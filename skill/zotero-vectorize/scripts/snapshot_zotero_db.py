#!/usr/bin/env python3
"""Copy the Zotero database into a consistent, read-only snapshot. Zotero may stay open; it is never modified.

The build and update scripts take their own snapshot; this script is for inspecting the database separately.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from zvlib import cli
from zvlib.store import SNAPSHOT_DIR
from zvlib.zotero_db import DEFAULT_SNAPSHOTS_KEPT, list_snapshots, snapshot_database


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_zotero_args(parser)
    cli.add_output_arg(parser)
    parser.add_argument("--snapshot-dir", help="Where snapshots go (default: <output-dir>/snapshots)")
    parser.add_argument("--keep", type=int, default=DEFAULT_SNAPSHOTS_KEPT,
                        help=f"Snapshots kept in that folder (default: {DEFAULT_SNAPSHOTS_KEPT})")
    args = parser.parse_args()
    if args.keep < 1:
        raise cli.UserError("--keep must be at least 1")

    paths = cli.zotero_paths(args)
    snapshot_dir = Path(args.snapshot_dir).expanduser() if args.snapshot_dir else cli.output_dir(args) / SNAPSHOT_DIR
    snapshot = snapshot_database(paths.database, snapshot_dir, keep=args.keep)
    cli.print_json({
        "source_db": str(paths.database),
        "snapshot_db": str(snapshot),
        "snapshot_exists": snapshot.is_file(),
        "snapshots": [path.name for path in list_snapshots(snapshot_dir)],
    })
    return 0


if __name__ == "__main__":
    cli.run(main)
