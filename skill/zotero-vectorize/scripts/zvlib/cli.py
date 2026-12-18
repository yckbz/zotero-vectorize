"""Command-line plumbing shared by the scripts: common flags, path resolution, model loading and error output."""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, NoReturn

from .embedding import (
    MIRRORS,
    ModelNotAvailable,
    OnnxEmbedder,
    files_revision,
    resolve_model,
)
from .pdf import MissingDependency
from .store import LegacyStoreError, StoreError, VectorStore
from .sync import Settings, stderr_log
from .zotero_db import LibrarySnapshot, ZoteroError, ZoteroPaths, ZoteroReader, resolve_zotero_paths, snapshot_database

EXIT_ERROR = 1
EXIT_BLOCKED = 2
EXIT_INTERRUPTED = 130


class UserError(RuntimeError):
    """A problem the user can fix; reported without a traceback."""


def fail(message: str, code: int = EXIT_ERROR) -> NoReturn:
    print(f"Error: {message}", file=sys.stderr, flush=True)
    raise SystemExit(code)


def print_json(payload) -> None:
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
    sys.stdout.flush()


def use_utf8_output() -> None:
    """Write UTF-8 whatever the console or pipe encoding is (on Windows a pipe defaults to the ANSI code page,
    which cannot encode most titles)."""
    for stream, errors in ((sys.stdout, "strict"), (sys.stderr, "backslashreplace")):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors=errors)
            except (ValueError, OSError):
                pass


def _interrupt(_signum, _frame) -> None:
    raise KeyboardInterrupt


def run(main: Callable[[], int | None]) -> NoReturn:
    """Run a script's main function, turning expected failures into short messages and exit codes."""
    use_utf8_output()
    # A terminated background run saves its progress as Ctrl-C does.
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _interrupt)
    try:
        code = main()
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        raise SystemExit(EXIT_INTERRUPTED)
    except (UserError, ZoteroError, StoreError, ModelNotAvailable, MissingDependency, ValueError) as error:
        fail(str(error))
    raise SystemExit(code or 0)


# --- Flags -------------------------------------------------------------------------------------------------------

def add_zotero_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("Zotero")
    group.add_argument("--data-dir", help="Zotero data directory (default: $ZOTERO_DATA_DIR, Zotero's setting, ~/Zotero)")
    group.add_argument("--db", help="zotero.sqlite (default: <data-dir>/zotero.sqlite or $ZOTERO_DB)")
    group.add_argument("--storage-dir", help="Attachment storage (default: <data-dir>/storage or $ZOTERO_STORAGE)")
    group.add_argument("--linked-attachment-base", help="Base directory of linked files saved with relative paths "
                       "(default: Zotero's setting or $ZOTERO_LINKED_ATTACHMENT_BASE)")
    group.add_argument("--snapshot-db", help="Read this existing snapshot instead of taking a new one")


def add_output_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output-dir", help="Vector store directory (default: $ZOTERO_VECTORS_DIR or ./zotero-vectors)")


def add_model_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("embedding model")
    group.add_argument("--model", help="Model id (default: the store's model, else "
                       "Xenova/paraphrase-multilingual-MiniLM-L12-v2, the plugin's default)")
    group.add_argument("--model-dir", type=Path, help="Folder with tokenizer.json and an ONNX model; nothing is "
                       "downloaded (default: $ZOTERO_VECTORIZE_MODEL_DIR)")
    group.add_argument("--max-seq-length", type=int, help="Tokens per text, 64-512 (default: the store's, else 512)")
    group.add_argument("--offline", action="store_true", help="Never download; fail fast if the model is missing "
                       "(also $ZOTERO_VECTORIZE_OFFLINE=1 or $HF_HUB_OFFLINE=1)")
    group.add_argument("--mirror", choices=MIRRORS, default="huggingface",
                       help="Host tried first for downloads; the other is the fallback")
    # Accepted for compatibility with skill 1.x; batch sizes now follow the plugin so vectors match it.
    for flag in ("--batch-size", "--metadata-batch-size", "--fulltext-batch-size"):
        group.add_argument(flag, type=int, help=argparse.SUPPRESS)


def add_chunk_args(parser: argparse.ArgumentParser) -> None:
    group = parser.add_argument_group("PDF passages")
    group.add_argument("--chunk-size", type=int, help="Characters per passage, 180-2000 (default: the store's, else 1024)")
    group.add_argument("--chunk-overlap", type=int, help="Characters shared by neighbouring passages, 0-600 "
                       "(default: the store's, else 128)")
    group.add_argument("--max-pdf-pages", type=int, help="Pages read per PDF, 0 for all (default: the store's, else 64)")


