"""A small synthetic Zotero library (database, storage and PDFs) and a fake embedder for the skill's tests."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np

import _support  # noqa: F401 - makes zvlib importable

from zvlib.embedding import DEFAULT_MODEL, embedding_profile_id
from zvlib.hashing import build_model_fingerprint
from zvlib.zotero_db import ZoteroPaths, resolve_zotero_paths

SCHEMA = """
CREATE TABLE libraries (libraryID INTEGER PRIMARY KEY, type TEXT NOT NULL, editable INT, filesEditable INT,
    version INT, storageVersion INT, lastSync INT, archived INT);
CREATE TABLE groups (groupID INTEGER PRIMARY KEY, libraryID INT NOT NULL UNIQUE, name TEXT NOT NULL,
    description TEXT, version INT);
CREATE TABLE itemTypes (itemTypeID INTEGER PRIMARY KEY, typeName TEXT, templateItemTypeID INT, display INT);
CREATE TABLE fields (fieldID INTEGER PRIMARY KEY, fieldName TEXT, fieldFormatID INT);
CREATE TABLE baseFieldMappings (itemTypeID INT, baseFieldID INT, fieldID INT, PRIMARY KEY (itemTypeID, baseFieldID));
CREATE TABLE items (itemID INTEGER PRIMARY KEY, itemTypeID INT NOT NULL, dateAdded TEXT, dateModified TEXT,
    clientDateModified TEXT, libraryID INT NOT NULL, key TEXT NOT NULL, version INT, synced INT,
    UNIQUE (libraryID, key));
CREATE TABLE itemDataValues (valueID INTEGER PRIMARY KEY, value UNIQUE);
CREATE TABLE itemData (itemID INT, fieldID INT, valueID INT, PRIMARY KEY (itemID, fieldID));
CREATE TABLE creators (creatorID INTEGER PRIMARY KEY, firstName TEXT, lastName TEXT, fieldMode INT);
CREATE TABLE itemCreators (itemID INT, creatorID INT, creatorTypeID INT, orderIndex INT,
    PRIMARY KEY (itemID, orderIndex));
