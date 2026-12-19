"""The Zotero Vectorize plugin's own settings, read from Zotero's ``prefs.js``, so the skill follows them.

``prefs.js`` holds only the preferences the user changed; anything absent keeps the plugin's default. Values are
parsed as the plugin's ``readPluginConfig`` parses them (``src/zotero/config.ts``). Only the settings below are
read: other preferences, such as API keys, are never looked at.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from pathlib import Path

from .embedding import DEFAULT_MODEL, ENGINE
from .zotero_db import read_zotero_prefs

PREF_BRANCH = "extensions.zotero-vectorize."
IGNORE_ENV = "ZOTERO_VECTORIZE_IGNORE_PLUGIN_SETTINGS"
ENGINES = ("local-onnx", "ollama", "openai")


@dataclass(frozen=True)
class PluginPreferences:
    """The plugin's settings. None (or False) where the user kept the plugin's default."""

    found: bool = False  # whether Zotero's preferences hold any of the plugin's settings
    engine: str = ENGINE
    model_id: str | None = None
    model_dir: Path | None = None
    mirror: str | None = None
    max_seq_length: int | None = None
    chunk_size: int | None = None
    chunk_overlap: int | None = None
    max_pdf_pages: int | None = None
    semantic_weight: float | None = None
    normalize_notation: bool = False
    skip_reference_passages: bool = False

    @property
    def local_model(self) -> bool:
        """Whether the plugin embeds with a local ONNX model, the only engine the skill runs."""
        return self.engine == ENGINE

    @property
    def local_model_id(self) -> str:
        """The plugin's local model (its default unless the user picked another)."""
        return self.model_id or DEFAULT_MODEL

    def model_dir_for(self, model_id: str) -> Path | None:
        """The folder the user set in the plugin for its local model, when that model is ``model_id``."""
        return self.model_dir if self.model_dir is not None and self.local_model_id == model_id else None

    def index_settings(self) -> dict:
        """Index settings the user changed in the plugin, as ``Settings`` fields. The model and its token limit
        apply only while the plugin uses a local model."""
        values = {
            "model_id": self.model_id if self.local_model else None,
            "max_seq_length": self.max_seq_length if self.local_model else None,
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
            "max_pdf_pages": self.max_pdf_pages,
        }
        return {key: value for key, value in values.items() if value is not None}

    def to_json(self) -> dict:
        return {
            "found": self.found,
            "engine": self.engine,
            "model": self.local_model_id,
            "model_dir": str(self.model_dir) if self.model_dir else None,
            "mirror": self.mirror,
            "max_seq_length": self.max_seq_length,
            "chunk_size": self.chunk_size,
            "chunk_overlap": self.chunk_overlap,
            "max_pdf_pages": self.max_pdf_pages,
            "semantic_weight": self.semantic_weight,
            "normalize_notation": self.normalize_notation,
            "skip_reference_passages": self.skip_reference_passages,
        }


def _finite(raw: object) -> float | None:
    # Number(raw) in the plugin: unset, empty or boolean values mean the default, as do non-numbers.
    if raw is None or raw == "" or isinstance(raw, bool):
        return None
    try:
        number = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _number(prefs: dict, key: str, low: int, high: int) -> int | None:
    # readNumberPref: rounded (Math.round) and clamped to the preference's range.
    number = _finite(prefs.get(PREF_BRANCH + key))
    if number is None:
        return None
    return max(low, min(high, int(math.floor(number + 0.5))))


def _text(prefs: dict, key: str) -> str | None:
    raw = prefs.get(PREF_BRANCH + key)
    return raw.strip() if isinstance(raw, str) and raw.strip() else None


def parse_plugin_preferences(prefs: dict) -> PluginPreferences:
    # The plugin compares these two exactly; anything else means its default.
    engine = prefs.get(PREF_BRANCH + "engine")
    mirror = prefs.get(PREF_BRANCH + "localMirror")
    weight = _finite(prefs.get(PREF_BRANCH + "hybridSemanticWeight"))
    model_dir = _text(prefs, "localModelDir")
    return PluginPreferences(
        found=any(isinstance(key, str) and key.startswith(PREF_BRANCH) for key in prefs),
        engine=engine if engine in ENGINES else ENGINE,
        model_id=_text(prefs, "localModelId"),
        model_dir=Path(model_dir).expanduser() if model_dir else None,
        mirror=("hf-mirror" if mirror == "hf-mirror" else "huggingface") if mirror else None,
        max_seq_length=_number(prefs, "localMaxSeqLength", 64, 512),
        chunk_size=_number(prefs, "chunkSize", 180, 2000),
        chunk_overlap=_number(prefs, "chunkOverlap", 0, 600),
        max_pdf_pages=_number(prefs, "maxPdfPages", 0, 1000),
        semantic_weight=None if weight is None else max(0.0, min(1.0, weight)),
        normalize_notation=bool(prefs.get(PREF_BRANCH + "normalizeNotation")),
        skip_reference_passages=bool(prefs.get(PREF_BRANCH + "skipReferencePassages")),
    )


def read_plugin_preferences() -> PluginPreferences:
    """The plugin's settings from the most recently used Zotero profile; its defaults when there is none, or when
    ``ZOTERO_VECTORIZE_IGNORE_PLUGIN_SETTINGS`` is set."""
    if os.environ.get(IGNORE_ENV, "").strip().lower() in ("1", "true", "yes", "on"):
        return PluginPreferences()
    return parse_plugin_preferences(read_zotero_prefs())
