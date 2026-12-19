"""The command-line scripts, run as an agent runs them, on a synthetic library (no model needed)."""

from __future__ import annotations

import json
import os
import subprocess
import sys

from _support import SCRIPTS_DIR
from _zotero_fixture import home_env, write_zotero_prefs
from test_sync import SyncTestCase

from zvlib.cli import store_lock
from zvlib.store import METADATA_FILE, STORE_META_FILE


class ScriptsTest(SyncTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.sync()
        self.env = {key: value for key, value in os.environ.items()
                    if not key.startswith(("ZOTERO_", "HF_"))}
        # No model anywhere: scripts that would need one must say so instead of downloading it.
        self.env["ZOTERO_VECTORIZE_MODEL_CACHE"] = str(self.root / "model-cache")
        self.env["ZOTERO_VECTORIZE_OFFLINE"] = "1"
        # A home folder of the test's own, so the real Zotero profile's plugin settings are never read.
        self.home = self.root / "home"
        self.env.update(home_env(self.home))

    def run_script(self, name: str, *args: str, expect: int = 0) -> subprocess.CompletedProcess:
        process = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / name), *args],
            capture_output=True, text=True, env=self.env, cwd=self.root, timeout=120,
        )
        self.assertEqual(process.returncode, expect, process.stderr)
        return process

    def zotero_args(self) -> list[str]:
        return ["--data-dir", str(self.z.root), "--output-dir", str(self.out)]

    def test_check_reports_without_changing_the_store(self) -> None:
        before = (self.out / METADATA_FILE).read_bytes()
        self.z.set_field(self.other, "title", "Changed")
        report = json.loads(self.run_script("check_incremental_updates.py", *self.zotero_args()).stdout)
        self.assertEqual(report["plan"]["metadata"]["to_embed"], 1)
        self.assertFalse(report["plan"]["up_to_date"])
        self.assertEqual((self.out / METADATA_FILE).read_bytes(), before)
        snapshots = sorted((self.out / "snapshots").glob("*"))
        self.run_script("check_incremental_updates.py", *self.zotero_args())
        self.assertEqual(sorted((self.out / "snapshots").glob("*")), snapshots)  # checks take no snapshot here
        fresh = self.root / "not-built-yet"
        self.run_script("check_incremental_updates.py", "--data-dir", str(self.z.root), "--output-dir", str(fresh))
        self.assertFalse(fresh.exists())

    def test_update_without_model_fails_fast_with_guidance(self) -> None:
        self.z.set_field(self.other, "title", "Changed")
        process = self.run_script("apply_incremental_updates.py", *self.zotero_args(), expect=1)
        self.assertIn("download_model.py", process.stderr)

    def test_update_with_nothing_to_embed_needs_no_model(self) -> None:
        self.z.set_field(self.other, "url", "https://example.org")
        report = json.loads(self.run_script("apply_incremental_updates.py", *self.zotero_args()).stdout)
        self.assertEqual(report["result"]["metadata"]["refreshed"], 1)

    def test_only_one_writer_at_a_time(self) -> None:
        self.z.set_field(self.other, "url", "https://example.org")
        with store_lock(self.out):
            process = self.run_script("apply_incremental_updates.py", *self.zotero_args(), expect=1)
            self.assertIn("Another build or update is running", process.stderr)
            self.run_script("check_incremental_updates.py", *self.zotero_args())  # reading is not blocked
        self.run_script("apply_incremental_updates.py", *self.zotero_args())

    def test_new_stores_follow_the_plugin_settings(self) -> None:
        write_zotero_prefs(self.home, {"extensions.zotero-vectorize.chunkOverlap": 256,
                                       "extensions.zotero-vectorize.localMirror": "hf-mirror"})
        detected = json.loads(self.run_script("detect_zotero_paths.py", *self.zotero_args()).stdout)
        self.assertEqual(detected["plugin_settings"]["chunk_overlap"], 256)
        self.assertTrue(detected["plugin_settings"]["found"])

        fresh = ["--data-dir", str(self.z.root), "--output-dir", str(self.root / "fresh")]
        report = json.loads(self.run_script("check_incremental_updates.py", *fresh).stdout)
        self.assertEqual(report["plan"]["settings"]["chunking"]["chunk_overlap"], 256)
        self.assertIn("Following the Zotero plugin's settings: chunk_overlap 256.", report["plan"]["notes"])

        # The store built in setUp keeps its own layout, and says how to follow the plugin.
        report = json.loads(self.run_script("check_incremental_updates.py", *self.zotero_args()).stdout)
        self.assertEqual(report["plan"]["settings"]["chunking"]["chunk_overlap"], 128)
        self.assertTrue(report["plan"]["up_to_date"])
        self.assertIn("pass --chunk-overlap 256", " ".join(report["plan"]["notes"]))

        self.env["ZOTERO_VECTORIZE_IGNORE_PLUGIN_SETTINGS"] = "1"
        report = json.loads(self.run_script("check_incremental_updates.py", *fresh).stdout)
        self.assertEqual(report["plan"]["settings"]["chunking"]["chunk_overlap"], 128)

    def test_detect_reports_missing_packages_without_them(self) -> None:
        blocked = self.root / "blocked"
        blocked.mkdir()
        (blocked / "numpy.py").write_text("raise ImportError('numpy is not installed (test)')\n")
        self.env["PYTHONPATH"] = str(blocked)
        report = json.loads(self.run_script("detect_zotero_paths.py").stdout)
        self.assertIn("numpy", report["missing_packages"])
        self.assertIn("pip install -r requirements.txt", report["notes"][0])

    def test_first_update_of_a_plugin_export_applies_passage_flags(self) -> None:
        header = json.loads((self.out / STORE_META_FILE).read_text())
        header.pop("skill")
        (self.out / STORE_META_FILE).write_text(json.dumps(header))
        plain = json.loads(self.run_script("check_incremental_updates.py", *self.zotero_args()).stdout)["plan"]
        self.assertEqual(plain["fulltext"]["to_index"], 0)
        flagged = json.loads(self.run_script("check_incremental_updates.py", *self.zotero_args(),
                                             "--max-pdf-pages", "0").stdout)["plan"]
        self.assertEqual(flagged["fulltext"]["to_index_by_reason"], {"layout": 2})

    def test_model_list(self) -> None:
        models = json.loads(self.run_script("download_model.py", "--list").stdout)["models"]
        default = [model for model in models if model["default"]]
        self.assertEqual([model["id"] for model in default], ["Xenova/paraphrase-multilingual-MiniLM-L12-v2"])
        self.assertEqual(default[0]["dimensions"], 384)

    def test_model_change_is_blocked(self) -> None:
        process = self.run_script("check_incremental_updates.py", *self.zotero_args(),
                                  "--model", "Xenova/all-MiniLM-L6-v2", expect=2)
        self.assertTrue(json.loads(process.stdout)["plan"]["blockers"])

    def test_verify(self) -> None:
        report = json.loads(self.run_script("verify_vector_store.py", "--output-dir", str(self.out)).stdout)
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(report["counts"]["metadata_items"], 2)
        header_path = self.out / "vector_store_metadata.json"
        header = json.loads(header_path.read_text())
        header["chunk_count"] += 1
        header_path.write_text(json.dumps(header))
        report = json.loads(self.run_script("verify_vector_store.py", "--output-dir", str(self.out), expect=1).stdout)
        self.assertFalse(report["ok"])

    def test_search_falls_back_to_keywords_without_the_model(self) -> None:
        result = json.loads(self.run_script("search_papers.py", "graphene", "membranes", *self.zotero_args()).stdout)
        self.assertEqual(result["papers"][0]["item_key"], "PAPER002")
        self.assertFalse(result["search"]["semantic_used"])
        self.assertIn("keyword matching", result["search"]["warnings"][0])
        result = json.loads(self.run_script("search_papers.py", "fourth", "--match", "keyword",
                                            "--output-dir", str(self.out)).stdout)
        self.assertEqual(result["papers"][0]["passages"][0]["page"], 4)
        self.assertNotIn("warnings", result["search"])

    def test_related_and_fulltext(self) -> None:
        related = json.loads(self.run_script("find_related_papers.py", "PAPER001", "--output-dir", str(self.out)).stdout)
        self.assertIn("papers", related)
        text = self.run_script("get_fulltext.py", "PAPER001", "--data-dir", str(self.z.root),
                               "--max-pages", "2").stdout
        self.assertIn("pages: 1-2 of 4", text)
        self.assertIn("next_start_page: 3", text)
        process = self.run_script("get_fulltext.py", "NOTHERE1", "--data-dir", str(self.z.root), expect=1)
        self.assertIn("No paper", process.stderr)

    def test_snapshot_backup_and_detect(self) -> None:
        snap = json.loads(self.run_script("snapshot_zotero_db.py", *self.zotero_args()).stdout)
        self.assertTrue(snap["snapshot_exists"])
        backup = json.loads(self.run_script("backup_with_retention.py", "--output-dir", str(self.out),
                                            "--keep", "1").stdout)
        self.assertIn(f"{METADATA_FILE}.bak.1", backup["created_backups"])
        self.assertFalse((self.out / f"{METADATA_FILE}.bak.2").exists())
        detected = json.loads(self.run_script("detect_zotero_paths.py", *self.zotero_args()).stdout)
        self.assertTrue(detected["exists"]["db_path"])
        self.assertEqual(detected["vector_store_format"], "zotero-vectorize JSON")
        self.assertFalse(detected["model"]["installed"])

    def test_skill_1x_store_is_reported(self) -> None:
        (self.out / METADATA_FILE).write_text(json.dumps([{"item_key": "PAPER001", "vector": [0.1]}]))
        process = self.run_script("search_papers.py", "water", "--output-dir", str(self.out), expect=1)
        self.assertIn("1.x", process.stderr)
        report = json.loads(self.run_script("check_incremental_updates.py", *self.zotero_args(), expect=2).stdout)
        self.assertIn("1.x", report["plan"]["blockers"][0])
