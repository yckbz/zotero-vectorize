"""The plugin's settings: read from Zotero's prefs.js as the plugin reads them, and followed by new stores only."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _zotero_fixture import home_env, write_zotero_prefs
from test_sync import SyncTestCase

from zvlib.embedding import DEFAULT_MODEL, ModelNotAvailable, resolve_model
from zvlib.plugin_prefs import IGNORE_ENV, PREF_BRANCH, parse_plugin_preferences, read_plugin_preferences
from zvlib.store import STORE_META_FILE, VectorStore
from zvlib.sync import Settings, plugin_settings_notes, resolve_settings

OTHER_MODEL = "Xenova/multilingual-e5-small"


def prefs(**values: object) -> dict[str, object]:
    return {PREF_BRANCH + key: value for key, value in values.items()}


class ParseTest(unittest.TestCase):
    def test_nothing_set_means_the_plugin_defaults(self) -> None:
        parsed = parse_plugin_preferences({"extensions.zotero.dataDir": "/somewhere"})
        self.assertFalse(parsed.found)
        self.assertEqual(parsed.index_settings(), {})
        self.assertEqual(parsed.local_model_id, DEFAULT_MODEL)
        self.assertIsNone(parsed.semantic_weight)
        self.assertFalse(parsed.normalize_notation or parsed.skip_reference_passages)

    def test_numbers_are_rounded_and_clamped_like_read_number_pref(self) -> None:
        parsed = parse_plugin_preferences(prefs(chunkSize="800", chunkOverlap=999, maxPdfPages=True,
                                                localMaxSeqLength=255.5))
        self.assertTrue(parsed.found)
        self.assertEqual((parsed.chunk_size, parsed.chunk_overlap, parsed.max_pdf_pages, parsed.max_seq_length),
                         (800, 600, None, 256))
        self.assertEqual(parse_plugin_preferences(prefs(chunkSize=10, localMaxSeqLength="x")).chunk_size, 180)
        self.assertIsNone(parse_plugin_preferences(prefs(localMaxSeqLength="x")).max_seq_length)
        self.assertIsNone(parse_plugin_preferences(prefs(chunkSize="")).chunk_size)

    def test_search_settings(self) -> None:
        parsed = parse_plugin_preferences(prefs(hybridSemanticWeight="0.6", normalizeNotation=True,
                                                skipReferencePassages=True))
        self.assertEqual(parsed.semantic_weight, 0.6)
        self.assertTrue(parsed.normalize_notation and parsed.skip_reference_passages)
        self.assertEqual(parse_plugin_preferences(prefs(hybridSemanticWeight=3)).semantic_weight, 1.0)
        self.assertIsNone(parse_plugin_preferences(prefs(hybridSemanticWeight="")).semantic_weight)

    def test_engine_mirror_and_model(self) -> None:
        parsed = parse_plugin_preferences(prefs(engine="openai", localModelId=OTHER_MODEL, localMaxSeqLength=256,
                                                chunkOverlap=256, localMirror="hf-mirror", openaiApiKey="secret"))
        self.assertFalse(parsed.local_model)
        # The skill runs local models only, so a remote engine's model settings do not apply to its stores.
        self.assertEqual(parsed.index_settings(), {"chunk_overlap": 256})
        self.assertEqual(parsed.mirror, "hf-mirror")
        self.assertNotIn("secret", json.dumps(parsed.to_json()))
        self.assertEqual(parse_plugin_preferences(prefs(engine="other")).engine, "local-onnx")
        self.assertEqual(parse_plugin_preferences(prefs(localMirror="elsewhere")).mirror, "huggingface")
        local = parse_plugin_preferences(prefs(localModelId=OTHER_MODEL, localMaxSeqLength=256))
        self.assertEqual(local.index_settings(), {"model_id": OTHER_MODEL, "max_seq_length": 256})

    def test_model_folder_applies_to_the_plugin_model_only(self) -> None:
        parsed = parse_plugin_preferences(prefs(localModelDir=" /models/minilm "))
        self.assertEqual(parsed.model_dir_for(DEFAULT_MODEL), Path("/models/minilm"))
        self.assertIsNone(parsed.model_dir_for(OTHER_MODEL))


class ReadTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_reads_the_zotero_profile(self) -> None:
        write_zotero_prefs(self.home, prefs(chunkOverlap=256) | {"extensions.zotero.useDataDir": False})
        with mock.patch.dict(os.environ, home_env(self.home)):
            os.environ.pop(IGNORE_ENV, None)
            self.assertEqual(read_plugin_preferences().chunk_overlap, 256)
            os.environ[IGNORE_ENV] = "1"
            self.assertFalse(read_plugin_preferences().found)

    def test_no_profile(self) -> None:
        with mock.patch.dict(os.environ, home_env(self.home)):
            self.assertFalse(read_plugin_preferences().found)

    def test_model_is_found_in_the_folder_set_in_the_plugin(self) -> None:
        folder = self.home / "my-model"
        (folder / "onnx").mkdir(parents=True)
        (folder / "tokenizer.json").write_text("{}")
        (folder / "onnx" / "model_quantized.onnx").write_bytes(b"")
        with mock.patch.dict(os.environ, {"ZOTERO_VECTORIZE_MODEL_CACHE": str(self.home / "cache")}):
            os.environ.pop("ZOTERO_VECTORIZE_MODEL_DIR", None)
            resolved = resolve_model(DEFAULT_MODEL, zotero_data_dir=self.home / "Zotero", plugin_custom_dir=folder,
                                     allow_download=False)
        self.assertEqual((resolved.source, resolved.files.directory), ("zotero-plugin", folder))

    def test_explicit_model_folder_is_never_downloaded_into(self) -> None:
        empty = self.home / "empty"
        empty.mkdir()
        with mock.patch("zvlib.embedding.download_model", side_effect=AssertionError("downloaded")) as download, \
                mock.patch.dict(os.environ, {"ZOTERO_VECTORIZE_MODEL_DIR": str(empty)}):
            os.environ.pop("ZOTERO_VECTORIZE_OFFLINE", None)
            os.environ.pop("HF_HUB_OFFLINE", None)
            for explicit in ({"model_dir": empty}, {}):  # the flag, then the environment variable
                with self.subTest(**{key: str(value) for key, value in explicit.items()}), \
                        self.assertRaisesRegex(ModelNotAvailable, "has no usable model files"):
                    resolve_model(DEFAULT_MODEL, allow_download=True, **explicit)
            with self.assertRaisesRegex(AssertionError, "downloaded"):  # download_model.py may
                resolve_model(DEFAULT_MODEL, model_dir=empty, allow_download=True, download_to_model_dir=True)
        download.assert_called_once()


class FollowTest(SyncTestCase):
    plugin = parse_plugin_preferences(prefs(chunkOverlap=256, maxPdfPages=0, localMaxSeqLength=256))

    def test_new_store_follows_the_plugin(self) -> None:
        settings = resolve_settings(None, {}, self.plugin)
        self.assertEqual((settings.chunk_overlap, settings.max_pdf_pages, settings.max_seq_length), (256, 0, 256))
        self.assertEqual(settings.chunk_size, Settings().chunk_size)
        notes = plugin_settings_notes(None, settings, self.plugin, {})
        self.assertEqual(notes, ["Following the Zotero plugin's settings: max_seq_length 256, chunk_overlap 256, "
                                 "max_pdf_pages 0."])

    def test_building_metadata_first_keeps_the_plugin_passage_settings(self) -> None:
        # The order SKILL.md gives: build_metadata_vectors.py, then build_fulltext_vectors.py.
        self.sync(parts=("metadata",), rebuild=("metadata",), settings=resolve_settings(None, {}, self.plugin))
        settings = resolve_settings(VectorStore.load(self.out), {}, self.plugin)
        self.assertEqual((settings.chunk_overlap, settings.max_pdf_pages), (256, 0))
        # A store that recorded no passage settings yet takes the plugin's.
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header["skill"].pop("chunking")
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        settings = resolve_settings(VectorStore.load(self.out), {}, self.plugin)
        self.assertEqual((settings.chunk_overlap, settings.max_pdf_pages), (256, 0))

    def test_flags_come_first(self) -> None:
        overrides = {"chunk_overlap": 64, "max_seq_length": None}
        settings = resolve_settings(None, overrides, self.plugin)
        self.assertEqual((settings.chunk_overlap, settings.max_seq_length), (64, 256))
        self.assertNotIn("chunk_overlap", " ".join(plugin_settings_notes(None, settings, self.plugin, overrides)))

    def test_built_store_keeps_its_settings_and_says_how_to_follow(self) -> None:
        self.sync()
        store = VectorStore.load(self.out)
        settings = resolve_settings(store, {}, self.plugin)
        self.assertEqual(settings, Settings())
        [note] = plugin_settings_notes(store, settings, self.plugin, {})
        self.assertIn("max_seq_length 256 (this store: 512)", note)
        self.assertIn("build_fulltext_vectors.py --max-seq-length 256 --chunk-overlap 256 --max-pdf-pages 0", note)
        chunking_only = parse_plugin_preferences(prefs(chunkOverlap=256))
        [note] = plugin_settings_notes(store, settings, chunking_only, {})
        self.assertIn("pass --chunk-overlap 256 to the next update", note)
        self.assertEqual(plugin_settings_notes(store, settings, chunking_only, {}, ("metadata",)), [])
        self.assertEqual(plugin_settings_notes(store, settings, parse_plugin_preferences({}), {}), [])

    def test_plugin_export_keeps_its_model_and_takes_the_plugin_layout(self) -> None:
        self.sync()
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")
        header["model"] = OTHER_MODEL
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        settings = resolve_settings(VectorStore.load(self.out), {}, self.plugin)
        self.assertEqual((settings.model_id, settings.chunk_overlap), (OTHER_MODEL, 256))

    def test_remote_engine_keeps_the_local_default_model(self) -> None:
        remote = parse_plugin_preferences(prefs(engine="ollama", localMaxSeqLength=128, chunkOverlap=256))
        settings = resolve_settings(None, {}, remote)
        self.assertEqual((settings.model_id, settings.max_seq_length, settings.chunk_overlap),
                         (DEFAULT_MODEL, Settings().max_seq_length, 256))
        notes = plugin_settings_notes(None, settings, remote, {})
        self.assertIn("embeds with ollama", notes[-1])


if __name__ == "__main__":
    unittest.main()
