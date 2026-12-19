"""Hashes and model fingerprints, ported from the plugin's ``src/core/hash.ts``.

The plugin compares ``metadata_hash`` when it imports an index and skips items whose hash differs from the one
it computes, so these must produce exactly the same strings.
"""

from __future__ import annotations

from .jsutil import js_trim, utf16_key

_FNV_OFFSET = 0xCBF29CE484222325
_FNV_PRIME = 0x100000001B3
_MASK64 = 0xFFFFFFFFFFFFFFFF


def fnv1a64(text: str) -> str:
    """64-bit FNV-1a over UTF-16 code units, low byte first and the high byte only when it is non-zero."""
    h = _FNV_OFFSET
    data = text.encode("utf-16-le", "surrogatepass")
    for i in range(0, len(data), 2):
        code = data[i] | (data[i + 1] << 8)
        h = ((h ^ (code & 0xFF)) * _FNV_PRIME) & _MASK64
        if code > 0xFF:
            h = ((h ^ ((code >> 8) & 0xFF)) * _FNV_PRIME) & _MASK64
    return f"{h:016x}"


def build_model_fingerprint(engine: str, model: str, dim: int = 0) -> str:
    clean_engine = js_trim(str(engine or "local-onnx"))
    clean_model = js_trim(str(model or "default"))
    return f"{clean_engine}:{clean_model}:{dim}" if dim > 0 else f"{clean_engine}:{clean_model}"


def hash_metadata_fields(
    *,
    title: str,
    creators: str,
    year: str,
    publication_title: str,
    doi: str,
    tags: list[str],
    abstract_note: str,
) -> str:
    normalized = "\u001e".join([
        js_trim(title),
        js_trim(creators),
        js_trim(year),
        js_trim(publication_title),
        js_trim(doi),
        "\u001f".join(sorted(tags, key=utf16_key)),
        js_trim(abstract_note),
    ])
    return fnv1a64(normalized)
