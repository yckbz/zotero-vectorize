"""Shared setup for the skill's tests: makes ``zvlib`` importable and loads the plugin parity fixture."""

from __future__ import annotations

import json
import sys
from functools import lru_cache
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent / "zotero-vectorize" / "scripts"
FIXTURES_DIR = TESTS_DIR / "fixtures"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))


@lru_cache(maxsize=1)
def plugin_parity() -> dict:
    """Outputs of the plugin's TypeScript, recorded by fixtures/generate_plugin_parity.mjs."""
    return json.loads((FIXTURES_DIR / "plugin_parity.json").read_text(encoding="utf-8"))
