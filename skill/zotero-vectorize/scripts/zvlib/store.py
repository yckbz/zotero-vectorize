"""The vector store on disk, in the plugin's three-file JSON layout (``src/core/compat-json.ts``).

``metadata_vectors.json`` and ``fulltext_vectors.json`` hold exactly the entries the plugin exports, and
``vector_store_metadata.json`` holds the plugin's store header, so the plugin can import a store built here
(Settings, Import JSON) and the skill can read a store the plugin exported. What only the skill needs, such as
the state of each PDF for incremental updates, sits under the header's ``skill`` key, which the plugin ignores.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import numpy as np

METADATA_FILE = "metadata_vectors.json"
FULLTEXT_FILE = "fulltext_vectors.json"
STORE_META_FILE = "vector_store_metadata.json"
README_FILE = "README.md"
SNAPSHOT_DIR = "snapshots"
STORE_FILES = (METADATA_FILE, FULLTEXT_FILE, STORE_META_FILE)
COMPAT_SCHEMA_VERSION = "1.0"
SKILL_STATE_FORMAT = 2
BACKUPS_KEPT = 2
HISTORY_KEPT = 20


class StoreError(RuntimeError):
    """The store cannot be read or does not fit the request."""


class LegacyStoreError(StoreError):
    """The store was written by skill 1.x, whose vectors and passages cannot be reused."""


def now_iso() -> str:
    """The current UTC time as JavaScript's ``Date.prototype.toISOString`` writes it."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def round_embedding(vector: np.ndarray) -> list[float]:
    """``Number(v.toFixed(6))`` for each value, as the plugin exports embeddings."""
    return [round(float(value), 6) for value in vector]


def library_item_ref(library_id: int, key: str) -> str:
    """Text form of a (library, key) pair, used as a JSON object key."""
    return f"{library_id}/{key}"


def parse_ref(text: str) -> tuple[int, str]:
    library, _, key = text.partition("/")
    return int(library), key


@dataclass
class MetadataRecord:
    """One metadata entry; ``entry`` holds every exported field except the embedding."""

    entry: dict
    vector: np.ndarray

    @property
    def ref(self) -> tuple[int, str]:
        return (int(self.entry.get("library_id") or 1), str(self.entry["item_key"]))

    def to_json(self) -> dict:
        out = dict(self.entry)
        out["embedding"] = round_embedding(self.vector)
        # Keep the plugin's field order: updated_at comes after the embedding.
        out["updated_at"] = out.pop("updated_at", now_iso())
        return out


@dataclass
class ChunkRecord:
    entry: dict
    vector: np.ndarray

    @property
    def attachment_ref(self) -> tuple[int, str]:
        return (int(self.entry.get("library_id") or 1), str(self.entry["attachment_key"]))

    def to_json(self) -> dict:
        out = dict(self.entry)
        out["embedding"] = round_embedding(self.vector)
        return out


def _iter_json_array(path: Path) -> Iterator[dict]:
    """Entries of a JSON array file, read one line at a time when the file has one entry per line.

    Stores written by the skill have that layout, which keeps memory low for large libraries. Any other
    layout, such as the plugin's indented export, is detected on its first entry and parsed whole.
    """
    try:
        with path.open(encoding="utf-8") as f:
            if f.readline().strip() == "[":
                yielded = False
                for number, line in enumerate(f, start=2):
                    line = line.strip()
                    if not line or line == "]":
                        continue
                    try:
                        entry = json.loads(line[:-1] if line.endswith(",") else line)
                    except ValueError:
                        entry = None
                    if not isinstance(entry, dict):
                        if yielded:
                            raise StoreError(f"{path.name} is damaged at line {number}")
                        break  # Not one entry per line: parse the whole file below.
                    yielded = True
                    yield entry
                else:
                    return
    except OSError as error:
        raise StoreError(f"Cannot read {path.name}: {error}") from error
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise StoreError(f"Cannot read {path.name}: {error}") from error
    if not isinstance(data, list):
        raise LegacyStoreError(f"{path.name} is not a list of entries")
    for entry in data:
        if isinstance(entry, dict):
            yield entry


def _vector(values, dimension: int | None) -> np.ndarray | None:
    if not isinstance(values, list) or not values:
        return None
    try:
        vector = np.asarray(values, dtype=np.float32)
    except (TypeError, ValueError):
        return None
    if vector.ndim != 1 or (dimension and vector.shape[0] != dimension) or not np.all(np.isfinite(vector)):
        return None
    return vector


