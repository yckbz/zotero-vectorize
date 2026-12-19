"""Builds and updates the vector store from the Zotero library: the skill's counterpart of the plugin's indexer.

Every run compares a fresh snapshot of the library with the store, as the plugin's indexer does
(``src/zotero/indexer.ts``):

- Metadata: an item is embedded when it is new or its metadata hash changed, and removed when it was deleted or
  stopped being indexable. Fields that do not enter the hash (URL, item type, tag order) are refreshed in place.
- Full text: a PDF is read again when it is new, its content changed, it moved to another parent item, the passage
  layout changed or its last read failed. Passages whose index and text did not change keep their vectors. A PDF
  whose file is missing loses its passages; one that fails to read keeps the passages it had.

A rebuild re-embeds everything. With the same model it replaces entries one by one, so an interrupted rebuild
leaves a usable store and the next update finishes it. With another model the old vectors cannot be mixed with
the new ones, so they are dropped first (the previous files stay as backups).
"""

from __future__ import annotations

import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import numpy as np

from .chunker import (
    CHUNKER_VERSION,
    DEFAULT_MAX_PDF_PAGES,
    DEFAULT_PDF_CHUNK_OVERLAP,
    DEFAULT_PDF_CHUNK_SIZE,
    chunk_document_pages,
    chunking_key_for,
)
from .embedding import (
    DEFAULT_MAX_SEQ_LENGTH,
    DEFAULT_MODEL,
    ENGINE,
    MAX_MAX_SEQ_LENGTH,
    MIN_MAX_SEQ_LENGTH,
    OnnxEmbedder,
    embedding_profile_id,
)
from .pdf import extract_pdf_pages
from .plugin_prefs import PluginPreferences
from .store import ChunkRecord, MetadataRecord, VectorStore, library_item_ref, now_iso
from .zotero_db import FileSignature, ItemMetadata, LibrarySnapshot, PdfAttachment, file_signature

GENERATOR = "zotero-vectorize skill 2"
METADATA = "metadata"
FULLTEXT = "fulltext"
PARTS = (METADATA, FULLTEXT)
CHECKPOINT_SECONDS = 300

Log = Callable[[str], None]


def stderr_log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


# --- Settings ----------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Settings:
    """How vectors are made. Stored with the index, so updates keep using the settings it was built with."""

    model_id: str = DEFAULT_MODEL
    max_seq_length: int = DEFAULT_MAX_SEQ_LENGTH
    chunk_size: int = DEFAULT_PDF_CHUNK_SIZE
    chunk_overlap: int = DEFAULT_PDF_CHUNK_OVERLAP
    max_pdf_pages: int = DEFAULT_MAX_PDF_PAGES

    def validate(self) -> "Settings":
        # The plugin's preference ranges.
        checks = (
            ("max_seq_length", self.max_seq_length, MIN_MAX_SEQ_LENGTH, MAX_MAX_SEQ_LENGTH),
            ("chunk_size", self.chunk_size, 180, 2000),
            ("chunk_overlap", self.chunk_overlap, 0, 600),
            ("max_pdf_pages", self.max_pdf_pages, 0, 1000),
        )
        for name, value, low, high in checks:
            if not low <= value <= high:
                raise ValueError(f"{name} must be between {low} and {high} (got {value})")
        if not self.model_id.strip():
            raise ValueError("model_id must not be empty")
        return self

    @property
    def chunking_key(self) -> str:
        return chunking_key_for(self.chunk_size, self.chunk_overlap, self.max_pdf_pages)

    def chunking_state(self) -> dict:
        return {"version": CHUNKER_VERSION, "chunk_size": self.chunk_size, "chunk_overlap": self.chunk_overlap,
                "max_pdf_pages": self.max_pdf_pages}

    def to_json(self) -> dict:
        return {"model": self.model_id, "max_seq_length": self.max_seq_length, "chunking": self.chunking_state()}


def recorded_settings(store: VectorStore) -> Settings | None:
    """The settings a store was built with, as far as it records them."""
    if store.has_skill_state:
        chunking = store.skill.get("chunking") if isinstance(store.skill.get("chunking"), dict) else {}
        defaults = Settings()
        return Settings(
            model_id=store.model or defaults.model_id,
            max_seq_length=int(store.skill.get("max_seq_length") or defaults.max_seq_length),
            chunk_size=int(chunking.get("chunk_size") or defaults.chunk_size),
            chunk_overlap=int(chunking.get("chunk_overlap", defaults.chunk_overlap)),
            max_pdf_pages=int(chunking.get("max_pdf_pages", defaults.max_pdf_pages)),
        )
    if store.engine == ENGINE and store.model:
        return Settings(model_id=store.model)  # A store exported by the plugin records only its model.
    return None


def recorded_max_seq_length(store: VectorStore) -> int | None:
    """The token limit the skill recorded for the store's vectors, if any."""
    skill = store.header.get("skill")
    value = skill.get("max_seq_length") if isinstance(skill, dict) else None
    return int(value) if value else None


