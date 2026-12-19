"""The build and update flow of the scripts, run in-process with a stand-in model."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
from unittest import mock

from _zotero_fixture import FakeEmbedder
from test_sync import SyncTestCase

from zvlib import cli, commands
from zvlib.plugin_prefs import IGNORE_ENV
from zvlib.store import STORE_META_FILE, VectorStore
from zvlib.sync import METADATA, Settings


class FirstDownloadTest(SyncTestCase):
    """A plugin export made with a non-default token limit, updated where the model is not installed yet."""

    def setUp(self) -> None:
        super().setUp()
        self.sync(FakeEmbedder(max_seq_length=64), settings=Settings(max_seq_length=64))
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")  # the plugin's export of its verified 64-token index
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        self.passages = VectorStore.load(self.out).chunk_count
        environment = mock.patch.dict(os.environ, {IGNORE_ENV: "1"})
        environment.start()
        self.addCleanup(environment.stop)
        cli.plugin_preferences.cache_clear()
        self.addCleanup(cli.plugin_preferences.cache_clear)

    def run_sync(self, **options) -> int:
        args = argparse.Namespace(
            data_dir=str(self.z.root), db=None, storage_dir=None, linked_attachment_base=None, snapshot_db=None,
            output_dir=str(self.out), model=None, model_dir=None, max_seq_length=None, offline=False, mirror=None,
            chunk_size=None, chunk_overlap=None, max_pdf_pages=None,
            batch_size=None, metadata_batch_size=None, fulltext_batch_size=None)
        loads: list[int] = []

        def load_embedder(settings, _args, _paths):  # the model "downloads" when first loaded
            loads.append(settings.max_seq_length)
            return FakeEmbedder(max_seq_length=settings.max_seq_length)

        with mock.patch.object(commands, "installed_revision", return_value=None), \
                mock.patch.object(commands, "load_embedder", side_effect=load_embedder), \
                contextlib.redirect_stdout(io.StringIO()):
            code = commands.sync_main(args, apply_changes=True, **options)
        self.loads = loads
        return code

    def test_update_finds_the_token_limit_once_the_model_is_there(self) -> None:
        self.z.set_field(self.other, "title", "Changed")
        self.assertEqual(self.run_sync(), 0)
        self.assertEqual(self.loads[-1], 64)
        store = VectorStore.load(self.out)
        self.assertEqual(store.skill["max_seq_length"], 64)
        self.assertEqual(store.chunk_count, self.passages)

    def test_metadata_build_keeps_the_passages(self) -> None:
        self.assertEqual(self.run_sync(parts=(METADATA,), rebuild=(METADATA,)), 0)
        self.assertEqual(VectorStore.load(self.out).chunk_count, self.passages)