def _write_json_lines(path: Path, entries: Iterator[dict]) -> None:
    """Write a JSON array with one entry per line, atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write("[\n")
            first = True
            for entry in entries:
                if not first:
                    f.write(",\n")
                f.write(json.dumps(entry, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
                first = False
            f.write("\n]\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def rotate_backups(path: Path, keep: int = BACKUPS_KEPT) -> None:
    """Keep the current file as ``.bak.1`` and the one before as ``.bak.2`` (the plugin's ``rotateBackups``)."""
    if not path.exists() or keep <= 0:
        return
    for index in range(keep, 0, -1):
        source = path if index == 1 else path.with_name(f"{path.name}.bak.{index - 1}")
        target = path.with_name(f"{path.name}.bak.{index}")
        if source.exists():
            shutil.copy2(source, target)


def _is_legacy_metadata(entry: dict) -> bool:
    return "vector" in entry and "embedding" not in entry


def _is_legacy_chunk(entry: dict) -> bool:
    return isinstance(entry.get("chunks"), list) or ("vector" in entry and "embedding" not in entry)


@dataclass
class VectorStore:
    directory: Path
    header: dict = field(default_factory=dict)
    items: dict[tuple[int, str], MetadataRecord] = field(default_factory=dict)
    chunks: dict[tuple[int, str], list[ChunkRecord]] = field(default_factory=dict)
    skipped_entries: int = 0
    _backed_up: bool = False

    # --- header fields ----------------------------------------------------------------------------------------

    @property
    def engine(self) -> str:
        return str(self.header.get("engine") or "")

    @property
    def model(self) -> str:
        return str(self.header.get("model") or "")

    @property
    def dimension(self) -> int:
        return int(self.header.get("dimension") or 0)

    @property
    def skill(self) -> dict:
        """The skill's own state, created on first use."""
        state = self.header.get("skill")
        if not isinstance(state, dict):
            state = {}
            self.header["skill"] = state
        return state

    @property
    def has_skill_state(self) -> bool:
        return isinstance(self.header.get("skill"), dict) and bool(self.header["skill"].get("format"))

    @property
    def attachment_state(self) -> dict[str, dict]:
        state = self.skill.get("attachments")
        if not isinstance(state, dict):
            state = {}
            self.skill["attachments"] = state
        return state

    @property
    def chunk_count(self) -> int:
        return sum(len(records) for records in self.chunks.values())

    def is_empty(self) -> bool:
        return not self.items and not self.chunks

    # --- reading ------------------------------------------------------------------------------------------------

    @classmethod
    def exists(cls, directory: Path) -> bool:
        return any((directory / name).exists() for name in STORE_FILES)

    @classmethod
    def load(cls, directory: Path) -> "VectorStore":
        """Read a store; a missing store reads as an empty one. Raises LegacyStoreError for a skill 1.x store."""
        store = cls(directory=directory)
        header_path = directory / STORE_META_FILE
        if header_path.exists():
            try:
                header = json.loads(header_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise StoreError(f"Cannot read {STORE_META_FILE}: {error}") from error
            if not isinstance(header, dict):
                raise StoreError(f"{STORE_META_FILE} is not a JSON object")
            store.header = header
        dimension = store.dimension or None

        metadata_path = directory / METADATA_FILE
        if metadata_path.exists():
            for entry in _iter_json_array(metadata_path):
                if _is_legacy_metadata(entry):
                    raise LegacyStoreError("metadata_vectors.json was written by zotero-vectorize skill 1.x")
                vector = _vector(entry.pop("embedding", None), dimension)
                if vector is None or not entry.get("item_key"):
                    store.skipped_entries += 1
                    continue
                dimension = dimension or vector.shape[0]
                record = MetadataRecord(entry, vector)
                store.items[record.ref] = record

        fulltext_path = directory / FULLTEXT_FILE
        if fulltext_path.exists():
            for entry in _iter_json_array(fulltext_path):
                if _is_legacy_chunk(entry):
                    raise LegacyStoreError("fulltext_vectors.json was written by zotero-vectorize skill 1.x")
                vector = _vector(entry.pop("embedding", None), dimension)
                if vector is None or not entry.get("attachment_key") or not entry.get("text"):
                    store.skipped_entries += 1
                    continue
                dimension = dimension or vector.shape[0]
                record = ChunkRecord(entry, vector)
                store.chunks.setdefault(record.attachment_ref, []).append(record)
        for records in store.chunks.values():
            records.sort(key=lambda record: int(record.entry.get("chunk_index") or 0))

        if not store.is_empty() and not store.header.get("source") and not store.header.get("model"):
            raise LegacyStoreError("vector_store_metadata.json was written by zotero-vectorize skill 1.x")
        if dimension and not store.dimension:
            store.header["dimension"] = dimension
        return store

    # --- writing ------------------------------------------------------------------------------------------------

    def set_model(self, *, engine: str, model: str, fingerprint: str, profile_id: str | None, dimension: int) -> None:
        self.header.update({
            "schema_version": COMPAT_SCHEMA_VERSION,
            "source": "zotero-vectorize",
            "engine": engine,
            "model": model,
            "model_fingerprint": fingerprint,
            "embedding_profile_id": profile_id,
            "dimension": dimension,
        })
        if profile_id is None:
            self.header.pop("embedding_profile_id", None)

    def clear_metadata(self) -> None:
        self.items.clear()

    def clear_fulltext(self) -> None:
        self.chunks.clear()
        self.attachment_state.clear()

    def save(self) -> None:
        """Write all three files. The first save in a run first keeps the previous files as backups."""
        self.directory.mkdir(parents=True, exist_ok=True)
        if not self._backed_up:
            for name in STORE_FILES:
                rotate_backups(self.directory / name)
            self._backed_up = True
        now = now_iso()
        self.header.setdefault("schema_version", COMPAT_SCHEMA_VERSION)
        self.header.setdefault("source", "zotero-vectorize")
        self.header.setdefault("created_at", now)
        self.header["item_count"] = len(self.items)
        self.header["chunk_count"] = self.chunk_count
        self.header["updated_at"] = now
        self.skill["format"] = SKILL_STATE_FORMAT

        items = sorted(self.items.values(), key=lambda record: record.ref)
        _write_json_lines(self.directory / METADATA_FILE, (record.to_json() for record in items))
        chunk_lists = [self.chunks[ref] for ref in sorted(self.chunks)]
        _write_json_lines(self.directory / FULLTEXT_FILE,
                          (record.to_json() for records in chunk_lists for record in records))
        # The header goes last: a run interrupted before this point leaves the previous header, whose counts no
        # longer match, which `verify_vector_store.py` reports.
        write_json(self.directory / STORE_META_FILE, self._ordered_header())
        self._write_readme()

    def _write_readme(self) -> None:
        chunking = self.skill.get("chunking") if isinstance(self.skill.get("chunking"), dict) else {}
        lines = [
            "# Zotero vector store",
            "",
            "Built by the zotero-vectorize skill in the JSON layout of the Zotero Vectorize plugin. "
            "This file is rewritten on every update.",
            "",
            f"- Updated: {self.header.get('updated_at', '')}",
            f"- Model: {self.engine} / {self.model} ({self.dimension or '?'} dimensions)",
            f"- Embedding profile: {self.header.get('embedding_profile_id') or 'not recorded'}",
            f"- Metadata entries: {len(self.items)}",
            f"- Full-text passages: {self.chunk_count} from {len(self.chunks)} PDF attachment(s)",
        ]
        if chunking:
            pages = chunking.get("max_pdf_pages")
            lines.append(f"- Passages: {chunking.get('chunk_size')} characters, {chunking.get('chunk_overlap')} "
                         f"overlap, {'all' if pages == 0 else f'first {pages}'} pages per PDF")
        lines += [
            "",
            "## Files",
            "",
            f"- `{METADATA_FILE}`: one entry per Zotero item, with its metadata, the embedded text and its vector.",
            f"- `{FULLTEXT_FILE}`: one entry per PDF passage, with its page (`page_index` from 0, `page` from 1) "
            "and its vector.",
            f"- `{STORE_META_FILE}`: model, counts and the skill's update state (under `skill`).",
            "- `*.bak.1`, `*.bak.2`: the two previous versions of each file.",
            f"- `{SNAPSHOT_DIR}/`: read-only copies of the Zotero database used for updates.",
            "",
            "## Use",
            "",
            "- Search with `scripts/search_papers.py`; update with `scripts/check_incremental_updates.py` "
            "and `scripts/apply_incremental_updates.py`.",
            "- Zotero Vectorize can import this folder: Settings, Import Index…, Three-File Vector JSON.",
            "",
        ]
        (self.directory / README_FILE).write_text("\n".join(lines), encoding="utf-8")

    def _ordered_header(self) -> dict:
        order = ("schema_version", "source", "engine", "model", "model_fingerprint", "embedding_profile_id",
                 "dimension", "item_count", "chunk_count", "created_at", "updated_at")
        out = {key: self.header[key] for key in order if key in self.header}
        out.update({key: value for key, value in self.header.items() if key not in out})
        return out

    def add_history(self, event: dict) -> None:
        history = self.skill.get("history")
        if not isinstance(history, list):
            history = []
        history.append(event)
        self.skill["history"] = history[-HISTORY_KEPT:]


def human_size(size: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"  # pragma: no cover


def store_file_sizes(directory: Path) -> dict[str, int]:
    return {name: (directory / name).stat().st_size for name in STORE_FILES if (directory / name).exists()}


def is_finite_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
