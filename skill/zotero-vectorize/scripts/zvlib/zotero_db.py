"""Reads a Zotero library from a consistent, read-only snapshot of ``zotero.sqlite``.

The plugin reads the library through Zotero's API. This module reads the same data from the database and
applies the same rules: which items and PDF attachments are indexed (``isIndexableRegularItem`` and the indexer's
attachment scan), how metadata fields are read (``extractItemMetadata`` in ``src/zotero/extractor.ts``) and where
attachment files live. Zotero itself is never written to.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .chunker import compose_metadata_text
from .hashing import hash_metadata_fields
from .jsutil import JS_WORD_BOUNDARY, js_trim

SYNC_CONTAINER_EXTRA_MARKER = "Zotero-Vectorize-Sync: container-v1"
NON_REGULAR_ITEM_TYPES = ("note", "attachment", "annotation")
PDF_CONTENT_TYPE = "application/pdf"
LINK_MODE_IMPORTED_FILE = 0
LINK_MODE_IMPORTED_URL = 1
LINK_MODE_LINKED_FILE = 2
SNAPSHOT_PREFIX = "zotero-snapshot-"
DEFAULT_SNAPSHOTS_KEPT = 2

_YEAR_IN_DATE = re.compile(JS_WORD_BOUNDARY + r"(1[6-9][0-9]{2}|20[0-9]{2})" + JS_WORD_BOUNDARY)
_FOUR_DIGITS = re.compile(r"^[0-9]{4}$")
_MULTIPART_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2} ")
_LINE_BREAK = re.compile(r"\r?\n")
_PREF = re.compile(r'^user_pref\("([^"]+)",\s*(.+)\);\s*$')


class ZoteroError(RuntimeError):
    """The Zotero data directory or database is missing or unreadable."""


# --- Locating the data directory -------------------------------------------------------------------------------

@dataclass(frozen=True)
class ZoteroPaths:
    data_dir: Path
    database: Path
    storage: Path
    # Base directory for linked files saved with relative paths (Zotero's "Linked Attachment Base Directory").
    linked_attachment_base: Path | None
    data_dir_source: str


def _profile_prefs_files() -> list[Path]:
    home = Path.home()
    if sys.platform == "darwin":
        roots = [home / "Library" / "Application Support" / "Zotero" / "Profiles"]
    elif sys.platform == "win32":
        roots = [Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "Zotero" / "Zotero" / "Profiles"]
    else:
        roots = [home / ".zotero" / "zotero"]
    found = [prefs for root in roots if root.is_dir() for prefs in root.glob("*/prefs.js")]
    return sorted(found, key=lambda path: path.stat().st_mtime, reverse=True)


def read_zotero_prefs() -> dict[str, object]:
    """Zotero preferences from the most recently used profile, or an empty dict."""
    for prefs_file in _profile_prefs_files():
        prefs: dict[str, object] = {}
        try:
            lines = prefs_file.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for line in lines:
            match = _PREF.match(line.strip())
            if not match:
                continue
            try:
                prefs[match.group(1)] = json.loads(match.group(2))
            except ValueError:
                continue
        return prefs
    return {}


def resolve_zotero_paths(
    *,
    data_dir: str | Path | None = None,
    database: str | Path | None = None,
    storage: str | Path | None = None,
    linked_attachment_base: str | Path | None = None,
) -> ZoteroPaths:
    """Find Zotero's files: flags first, then environment variables, then Zotero's own settings, then ~/Zotero."""
    prefs: dict[str, object] | None = None

    def zotero_prefs() -> dict[str, object]:
        nonlocal prefs
        if prefs is None:
            prefs = read_zotero_prefs()
        return prefs

    if data_dir:
        directory, source = Path(data_dir), "flag"
    elif os.environ.get("ZOTERO_DATA_DIR"):
        directory, source = Path(os.environ["ZOTERO_DATA_DIR"]), "env"
    else:
        custom = zotero_prefs().get("extensions.zotero.dataDir")
        if zotero_prefs().get("extensions.zotero.useDataDir") and isinstance(custom, str) and custom:
            directory, source = Path(custom), "zotero-prefs"
        else:
            directory, source = Path.home() / "Zotero", "default"
    directory = directory.expanduser()

    db = Path(database or os.environ.get("ZOTERO_DB") or directory / "zotero.sqlite").expanduser()
    storage_dir = Path(storage or os.environ.get("ZOTERO_STORAGE") or directory / "storage").expanduser()

    base: Path | None
    if linked_attachment_base or os.environ.get("ZOTERO_LINKED_ATTACHMENT_BASE"):
        base = Path(linked_attachment_base or os.environ["ZOTERO_LINKED_ATTACHMENT_BASE"]).expanduser()
    else:
        configured = zotero_prefs().get("extensions.zotero.baseAttachmentPath")
        base = Path(configured) if isinstance(configured, str) and configured else None
    return ZoteroPaths(directory, db, storage_dir, base, source)


# --- Snapshots -------------------------------------------------------------------------------------------------

def _timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def list_snapshots(snapshot_dir: Path) -> list[Path]:
    """Snapshots in a directory, newest first."""
    if not snapshot_dir.is_dir():
        return []
    return sorted(snapshot_dir.glob(f"{SNAPSHOT_PREFIX}*.sqlite"), reverse=True)


def snapshot_database(database: Path, snapshot_dir: Path, keep: int = DEFAULT_SNAPSHOTS_KEPT) -> Path:
    """Copy ``zotero.sqlite`` into a single consistent snapshot file and return its path.

    Zotero keeps the database locked while it runs, so the file and its write-ahead log are copied as bytes,
    then SQLite folds the log into a fresh file and checks it. A copy made while Zotero was writing can be torn;
    the check catches that and the copy is retried. Only the newest ``keep`` snapshots are kept.
    """
    if not database.is_file():
        raise ZoteroError(f"Zotero database not found: {database}")
    snapshot_dir.mkdir(parents=True, exist_ok=True)
    last_error: Exception | None = None
    for attempt in range(3):
        if attempt:
            time.sleep(1.5 * attempt)
        final = snapshot_dir / f"{SNAPSHOT_PREFIX}{_timestamp()}.sqlite"
        partial = final.with_name(final.name + ".part")
        try:
            with tempfile.TemporaryDirectory(prefix="zv-snapshot-", dir=snapshot_dir) as staging:
                copy = Path(staging) / "zotero.sqlite"
                shutil.copyfile(database, copy)
                for suffix in ("-wal", "-journal"):
                    companion = database.with_name(database.name + suffix)
                    if companion.is_file():
                        shutil.copyfile(companion, copy.with_name(copy.name + suffix))
                source = sqlite3.connect(copy)
                try:
                    target = sqlite3.connect(partial)
                    try:
                        source.backup(target)
                        target.execute("PRAGMA journal_mode=DELETE")
                        result = target.execute("PRAGMA quick_check").fetchone()[0]
                        if result != "ok":
                            raise ZoteroError(f"snapshot check failed: {result}")
                        _require_tables(target)
                    finally:
                        target.close()
                finally:
                    source.close()
            os.replace(partial, final)
            for old in list_snapshots(snapshot_dir)[max(1, keep):]:
                old.unlink(missing_ok=True)
            return final
        except (sqlite3.Error, OSError, ZoteroError) as error:
            last_error = error
            partial.unlink(missing_ok=True)
    raise ZoteroError(f"Could not snapshot {database}: {last_error}")


def _require_tables(conn: sqlite3.Connection) -> None:
    names = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
    missing = {"items", "itemAttachments", "itemData", "itemDataValues", "libraries"} - names
    if missing:
        raise ZoteroError(f"not a Zotero database (missing {', '.join(sorted(missing))})")


# --- Library contents --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Library:
    library_id: int
    type: str  # user or group
    group_id: int | None
    name: str


@dataclass(frozen=True)
class ItemMetadata:
    """One indexable item, with the fields the plugin extracts and hashes."""

    item_id: int
    item_key: str
    library_id: int
    item_type: str
    title: str
    creators: str
    year: str
    publication_title: str
    doi: str
    url: str
    tags: tuple[str, ...]
    abstract_note: str
    date_modified: str

    @property
    def ref(self) -> tuple[int, str]:
        return (self.library_id, self.item_key)

    def hash_fields(self) -> dict:
        return dict(
            title=self.title, creators=self.creators, year=self.year, publication_title=self.publication_title,
            doi=self.doi, tags=list(self.tags), abstract_note=self.abstract_note,
        )

    @property
    def text(self) -> str:
        """Text embedded for the item (``composeMetadataText``)."""
        return compose_metadata_text(**self.hash_fields())

    @property
    def metadata_hash(self) -> str:
        return hash_metadata_fields(**self.hash_fields())


@dataclass(frozen=True)
class PdfAttachment:
    item_id: int
    attachment_key: str
    library_id: int
    parent_item_id: int
    parent_key: str
    title: str
    link_mode: int
    stored_path: str
    path: Path | None  # None when the stored path cannot be resolved

    @property
    def ref(self) -> tuple[int, str]:
        return (self.library_id, self.attachment_key)

    @property
    def parent_ref(self) -> tuple[int, str]:
        return (self.library_id, self.parent_key)


@dataclass
class LibrarySnapshot:
    libraries: dict[int, Library]
    items: dict[tuple[int, str], ItemMetadata]
    attachments: dict[tuple[int, str], PdfAttachment]
    items_by_id: dict[int, ItemMetadata] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.items_by_id = {item.item_id: item for item in self.items.values()}


def _multipart_to_str(value: str) -> str:
    """``Zotero.Date.multipartToStr``: the date as the user typed it, without the leading SQL date."""
    return value[11:] if _MULTIPART_DATE.match(value) else value


def _extract_year(date: str) -> str:
    """``extractYear``. Zotero has no "year" field, so the plugin's first check always reads an empty value."""
    raw_year = ""
    if _FOUR_DIGITS.match(raw_year):
        return raw_year
    match = _YEAR_IN_DATE.search(date)
    return match.group(1) if match else raw_year[:4]


