#!/usr/bin/env python3
"""Find papers in the store whose metadata resembles a given paper's, like the plugin's find_related_papers tool."""

from __future__ import annotations

import argparse

from zvlib import cli
from zvlib.query import DEFAULT_PAPERS, MAX_RELATED, StoreIndex


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("item_key", help="Zotero item key, as search_papers.py returns it")
    parser.add_argument("--limit", type=int, default=DEFAULT_PAPERS,
                        help=f"Number of papers, 1-{MAX_RELATED} (default: {DEFAULT_PAPERS})")
    parser.add_argument("--library-id", type=int, help="Library of the item, when its key exists in several")
    cli.add_output_arg(parser)
    args = parser.parse_args()

    store = cli.load_search_store(cli.output_dir(args))
    cli.print_json(StoreIndex(store).find_related_papers(args.item_key, library_id=args.library_id, limit=args.limit))
    return 0


if __name__ == "__main__":
    cli.run(main)
