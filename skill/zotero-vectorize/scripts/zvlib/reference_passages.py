"""Recognize passages that belong to a paper's reference list.

Port of the plugin's ``src/core/reference-passages.ts``; see that file for how the thresholds were chosen. A
search for a paper's title can then leave out the papers that merely cite it.
"""

from __future__ import annotations

import regex

from .jsutil import JS_WORD_BOUNDARY, NOT_WS, WS, from_utf16_view, to_utf16_view, utf16_len

_B = JS_WORD_BOUNDARY
_AUTHOR = regex.compile(
    rf"(?:{_B}\p{{Lu}}[\p{{Ll}}\p{{M}}'-]+,? (?:\p{{Lu}}\.[ -]?){{1,3}}[,;]"
    rf"|{_B}(?:\p{{Lu}}\.[ -]?){{1,3}} ?\p{{Lu}}[\p{{Ll}}\p{{M}}'-]+[,;]"
    rf"|{_B}\p{{Lu}}[\p{{Ll}}'-]+ \p{{Lu}}{{1,3}},)"
)
_ET_AL = regex.compile(rf"{_B}et al\.?")
_PUBLICATION_TAIL = regex.compile(
    rf"{_B}(?:18|19|20)[0-9]{{2}}[a-z]?[,;] ?[0-9]{{1,4}}(?: ?\([0-9]+\))?[,:] ?[0-9]{{1,7}}"
    rf"|{_B}[0-9]{{1,4}} \((?:18|19|20)[0-9]{{2}}\)[ ,]+[0-9]{{1,7}}"
    rf"|{_B}[0-9]{{1,4}}, [0-9]{{1,7}}[–−-][0-9]{{1,7}} \((?:18|19|20)[0-9]{{2}}\)"
)
# "54, 1703 (1996)", "99, L041104 (2019)" and "19 (2025): 29242"; only used by the stricter check.
_ARTICLE_TAIL = regex.compile(
    rf"{_B}[0-9]{{1,4}}, [A-Z]?[0-9]{{1,7}} \((?:18|19|20)[0-9]{{2}}\)"
    rf"|{_B}[0-9]{{1,4}} \((?:18|19|20)[0-9]{{2}}\): ?[A-Z]?[0-9]{{1,7}}"
)
_DOI = regex.compile(rf"{_B}10\.[0-9]{{4,9}}/{NOT_WS}+")
_ENTRY_NUMBER = regex.compile(r"(?:^|[ .])(?:\[[0-9]{1,3}\]|\([0-9]{1,3}\)) \p{Lu}")
_YEAR = regex.compile(rf"{_B}(?:18|19|20)[0-9]{{2}}[a-z]?{_B}")
# The plugin's /i flag without /u folds ASCII letters only.
_PROSE_WORD = regex.compile(
    rf"{_B}(?:[Ww][Ee]|[Oo][Uu][Rr]|[Ii][Ss]|[Aa][Rr][Ee]|[Ww][Aa][Ss]|[Ww][Ee][Rr][Ee]|[Cc][Aa][Nn]"
    rf"|[Cc][Oo][Uu][Ll][Dd]|[Tt][Hh][Ii][Ss]|[Tt][Hh][Ee][Ss][Ee]|[Ww][Hh][Ii][Cc][Hh]"
    rf"|[Hh][Oo][Ww][Ee][Vv][Ee][Rr]|[Ss][Hh][Oo][Ww][Nn]|[Tt][Hh][Uu][Ss]"
    rf"|[Tt][Hh][Ee][Rr][Ee][Ff][Oo][Rr][Ee]|[Hh][Ee][Rr][Ee]|[Ww][Hh][Ii][Ll][Ee]|[Ww][Hh][Ee][Nn]){_B}"
)
_SENTENCE_END = regex.compile(rf"(?<=[.!?]){WS}+")
_WORD_SPLIT = regex.compile(rf"{WS}+")
_EDGE_CHARS = 200


def _count(text: str, pattern: "regex.Pattern[str]") -> int:
    return len(pattern.findall(text))


def _is_dense_list(text: str, tail_count: int, per_thousand: float) -> bool:
    # Cheap gates first: most body passages have too few publication tails or years to qualify.
    tails = tail_count * per_thousand
    if tails < 2:
        return False
    years = _count(text, _YEAR) * per_thousand
    if years < 3:
        return False
    authors = _count(text, _AUTHOR) * per_thousand
    if authors < 3:
        return False
    score = (authors + 2 * tails + _count(text, _DOI) * per_thousand
             + 0.5 * _count(text, _ET_AL) * per_thousand + 0.5 * _count(text, _ENTRY_NUMBER) * per_thousand)
    return score >= 12


def _looks_like_entry(text: str) -> bool:
    return _count(text, _AUTHOR) > 0 or _count(text, _PUBLICATION_TAIL) > 0 or _count(text, _ARTICLE_TAIL) > 0


def _has_prose_sentence(text: str) -> bool:
    """A sentence of ten or more words with no year and two or more function words reads as prose."""
    return any(
        _count(sentence, _YEAR) == 0 and len(_WORD_SPLIT.split(sentence)) >= 10 and _count(sentence, _PROSE_WORD) >= 2
        for sentence in _SENTENCE_END.split(text)
    )


def is_bibliography_passage(text: str) -> bool:
    """True when the passage reads as a list of bibliography entries rather than prose."""
    if not text:
        return False
    # The plugin measures and slices in UTF-16 units.
    per_thousand = 1000 / max(300, utf16_len(text))
    tails = _count(text, _PUBLICATION_TAIL)
    if _is_dense_list(text, tails, per_thousand):
        return True
    article_tails = _count(text, _ARTICLE_TAIL)
    if not (article_tails > 0 and _is_dense_list(text, tails + article_tails, per_thousand)):
        return False
    view = to_utf16_view(text)
    head = from_utf16_view(view[:_EDGE_CHARS])
    tail = from_utf16_view(view[-_EDGE_CHARS:])
    return _looks_like_entry(head) and _looks_like_entry(tail) and not _has_prose_sentence(text)
