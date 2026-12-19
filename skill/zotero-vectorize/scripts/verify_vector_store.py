#!/usr/bin/env python3
"""Check the vector store's files: counts, sizes, model, page numbers and the skill's update state.

Reads only the store, not Zotero; check_incremental_updates.py compares the store with the library.
Exit status 1 means problems were found.
"""

from __future__ import annotations

import argparse

from zvlib import cli
from zvlib.store import (
    FULLTEXT_FILE,
    METADATA_FILE,
    README_FILE,
    STORE_FILES,
    STORE_META_FILE,
    human_size,
    store_file_sizes,
)


def check_store(store) -> tuple[list[str], list[str]]:
    problems: list[str] = []
    warnings: list[str] = []
    header = store.header
    if store.skipped_entries:
        problems.append(f"{store.skipped_entries} entries have no usable embedding and are ignored")
    if header.get("item_count") is not None and header["item_count"] != len(store.items):
        problems.append(f"{STORE_META_FILE} counts {header['item_count']} metadata entries, "
                        f"{METADATA_FILE} has {len(store.items)} (an update was interrupted; run it again)")
    if header.get("chunk_count") is not None and header["chunk_count"] != store.chunk_count:
        problems.append(f"{STORE_META_FILE} counts {header['chunk_count']} passages, "
                        f"{FULLTEXT_FILE} has {store.chunk_count} (an update was interrupted; run it again)")
    if not store.is_empty() and not store.model:
        problems.append("The store does not record its embedding model")

    seen_ids: set[str] = set()
    bad_pages = bad_order = bad_offsets = duplicates = 0
    for records in store.chunks.values():
        for position, record in enumerate(records):
            entry = record.entry
            page_index = entry.get("page_index")
            if not isinstance(page_index, int) or page_index < 0 or entry.get("page") != page_index + 1:
                bad_pages += 1
            if entry.get("chunk_index") != position:
                bad_order += 1
            start, end = entry.get("char_start"), entry.get("char_end")
            if not isinstance(start, int) or not isinstance(end, int) or not 0 <= start <= end:
                bad_offsets += 1
            chunk_id = str(entry.get("chunk_id") or "")
            if chunk_id in seen_ids:
                duplicates += 1
            seen_ids.add(chunk_id)
    for count, what in ((bad_pages, "have a missing or inconsistent page"),
                        (bad_order, "are out of order or have gaps in chunk_index"),
                        (bad_offsets, "have invalid character offsets"),
                        (duplicates, "repeat another passage's chunk_id")):
        if count:
            problems.append(f"{count} passages {what}")

    if store.has_skill_state:
        states = store.attachment_state
        for key, state in states.items():
            library_id, _, attachment_key = key.partition("/")
            records = store.chunks.get((int(library_id), attachment_key), [])
            if state.get("status") == "indexed" and len(records) != state.get("chunk_count"):
                problems.append(f"PDF {attachment_key}: {len(records)} passages stored, "
                                f"{state.get('chunk_count')} recorded")
        unrecorded = [ref for ref in store.chunks if f"{ref[0]}/{ref[1]}" not in states]
        if unrecorded:
            warnings.append(f"{len(unrecorded)} PDFs have passages but no update state; "
                            "the next update records them without reading them again")
        failed = [state for state in states.values() if state.get("status") == "error"]
        if failed:
            warnings.append(f"{len(failed)} PDFs could not be read; the next update tries them again")
        pending = store.skill.get("pending_rebuild") or {}
        for part, refs in pending.items():
            if refs:
                warnings.append(f"A {part} rebuild was interrupted with {len(refs)} entries left; "
                                "apply_incremental_updates.py finishes it")
    elif not store.is_empty():
        warnings.append("The store has no skill update state (for example a plugin export); "
                        "the first update records it")
    if not store.is_empty() and not store.header.get("embedding_profile_id"):
        warnings.append("The vectors record no embedding profile (for example a plugin export of a legacy or "
                        "imported index); updates need a rebuild, and search may rank less accurately")
    return problems, warnings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    cli.add_output_arg(parser)
    # Accepted for compatibility with skill 1.x; verification needs no Zotero paths.
    for flag in ("--data-dir", "--db", "--storage-dir"):
        parser.add_argument(flag, help=argparse.SUPPRESS)
    args = parser.parse_args()

    directory = cli.output_dir(args)
    exists = {name: (directory / name).is_file() for name in (*STORE_FILES, README_FILE)}
    sizes = store_file_sizes(directory)
    report = {
        "output_dir": str(directory),
        "exists": exists,
        "sizes": {name: {"bytes": size, "human": human_size(size)} for name, size in sizes.items()},
    }
    store, legacy = cli.load_store(directory)
    if legacy:
        report.update({"ok": False, "format": "zotero-vectorize skill 1.x", "problems": [
            "The store was written by skill 1.x, whose passages carry no pages. Rebuild it with "
            "build_metadata_vectors.py and build_fulltext_vectors.py."]})
        cli.print_json(report)
        return 1
    if not any(exists[name] for name in STORE_FILES):
        report.update({"ok": False, "problems": ["No vector store in this folder"]})
        cli.print_json(report)
        return 1

    problems, warnings = check_store(store)
    skill = store.skill if store.has_skill_state else {}
    report.update({
        "ok": not problems,
        "model": {
            "engine": store.engine or None,
            "model": store.model or None,
            "dimension": store.dimension or None,
            "max_seq_length": skill.get("max_seq_length"),
            "embedding_profile_id": store.header.get("embedding_profile_id"),
        },
        "counts": {
            "metadata_items": len(store.items),
            "fulltext_attachments": len(store.chunks),
            "fulltext_chunks": store.chunk_count,
            "pages_cited": len({(ref, record.entry.get("page_index")) for ref, records in store.chunks.items()
                                for record in records}),
        },
        "chunking": skill.get("chunking"),
        "created_at": store.header.get("created_at"),
        "updated_at": store.header.get("updated_at"),
        "last_runs": (skill.get("history") or [])[-3:],
        "problems": problems,
        "warnings": warnings,
    })
    cli.print_json(report)
    return 0 if not problems else 1


if __name__ == "__main__":
    cli.run(main)
