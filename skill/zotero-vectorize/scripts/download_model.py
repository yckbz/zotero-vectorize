#!/usr/bin/env python3
"""Download the embedding model once, so builds and searches can run offline.

Nothing is downloaded when the Zotero plugin already has the model: the skill reads the plugin's copy. Where
huggingface.co is slow or blocked use --mirror hf-mirror, or set HF_ENDPOINT to another mirror.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from zvlib import cli
from zvlib.embedding import (
    DEFAULT_MAX_SEQ_LENGTH,
    DEFAULT_MODEL,
    MIRRORS,
    MODEL_PRESETS,
    OnnxEmbedder,
    default_cache_dir,
    model_slug,
)
from zvlib.sync import stderr_log


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_zotero_args(parser)
    parser.add_argument("--model", help=f"Model id (default: the Zotero plugin's local model, else {DEFAULT_MODEL})")
    parser.add_argument("--model-dir", type=Path, help="Download into this folder instead of the skill's cache "
                        f"({default_cache_dir()})")
    parser.add_argument("--mirror", choices=MIRRORS,
                        help="Host tried first; the other is the fallback (default: the plugin's choice, else huggingface)")
    parser.add_argument("--list", action="store_true", help="List the models the plugin offers and exit")
    args = parser.parse_args()

    if args.list:
        cli.print_json({"models": [
            {"id": preset.id, "dimensions": preset.dimensions, "size": preset.size_label,
             "cross_lingual": preset.cross_lingual, "description": preset.description,
             "default": preset.id == DEFAULT_MODEL}
            for preset in MODEL_PRESETS.values()]})
        return 0
    model_id = args.model or cli.default_model()
    if model_id not in MODEL_PRESETS:
        stderr_log(f"Note: {model_id} is not one of the plugin's models; it needs tokenizer.json and an ONNX file.")
    paths = cli.zotero_paths(args)
    resolved = cli.find_model(model_id, args, paths.data_dir, allow_download=True, download_to_model_dir=True)
    embedder = OnnxEmbedder(model_id, resolved.files, DEFAULT_MAX_SEQ_LENGTH)
    cli.print_json({
        "model": model_id,
        "source": resolved.source,
        "directory": str(resolved.files.directory),
        "files": {"model": resolved.files.model.name, "tokenizer": resolved.files.tokenizer.name},
        "dimensions": embedder.dimensions,
        "revision": embedder.revision,
        "cache_folder_name": model_slug(model_id),
    })
    return 0


if __name__ == "__main__":
    cli.run(main)
