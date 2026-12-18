#!/usr/bin/env python3
"""Read every PDF attachment again, split it into passages page by page and embed them.

Writes fulltext_vectors.json in the plugin's JSON layout, with each passage's real page. With the store's own
model the old passages stay usable until each PDF is redone, and an interrupted run is finished by
apply_incremental_updates.py.
"""

from __future__ import annotations

import argparse

from zvlib import cli
from zvlib.commands import sync_main
from zvlib.sync import FULLTEXT


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_zotero_args(parser)
    cli.add_output_arg(parser)
    cli.add_model_args(parser)
    cli.add_chunk_args(parser)
    args = parser.parse_args()
    return sync_main(args, parts=(FULLTEXT,), rebuild=(FULLTEXT,), apply_changes=True)


if __name__ == "__main__":
    cli.run(main)
