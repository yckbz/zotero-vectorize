"""Searching a store and reading full text, shaped like the plugin's MCP tools."""

from __future__ import annotations

import json
import unittest

from _zotero_fixture import FakeEmbedder, page_text, write_pdf
from test_sync import SyncTestCase

from zvlib.query import QueryError, StoreIndex, get_fulltext, matched_in
from zvlib.store import STORE_META_FILE, VectorStore
from zvlib.zotero_db import ZoteroReader, snapshot_database


class QueryTest(SyncTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.sync()
        self.index = StoreIndex(VectorStore.load(self.out))

    def test_keyword_search_returns_papers_with_page_links(self) -> None:
        result = self.index.search_papers("graphene", None, match="keyword")
        self.assertEqual(result["search"]["match"], "keyword")
        self.assertFalse(result["search"]["semantic_used"])
        paper = result["papers"][0]
        self.assertEqual(paper["item_key"], "PAPER002")
        self.assertEqual(paper["zotero_url"], "zotero://select/library/items/PAPER002")
        self.assertTrue(paper["has_pdf"])
        self.assertIn("title", paper["matched_in"])
        passage = paper["passages"][0]
        self.assertEqual(passage["page"], 1)
        self.assertEqual(passage["zotero_url"], "zotero://open-pdf/library/items/PDFKEY02?page=1")
        self.assertEqual(set(passage), {"page", "excerpt", "zotero_url"})

    def test_passages_cite_their_own_page(self) -> None:
        result = self.index.search_papers("fourth sentence", None, match="keyword")
        paper = next(p for p in result["papers"] if p["item_key"] == "PAPER001")
        self.assertEqual(paper["passages"][0]["page"], 4)
        self.assertTrue(paper["passages"][0]["zotero_url"].endswith("?page=4"))

    def test_hybrid_search_uses_the_query_vector(self) -> None:
        vector = FakeEmbedder().embed_query("membranes")
        result = self.index.search_papers("membranes", vector)
        self.assertTrue(result["search"]["semantic_used"])

    def test_filters(self) -> None:
        result = self.index.search_papers("water", None, match="keyword", author="curie")
        self.assertEqual(result["search"]["papers_matching_filters"], 1)
        self.assertTrue(all(p["item_key"] == "PAPER002" for p in result["papers"]))
        result = self.index.search_papers("water", None, match="keyword", year_from=2020, year_to=2020)
        self.assertEqual([p["item_key"] for p in result["papers"]], ["PAPER001"])
        with self.assertRaises(QueryError):
            self.index.search_papers("water", None, year_from=2021, year_to=2020)
        with self.assertRaises(QueryError):
            self.index.search_papers("   ", None)

    def test_related_papers(self) -> None:
        result = self.index.find_related_papers("PAPER001")
        self.assertTrue(all(p["item_key"] != "PAPER001" for p in result["papers"]))
        with self.assertRaises(QueryError):
            self.index.find_related_papers("NOTHERE1")
        with self.assertRaises(QueryError):
            self.index.find_related_papers("bad key")

    def test_group_library_links(self) -> None:
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header["skill"]["libraries"]["1"] = {"type": "group", "group_id": 42, "name": "Lab"}
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        index = StoreIndex(VectorStore.load(self.out))
        paper = index.search_papers("graphene", None, match="keyword")["papers"][0]
        self.assertEqual(paper["zotero_url"], "zotero://select/groups/42/items/PAPER002")
        self.assertEqual(paper["library"]["group_id"], 42)

    def test_matched_in(self) -> None:
        self.assertEqual(matched_in("water splitting catalyst", [("title", "Water splitting"), ("abstract", "x")]),
                         ["title"])


class FulltextTest(SyncTestCase):
    def read(self, key="PAPER001", **options) -> str:
        snapshot = snapshot_database(self.z.database, self.root / "snaps")
        reader = ZoteroReader(snapshot, self.z.paths)
        try:
            return get_fulltext(reader, reader.read(), key, **options)
        finally:
            reader.close()

    def test_pages_with_links(self) -> None:
        text = self.read()
        header, _, body = text.partition("\n\n")
        self.assertIn("title: Water splitting", header)
        self.assertIn("attachment_key: PDFKEY01", header)
        self.assertIn("pages: 1-4 of 4", header)
        self.assertIn("--- Page 1 (zotero://open-pdf/library/items/PDFKEY01?page=1) ---\nfirst sentence 0", body)
        self.assertIn("--- Page 3 (zotero://open-pdf/library/items/PDFKEY01?page=3) ---\n"
                      "[No extractable text on this page]", body)

    def test_page_window_and_next_page(self) -> None:
        text = self.read(start_page=2, max_pages=1)
        self.assertIn("pages: 2-2 of 4", text)
        self.assertIn("next_start_page: 3", text)
        self.assertNotIn("Page 1 (", text)
        with self.assertRaises(QueryError):
            self.read(start_page=9)

    def test_file_path_and_other_pdfs(self) -> None:
        self.z.add_pdf(self.paper, "PDFKEY09", [page_text("supplement")], title="Supplement")
        text = self.read(output="file_path")
        self.assertIn("other_pdfs: PDFKEY09 (Supplement)", text)
        self.assertIn(f"file_path: {self.z.pdf_path('PDFKEY01')}", text)
        self.assertIn("supplement sentence", self.read(attachment_key="PDFKEY09"))

    def test_errors(self) -> None:
        empty = self.z.add_item("PAPER004", fields={"title": "Scan"})
        self.z.add_pdf(empty, "PDFKEY04", ["", ""])
        with self.assertRaisesRegex(QueryError, "no text layer"):
            self.read("PAPER004")
        self.z.pdf_path("PDFKEY02").unlink()
        with self.assertRaisesRegex(QueryError, "not on this computer"):
            self.read("PAPER002")
        with self.assertRaisesRegex(QueryError, "No paper"):
            self.read("NOTHERE1")
        write_pdf(self.z.pdf_path("PDFKEY02"), [page_text("back")])
        self.assertIn("back sentence", self.read("PAPER002"))


if __name__ == "__main__":
    unittest.main()
