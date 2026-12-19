"""Reading a Zotero database the way the plugin's extractor reads items."""

from __future__ import annotations

import hashlib
import tempfile
import unittest
from pathlib import Path

from _zotero_fixture import ZoteroFixture, page_text

from zvlib.chunker import compose_metadata_text
from zvlib.zotero_db import ZoteroReader, file_signature, list_snapshots, snapshot_database


class ZoteroReaderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.z = ZoteroFixture(self.root / "Zotero")

    def tearDown(self) -> None:
        self.z.close()
        self.tmp.cleanup()

    def read(self):
        snapshot = snapshot_database(self.z.database, self.root / "snaps")
        reader = ZoteroReader(snapshot, self.z.paths)
        self.addCleanup(reader.close)
        return reader.read(), reader

    def test_item_fields_follow_the_extractor(self) -> None:
        article = self.z.add_item("AAAAAAAA", fields={
            "title": "  Water splitting　", "date": "2021-03-00 March 2021", "publicationTitle": "Nature",
            "DOI": "10.1/x", "url": "https://example.org", "abstractNote": "An abstract."},
            creators=[("Ada", "Lovelace"), ("", "Curie")], tags=[" catalysis ", "", "water"])
        self.z.add_item("BBBBBBBB", item_type="conferencePaper",
                        fields={"title": "Talk", "proceedingsTitle": "Proc. Conf.", "date": "circa 1999"})
        self.z.add_item("CCCCCCCC", item_type="note")
        deleted = self.z.add_item("DDDDDDDD", fields={"title": "Gone"})
        self.z.delete_item(deleted)
        self.z.add_item("EEEEEEEE", fields={"title": "Sync", "extra": "x\nZotero-Vectorize-Sync: container-v1"})

        library, _ = self.read()
        self.assertEqual(sorted(key for _, key in library.items), ["AAAAAAAA", "BBBBBBBB"])
        item = library.items[(1, "AAAAAAAA")]
        self.assertEqual(item.item_id, article)
        self.assertEqual(item.title, "Water splitting")  # JavaScript trim removes the ideographic space
        self.assertEqual(item.creators, "Ada Lovelace, Curie")
        self.assertEqual(item.year, "2021")
        self.assertEqual(item.tags, ("catalysis", "water"))
        self.assertEqual(item.text, compose_metadata_text(**item.hash_fields()))
        paper = library.items[(1, "BBBBBBBB")]
        self.assertEqual(paper.publication_title, "Proc. Conf.")
        self.assertEqual(paper.year, "1999")
        self.assertEqual(paper.item_type, "conferencePaper")

    def test_pdf_attachments_and_paths(self) -> None:
        parent = self.z.add_item("AAAAAAAA", fields={"title": "Paper"})
        self.z.add_pdf(parent, "PDF00001", [page_text("one")], title="Main PDF")
        self.z.add_pdf(parent, "PDF00002", None)  # no file on disk
        linked = self.root / "elsewhere" / "linked.pdf"
        self.z.add_pdf(parent, "PDF00003", [page_text("linked")], link_mode=2, linked_path=str(linked))
        orphan_parent = self.z.add_item("BBBBBBBB", fields={"title": "Deleted parent"})
        self.z.add_pdf(orphan_parent, "PDF00004", [page_text("orphan")])
        self.z.delete_item(orphan_parent)

        library, reader = self.read()
        self.assertEqual(sorted(key for _, key in library.attachments), ["PDF00001", "PDF00002", "PDF00003"])
        main = library.attachments[(1, "PDF00001")]
        self.assertEqual(main.title, "Main PDF")
        self.assertEqual(main.parent_key, "AAAAAAAA")
        self.assertEqual(main.path, self.z.pdf_path("PDF00001"))
        self.assertEqual(library.attachments[(1, "PDF00003")].path, linked)
        self.assertIsNone(file_signature(library.attachments[(1, "PDF00002")].path))
        best = reader.best_pdf_attachments(library, library.items[(1, "AAAAAAAA")])
        self.assertEqual([att.attachment_key for att in best], ["PDF00001", "PDF00002", "PDF00003"])

    def test_group_libraries_are_read_and_feeds_skipped(self) -> None:
        self.z.add_library(2, "group", group_id=77, name="Lab")
        self.z.add_library(3, "feed")
        self.z.add_item("AAAAAAAA", library_id=2, fields={"title": "Group paper"})
        self.z.add_item("BBBBBBBB", library_id=3, fields={"title": "Feed item"})
        library, _ = self.read()
        self.assertEqual(list(library.items), [(2, "AAAAAAAA")])
        self.assertEqual(library.libraries[2].group_id, 77)
        self.assertNotIn(3, library.libraries)

    def test_snapshot_leaves_the_database_untouched(self) -> None:
        self.z.add_item("AAAAAAAA", fields={"title": "Paper"})
        before = hashlib.md5(self.z.database.read_bytes()).hexdigest()
        snapshots = self.root / "snaps"
        for _ in range(3):
            snapshot_database(self.z.database, snapshots, keep=2)
        self.assertEqual(hashlib.md5(self.z.database.read_bytes()).hexdigest(), before)
        self.assertEqual(len(list_snapshots(snapshots)), 2)

    def test_file_signature_reuses_md5_of_unchanged_files(self) -> None:
        path = self.root / "file.pdf"
        path.write_bytes(b"%PDF-1.4 test")
        first = file_signature(path)
        self.assertEqual(first.md5, hashlib.md5(b"%PDF-1.4 test").hexdigest())
        reused = file_signature(path, previous={"size": first.size, "mtime_ms": first.mtime_ms, "md5": "cached"})
        self.assertEqual(reused.md5, "cached")


if __name__ == "__main__":
    unittest.main()