def store_max_seq_length(store: VectorStore, model_id: str, revision: str | None) -> int | None:
    """The token limit of the store's vectors: as recorded, else found from its embedding profile id (a plugin
    export, or a store that adopted one without embedding anything, records it only there)."""
    recorded = recorded_max_seq_length(store)
    if recorded or not revision or store.model != model_id:
        return recorded
    return infer_max_seq_length(model_id, revision, store.header.get("embedding_profile_id"))


def infer_max_seq_length(model_id: str, revision: str, profile_id: str | None) -> int | None:
    """The token limit whose embedding profile matches ``profile_id`` (for stores the plugin exported, which
    record only the profile id)."""
    if not profile_id:
        return None
    for length in range(MIN_MAX_SEQ_LENGTH, MAX_MAX_SEQ_LENGTH + 1):
        if embedding_profile_id(model_id, length, revision) == profile_id:
            return length
    return None


# Settings fields, with the names reports use and the flags that set them.
SETTING_NAMES = {"model_id": "model", "max_seq_length": "max_seq_length", "chunk_size": "chunk_size",
                 "chunk_overlap": "chunk_overlap", "max_pdf_pages": "max_pdf_pages"}
SETTING_FLAGS = {"model_id": "--model", "max_seq_length": "--max-seq-length", "chunk_size": "--chunk-size",
                 "chunk_overlap": "--chunk-overlap", "max_pdf_pages": "--max-pdf-pages"}
EMBEDDING_FIELDS = ("model_id", "max_seq_length")
CHUNKING_FIELDS = ("chunk_size", "chunk_overlap", "max_pdf_pages")


def resolve_settings(store: VectorStore | None, overrides: dict, plugin: PluginPreferences | None = None) -> Settings:
    """The settings to build or update with.

    Values given on the command line come first. A store built by the skill keeps the settings it was built with,
    so updates never change its passages or vectors unasked. A new store, or one the plugin exported (which
    records only its model), takes the plugin's settings where the user changed them, else the plugin's defaults.
    """
    plugin_values = plugin.index_settings() if plugin else {}
    if store is not None and store.has_skill_state:
        base = recorded_settings(store) or Settings()
        if not isinstance(store.skill.get("chunking"), dict):  # no passage settings recorded yet
            base = replace(base, **{key: value for key, value in plugin_values.items() if key in CHUNKING_FIELDS})
    else:
        base = replace(Settings(), **plugin_values)
        if store is not None and store.engine == ENGINE and store.model:
            base = replace(base, model_id=store.model)
    return replace(base, **{key: value for key, value in overrides.items() if value is not None}).validate()


def plugin_settings_notes(store: VectorStore | None, settings: Settings, plugin: PluginPreferences | None,
                          overrides: dict, parts: tuple[str, ...] = PARTS) -> list[str]:
    """Notes on the plugin's settings: which ones a new store follows, or how a store's own settings differ."""
    if plugin is None or not plugin.found:
        return []
    chosen = {key for key, value in overrides.items() if value is not None}
    fields = [name for name in (*EMBEDDING_FIELDS, *(CHUNKING_FIELDS if FULLTEXT in parts else ()))
              if name not in chosen and (plugin.local_model or name not in EMBEDDING_FIELDS)]
    notes = []
    if store is not None and store.has_skill_state:
        wanted = replace(Settings(), **plugin.index_settings())  # the plugin's values, with its defaults
        differing = [name for name in fields if getattr(wanted, name) != getattr(settings, name)]
        if differing:
            listed = ", ".join(f"{SETTING_NAMES[name]} {getattr(wanted, name)} (this store: {getattr(settings, name)})"
                               for name in differing)
            flags = " ".join(f"{SETTING_FLAGS[name]} {getattr(wanted, name)}" for name in differing)
            if any(name in EMBEDDING_FIELDS for name in differing):
                how = (f"rebuild with build_metadata_vectors.py and build_fulltext_vectors.py {flags} "
                       "(everything is embedded again)")
            else:
                how = f"pass {flags} to the next update (every PDF is read again)"
            notes.append(f"The Zotero plugin uses {listed}. The store keeps the settings it was built with; "
                         f"to follow the plugin, {how}.")
        return notes
    changed = plugin.index_settings()
    defaults = Settings()
    followed = [name for name in fields if name in changed and getattr(settings, name) == changed[name]
                and changed[name] != getattr(defaults, name)]
    if followed:
        notes.append("Following the Zotero plugin's settings: "
                     + ", ".join(f"{SETTING_NAMES[name]} {getattr(settings, name)}" for name in followed) + ".")
    if not plugin.local_model and (store is None or store.is_empty()) and "model_id" not in chosen:
        notes.append(f"The Zotero plugin embeds with {plugin.engine}, which the skill cannot run, so the store "
                     f"uses the local model {settings.model_id}. The plugin would import these vectors as a "
                     "separate index, not as its active one.")
    return notes


# --- Planning ----------------------------------------------------------------------------------------------------

