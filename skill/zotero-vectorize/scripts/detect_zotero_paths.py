#!/usr/bin/env python3
"""Show where the skill finds Zotero, the vector store, the embedding model and the plugin's settings, and which
packages are missing."""

from __future__ import annotations

import argparse
import importlib
import platform
import sys

from zvlib import cli
from zvlib.embedding import ModelNotAvailable
from zvlib.store import VectorStore


def package_version(name: str) -> str | None:
    try:
        module = importlib.import_module(name)
    except ImportError:
        return None
    return str(getattr(module, "__version__", None) or getattr(module, "VersionBind", None) or "installed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_zotero_args(parser)
    cli.add_output_arg(parser)
    parser.add_argument("--model", help="Model to look for (default: the store's model, else the plugin's)")
    parser.add_argument("--model-dir", help="Folder holding the model files")
    args = parser.parse_args()

    paths = cli.zotero_paths(args)
    directory = cli.output_dir(args)
    store, legacy = cli.load_store(directory)
    model_id = args.model or (store.model if not legacy and store.model else cli.default_model())
    try:
        resolved = cli.find_model(model_id, args, paths.data_dir)
        model = {"id": model_id, "installed": True, "source": resolved.source, "directory": str(resolved.files.directory)}
    except ModelNotAvailable:
        model = {"id": model_id, "installed": False,
                 "note": "Download it once with scripts/download_model.py, or pass --model-dir."}

    packages = {name: package_version(module) for name, module in
                (("numpy", "numpy"), ("regex", "regex"), ("onnxruntime", "onnxruntime"), ("pymupdf", "pymupdf"))}
    if packages["pymupdf"] is None and package_version("fitz"):
        packages["pymupdf"] = package_version("fitz")
    missing = [name for name, version in packages.items() if version is None]

    cli.print_json({
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "data_dir": str(paths.data_dir),
        "data_dir_source": paths.data_dir_source,
        "db_path": str(paths.database),
        "storage_dir": str(paths.storage),
        "linked_attachment_base": str(paths.linked_attachment_base) if paths.linked_attachment_base else None,
        "output_dir": str(directory),
        "exists": {
            "data_dir": paths.data_dir.is_dir(),
            "db_path": paths.database.is_file(),
            "storage_dir": paths.storage.is_dir(),
            "output_dir": directory.is_dir(),
            "vector_store": VectorStore.exists(directory),
        },
        "vector_store_format": "zotero-vectorize skill 1.x (rebuild needed)" if legacy else (
            "zotero-vectorize JSON" if VectorStore.exists(directory) else None),
        "model": model,
        "plugin_settings": cli.plugin_preferences().to_json(),
        "packages": packages,
        "missing_packages": missing,
        "notes": [note for note in (
            None if paths.database.is_file() else
            "zotero.sqlite was not found: in Zotero open Settings, Advanced, Files and Folders, Show Data Directory, "
            "and pass that folder with --data-dir.",
            None if not missing else "Install the missing packages: python -m pip install -r requirements.txt",
        ) if note],
    })
    return 0


if __name__ == "__main__":
    cli.run(main)
