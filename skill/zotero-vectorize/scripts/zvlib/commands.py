"""The build, check and apply commands, which share one flow: snapshot, compare, then (unless checking) update."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path

from .cli import (
    EXIT_BLOCKED,
    EXIT_INTERRUPTED,
    installed_revision,
    load_embedder,
    load_store,
    open_library,
    output_dir,
    plugin_preferences,
    print_json,
    setting_overrides,
    store_lock,
    warn_ignored_flags,
    zotero_paths,
)
from .pdf import require_pymupdf
from .store import SNAPSHOT_DIR
from .sync import (
    PARTS,
    library_summary,
    make_plan,
    plugin_settings_notes,
    resolve_settings,
    run_plan,
    store_max_seq_length,
    store_summary,
)


def sync_main(
    args: argparse.Namespace,
    *,
    parts: tuple[str, ...] = PARTS,
    rebuild: tuple[str, ...] = (),
    apply_changes: bool,
    preview: int = 20,
    only_item_ids: set[int] | None = None,
) -> int:
    warn_ignored_flags(args)
    directory = output_dir(args)
    if not apply_changes:
        return _sync(args, directory, parts, rebuild, False, preview, only_item_ids)
    with store_lock(directory):
        return _sync(args, directory, parts, rebuild, True, preview, only_item_ids)


def _sync(args: argparse.Namespace, directory: Path, parts: tuple[str, ...], rebuild: tuple[str, ...],
          apply_changes: bool, preview: int, only_item_ids: set[int] | None) -> int:
    paths = zotero_paths(args)
    store, legacy = load_store(directory)
    known_store = None if legacy else store
    overrides = setting_overrides(args)
    settings = resolve_settings(known_store, overrides, plugin_preferences())
    revision = installed_revision(settings, args, paths)
    if not legacy and getattr(args, "max_seq_length", None) is None:
        # A plugin export records its token limit only inside the embedding profile id.
        inferred = store_max_seq_length(store, settings.model_id, revision)
        if inferred:
            settings = replace(settings, max_seq_length=inferred)
    notes = plugin_settings_notes(known_store, settings, plugin_preferences(), overrides, parts)
    # A plugin export does not record how its passages were cut; the plugin's settings are the best guess.
    export_layout = resolve_settings(known_store, {}, plugin_preferences()).chunking_key

    # A check only reads: its snapshot goes to a temporary folder, so it never writes into the store's directory.
    snapshot_dir = directory / SNAPSHOT_DIR if apply_changes else None
    with open_library(args, paths, snapshot_dir) as (library, _reader, snapshot):

        def plan_with(model_revision: str | None):
            plan = make_plan(store, library, settings, parts=parts, rebuild=rebuild, model_revision=model_revision,
                             only_item_ids=only_item_ids, legacy_store=legacy, export_chunking_key=export_layout)
            plan.notes.extend(notes)
            return plan

        plan = plan_with(revision)
        if revision is None and plan.needs_embedder and not plan.blockers:
            plan.notes.append(f"The model {settings.model_id} is not installed yet; "
                              "it is downloaded on first use (see download_model.py).")
        report = {
            "output_dir": str(directory),
            "snapshot": snapshot.name,
            "library": library_summary(library),
            "store": store_summary(store, directory),
            "plan": plan.report(preview),
        }
        if legacy:
            report["store"]["format"] = "zotero-vectorize skill 1.x"
        if not apply_changes or plan.blockers:
            print_json(report)
            return EXIT_BLOCKED if plan.blockers else 0
        if not plan.has_changes and not rebuild:
            report["result"] = "The store is up to date."
            print_json(report)
            return 0

        if plan.attachment_index:
            require_pymupdf()
        embedder = None
        if plan.needs_embedder:
            embedder = load_embedder(settings, args, paths)
            if revision is None and not legacy and getattr(args, "max_seq_length", None) is None:
                # The model was only now installed: its files tell the token limit a plugin export was made with.
                inferred = store_max_seq_length(store, settings.model_id, embedder.revision)
                if inferred and inferred != settings.max_seq_length:
                    settings = replace(settings, max_seq_length=inferred)
                    embedder = load_embedder(settings, args, paths)
            if embedder.revision != revision:
                plan = plan_with(embedder.revision)
                report["plan"] = plan.report(preview)
                if plan.blockers:
                    print_json(report)
                    return EXIT_BLOCKED
        result = run_plan(plan, store, library, embedder)
        report["result"] = result.to_json()
        report["store"] = store_summary(store, directory)
        print_json(report)
        return EXIT_INTERRUPTED if result.interrupted else 0
