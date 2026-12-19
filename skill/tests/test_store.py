"""Reading and writing the plugin's three-file JSON store."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

import _support  # noqa: F401 - makes zvlib importable

from zvlib.store import (
    FULLTEXT_FILE,
    METADATA_FILE,
    STORE_META_FILE,
    ChunkRecord,
    LegacyStoreError,
    MetadataRecord,
    StoreError,
    VectorStore,
)


def vector(*values: float) -> np.ndarray:
    return np.asarray(values, dtype=np.float32)


class StoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def make_store(self) -> VectorStore:
        store = VectorStore(directory=self.dir)
        store.set_model(engine="local-onnx", model="m", fingerprint="local-onnx:m:2", profile_id="model-x", dimension=2)
        store.items[(1, "AAAAAAAA")] = MetadataRecord(
            {"item_key": "AAAAAAAA", "item_id": 1, "library_id": 1, "title": "Té", "updated_at": "now"},
            vector(0.123456789, -1.0))
        store.chunks[(1, "PDF00001")] = [ChunkRecord({
            "library_id": 1, "chunk_id": "2:PDF00001#0", "item_key": "AAAAAAAA", "attachment_key": "PDF00001",
            "chunk_index": 0, "page_index": 2, "page": 3, "text": "Passage", "snippet": "Passage"}, vector(1, 0))]
        return store

    def test_round_trip_keeps_vectors_as_written(self) -> None:
        self.make_store().save()
        loaded = VectorStore.load(self.dir)
        self.assertEqual(loaded.header["item_count"], 1)
        self.assertEqual(loaded.header["chunk_count"], 1)
        np.testing.assert_allclose(loaded.items[(1, "AAAAAAAA")].vector, [0.123457, -1.0], rtol=0, atol=1e-7)
        self.assertEqual(loaded.chunks[(1, "PDF00001")][0].entry["page"], 3)
        entry = json.loads((self.dir / METADATA_FILE).read_text(encoding="utf-8"))[0]
        self.assertEqual(list(entry)[-2:], ["embedding", "updated_at"])
        self.assertEqual(entry["title"], "Té")

    def test_reads_indented_plugin_exports(self) -> None:
        self.make_store().save()
        for name in (METADATA_FILE, FULLTEXT_FILE):
            data = json.loads((self.dir / name).read_text(encoding="utf-8"))
            (self.dir / name).write_text(json.dumps(data, indent=2), encoding="utf-8")
        loaded = VectorStore.load(self.dir)
        self.assertEqual(len(loaded.items), 1)
        self.assertEqual(loaded.chunk_count, 1)

    def test_damaged_file_is_an_error_not_an_empty_store(self) -> None:
        store = self.make_store()
        store.items[(1, "BBBBBBBB")] = MetadataRecord({"item_key": "BBBBBBBB", "library_id": 1}, vector(0, 1))
        store.save()
        path = self.dir / METADATA_FILE
        lines = path.read_text(encoding="utf-8").splitlines()
        lines[2] = lines[2][:20]
        path.write_text("\n".join(lines), encoding="utf-8")
        with self.assertRaises(StoreError):
            VectorStore.load(self.dir)

    def test_entries_without_usable_vectors_are_counted(self) -> None:
        self.make_store().save()
        path = self.dir / METADATA_FILE
        data = json.loads(path.read_text(encoding="utf-8"))
        data.append({"item_key": "CCCCCCCC", "library_id": 1, "embedding": [1.0, 2.0, 3.0]})  # wrong dimension
        path.write_text(json.dumps(data), encoding="utf-8")
        loaded = VectorStore.load(self.dir)
        self.assertEqual(loaded.skipped_entries, 1)

    def test_skill_1x_files_are_recognized(self) -> None:
        (self.dir / METADATA_FILE).write_text(json.dumps([{"item_key": "A", "vector": [1]}]), encoding="utf-8")
        with self.assertRaises(LegacyStoreError):
            VectorStore.load(self.dir)

    def test_missing_store_is_empty(self) -> None:
        store = VectorStore.load(self.dir / "nothing")
        self.assertTrue(store.is_empty())
        self.assertFalse(VectorStore.exists(self.dir / "nothing"))

    def test_header_is_written_last(self) -> None:
        self.make_store().save()
        header = json.loads((self.dir / STORE_META_FILE).read_text(encoding="utf-8"))
        self.assertEqual(header["source"], "zotero-vectorize")
        self.assertEqual(header["schema_version"], "1.0")
        self.assertEqual(header["skill"]["format"], 2)


if __name__ == "__main__":
    unittest.main()
