#!/usr/bin/env python3
"""Back up the vector store files now, keeping only the newest backups of each.

Every update already keeps the two previous versions of each file (.bak.1 and .bak.2); use this before changing
the store by hand.
"""

from __future__ import annotations

import argparse
import re

from zvlib import cli
from zvlib.store import BACKUPS_KEPT, STORE_FILES, rotate_backups


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_output_arg(parser)
    parser.add_argument("--keep", type=int, default=BACKUPS_KEPT,
                        help=f"Backups kept per file (default: {BACKUPS_KEPT})")
    # Accepted for compatibility with skill 1.x; backups need no Zotero paths.
    for flag in ("--data-dir", "--db", "--storage-dir"):
        parser.add_argument(flag, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.keep < 1:
        raise cli.UserError("--keep must be at least 1")

    directory = cli.output_dir(args)
    created, removed = [], []
    for name in STORE_FILES:
        path = directory / name
        if not path.is_file():
            continue
        rotate_backups(path, keep=args.keep)
        created.append(f"{name}.bak.1")
        pattern = re.compile(re.escape(name) + r"\.bak\.([0-9]+)$")
        for backup in directory.iterdir():
            match = pattern.match(backup.name)
            if match and int(match.group(1)) > args.keep:
                backup.unlink()
                removed.append(backup.name)
    if not created:
        raise cli.UserError(f"No vector store files in {directory}")
    cli.print_json({"output_dir": str(directory), "created_backups": created, "removed_backups": sorted(removed),
                    "keep": args.keep})
    return 0


if __name__ == "__main__":
    cli.run(main)
