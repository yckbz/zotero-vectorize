"""JavaScript string semantics that the plugin's text processing depends on.

Python's ``str.strip`` and ``\\s`` treat a slightly different set of characters as whitespace than JavaScript, and
``re.split`` handles empty matches differently from ``String.prototype.split``. The ports use these helpers so
they cut text exactly where the plugin does. Lengths and indexes count code points, which equal JavaScript's
UTF-16 units for all text outside the astral planes; code that measures or cuts text works on a "UTF-16 view"
(see ``to_utf16_view``) so it also agrees on astral characters such as math italic letters.
"""

from __future__ import annotations

import struct

import regex

# ECMAScript WhiteSpace and LineTerminator code points, the set matched by \s and removed by trim().
JS_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)
WS = "[" + regex.escape(JS_WHITESPACE) + "]"
NOT_WS = "[^" + regex.escape(JS_WHITESPACE) + "]"
# JavaScript's \b and \d are ASCII-only even with the u flag, unlike Python's.
JS_WORD_BOUNDARY = r"(?:(?<=[A-Za-z0-9_])(?![A-Za-z0-9_])|(?<![A-Za-z0-9_])(?=[A-Za-z0-9_]))"


def js_trim(text: str) -> str:
    return text.strip(JS_WHITESPACE)


def js_trim_start(text: str) -> str:
    return text.lstrip(JS_WHITESPACE)


def js_is_space(ch: str) -> bool:
    return ch in JS_WHITESPACE


def last_index_of(text: str, search: str, position: int | None = None) -> int:
    """``String.prototype.lastIndexOf``: the last match starting at or before ``position``."""
    if position is None:
        return text.rfind(search)
    position = max(0, min(position, len(text)))
    return text.rfind(search, 0, position + len(search))


def js_split(pattern: "regex.Pattern[str]", text: str) -> list[str | None]:
    """``String.prototype.split`` with a regular expression, captures included.

    Unlike ``re.split`` it never splits on an empty match at the end of the string or right where the previous
    separator ended. Groups that did not take part in a match come back as ``None`` (JavaScript's undefined).
    """
    size = len(text)
    if size == 0:
        return [] if pattern.match(text) else [text]
    out: list[str | None] = []
    p = 0
    q = 0
    while q < size:
        match = pattern.match(text, q)
        if match is None:
            q += 1
            continue
        end = min(match.end(), size)
        if end == p:
            q += 1
            continue
        out.append(text[p:q])
        out.extend(match.groups())
        p = end
        q = p
    out.append(text[p:])
    return out


def utf16_key(text: str) -> bytes:
    """Sort key giving JavaScript's default ``Array.prototype.sort`` order (UTF-16 code units)."""
    return text.encode("utf-16-be", "surrogatepass")


_ASTRAL = regex.compile("[\\U00010000-\\U0010ffff]")
_SURROGATE = regex.compile("[\\ud800-\\udfff]")


def utf16_len(text: str) -> int:
    """``String.prototype.length``."""
    return len(text) + len(_ASTRAL.findall(text))


def to_utf16_view(text: str) -> str:
    """The text with every astral character split into its two surrogate code points.

    Lengths, indexes and slices of the view equal JavaScript's. Patterns the plugin runs without the ``u`` flag
    match the view as they match a JavaScript string.
    """
    if not _ASTRAL.search(text):
        return text
    data = text.encode("utf-16-le", "surrogatepass")
    return "".join(map(chr, struct.unpack(f"<{len(data) // 2}H", data)))


def from_utf16_view(view: str) -> str:
    """Join surrogate pairs of a view back into characters. An unpaired surrogate stays as it is."""
    if not _SURROGATE.search(view):
        return view
    return view.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


def drop_lone_surrogates(text: str) -> str:
    """Remove unpaired surrogates, which cannot be written as UTF-8."""
    return _SURROGATE.sub("", from_utf16_view(text))