@dataclass
class AttachmentTask:
    attachment: PdfAttachment
    reason: str  # new, changed, moved, layout, retry, incomplete or rebuild
    signature: FileSignature | None


@dataclass
class Plan:
    settings: Settings
    parts: tuple[str, ...]
    rebuild: tuple[str, ...]
    # Parts emptied before running because their vectors cannot be mixed with the new ones.
    reset: dict[str, str] = field(default_factory=dict)
    # Passage layout of passages a plugin export brought (None: the layout asked for).
    export_chunking_key: str | None = None
    metadata_embed: list[tuple[ItemMetadata, str]] = field(default_factory=list)
    metadata_refresh: list[ItemMetadata] = field(default_factory=list)
    metadata_remove: list[tuple[int, str]] = field(default_factory=list)
    metadata_unchanged: int = 0
    attachment_index: list[AttachmentTask] = field(default_factory=list)
    attachment_missing: list[PdfAttachment] = field(default_factory=list)
    attachment_remove: list[tuple[int, str]] = field(default_factory=list)
    attachment_refresh: list[PdfAttachment] = field(default_factory=list)
    attachment_adopt: list[tuple[PdfAttachment, FileSignature | None]] = field(default_factory=list)
    attachment_unchanged: int = 0
    attachment_failed_before: int = 0
    blockers: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def needs_embedder(self) -> bool:
        return bool(self.metadata_embed or self.attachment_index)

    @property
    def has_changes(self) -> bool:
        return bool(self.reset or self.metadata_embed or self.metadata_refresh or self.metadata_remove
                    or self.attachment_index or self.attachment_missing or self.attachment_remove
                    or self.attachment_refresh or self.attachment_adopt)

    def report(self, preview: int = 20) -> dict:
        def item_row(item: ItemMetadata, reason: str | None = None) -> dict:
            row = {"item_id": item.item_id, "item_key": item.item_key, "title": item.title, "year": item.year}
            if item.library_id != 1:
                row["library_id"] = item.library_id
            if reason:
                row["reason"] = reason
            return row

        def attachment_row(task: AttachmentTask) -> dict:
            att = task.attachment
            return {"attachment_id": att.item_id, "attachment_key": att.attachment_key, "item_key": att.parent_key,
                    "title": att.title, "reason": task.reason}

        reasons: dict[str, int] = {}
        for task in self.attachment_index:
            reasons[task.reason] = reasons.get(task.reason, 0) + 1
        metadata_reasons: dict[str, int] = {}
        for _, reason in self.metadata_embed:
            metadata_reasons[reason] = metadata_reasons.get(reason, 0) + 1
        return {
            "settings": self.settings.to_json(),
            "parts": list(self.parts),
            "rebuild": list(self.rebuild),
            "reset": self.reset,
            "metadata": {
                "to_embed": len(self.metadata_embed),
                "to_embed_by_reason": metadata_reasons,
                "to_refresh": len(self.metadata_refresh),
                "to_remove": len(self.metadata_remove),
                "unchanged": self.metadata_unchanged,
                "preview": [item_row(item, reason) for item, reason in self.metadata_embed[:preview]],
            },
            "fulltext": {
                "to_index": len(self.attachment_index),
                "to_index_by_reason": reasons,
                "missing_files": len(self.attachment_missing),
                "to_remove": len(self.attachment_remove),
                "to_refresh": len(self.attachment_refresh),
                "unchanged": self.attachment_unchanged,
                "preview": [attachment_row(task) for task in self.attachment_index[:preview]],
                "missing_preview": [{"attachment_key": att.attachment_key, "item_key": att.parent_key,
                                     "title": att.title} for att in self.attachment_missing[:preview]],
            },
            "blockers": self.blockers,
            "notes": self.notes,
            "up_to_date": not self.has_changes and not self.blockers,
        }


UNVERIFIED_VECTORS = ("the store's vectors record no embedding profile (as in a plugin export of a legacy or imported "
                      "index), so the model files and token limit that made them are unknown")


def compatibility_problem(store: VectorStore, settings: Settings, revision: str | None) -> str | None:
    """Why new vectors could not be added to the store's existing ones, or None when they can."""
    if store.is_empty():
        return None
    if store.engine != ENGINE or store.model != settings.model_id:
        held = f"{store.engine or 'unknown engine'} / {store.model or 'unknown model'}"
        return f"the store holds vectors from {held}, not {ENGINE} / {settings.model_id}"
    recorded_length = recorded_max_seq_length(store)
    if recorded_length and int(recorded_length) != settings.max_seq_length:
        return (f"the store was embedded with max_seq_length {recorded_length}, "
                f"not {settings.max_seq_length}")
    claimed = store.header.get("embedding_profile_id")
    if not claimed:
        # The plugin exports a "Legacy or imported" index without a profile: which model files and token limit made
        # its vectors is unknown, so new vectors must not be mixed in and the store must not be labelled verified.
        return UNVERIFIED_VECTORS
    if revision and claimed != embedding_profile_id(settings.model_id, settings.max_seq_length, revision):
        return "the store was embedded with different model files than the ones installed now"
    return None


