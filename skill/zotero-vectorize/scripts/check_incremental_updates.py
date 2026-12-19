#!/usr/bin/env python3
"""Compare the Zotero library with the vector store and report what an update would change. Changes nothing.

Exit status 2 means the store cannot be updated as it is (see "blockers" in the report).
"""

from __future__ import annotations

import argparse

from zvlib import cli
from zvlib.commands import sync_main


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_zotero_args(parser)
    cli.add_output_arg(parser)
    cli.add_model_args(parser)
    cli.add_chunk_args(parser)
    parser.add_argument("--item-id", action="append", type=int, help="Only this Zotero item ID (repeatable)")
    parser.add_argument("--limit", type=int, default=20, help="Rows in each preview list (default: 20)")
    args = parser.parse_args()
    return sync_main(args, apply_changes=False, preview=max(0, args.limit),
                     only_item_ids=set(args.item_id) if args.item_id else None)


if __name__ == "__main__":
    cli.run(main)
