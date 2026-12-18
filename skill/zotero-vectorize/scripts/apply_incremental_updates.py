#!/usr/bin/env python3
"""Update the vector store with the changes check_incremental_updates.py reports.

New and changed items are embedded, deleted ones removed, and only new or changed PDFs are read again.
Progress is saved every few minutes and on Ctrl-C, so an interrupted update can simply be run again.
"""

from __future__ import annotations

import argparse

from zvlib import cli
from zvlib.commands import sync_main
from zvlib.sync import FULLTEXT, METADATA, PARTS


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_zotero_args(parser)
    cli.add_output_arg(parser)
    cli.add_model_args(parser)
    cli.add_chunk_args(parser)
    parser.add_argument("--item-id", action="append", type=int, help="Only this Zotero item ID (repeatable)")
    only = parser.add_mutually_exclusive_group()
    only.add_argument("--metadata-only", action="store_true", help="Update only metadata vectors")
    only.add_argument("--fulltext-only", action="store_true", help="Update only full-text passages")
    args = parser.parse_args()
    parts = (METADATA,) if args.metadata_only else (FULLTEXT,) if args.fulltext_only else PARTS
    return sync_main(args, parts=parts, apply_changes=True,
                     only_item_ids=set(args.item_id) if args.item_id else None)


if __name__ == "__main__":
    cli.run(main)
