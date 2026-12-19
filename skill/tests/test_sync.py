"""Building and updating a store: the plugin's indexing rules, run on a synthetic library with a fake embedder."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _zotero_fixture import FakeEmbedder, ZoteroFixture, page_text, write_pdf

from zvlib.embedding import DEFAULT_MODEL, embedding_profile_id
from zvlib import store as store_module
from zvlib.store import FULLTEXT_FILE, METADATA_FILE, STORE_META_FILE, LegacyStoreError, VectorStore
from zvlib.sync import (
    FULLTEXT,
    METADATA,
    PARTS,
    Settings,
    infer_max_seq_length,
    make_plan,
    run_plan,
    store_max_seq_length,
)
from zvlib.zotero_db import ZoteroReader, snapshot_database


def quiet(_message: str) -> None:
    pass


class SyncTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.z = ZoteroFixture(self.root / "Zotero")
        self.out = self.root / "store"
        self.paper = self.z.add_item("PAPER001", fields={"title": "Water splitting", "date": "2020",
                                                         "abstractNote": "Hydrogen evolution."},
                                     creators=[("Ada", "Lovelace")])
        self.z.add_pdf(self.paper, "PDFKEY01", [page_text("first", 30), page_text("second", 30), "",
                                                page_text("fourth", 30)])
        self.other = self.z.add_item("PAPER002", fields={"title": "Graphene membranes", "date": "2019"},
                                     creators=[("Marie", "Curie")])
        self.z.add_pdf(self.other, "PDFKEY02", [page_text("graphene", 10)])

    def tearDown(self) -> None:
        self.z.close()
        self.tmp.cleanup()

    def library(self):
        snapshot = snapshot_database(self.z.database, self.root / "snaps")
        reader = ZoteroReader(snapshot, self.z.paths)
        try:
            return reader.read()
        finally:
            reader.close()

    def sync(self, embedder=None, *, parts=PARTS, rebuild=(), settings=None, only=None, expect_blocked=False,
             export_chunking_key=None):
        """Plan and run one update from a fresh snapshot; returns (plan, result, store)."""
        embedder = embedder or FakeEmbedder()
        try:
            store, legacy = VectorStore.load(self.out), False
        except LegacyStoreError:
            store, legacy = VectorStore(directory=self.out), True
        library = self.library()
        plan = make_plan(store, library, settings or Settings(), parts=parts, rebuild=rebuild,
                         model_revision=embedder.revision, only_item_ids=only, legacy_store=legacy,
                         export_chunking_key=export_chunking_key)
        if expect_blocked:
            self.assertTrue(plan.blockers)
            return plan, None, store
        self.assertEqual(plan.blockers, [])
        result = run_plan(plan, store, library, embedder if plan.needs_embedder else None, log=quiet)
        return plan, result, VectorStore.load(self.out)


class BuildTest(SyncTestCase):
    def test_build_writes_the_plugin_layout_with_real_pages(self) -> None:
        _, result, store = self.sync()
        self.assertEqual(result.metadata_embedded, 2)
        self.assertEqual(result.attachments_indexed, 2)
        header = json.loads((self.out / STORE_META_FILE).read_text())
        self.assertEqual(list(header)[:11], ["schema_version", "source", "engine", "model", "model_fingerprint",
                                             "embedding_profile_id", "dimension", "item_count", "chunk_count",
                                             "created_at", "updated_at"])
        self.assertEqual(header["embedding_profile_id"], FakeEmbedder().profile_id)

        metadata = json.loads((self.out / METADATA_FILE).read_text())
        self.assertEqual(list(metadata[0]), ["item_key", "item_id", "library_id", "item_type", "title", "creators",
                                             "year", "publication_title", "doi", "url", "tags", "abstract", "text",
                                             "metadata_hash", "embedding", "updated_at"])
        passages = json.loads((self.out / FULLTEXT_FILE).read_text())
        self.assertEqual(list(passages[0]), ["library_id", "chunk_id", "item_key", "attachment_key",
                                             "attachment_title", "chunk_index", "page_index", "page", "char_start",
                                             "char_end", "text", "snippet", "embedding"])
        main = [entry for entry in passages if entry["attachment_key"] == "PDFKEY01"]
        self.assertEqual({entry["page_index"] for entry in main}, {0, 1, 3})  # the blank third page has none
        for index, entry in enumerate(main):
            self.assertEqual(entry["chunk_index"], index)
            self.assertEqual(entry["page"], entry["page_index"] + 1)
            self.assertTrue(entry["chunk_id"].endswith(f":PDFKEY01#{index}"))
            self.assertLessEqual(len(entry["text"]), 1024)
        self.assertTrue(any(entry["text"].startswith("fourth") for entry in main if entry["page"] == 4))
        self.assertEqual(store.attachment_state["1/PDFKEY01"]["status"], "indexed")
        self.assertTrue((self.out / "README.md").is_file())
        self.assertNotIn(str(self.root), (self.out / "README.md").read_text())

    def test_second_run_changes_nothing(self) -> None:
        self.sync()
        embedder = FakeEmbedder()
        plan, result, _ = self.sync(embedder)
        self.assertFalse(plan.has_changes)
        self.assertEqual(embedder.embedded, [])
        self.assertEqual(plan.metadata_unchanged, 2)
        self.assertEqual(plan.attachment_unchanged, 2)

    def test_store_written_once_per_save_keeps_two_backups(self) -> None:
        for title in ("A", "B", "C"):
            self.z.set_field(self.other, "title", title)
            self.sync()
        self.assertTrue((self.out / f"{METADATA_FILE}.bak.1").is_file())
        self.assertTrue((self.out / f"{METADATA_FILE}.bak.2").is_file())
        self.assertFalse((self.out / f"{METADATA_FILE}.bak.3").exists())


class IncrementalTest(SyncTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.sync()

    def test_changed_metadata_is_embedded_again(self) -> None:
        self.z.set_field(self.other, "title", "Graphene oxide membranes")
        embedder = FakeEmbedder()
        plan, result, store = self.sync(embedder)
        self.assertEqual([(item.item_key, reason) for item, reason in plan.metadata_embed], [("PAPER002", "changed")])
        self.assertEqual(len(embedder.embedded), 1)
        self.assertEqual(store.items[(1, "PAPER002")].entry["title"], "Graphene oxide membranes")

    def test_fields_outside_the_hash_are_refreshed_without_embedding(self) -> None:
        self.z.set_field(self.other, "url", "https://example.org/new")
        embedder = FakeEmbedder()
        plan, result, store = self.sync(embedder)
        self.assertEqual(result.metadata_refreshed, 1)
        self.assertEqual(embedder.embedded, [])
        self.assertEqual(store.items[(1, "PAPER002")].entry["url"], "https://example.org/new")

    def test_deleted_items_lose_metadata_and_passages(self) -> None:
        self.z.delete_item(self.other)
        _, result, store = self.sync()
        self.assertEqual(result.metadata_removed, 1)
        self.assertEqual(result.attachments_removed, 1)
        self.assertNotIn((1, "PAPER002"), store.items)
        self.assertNotIn((1, "PDFKEY02"), store.chunks)
        self.assertNotIn("1/PDFKEY02", store.attachment_state)

    def test_changed_pdf_reuses_vectors_of_unchanged_passages(self) -> None:
        before = VectorStore.load(self.out).chunks[(1, "PDFKEY01")]
        path = self.z.pdf_path("PDFKEY01")
        write_pdf(path, [page_text("first", 30), page_text("second", 30), "", page_text("changed", 30)])
        embedder = FakeEmbedder()
        plan, result, store = self.sync(embedder)
        self.assertEqual([task.reason for task in plan.attachment_index], ["changed"])
        after = store.chunks[(1, "PDFKEY01")]
        unchanged = sum(1 for old, new in zip(before, after) if old.entry["text"] == new.entry["text"])
        self.assertGreater(unchanged, 0)
        self.assertEqual(result.passages_reused, unchanged)
        self.assertEqual(len(embedder.embedded), len(after) - unchanged)

    def test_missing_file_drops_passages_and_comes_back(self) -> None:
        path = self.z.pdf_path("PDFKEY02")
        content = path.read_bytes()
        path.unlink()
        _, result, store = self.sync()
        self.assertEqual(result.attachments_missing, 1)
        self.assertNotIn((1, "PDFKEY02"), store.chunks)
        self.assertEqual(store.attachment_state["1/PDFKEY02"]["status"], "missing")
        plan, _, _ = self.sync()
        self.assertFalse(plan.has_changes)  # still missing: nothing to do
        path.write_bytes(content)
        plan, result, store = self.sync()
        self.assertEqual([task.reason for task in plan.attachment_index], ["changed"])
        self.assertIn((1, "PDFKEY02"), store.chunks)

    def test_unreadable_pdf_keeps_old_passages_and_is_retried(self) -> None:
        count = len(VectorStore.load(self.out).chunks[(1, "PDFKEY02")])
        self.z.pdf_path("PDFKEY02").write_bytes(b"not a pdf at all")
        _, result, store = self.sync()
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(len(store.chunks[(1, "PDFKEY02")]), count)  # kept, as the plugin does
        self.assertEqual(store.attachment_state["1/PDFKEY02"]["status"], "indexed")

        new_parent = self.z.add_item("PAPER003", fields={"title": "Broken"})
        self.z.add_pdf(new_parent, "PDFKEY03", None)
        self.z.pdf_path("PDFKEY03").parent.mkdir(parents=True)
        self.z.pdf_path("PDFKEY03").write_bytes(b"broken")
        _, _, store = self.sync()
        self.assertEqual(store.attachment_state["1/PDFKEY03"]["status"], "error")
        # The stored error names the file but not where it lives.
        self.assertIn("paper.pdf", store.attachment_state["1/PDFKEY03"]["error"])
        for name in (METADATA_FILE, FULLTEXT_FILE, STORE_META_FILE):
            self.assertNotIn(str(self.root), (self.out / name).read_text(encoding="utf-8"))
        plan, _, _ = self.sync()
        self.assertIn(("PDFKEY03", "retry"), [(t.attachment.attachment_key, t.reason) for t in plan.attachment_index])

    def test_renamed_attachment_updates_titles_without_reading(self) -> None:
        attachment_id = self.z.conn.execute("SELECT itemID FROM items WHERE key = 'PDFKEY02'").fetchone()[0]
        self.z.set_field(attachment_id, "title", "Renamed")
        embedder = FakeEmbedder()
        plan, result, store = self.sync(embedder)
        self.assertEqual(plan.attachment_index, [])
        self.assertEqual(result.attachments_refreshed, 1)
        self.assertEqual(embedder.embedded, [])
        self.assertEqual({r.entry["attachment_title"] for r in store.chunks[(1, "PDFKEY02")]}, {"Renamed"})

    def test_touched_file_with_same_content_is_not_read_again(self) -> None:
        path = self.z.pdf_path("PDFKEY02")
        os.utime(path, (1_700_000_000, 1_700_000_000))
        plan, result, store = self.sync()
        self.assertEqual(plan.attachment_index, [])
        self.assertEqual(store.attachment_state["1/PDFKEY02"]["mtime_ms"], 1_700_000_000_000)

    def test_new_passage_layout_rechunks_everything(self) -> None:
        plan, _, store = self.sync(settings=Settings(chunk_size=600, chunk_overlap=60))
        self.assertEqual({task.reason for task in plan.attachment_index}, {"layout"})
        self.assertEqual(store.skill["chunking"]["chunk_size"], 600)
        self.assertTrue(all(len(r.entry["text"]) <= 600 for records in store.chunks.values() for r in records))

    def test_item_filter_limits_the_update(self) -> None:
        self.z.set_field(self.paper, "title", "Changed 1")
        self.z.set_field(self.other, "title", "Changed 2")
        plan, _, _ = self.sync(only={self.other})
        self.assertEqual([item.item_key for item, _ in plan.metadata_embed], ["PAPER002"])

    def test_item_filter_does_not_remove_other_deleted_items(self) -> None:
        self.z.delete_item(self.other)
        plan, _, store = self.sync(only={self.paper})
        self.assertEqual(plan.metadata_remove, [])
        self.assertEqual(plan.attachment_remove, [])
        plan, _, store = self.sync(only={self.other})
        self.assertEqual(plan.metadata_remove, [(1, "PAPER002")])
        self.assertEqual(plan.attachment_remove, [(1, "PDFKEY02")])

    def test_metadata_only_update_leaves_passages_alone(self) -> None:
        self.z.pdf_path("PDFKEY02").unlink()
        plan, _, store = self.sync(parts=(METADATA,))
        self.assertEqual(plan.attachment_missing, [])
        self.assertIn((1, "PDFKEY02"), store.chunks)


class ModelAndRebuildTest(SyncTestCase):
    def test_other_model_blocks_updates_and_rebuild_replaces_everything(self) -> None:
        self.sync()
        other = FakeEmbedder(model_id="Xenova/all-MiniLM-L6-v2", dimensions=8)
        settings = Settings(model_id=other.model_id)
        plan, _, _ = self.sync(other, settings=settings, expect_blocked=True)
        self.assertIn("Xenova/all-MiniLM-L6-v2", plan.blockers[0])

        plan, _, store = self.sync(other, settings=settings, parts=(METADATA,), rebuild=(METADATA,))
        self.assertEqual(set(plan.reset), {METADATA, FULLTEXT})
        self.assertTrue(plan.notes)  # tells that the passages were dropped
        self.assertEqual(store.model, other.model_id)
        self.assertEqual(store.chunk_count, 0)
        self.assertEqual(len(store.items), 2)

    def test_model_switch_interrupted_while_saving_never_mixes_vectors(self) -> None:
        self.sync()
        before = {entry["item_key"]: entry["embedding"]
                  for entry in json.loads((self.out / METADATA_FILE).read_text())}

        class OtherModel(FakeEmbedder):
            def _vector(self, text: str):
                return super()._vector("other model: " + text)

        other = OtherModel(model_id="Xenova/all-MiniLM-L6-v2")
        original = store_module._write_json_lines
        failing = {"on": False}

        def write(path, entries):
            entries = list(entries)
            if failing["on"] or (path.name == FULLTEXT_FILE and wrote_vectors["metadata"]):
                failing["on"] = True  # the disk stays full from here on
                raise OSError("No space left on device")
            wrote_vectors["metadata"] |= path.name == METADATA_FILE and bool(entries)
            original(path, iter(entries))

        wrote_vectors = {"metadata": False}
        with mock.patch.object(store_module, "_write_json_lines", write), self.assertRaises(OSError):
            self.sync(other, settings=Settings(model_id=other.model_id), parts=(METADATA,), rebuild=(METADATA,))
        header = json.loads((self.out / STORE_META_FILE).read_text())
        on_disk = {entry["item_key"]: entry["embedding"] for entry in json.loads((self.out / METADATA_FILE).read_text())}
        if header["model"] != other.model_id:
            self.assertTrue(all(on_disk[key] == before[key] for key in on_disk), "new vectors under the old header")
        else:
            self.assertEqual(header["embedding_profile_id"], other.profile_id)
            self.assertEqual(json.loads((self.out / FULLTEXT_FILE).read_text()), [])

    def test_changed_model_files_block_updates(self) -> None:
        self.sync()
        plan, _, _ = self.sync(FakeEmbedder(revision="new:files"), expect_blocked=True)
        self.assertIn("different model files", plan.blockers[0])

    def test_interrupted_rebuild_resumes_with_the_next_update(self) -> None:
        self.sync()
        _, result, store = self.sync(FakeEmbedder(fail_after=1), parts=(METADATA,), rebuild=(METADATA,))
        self.assertTrue(result.interrupted)
        self.assertEqual(len(store.items), 2)  # the old vector of the item not redone yet is still there
        self.assertEqual(len(store.skill["pending_rebuild"][METADATA]), 1)
        embedder = FakeEmbedder()
        plan, _, store = self.sync(embedder)
        self.assertEqual([reason for _, reason in plan.metadata_embed], ["rebuild"])
        self.assertEqual(len(embedder.embedded), 1)
        self.assertNotIn("pending_rebuild", store.skill)

    def test_error_during_run_saves_finished_work(self) -> None:
        with self.assertRaises(RuntimeError):
            self.sync(FakeEmbedder(fail_after=1, error=RuntimeError))
        store = VectorStore.load(self.out)
        self.assertEqual(len(store.items), 1)
        plan, _, _ = self.sync()
        self.assertEqual(len(plan.metadata_embed), 1)

    def test_skill_1x_store_must_be_rebuilt(self) -> None:
        self.out.mkdir()
        (self.out / METADATA_FILE).write_text(json.dumps([{"item_key": "PAPER001", "vector": [0.1, 0.2]}]))
        (self.out / FULLTEXT_FILE).write_text(json.dumps([{"item_key": "PAPER001", "chunks": []}]))
        (self.out / STORE_META_FILE).write_text(json.dumps({"model": "x"}))
        plan, _, _ = self.sync(expect_blocked=True)
        self.assertIn("1.x", plan.blockers[0])
        _, _, store = self.sync(parts=(FULLTEXT,), rebuild=(FULLTEXT,))
        self.assertEqual(len(store.items), 0)
        self.assertGreater(store.chunk_count, 0)
        self.assertTrue((self.out / f"{METADATA_FILE}.bak.1").is_file())

    def test_plugin_export_is_adopted_without_embedding(self) -> None:
        self.sync()
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")  # what the plugin's "Three-File Vector JSON" export looks like
        (self.out / STORE_META_FILE).write_text(json.dumps(header, indent=2))
        for name in (METADATA_FILE, FULLTEXT_FILE):  # the plugin writes indented JSON
            path = self.out / name
            path.write_text(json.dumps(json.loads(path.read_text()), indent=2))
        embedder = FakeEmbedder()
        plan, result, store = self.sync(embedder)
        self.assertEqual(result.attachments_adopted, 2)
        self.assertEqual(embedder.embedded, [])
        self.assertEqual(store.attachment_state["1/PDFKEY01"]["status"], "indexed")
        plan, _, _ = self.sync()
        self.assertFalse(plan.has_changes)

    def test_pdf_moved_after_the_plugin_export_is_cited_under_its_new_item(self) -> None:
        self.sync()
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        # After the export the paper is merged into the other one: its PDF moves there and it goes to the trash.
        self.z.conn.execute("UPDATE itemAttachments SET parentItemID = ? WHERE itemID = "
                            "(SELECT itemID FROM items WHERE key = 'PDFKEY01')", (self.other,))
        self.z.delete_item(self.paper)
        plan, result, store = self.sync()
        self.assertEqual([(t.attachment.attachment_key, t.reason) for t in plan.attachment_index],
                         [("PDFKEY01", "moved")])
        self.assertEqual(result.attachments_adopted, 1)
        self.assertEqual({record.entry["item_key"] for record in store.chunks[(1, "PDFKEY01")]}, {"PAPER002"})
        self.assertNotIn((1, "PAPER001"), store.items)
        plan, _, _ = self.sync()
        self.assertFalse(plan.has_changes)

    def test_missing_pdf_loses_its_passages_on_the_first_update_of_an_export(self) -> None:
        self.sync()
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        self.z.pdf_path("PDFKEY02").unlink()
        plan, result, store = self.sync()
        self.assertEqual([att.attachment_key for att in plan.attachment_missing], ["PDFKEY02"])
        self.assertEqual(result.attachments_adopted, 1)
        self.assertNotIn((1, "PDFKEY02"), store.chunks)
        self.assertEqual(store.attachment_state["1/PDFKEY02"]["status"], "missing")
        plan, _, _ = self.sync()
        self.assertFalse(plan.has_changes)

    def test_passage_layout_asked_for_on_adoption_is_applied(self) -> None:
        exported = Settings(max_pdf_pages=1)  # the plugin read only the first page of each PDF
        self.sync(settings=exported)
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        everything = Settings(max_pdf_pages=0)  # --max-pdf-pages 0 on the first update
        plan, _, store = self.sync(settings=everything, export_chunking_key=exported.chunking_key)
        self.assertEqual(sorted(t.reason for t in plan.attachment_index), ["layout", "layout"])
        self.assertIn(3, {record.entry["page_index"] for record in store.chunks[(1, "PDFKEY01")]})
        plan, _, _ = self.sync(settings=everything)
        self.assertFalse(plan.has_changes)

    def test_passage_layout_change_survives_an_interrupted_first_update(self) -> None:
        exported = Settings(max_pdf_pages=1)
        self.sync(settings=exported)
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        everything = Settings(max_pdf_pages=0)
        # The first update reaches only the first paper (as if stopped there, or run with --item-id) ...
        plan, _, store = self.sync(settings=everything, export_chunking_key=exported.chunking_key, only={self.paper})
        self.assertEqual(store.skill["export_chunking_key"], exported.chunking_key)
        # ... and the next one, where the store's own settings already ask for all pages, still re-cuts the other.
        plan, _, store = self.sync(settings=everything, export_chunking_key=everything.chunking_key)
        self.assertEqual([(t.attachment.attachment_key, t.reason) for t in plan.attachment_index],
                         [("PDFKEY02", "layout")])
        plan, _, _ = self.sync(settings=everything, export_chunking_key=everything.chunking_key)
        self.assertFalse(plan.has_changes)

    def test_pdf_replaced_after_the_plugin_export_is_read_again(self) -> None:
        self.sync()
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        # After the export the first PDF is replaced by a one-page version whose text sits on page 1.
        path = self.z.pdf_path("PDFKEY01")
        write_pdf(path, [page_text("replacement", 30)])
        later = time.time() + 60
        os.utime(path, (later, later))
        embedder = FakeEmbedder()
        plan, result, store = self.sync(embedder)
        self.assertEqual([(t.attachment.attachment_key, t.reason) for t in plan.attachment_index],
                         [("PDFKEY01", "changed")])
        self.assertEqual(result.attachments_adopted, 1)  # the untouched PDF
        self.assertEqual({record.entry["page_index"] for record in store.chunks[(1, "PDFKEY01")]}, {0})
        self.assertTrue(all("replacement" in record.entry["text"] for record in store.chunks[(1, "PDFKEY01")]))
        self.assertEqual(store.skill["export_updated_at"], header["updated_at"])
        plan, _, _ = self.sync()
        self.assertFalse(plan.has_changes)

    def test_token_limit_of_an_adopted_export_is_found_again_on_later_updates(self) -> None:
        short = FakeEmbedder(max_seq_length=64)
        self.sync(short, settings=Settings(max_seq_length=64))
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")  # the plugin's export of a verified 64-token index
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        for _ in range(2):  # the first update adopts without embedding; the second must still know the limit
            store = VectorStore.load(self.out)
            limit = store_max_seq_length(store, DEFAULT_MODEL, short.revision)
            self.assertEqual(limit, 64)
            plan, _, _ = self.sync(short, settings=Settings(max_seq_length=limit))
        self.assertFalse(plan.has_changes)
        self.sync(short, settings=Settings(), expect_blocked=True)  # 512 would not match the vectors

    def test_vectors_without_a_profile_are_never_labelled_verified(self) -> None:
        self.sync()
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")
        header.pop("embedding_profile_id")  # the plugin's export of a "Legacy or imported" index
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        self.z.set_field(self.other, "title", "Changed")
        plan, _, _ = self.sync(expect_blocked=True)
        self.assertIn("no embedding profile", plan.blockers[0])
        # A metadata rebuild drops the unverified passages too, instead of relabelling them.
        plan, _, store = self.sync(parts=(METADATA,), rebuild=(METADATA,))
        self.assertEqual(set(plan.reset), set(PARTS))
        self.assertEqual(store.chunk_count, 0)
        self.assertEqual(store.header["embedding_profile_id"], FakeEmbedder().profile_id)


class SettingsTest(unittest.TestCase):
    def test_token_limit_is_inferred_from_a_plugin_profile_id(self) -> None:
        profile = embedding_profile_id(DEFAULT_MODEL, 256, "abc:def")
        self.assertEqual(infer_max_seq_length(DEFAULT_MODEL, "abc:def", profile), 256)
        self.assertIsNone(infer_max_seq_length(DEFAULT_MODEL, "other:files", profile))
        self.assertIsNone(infer_max_seq_length(DEFAULT_MODEL, "abc:def", None))

    def test_plugin_ranges(self) -> None:
        Settings().validate()
        for bad in (dict(chunk_size=100), dict(chunk_overlap=601), dict(max_pdf_pages=-1), dict(max_seq_length=32)):
            with self.subTest(**bad), self.assertRaises(ValueError):
                Settings(**bad).validate()


if __name__ == "__main__":
    unittest.main()