def _format_creators(rows: list[tuple[str | None, str | None]]) -> str:
    names = []
    for first, last in rows:
        joined = js_trim(" ".join(part for part in (first, last) if part))
        if joined:
            names.append(joined)
    return ", ".join(names)


class ZoteroReader:
    """Read-only access to a Zotero database snapshot."""

    def __init__(self, snapshot: Path, paths: ZoteroPaths) -> None:
        self.snapshot = snapshot
        self.paths = paths
        self.conn = sqlite3.connect(f"{snapshot.resolve().as_uri()}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        _require_tables(self.conn)
        tables = {row[0] for row in self.conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
        self._fields_table = "fieldsCombined" if "fieldsCombined" in tables else "fields"
        self._types_table = "itemTypesCombined" if "itemTypesCombined" in tables else "itemTypes"
        self._base_table = ("baseFieldMappingsCombined" if "baseFieldMappingsCombined" in tables
                            else "baseFieldMappings")
        self._has_groups = "groups" in tables
        self._has_feed_items = "feedItems" in tables

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "ZoteroReader":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def libraries(self) -> dict[int, Library]:
        groups = {}
        if self._has_groups:
            groups = {row["libraryID"]: (row["groupID"], row["name"])
                      for row in self.conn.execute("SELECT groupID, libraryID, name FROM groups")}
        result = {}
        for row in self.conn.execute("SELECT libraryID, type FROM libraries"):
            if row["type"] == "feed":
                continue
            group = groups.get(row["libraryID"])
            result[row["libraryID"]] = Library(
                row["libraryID"], row["type"], group[0] if group else None,
                group[1] if group else "My Library",
            )
        return result

    def read(self) -> LibrarySnapshot:
        libraries = self.libraries()
        items = self._indexable_items(libraries)
        attachments = self._pdf_attachments({item.item_id: item for item in items.values()})
        return LibrarySnapshot(libraries, items, attachments)

    def _indexable_items(self, libraries: dict[int, Library]) -> dict[tuple[int, str], ItemMetadata]:
        conn = self.conn
        field_ids = {row[1]: row[0] for row in conn.execute(f"SELECT fieldID, fieldName FROM {self._fields_table}")}
        base_map = {(row[0], row[1]): row[2] for row in
                    conn.execute(f"SELECT itemTypeID, baseFieldID, fieldID FROM {self._base_table}")}
        type_names = {row[0]: row[1] for row in conn.execute(f"SELECT itemTypeID, typeName FROM {self._types_table}")}

        feed_filter = "AND i.itemID NOT IN (SELECT itemID FROM feedItems)" if self._has_feed_items else ""
        rows = conn.execute(f"""
            SELECT i.itemID, i.key, i.libraryID, i.itemTypeID, i.dateModified FROM items i
            WHERE i.itemID NOT IN (SELECT itemID FROM deletedItems) {feed_filter}
            ORDER BY i.itemID""").fetchall()
        candidates = {
            row["itemID"]: row for row in rows
            if row["libraryID"] in libraries and type_names.get(row["itemTypeID"]) not in NON_REGULAR_ITEM_TYPES
        }

        data: dict[int, dict[int, str]] = {}
        for item_id, field_id, value in conn.execute(
                "SELECT d.itemID, d.fieldID, v.value FROM itemData d JOIN itemDataValues v USING (valueID)"):
            if item_id in candidates:
                data.setdefault(item_id, {})[field_id] = "" if value is None else str(value)
        creators: dict[int, list[tuple[str | None, str | None]]] = {}
        for row in conn.execute("""SELECT ic.itemID, c.firstName, c.lastName FROM itemCreators ic
                                   JOIN creators c USING (creatorID) ORDER BY ic.itemID, ic.orderIndex"""):
            if row[0] in candidates:
                creators.setdefault(row[0], []).append((row[1], row[2]))
        tags: dict[int, list[str]] = {}
        for row in conn.execute("""SELECT it.itemID, t.name FROM itemTags it JOIN tags t USING (tagID)
                                   ORDER BY it.itemID, it.tagID"""):
            if row[0] in candidates:
                tag = js_trim(row[1] or "")
                if tag:
                    tags.setdefault(row[0], []).append(tag)

        date_field = field_ids.get("date")
        date_fields = {date_field} | {fid for (_, base), fid in base_map.items() if base == date_field}

        def get_field(item_id: int, type_id: int, name: str) -> str:
            # Item.getField(name, false, true): read the item type's field mapped to this base field, if any.
            field_id = field_ids.get(name)
            if field_id is None:
                return ""
            field_id = base_map.get((type_id, field_id), field_id)
            value = data.get(item_id, {}).get(field_id, "")
            if value and field_id in date_fields:
                value = _multipart_to_str(value)
            return js_trim(value)

        result: dict[tuple[int, str], ItemMetadata] = {}
        for item_id, row in candidates.items():
            type_id = row["itemTypeID"]
            extra = get_field(item_id, type_id, "extra")
            if extra and any(js_trim(line) == SYNC_CONTAINER_EXTRA_MARKER for line in _LINE_BREAK.split(extra)):
                continue
            publication_title = next((value for value in (
                get_field(item_id, type_id, name) for name in
                ("publicationTitle", "proceedingsTitle", "bookTitle", "university", "websiteTitle", "repository")
            ) if value), "")
            item = ItemMetadata(
                item_id=item_id,
                item_key=row["key"],
                library_id=row["libraryID"] or 1,
                item_type=type_names.get(type_id) or "document",
                # Zotero's display title for an untitled letter, interview or case is localized, so the
                # plugin's fallback cannot be reproduced here; such items keep an empty title.
                title=get_field(item_id, type_id, "title"),
                creators=_format_creators(creators.get(item_id, [])),
                year=_extract_year(get_field(item_id, type_id, "date")),
                publication_title=publication_title,
                doi=get_field(item_id, type_id, "DOI"),
                url=get_field(item_id, type_id, "url"),
                tags=tuple(tags.get(item_id, [])),
                abstract_note=get_field(item_id, type_id, "abstractNote"),
                date_modified=str(row["dateModified"] or ""),
            )
            result[item.ref] = item
        return result

    def _pdf_attachments(self, items_by_id: dict[int, ItemMetadata]) -> dict[tuple[int, str], PdfAttachment]:
        title_field = self.conn.execute(
            f"SELECT fieldID FROM {self._fields_table} WHERE fieldName = 'title'").fetchone()
        titles: dict[int, str] = {}
        if title_field:
            titles = {row[0]: str(row[1] or "") for row in self.conn.execute(
                """SELECT d.itemID, v.value FROM itemData d JOIN itemDataValues v USING (valueID)
                   JOIN itemAttachments a ON a.itemID = d.itemID WHERE d.fieldID = ?""", (title_field[0],))}
        rows = self.conn.execute("""
            SELECT a.itemID, i.key, i.libraryID, a.parentItemID, a.linkMode, a.path FROM itemAttachments a
            JOIN items i ON i.itemID = a.itemID
            WHERE a.contentType = ? AND a.linkMode IN (?, ?, ?) AND a.parentItemID IS NOT NULL
              AND a.itemID NOT IN (SELECT itemID FROM deletedItems)
            ORDER BY a.parentItemID, a.itemID""",
            (PDF_CONTENT_TYPE, LINK_MODE_IMPORTED_FILE, LINK_MODE_IMPORTED_URL, LINK_MODE_LINKED_FILE)).fetchall()
        result: dict[tuple[int, str], PdfAttachment] = {}
        for row in rows:
            parent = items_by_id.get(row["parentItemID"])
            if parent is None:
                continue
            stored = str(row["path"] or "")
            attachment = PdfAttachment(
                item_id=row["itemID"],
                attachment_key=row["key"],
                library_id=row["libraryID"],
                parent_item_id=parent.item_id,
                parent_key=parent.item_key,
                title=titles.get(row["itemID"]) or row["key"],
                link_mode=row["linkMode"],
                stored_path=stored,
                path=self.resolve_attachment_path(row["key"], row["linkMode"], stored),
            )
            result[attachment.ref] = attachment
        return result

    def best_pdf_attachments(self, library: LibrarySnapshot, parent: ItemMetadata) -> list[PdfAttachment]:
        """A paper's PDFs in Zotero's "best attachment" order (``getBestAttachments``): the PDF saved from the
        paper's own URL first, then the oldest."""
        url_field = self.conn.execute(
            f"SELECT fieldID FROM {self._fields_table} WHERE fieldName = 'url'").fetchone()
        rows = self.conn.execute("""
            SELECT a.itemID, i.dateAdded, v.value AS url FROM itemAttachments a JOIN items i ON i.itemID = a.itemID
            LEFT JOIN itemData d ON d.itemID = a.itemID AND d.fieldID = ?
            LEFT JOIN itemDataValues v ON v.valueID = d.valueID
            WHERE a.parentItemID = ?""", (url_field[0] if url_field else -1, parent.item_id)).fetchall()
        by_id = {att.item_id: att for att in library.attachments.values() if att.parent_item_id == parent.item_id}
        ordered = sorted((row for row in rows if row["itemID"] in by_id),
                         key=lambda row: (0 if parent.url and row["url"] == parent.url else 1,
                                          str(row["dateAdded"] or ""), row["itemID"]))
        return [by_id[row["itemID"]] for row in ordered]

    def resolve_attachment_path(self, attachment_key: str, link_mode: int, stored: str) -> Path | None:
        """Where Zotero keeps an attachment's file (``Zotero.Item.getFilePath``)."""
        if not stored:
            return None
        if link_mode in (LINK_MODE_IMPORTED_FILE, LINK_MODE_IMPORTED_URL):
            if not stored.startswith("storage:"):
                return None
            return self.paths.storage / attachment_key / stored[len("storage:"):]
        if stored.startswith("attachments:"):
            if self.paths.linked_attachment_base is None:
                return None
            relative = stored[len("attachments:"):].replace("\\", "/")
            return self.paths.linked_attachment_base.joinpath(*[part for part in relative.split("/") if part])
        return Path(stored)


# --- File state --------------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class FileSignature:
    size: int
    mtime_ms: int
    md5: str


def file_md5(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def file_signature(path: Path, previous: dict | None = None) -> FileSignature | None:
    """The file's size, modification time and MD5 (the plugin's ``attachmentHash``), or None if it is missing.

    The MD5 of an unchanged file (same size and modification time as ``previous``) is reused, not reread.
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    mtime_ms = int(stat.st_mtime * 1000)
    if previous and previous.get("size") == stat.st_size and previous.get("mtime_ms") == mtime_ms \
            and previous.get("md5"):
        return FileSignature(stat.st_size, mtime_ms, previous["md5"])
    try:
        return FileSignature(stat.st_size, mtime_ms, file_md5(path))
    except OSError:
        return None