def make_plan(
    store: VectorStore,
    library: LibrarySnapshot,
    settings: Settings,
    *,
    parts: tuple[str, ...] = PARTS,
    rebuild: tuple[str, ...] = (),
    model_revision: str | None = None,
    only_item_ids: set[int] | None = None,
    legacy_store: bool = False,
    export_chunking_key: str | None = None,
) -> Plan:
    """Compare the library with the store. Reads PDF files' signatures but never their text.

    ``export_chunking_key`` is the passage layout assumed for passages a plugin export brought (the export does
    not record it); passages are adopted only when it is the layout asked for. None assumes the asked layout. Once
    the skill has saved the store, the layout recorded by its first run is used instead, so passages a first run
    did not reach (interrupted, or limited with --item-id) are still compared with the layout they really have.
    """
    plan = Plan(settings=settings, parts=parts, rebuild=rebuild)
    if store.has_skill_state:
        recorded = store.skill.get("export_chunking_key")
        export_chunking_key = recorded if isinstance(recorded, str) and recorded else None
    plan.export_chunking_key = export_chunking_key

    if legacy_store:
        if rebuild:
            for part in PARTS:
                plan.reset[part] = "the store was written by zotero-vectorize skill 1.x"
            plan.notes.append("The skill 1.x store is replaced; its files are kept as .bak.1 backups.")
        else:
            plan.blockers.append(
                "The store was written by zotero-vectorize skill 1.x, whose passages and vectors cannot be reused. "
                "Rebuild it with build_metadata_vectors.py and build_fulltext_vectors.py.")
            return plan

    problem = None if plan.reset else compatibility_problem(store, settings, model_revision)
    if problem:
        if rebuild:
            for part in PARTS:
                plan.reset[part] = problem
            other = [part for part in PARTS if part not in rebuild]
            if other and (store.items if other[0] == METADATA else store.chunks):
                plan.notes.append(
                    f"The existing {other[0]} vectors are dropped because {problem}. Run "
                    f"build_{other[0]}_vectors.py to rebuild them with the new settings.")
        else:
            plan.blockers.append(
                f"Cannot update: {problem}. Rebuild with build_metadata_vectors.py and build_fulltext_vectors.py, "
                f"or run with the store's own settings.")
            return plan
    pending = store.skill.get("pending_rebuild") if store.has_skill_state else None
    pending = pending if isinstance(pending, dict) else {}

    def selected(item_id: int) -> bool:
        return only_item_ids is None or item_id in only_item_ids

    if METADATA in parts:
        _plan_metadata(plan, store, library, METADATA in rebuild or METADATA in plan.reset,
                       set(pending.get(METADATA) or []), selected)
    if FULLTEXT in parts:
        _plan_fulltext(plan, store, library, FULLTEXT in rebuild or FULLTEXT in plan.reset,
                       set(pending.get(FULLTEXT) or []), only_item_ids, plan.export_chunking_key)
    if only_item_ids is not None:
        known = {item.item_id for item in library.items.values()}
        unknown = sorted(only_item_ids - known)
        if unknown:
            plan.notes.append(f"Not indexable or not found in Zotero: item IDs {', '.join(map(str, unknown))}.")
    return plan


def _plan_metadata(plan: Plan, store: VectorStore, library: LibrarySnapshot, rebuild: bool,
                   pending: set[str], selected: Callable[[int], bool]) -> None:
    existing = {} if METADATA in plan.reset else store.items
    for ref, item in sorted(library.items.items()):
        if not selected(item.item_id):
            continue
        record = existing.get(ref)
        if rebuild:
            plan.metadata_embed.append((item, "rebuild"))
        elif record is None:
            plan.metadata_embed.append((item, "new"))
        elif record.entry.get("metadata_hash") != item.metadata_hash:
            plan.metadata_embed.append((item, "changed"))
        elif library_item_ref(*ref) in pending:
            plan.metadata_embed.append((item, "rebuild"))
        elif _metadata_entry(item, "") != {**record.entry, "updated_at": ""}:
            plan.metadata_refresh.append(item)
        else:
            plan.metadata_unchanged += 1
    for ref, record in sorted(existing.items()):
        item_id = record.entry.get("item_id")
        if ref not in library.items and (not isinstance(item_id, int) or selected(item_id)):
            plan.metadata_remove.append(ref)