def setting_overrides(args: argparse.Namespace) -> dict:
    return {
        "model_id": getattr(args, "model", None),
        "max_seq_length": getattr(args, "max_seq_length", None),
        "chunk_size": getattr(args, "chunk_size", None),
        "chunk_overlap": getattr(args, "chunk_overlap", None),
        "max_pdf_pages": getattr(args, "max_pdf_pages", None),
    }


def warn_ignored_flags(args: argparse.Namespace) -> None:
    if any(getattr(args, name, None) is not None for name in ("batch_size", "metadata_batch_size", "fulltext_batch_size")):
        stderr_log("Note: batch-size flags are ignored; batches follow the plugin so the vectors match it.")


# --- Paths -------------------------------------------------------------------------------------------------------

def zotero_paths(args: argparse.Namespace) -> ZoteroPaths:
    return resolve_zotero_paths(
        data_dir=args.data_dir, database=args.db, storage=args.storage_dir,
        linked_attachment_base=getattr(args, "linked_attachment_base", None),
    )


def output_dir(args: argparse.Namespace) -> Path:
    return Path(args.output_dir or os.environ.get("ZOTERO_VECTORS_DIR") or Path.cwd() / "zotero-vectors").expanduser()


@contextmanager
def open_library(args: argparse.Namespace, paths: ZoteroPaths, snapshot_dir: Path | None) -> Iterator[
        tuple[LibrarySnapshot, ZoteroReader, Path]]:
    """Snapshot the database (or use --snapshot-db) and read the library from it.

    Without a snapshot directory the snapshot goes to a temporary folder that is removed afterwards.
    """
    with tempfile.TemporaryDirectory(prefix="zotero-vectorize-") as temporary:
        if args.snapshot_db:
            snapshot = Path(args.snapshot_db).expanduser()
            if not snapshot.is_file():
                raise UserError(f"Snapshot not found: {snapshot}")
        else:
            snapshot = snapshot_database(paths.database, snapshot_dir or Path(temporary))
        reader = ZoteroReader(snapshot, paths)
        try:
            yield reader.read(), reader, snapshot
        finally:
            reader.close()


LOCK_FILE = ".zotero-vectorize.lock"


@contextmanager
def store_lock(directory: Path) -> Iterator[None]:
    """Hold the store for one writer. The operating system releases the lock when the process ends, so a crashed
    run never leaves the store locked."""
    directory.mkdir(parents=True, exist_ok=True)
    handle = open(directory / LOCK_FILE, "a+b")
    try:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            raise UserError(f"Another build or update is running on {directory}; wait for it to finish.") from error
        try:
            yield
        finally:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                try:
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
    finally:
        handle.close()


def load_store(directory: Path) -> tuple[VectorStore, bool]:
    """The store in a directory and whether it is a skill 1.x store (which loads as empty)."""
    try:
        return VectorStore.load(directory), False
    except LegacyStoreError:
        return VectorStore(directory=directory), True


# --- Model -------------------------------------------------------------------------------------------------------

def installed_revision(settings: Settings, args: argparse.Namespace, paths: ZoteroPaths) -> str | None:
    """Revision of the installed model files, or None when the model is not installed."""
    try:
        resolved = resolve_model(settings.model_id, model_dir=args.model_dir, zotero_data_dir=paths.data_dir,
                                 allow_download=False)
    except ModelNotAvailable:
        return None
    return files_revision(resolved.files)


def load_embedder(settings: Settings, args: argparse.Namespace, paths: ZoteroPaths) -> OnnxEmbedder:
    resolved = resolve_model(
        settings.model_id, model_dir=args.model_dir, zotero_data_dir=paths.data_dir,
        allow_download=True, offline=bool(getattr(args, "offline", False)), mirror=getattr(args, "mirror", "huggingface"),
        log=stderr_log,
    )
    source = {"zotero-plugin": "the Zotero plugin's copy", "cache": "the skill's model cache",
              "downloaded": "a new download", "model-dir": "--model-dir", "env": "$ZOTERO_VECTORIZE_MODEL_DIR"}
    stderr_log(f"Model {settings.model_id} from {source.get(resolved.source, resolved.source)}")
    return OnnxEmbedder(settings.model_id, resolved.files, settings.max_seq_length)

