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
    resolve_model,
)
from zvlib.sync import stderr_log


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_zotero_args(parser)
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Model id (default: {DEFAULT_MODEL})")
    parser.add_argument("--model-dir", type=Path, help="Download into this folder instead of the skill's cache "
                        f"({default_cache_dir()})")
    parser.add_argument("--mirror", choices=MIRRORS, default="huggingface",
                        help="Host tried first; the other is the fallback")
    parser.add_argument("--list", action="store_true", help="List the models the plugin offers and exit")
    args = parser.parse_args()

    if args.list:
        cli.print_json({"models": [
            {"id": preset.id, "dimensions": preset.dims, "size": preset.size_label,
             "cross_lingual": preset.cross_lingual, "description": preset.description,
             "default": preset.id == DEFAULT_MODEL}
            for preset in MODEL_PRESETS.values()]})
        return 0
    if args.model not in MODEL_PRESETS:
        stderr_log(f"Note: {args.model} is not one of the plugin's models; it needs tokenizer.json and an ONNX file.")
    paths = cli.zotero_paths(args)
    resolved = resolve_model(args.model, model_dir=args.model_dir, zotero_data_dir=paths.data_dir,
                             allow_download=True, mirror=args.mirror, log=stderr_log)
    embedder = OnnxEmbedder(args.model, resolved.files, DEFAULT_MAX_SEQ_LENGTH)
    cli.print_json({
        "model": args.model,
        "source": resolved.source,
        "directory": str(resolved.files.directory),
        "files": {"model": resolved.files.model.name, "tokenizer": resolved.files.tokenizer.name},
        "dimensions": embedder.dimensions,
        "revision": embedder.revision,
        "cache_folder_name": model_slug(args.model),
    })
    return 0


if __name__ == "__main__":
    cli.run(main)