def export_time_ms(store: VectorStore) -> int | None:
    """When the plugin exported the store's passages (milliseconds since the epoch), or None when unknown."""
    stamp = store.skill.get("export_updated_at") if store.has_skill_state else store.header.get("updated_at")
    if not isinstance(stamp, str) or not stamp.strip():
        return None
    try:
        moment = datetime.fromisoformat(stamp.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return int(moment.timestamp() * 1000)


def _plan_fulltext(plan: Plan, store: VectorStore, library: LibrarySnapshot, rebuild: bool,
                   pending: set[str], only_item_ids: set[int] | None, export_chunking_key: str | None) -> None:
    def selected(item_id: int) -> bool:
        return only_item_ids is None or item_id in only_item_ids

    reset = FULLTEXT in plan.reset
    chunks = {} if reset else store.chunks
    states = {} if reset else (store.attachment_state if store.has_skill_state else {})
    chunking_key = plan.settings.chunking_key
    exported_at = export_time_ms(store)
    for ref, att in sorted(library.attachments.items()):
        if not selected(att.parent_item_id):
            continue
        key = library_item_ref(*ref)
        state = states.get(key)
        existing = chunks.get(ref, [])
        signature = file_signature(att.path, previous=state) if att.path else None

        if state is None and existing and not rebuild and signature is not None:
            # Passages without skill state come from a store the plugin exported. The export records no file
            # signatures, so passages are kept only for files not modified since the export, and only while the
            # PDF still belongs to the item they name (it may have been moved, or its item merged into another).
            # Others are read again; passages whose text did not change keep their vectors. A missing file loses
            # its passages below, as on any update.
            if str(existing[0].entry.get("item_key") or "") != att.parent_key:
                plan.attachment_index.append(AttachmentTask(att, "moved", signature))
            elif exported_at is None or signature.mtime_ms > exported_at:
                plan.attachment_index.append(AttachmentTask(att, "changed", signature))
            elif export_chunking_key not in (None, chunking_key):
                # Another passage layout was asked for (for example --max-pdf-pages): cut the PDF that way.
                plan.attachment_index.append(AttachmentTask(att, "layout", signature))
            else:
                plan.attachment_adopt.append((att, signature))
            continue
        if signature is None:
            if rebuild or existing or not state or state.get("status") != "missing":
                plan.attachment_missing.append(att)
            else:
                plan.attachment_unchanged += 1
            continue
        if rebuild:
            plan.attachment_index.append(AttachmentTask(att, "rebuild", signature))
            continue
        if state is None:
            plan.attachment_index.append(AttachmentTask(att, "new", signature))
            continue
        status = state.get("status")
        if state.get("item_key") != att.parent_key:
            reason = "moved"
        elif state.get("md5") != signature.md5:
            reason = "changed"
        elif state.get("chunking_key") != chunking_key:
            reason = "layout"
        elif status == "error":
            reason = "retry"
            plan.attachment_failed_before += 1
        elif status == "indexed" and len(existing) != int(state.get("chunk_count") or 0):
            reason = "incomplete"
        elif key in pending:
            reason = "rebuild"
        elif status in ("indexed", "no_text", "missing"):
            # Same content: a new title or timestamp only needs the stored state and titles refreshed.
            if (state.get("title") != att.title
                    or (existing and existing[0].entry.get("attachment_title") != att.title)
                    or state.get("size") != signature.size or state.get("mtime_ms") != signature.mtime_ms):
                plan.attachment_refresh.append(att)
            else:
                plan.attachment_unchanged += 1
            continue
        else:
            reason = "retry"
        plan.attachment_index.append(AttachmentTask(att, reason, signature))

    known = set(library.attachments)
    for ref in sorted(set(chunks) | {_ref(key) for key in states}):
        if ref in known:
            continue
        state = states.get(library_item_ref(*ref)) or {}
        records = chunks.get(ref)
        parent_key = str(records[0].entry.get("item_key") if records else state.get("item_key") or "")
        if _parent_selected((ref[0], parent_key), library, store, only_item_ids):
            plan.attachment_remove.append(ref)


def _parent_selected(parent_ref: tuple[int, str], library: LibrarySnapshot, store: VectorStore,
                     only_item_ids: set[int] | None) -> bool:
    """Whether an attachment that left the library belongs to an item this run covers. When the parent is
    unknown, only a run over the whole library removes it."""
    if only_item_ids is None:
        return True
    parent = library.items.get(parent_ref)
    record = store.items.get(parent_ref)
    item_id = parent.item_id if parent else record.entry.get("item_id") if record else None
    return isinstance(item_id, int) and item_id in only_item_ids


def _ref(key: str) -> tuple[int, str]:
    library, _, attachment_key = key.partition("/")
    return int(library), attachment_key


# --- Running -----------------------------------------------------------------------------------------------------

def _metadata_entry(item: ItemMetadata, updated_at: str) -> dict:
    return {
        "item_key": item.item_key,
        "item_id": item.item_id,
        "library_id": item.library_id,
        "item_type": item.item_type,
        "title": item.title,
        "creators": item.creators,
        "year": item.year,
        "publication_title": item.publication_title,
        "doi": item.doi,
        "url": item.url,
        "tags": list(item.tags),
        "abstract": item.abstract_note,
        "text": item.text,
        "metadata_hash": item.metadata_hash,
        "updated_at": updated_at,
    }


def _state_for(att: PdfAttachment, signature: FileSignature | None, status: str, chunk_count: int,
               chunking_key: str, error: str | None = None) -> dict:
    state = {
        "item_key": att.parent_key,
        "attachment_id": att.item_id,
        "title": att.title,
        "status": status,
        "chunk_count": chunk_count,
        "chunking_key": chunking_key,
        "size": signature.size if signature else None,
        "mtime_ms": signature.mtime_ms if signature else None,
        "md5": signature.md5 if signature else None,
        "updated_at": now_iso(),
    }
    if error:
        state["error"] = error
    return state


@dataclass
class RunResult:
    metadata_embedded: int = 0
    metadata_refreshed: int = 0
    metadata_removed: int = 0
    attachments_indexed: int = 0
    attachments_no_text: int = 0
    attachments_missing: int = 0
    attachments_removed: int = 0
    attachments_refreshed: int = 0
    attachments_adopted: int = 0
    passages_embedded: int = 0
    passages_reused: int = 0
    failures: list[dict] = field(default_factory=list)
    interrupted: bool = False
    seconds: float = 0.0

    def to_json(self) -> dict:
        return {
            "metadata": {"embedded": self.metadata_embedded, "refreshed": self.metadata_refreshed,
                         "removed": self.metadata_removed},
            "fulltext": {"indexed": self.attachments_indexed, "no_text": self.attachments_no_text,
                         "missing_files": self.attachments_missing, "removed": self.attachments_removed,
                         "refreshed": self.attachments_refreshed, "adopted": self.attachments_adopted,
                         "passages_embedded": self.passages_embedded, "passages_reused": self.passages_reused},
            "failures": self.failures,
            "interrupted": self.interrupted,
            "seconds": round(self.seconds, 1),
        }


def run_plan(
    plan: Plan,
    store: VectorStore,
    library: LibrarySnapshot,
    embedder: OnnxEmbedder | None,
    *,
    log: Log = stderr_log,
    checkpoint_seconds: float = CHECKPOINT_SECONDS,
) -> RunResult:
    """Carry out a plan and save the store. Progress is saved periodically and when the run is interrupted."""
    if plan.blockers:
        raise RuntimeError("The plan has blockers: " + " ".join(plan.blockers))
    if not store.has_skill_state and not store.is_empty():
        # The first run of the skill on a plugin export keeps what later runs need to judge passages it does not
        # reach: the export's time (saving replaces updated_at) and the passage layout assumed for the export.
        if store.header.get("updated_at"):
            store.skill.setdefault("export_updated_at", store.header["updated_at"])
        store.skill.setdefault("export_chunking_key", plan.export_chunking_key or plan.settings.chunking_key)
    if plan.needs_embedder and embedder is None:
        raise RuntimeError("This plan embeds text but no embedder was given")
    if embedder is not None and embedder.model_id != plan.settings.model_id:
        raise RuntimeError("The embedder does not use the plan's model")

    result = RunResult()
    started = time.monotonic()
    settings = plan.settings

    # Reset parts whose vectors cannot be kept.
    if METADATA in plan.reset:
        store.clear_metadata()
    if FULLTEXT in plan.reset:
        store.clear_fulltext()
    if plan.reset:
        store.skill.pop("pending_rebuild", None)
        store.header.pop("embedding_profile_id", None)
    if embedder is not None:
        if not store.is_empty() and store.dimension and store.dimension != embedder.dimensions:
            raise RuntimeError(
                f"The model makes {embedder.dimensions}-dimensional vectors but the store holds {store.dimension}")
        store.set_model(engine=ENGINE, model=embedder.model_id, fingerprint=embedder.fingerprint,
                        profile_id=embedder.profile_id, dimension=embedder.dimensions)
        store.skill["model_revision"] = embedder.revision
        store.skill["max_seq_length"] = embedder.max_seq_length
    elif plan.reset or not store.model:
        # Nothing to embed: record the model the store is meant for, without claims about vectors it lacks.
        for key in ("model_fingerprint", "embedding_profile_id", "dimension"):
            store.header.pop(key, None)
        store.header.update({"engine": ENGINE, "model": settings.model_id})
        store.skill["max_seq_length"] = settings.max_seq_length
        store.skill.pop("model_revision", None)
    store.skill["generator"] = GENERATOR
    store.skill["libraries"] = {
        str(lib.library_id): {"type": lib.type, "group_id": lib.group_id, "name": lib.name}
        for lib in library.libraries.values()
    }
    # Recorded with every part, so building metadata first does not lose the passage settings it resolved.
    store.skill["chunking"] = settings.chunking_state()

    # A same-model rebuild replaces entries one at a time; remember what is left so an interruption can resume.
    pending = store.skill.get("pending_rebuild") if isinstance(store.skill.get("pending_rebuild"), dict) else {}
    present = {METADATA: {library_item_ref(*ref) for ref in library.items},
               FULLTEXT: {library_item_ref(*ref) for ref in library.attachments}}
    for part in list(pending):
        refs = pending[part] if isinstance(pending[part], list) else []
        pending[part] = [ref for ref in refs if ref in present.get(part, set())]
    for part in plan.rebuild:
        if part in plan.reset:
            continue
        if part == METADATA:
            pending[METADATA] = sorted(library_item_ref(*item.ref) for item, _ in plan.metadata_embed)
        else:
            pending[FULLTEXT] = sorted(library_item_ref(*task.attachment.ref) for task in plan.attachment_index)
    store.skill["pending_rebuild"] = pending
    if plan.reset:
        # Write the emptied store before embedding anything. A save writes three files one after another, and an
        # interruption between them must never leave new vectors under the old header, or old ones under the new
        # header: from here on every file holds no vectors or vectors of the model the header names.
        store.save()

    last_save = time.monotonic()

    def checkpoint(force: bool = False) -> None:
        nonlocal last_save
        if force or time.monotonic() - last_save >= checkpoint_seconds:
            _finish_pending(store)
            store.save()
            last_save = time.monotonic()

    try:
        if METADATA in plan.parts:
            _run_metadata(plan, store, embedder, result, log, checkpoint)
        if FULLTEXT in plan.parts:
            _run_fulltext(plan, store, library, embedder, result, log, checkpoint)
    except KeyboardInterrupt:
        result.interrupted = True
        log("Interrupted: saving the progress made so far.")
    except Exception:
        # Every entry in the store is complete (an attachment's passages are stored only once all are
        # embedded), so the work done so far is kept before the error is passed on.
        log("Stopped by an error: saving the progress made so far.")
        try:
            checkpoint(force=True)
        except Exception as error:  # noqa: BLE001 - report the original error, not the failed save
            log(f"Could not save the progress: {error}")
        raise
    result.seconds = time.monotonic() - started
    store.add_history({
        "at": now_iso(),
        "action": "rebuild " + "+".join(plan.rebuild) if plan.rebuild else "update",
        "parts": list(plan.parts),
        **{key: value for key, value in result.to_json().items() if key in ("metadata", "fulltext", "interrupted")},
        "failures": len(result.failures),
    })
    checkpoint(force=True)
    return result


def _finish_pending(store: VectorStore) -> None:
    pending = store.skill.get("pending_rebuild")
    if isinstance(pending, dict):
        for part in [part for part, refs in pending.items() if not refs]:
            del pending[part]
        if not pending:
            store.skill.pop("pending_rebuild", None)


def _drop_pending(store: VectorStore, part: str, key: str) -> None:
    pending = store.skill.get("pending_rebuild")
    if isinstance(pending, dict) and isinstance(pending.get(part), list):
        try:
            pending[part].remove(key)
        except ValueError:
            pass


def _run_metadata(plan: Plan, store: VectorStore, embedder: OnnxEmbedder | None, result: RunResult, log: Log,
                  checkpoint: Callable[[bool], None]) -> None:
    for ref in plan.metadata_remove:
        if store.items.pop(ref, None) is not None:
            result.metadata_removed += 1
    for item in plan.metadata_refresh:
        record = store.items.get(item.ref)
        if record is not None:
            record.entry = _metadata_entry(item, str(record.entry.get("updated_at") or now_iso()))
            result.metadata_refreshed += 1
    total = len(plan.metadata_embed)
    if total:
        log(f"Embedding metadata of {total} item(s)…")
    reported = time.monotonic()
    for index, (item, _) in enumerate(plan.metadata_embed, start=1):
        assert embedder is not None
        vector = embedder.embed_metadata([item.text])[0]
        store.items[item.ref] = MetadataRecord(_metadata_entry(item, now_iso()), vector)
        _drop_pending(store, METADATA, library_item_ref(*item.ref))
        result.metadata_embedded += 1
        if time.monotonic() - reported >= 10 or index == total:
            log(f"  metadata {index}/{total}")
            reported = time.monotonic()
        checkpoint(False)


def _run_fulltext(plan: Plan, store: VectorStore, library: LibrarySnapshot, embedder: OnnxEmbedder | None,
                  result: RunResult, log: Log, checkpoint: Callable[[bool], None]) -> None:
    settings = plan.settings
    states = store.attachment_state
    for ref in plan.attachment_remove:
        removed = store.chunks.pop(ref, None)
        state = states.pop(library_item_ref(*ref), None)
        if removed is not None or state is not None:
            result.attachments_removed += 1
    for att, signature in plan.attachment_adopt:
        records = store.chunks.get(att.ref, [])
        states[library_item_ref(*att.ref)] = _state_for(att, signature, "indexed" if records else "no_text",
                                                         len(records), settings.chunking_key)
        result.attachments_adopted += 1
    for att in plan.attachment_missing:
        key = library_item_ref(*att.ref)
        store.chunks.pop(att.ref, None)
        states[key] = _state_for(att, None, "missing", 0, settings.chunking_key)
        _drop_pending(store, FULLTEXT, key)
        result.attachments_missing += 1
    for att in plan.attachment_refresh:
        key = library_item_ref(*att.ref)
        for record in store.chunks.get(att.ref, []):
            record.entry["attachment_title"] = att.title
        state = states.get(key)
        if state is not None:
            signature = file_signature(att.path, previous=state) if att.path else None
            state["title"] = att.title
            if signature is not None:
                state.update({"size": signature.size, "mtime_ms": signature.mtime_ms, "md5": signature.md5})
        result.attachments_refreshed += 1

    total = len(plan.attachment_index)
    if total:
        log(f"Reading and embedding {total} PDF attachment(s)…")
    for index, task in enumerate(plan.attachment_index, start=1):
        att = task.attachment
        key = library_item_ref(*att.ref)
        log(f"  [{index}/{total}] {att.title or att.attachment_key} ({task.reason})")
        previous = store.chunks.get(att.ref, [])
        extracted = extract_pdf_pages(att.path, settings.max_pdf_pages)
        if extracted.status == "error":
            result.failures.append({"attachment_key": att.attachment_key, "item_key": att.parent_key,
                                    "title": att.title, "error": extracted.error})
            log(f"    could not read the PDF: {extracted.error}")
            if previous:
                continue  # Keep the passages it had; the next update tries again.
            states[key] = _state_for(att, task.signature, "error", 0, settings.chunking_key, extracted.error)
            _drop_pending(store, FULLTEXT, key)
            checkpoint(False)
            continue
        if extracted.status == "missing":
            store.chunks.pop(att.ref, None)
            states[key] = _state_for(att, None, "missing", 0, settings.chunking_key)
            _drop_pending(store, FULLTEXT, key)
            result.attachments_missing += 1
            continue

        chunks = chunk_document_pages(
            extracted.pages, item_key=att.parent_key, attachment_key=att.attachment_key,
            attachment_title=att.title, chunk_size=settings.chunk_size, chunk_overlap=settings.chunk_overlap,
        )
        reusable = {} if task.reason == "rebuild" else {
            (int(record.entry.get("chunk_index") or 0), record.entry.get("text")): record.vector
            for record in previous
        }
        vectors: list[np.ndarray | None] = [reusable.get((chunk.chunk_index, chunk.text)) for chunk in chunks]
        to_embed = [i for i, vector in enumerate(vectors) if vector is None]
        if to_embed:
            assert embedder is not None
            embedded = embedder.embed_passages([chunks[i].text for i in to_embed])
            for i, vector in zip(to_embed, embedded):
                vectors[i] = vector
        result.passages_embedded += len(to_embed)
        result.passages_reused += len(chunks) - len(to_embed)

        records = []
        for chunk, vector in zip(chunks, vectors):
            assert vector is not None
            records.append(ChunkRecord({
                "library_id": att.library_id,
                "chunk_id": f"{att.item_id}:{chunk.chunk_id}",
                "item_key": att.parent_key,
                "attachment_key": att.attachment_key,
                "attachment_title": att.title,
                "chunk_index": chunk.chunk_index,
                "page_index": chunk.page_index,
                "page": chunk.page_index + 1,
                "char_start": chunk.char_start,
                "char_end": chunk.char_end,
                "text": chunk.text,
                "snippet": chunk.snippet,
            }, vector))
        if records:
            store.chunks[att.ref] = records
            result.attachments_indexed += 1
        else:
            store.chunks.pop(att.ref, None)
            result.attachments_no_text += 1
        status = "indexed" if records else "no_text"
        states[key] = _state_for(att, task.signature, status, len(records), settings.chunking_key)
        if extracted.total_pages is not None:
            states[key]["total_pages"] = extracted.total_pages
        _drop_pending(store, FULLTEXT, key)
        checkpoint(False)


# --- Helpers for scripts -----------------------------------------------------------------------------------------

def library_summary(library: LibrarySnapshot) -> dict:
    with_files = sum(1 for att in library.attachments.values() if att.path is not None and att.path.is_file())
    return {
        "libraries": len(library.libraries),
        "items": len(library.items),
        "pdf_attachments": len(library.attachments),
        "pdf_attachments_with_files": with_files,
        "items_with_pdf": len({att.parent_ref for att in library.attachments.values()}),
    }


def store_summary(store: VectorStore, directory: Path) -> dict:
    from .store import store_file_sizes

    states = store.attachment_state.values() if store.has_skill_state else []
    statuses: dict[str, int] = {}
    for state in states:
        statuses[str(state.get("status"))] = statuses.get(str(state.get("status")), 0) + 1
    return {
        "exists": VectorStore.exists(directory),
        "engine": store.engine or None,
        "model": store.model or None,
        "dimension": store.dimension or None,
        "embedding_profile_id": store.header.get("embedding_profile_id"),
        "metadata_items": len(store.items),
        "fulltext_items": len({(record.entry.get("library_id"), record.entry.get("item_key"))
                               for records in store.chunks.values() for record in records[:1]}),
        "fulltext_attachments": len(store.chunks),
        "fulltext_chunks": store.chunk_count,
        "attachment_status": statuses,
        "pending_rebuild": {part: len(refs) for part, refs in
                            (store.skill.get("pending_rebuild") or {}).items()} if store.has_skill_state else {},
        "file_sizes": store_file_sizes(directory),
        "updated_at": store.header.get("updated_at"),
    }