CREATE TABLE tags (tagID INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE itemTags (itemID INT, tagID INT, type INT, PRIMARY KEY (itemID, tagID));
CREATE TABLE itemAttachments (itemID INTEGER PRIMARY KEY, parentItemID INT, linkMode INT, contentType TEXT,
    charsetID INT, path TEXT, syncState INT, storageModTime INT, storageHash TEXT, lastProcessedModificationTime INT);
CREATE TABLE deletedItems (itemID INTEGER PRIMARY KEY, dateDeleted TEXT);
CREATE TABLE feedItems (itemID INTEGER PRIMARY KEY, guid TEXT, readTime TEXT, translatedTime TEXT);
"""

ITEM_TYPES = ["journalArticle", "conferencePaper", "book", "note", "attachment", "annotation", "webpage"]
FIELDS = ["title", "date", "publicationTitle", "proceedingsTitle", "DOI", "url", "abstractNote", "extra",
          "websiteTitle"]


class ZoteroFixture:
    """Builds a Zotero data directory: ``zotero.sqlite`` plus ``storage/<key>/<file>.pdf``."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.storage = root / "storage"
        self.storage.mkdir(parents=True, exist_ok=True)
        self.database = root / "zotero.sqlite"
        self.conn = sqlite3.connect(self.database)
        self.conn.executescript(SCHEMA)
        self.conn.execute("INSERT INTO libraries (libraryID, type) VALUES (1, 'user')")
        self.type_ids = {}
        for type_id, name in enumerate(ITEM_TYPES, start=1):
            self.conn.execute("INSERT INTO itemTypes VALUES (?, ?, NULL, 1)", (type_id, name))
            self.type_ids[name] = type_id
        self.field_ids = {}
        for field_id, name in enumerate(FIELDS, start=1):
            self.conn.execute("INSERT INTO fields VALUES (?, ?, NULL)", (field_id, name))
            self.field_ids[name] = field_id
        # conferencePaper keeps its venue in proceedingsTitle, mapped to the base field publicationTitle;
        # webpage keeps it in websiteTitle.
        self.conn.execute("INSERT INTO baseFieldMappings VALUES (?, ?, ?)",
                          (self.type_ids["conferencePaper"], self.field_ids["publicationTitle"],
                           self.field_ids["proceedingsTitle"]))
        self.conn.execute("INSERT INTO baseFieldMappings VALUES (?, ?, ?)",
                          (self.type_ids["webpage"], self.field_ids["publicationTitle"],
                           self.field_ids["websiteTitle"]))
        self.next_id = 1
        self.added = 0
        self.conn.commit()

    @property
    def paths(self) -> ZoteroPaths:
        return resolve_zotero_paths(data_dir=self.root, linked_attachment_base=self.root / "linked")

    def close(self) -> None:
        self.conn.close()

    def commit(self) -> None:
        self.conn.commit()

    # --- items --------------------------------------------------------------------------------------------------

    def add_library(self, library_id: int, kind: str, group_id: int | None = None, name: str = "") -> None:
        self.conn.execute("INSERT INTO libraries (libraryID, type) VALUES (?, ?)", (library_id, kind))
        if kind == "group":
            self.conn.execute("INSERT INTO groups (groupID, libraryID, name) VALUES (?, ?, ?)",
                              (group_id, library_id, name))
        self.conn.commit()

    def add_item(self, key: str, *, item_type: str = "journalArticle", library_id: int = 1,
                 fields: dict[str, str] | None = None, creators: list[tuple[str, str]] = (),
                 tags: list[str] = ()) -> int:
        item_id = self.next_id
        self.next_id += 1
        self.added += 1
        added = f"2024-01-01 00:00:{self.added:02d}"
        self.conn.execute(
            "INSERT INTO items (itemID, itemTypeID, dateAdded, dateModified, libraryID, key) VALUES (?, ?, ?, ?, ?, ?)",
            (item_id, self.type_ids[item_type], added, added, library_id, key))
        for name, value in (fields or {}).items():
            self.set_field(item_id, name, value)
        for order, (first, last) in enumerate(creators):
            cursor = self.conn.execute("INSERT INTO creators (firstName, lastName, fieldMode) VALUES (?, ?, 0)",
                                       (first, last))
            self.conn.execute("INSERT INTO itemCreators VALUES (?, ?, 1, ?)", (item_id, cursor.lastrowid, order))
        for tag in tags:
            self.conn.execute("INSERT OR IGNORE INTO tags (name) VALUES (?)", (tag,))
            tag_id = self.conn.execute("SELECT tagID FROM tags WHERE name = ?", (tag,)).fetchone()[0]
            self.conn.execute("INSERT INTO itemTags VALUES (?, ?, 0)", (item_id, tag_id))
        self.conn.commit()
        return item_id

    def set_field(self, item_id: int, name: str, value: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO itemDataValues (value) VALUES (?)", (value,))
        value_id = self.conn.execute("SELECT valueID FROM itemDataValues WHERE value = ?", (value,)).fetchone()[0]
        self.conn.execute("INSERT OR REPLACE INTO itemData VALUES (?, ?, ?)", (item_id, self.field_ids[name], value_id))
        self.conn.commit()

    def delete_item(self, item_id: int) -> None:
        self.conn.execute("INSERT INTO deletedItems VALUES (?, '2024-02-01')", (item_id,))
        self.conn.commit()

    def add_pdf(self, parent_id: int, key: str, pages: list[str] | None, *, title: str = "PDF",
                file_name: str = "paper.pdf", link_mode: int = 0, linked_path: str | None = None) -> int:
        """A PDF attachment; ``pages`` is written as the file's text (None: no file on disk)."""
        library_id = self.conn.execute("SELECT libraryID FROM items WHERE itemID = ?", (parent_id,)).fetchone()[0]
        item_id = self.add_item(key, item_type="attachment", library_id=library_id, fields={"title": title})
        stored = linked_path if link_mode == 2 else f"storage:{file_name}"
        self.conn.execute(
            "INSERT INTO itemAttachments (itemID, parentItemID, linkMode, contentType, path) VALUES (?, ?, ?, ?, ?)",
            (item_id, parent_id, link_mode, "application/pdf", stored))
        self.conn.commit()
        if pages is not None:
            target = Path(linked_path) if link_mode == 2 else self.storage / key / file_name
            write_pdf(target, pages)
        return item_id

    def pdf_path(self, key: str, file_name: str = "paper.pdf") -> Path:
        return self.storage / key / file_name


def home_env(home: Path) -> dict[str, str]:
    """Environment variables that make ``home`` the user's home folder, where Zotero's profile is looked up."""
    return {"HOME": str(home), "USERPROFILE": str(home), "APPDATA": str(home / "AppData" / "Roaming")}


def write_zotero_prefs(home: Path, prefs: dict[str, object]) -> Path:
    """Write a Zotero profile's prefs.js under ``home``, where Zotero keeps it on this platform."""
    if sys.platform == "darwin":
        root = home / "Library" / "Application Support" / "Zotero" / "Profiles"
    elif sys.platform == "win32":
        root = home / "AppData" / "Roaming" / "Zotero" / "Zotero" / "Profiles"
    else:
        root = home / ".zotero" / "zotero"
    path = root / "abcd1234.default" / "prefs.js"
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["// Mozilla User Preferences", ""]
    lines += [f"user_pref({json.dumps(key)}, {json.dumps(value)});" for key, value in prefs.items()]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def write_pdf(path: Path, pages: list[str]) -> None:
    import pymupdf

    path.parent.mkdir(parents=True, exist_ok=True)
    document = pymupdf.open()
    for text in pages:
        page = document.new_page()
        if text:
            page.insert_textbox(pymupdf.Rect(40, 40, 560, 800), text, fontsize=8)
    document.save(str(path))
    document.close()


def page_text(label: str, sentences: int = 12) -> str:
    return " ".join(f"{label} sentence {i} discusses catalytic water splitting on platinum surfaces."
                    for i in range(sentences))


class FakeEmbedder:
    """Deterministic vectors from text hashes, counting the texts it embeds."""

    engine = "local-onnx"

    def __init__(self, model_id: str = DEFAULT_MODEL, dimensions: int = 8, revision: str = "abc:def",
                 max_seq_length: int = 512, fail_after: int | None = None, error: type[BaseException] = KeyboardInterrupt):
        self.model_id = model_id
        self.dimensions = dimensions
        self.revision = revision
        self.max_seq_length = max_seq_length
        self.embedded: list[str] = []
        self.fail_after = fail_after
        self.error = error

    @property
    def fingerprint(self) -> str:
        return build_model_fingerprint(self.engine, self.model_id, self.dimensions)

    @property
    def profile_id(self) -> str:
        return embedding_profile_id(self.model_id, self.max_seq_length, self.revision)

    def _vector(self, text: str) -> np.ndarray:
        if self.fail_after is not None and len(self.embedded) >= self.fail_after:
            raise self.error("stopped by the test")
        self.embedded.append(text)
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        vector = np.frombuffer(digest[:self.dimensions * 4], dtype=np.uint32).astype(np.float64) / 2**32 - 0.5
        return (vector / np.linalg.norm(vector)).astype(np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        return self._vector(text)

    def embed_metadata(self, texts) -> list[np.ndarray]:
        return [self._vector(text) for text in texts]

    def embed_passages(self, texts: list[str]) -> list[np.ndarray]:
        return [self._vector(text) for text in texts]
