#!/usr/bin/env python3
"""Print a paper's PDF text page by page with page links, like the plugin's get_fulltext tool.

Reads the PDF from Zotero's storage, so it works for any paper with a PDF, indexed or not.
"""

from __future__ import annotations

import argparse

from zvlib import cli
from zvlib.query import MAX_FULLTEXT_PAGES, get_fulltext


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("item_key", help="Zotero item key of the paper (not of the PDF)")
    parser.add_argument("--attachment-key", help="Read one of the paper's other_pdfs instead of its main PDF")
    parser.add_argument("--output", choices=("text", "file_path"), default="text",
                        help="text (default) or file_path, the local PDF path")
    parser.add_argument("--start-page", type=int, default=1, help="First page, from 1 (default: 1)")
    parser.add_argument("--max-pages", type=int, default=MAX_FULLTEXT_PAGES,
                        help=f"Pages to return, 1-{MAX_FULLTEXT_PAGES} (default: {MAX_FULLTEXT_PAGES})")
    parser.add_argument("--library-id", type=int, help="Library of the item, when its key exists in several")
    cli.add_zotero_args(parser)
    args = parser.parse_args()

    paths = cli.zotero_paths(args)
    with cli.open_library(args, paths, None) as (library, reader, _snapshot):
        text = get_fulltext(reader, library, args.item_key, library_id=args.library_id,
                            attachment_key=args.attachment_key, output=args.output,
                            start_page=args.start_page, max_pages=args.max_pages)
    print(text)
    return 0


if __name__ == "__main__":
    cli.run(main)
