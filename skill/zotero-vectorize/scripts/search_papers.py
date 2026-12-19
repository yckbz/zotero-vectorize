#!/usr/bin/env python3
"""Search the vector store by topic, question or details, like the plugin's search_papers tool.

Ranks papers by meaning and by query words (hybrid, the default), or by words only (--match keyword), and returns
each paper's best passages with their pages and zotero:// links, as JSON.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from zvlib import cli
from zvlib.query import DEFAULT_PAPERS, MAX_PAPERS, StoreIndex


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("query", nargs="+", help="What to look for; any language")
    parser.add_argument("--match", choices=("hybrid", "keyword"), default="hybrid",
                        help="hybrid (default) matches meaning and words; keyword matches the query words only, "
                        "for exact terms, formulas, names or identifiers")
    parser.add_argument("--author", help="Only papers with an author whose name contains this text")
    parser.add_argument("--year-from", type=int, help="Only papers published in or after this year")
    parser.add_argument("--year-to", type=int, help="Only papers published in or before this year")
    parser.add_argument("--limit", type=int, default=DEFAULT_PAPERS,
                        help=f"Number of papers, 1-{MAX_PAPERS} (default: {DEFAULT_PAPERS})")
    tuning = parser.add_argument_group("ranking (default: the Zotero plugin's search settings)")
    tuning.add_argument("--semantic-weight", type=float,
                        help="Weight of meaning against words in hybrid search, 0-1 (default: the plugin's "
                        "Semantic Weight, else 0.35 for local models)")
    tuning.add_argument("--normalize-notation", action=argparse.BooleanOptionalAction,
                        help="Match plain digits to subscript and superscript digits (default: the plugin's setting)")
    tuning.add_argument("--skip-reference-passages", action=argparse.BooleanOptionalAction,
                        help="Ignore passages from reference lists (default: the plugin's setting)")
    cli.add_output_arg(parser)
    parser.add_argument("--data-dir", help="Zotero data directory, to find the plugin's copy of the model")
    parser.add_argument("--model-dir", type=Path, help="Folder holding the store's model files")
    args = parser.parse_args()
    if args.semantic_weight is not None and not 0 <= args.semantic_weight <= 1:
        raise cli.UserError("--semantic-weight must be between 0 and 1")
    prefs = cli.plugin_preferences()
    semantic_weight = prefs.semantic_weight if args.semantic_weight is None else args.semantic_weight
    normalize_notation = prefs.normalize_notation if args.normalize_notation is None else args.normalize_notation
    skip_references = prefs.skip_reference_passages if args.skip_reference_passages is None \
        else args.skip_reference_passages

    query = " ".join(args.query)
    store = cli.load_search_store(cli.output_dir(args))
    index = StoreIndex(store)
    warnings: list[str] = []
    query_vector = None
    if args.match == "hybrid" and semantic_weight != 0 and index.index.has_vectors():
        embedder, warnings = cli.load_query_embedder(store, args)
        if embedder is not None:
            query_vector = embedder.embed_query(query)
    result = index.search_papers(
        query, query_vector, match=args.match, author=args.author, year_from=args.year_from, year_to=args.year_to,
        limit=args.limit, semantic_weight=semantic_weight, normalize_notation=normalize_notation,
        skip_reference_passages=skip_references,
    )
    if warnings:
        result["search"]["warnings"] = warnings
    cli.print_json(result)
    return 0


if __name__ == "__main__":
    cli.run(main)
