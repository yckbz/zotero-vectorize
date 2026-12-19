#!/usr/bin/env python3
"""Embed the metadata of every Zotero item again (title, authors, year, venue, DOI, tags, abstract).

Writes metadata_vectors.json in the plugin's JSON layout. With the store's own model the old vectors stay usable
until each is replaced, and an interrupted run is finished by apply_incremental_updates.py.
"""

from __future__ import annotations

import argparse

from zvlib import cli
from zvlib.commands import sync_main
from zvlib.sync import METADATA


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_zotero_args(parser)
    cli.add_output_arg(parser)
    cli.add_model_args(parser)
    args = parser.parse_args()
    return sync_main(args, parts=(METADATA,), rebuild=(METADATA,), apply_changes=True)


if __name__ == "__main__":
    cli.run(main)
