"""Word matching for hybrid search, ported from the plugin's ``src/core/lexical.ts``.

The plugin keeps each record's tokens as a sorted array and binary-searches it; here they are sets, which give
the same answers. Fuzzy matching is resolved once per distinct word of the index instead of once per record,
which gives the same scores in a fraction of the time.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable

import regex

from .jsutil import js_trim, utf16_len

_SCRIPT_DIGITS = "⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉"
_DIGITISH = "0-9⁰¹²³⁴⁵⁶⁷⁸⁹₀-₉"
_SCRIPT_DIGIT = regex.compile("[⁰¹²³⁴⁵⁶⁷⁸⁹₀-₉]")
_ANY_DIGIT = regex.compile("[" + _DIGITISH + "]")
_ASCII_DIGIT = regex.compile("[0-9]")
_WORD_PART = regex.compile(r"[\p{Script=Latin}" + _DIGITISH + "]+")
_LATIN_TOKEN = regex.compile(
    r"[\p{Script=Latin}" + _DIGITISH + r"]+(?:[._-][\p{Script=Latin}" + _DIGITISH + "]+)*"
)
_LATIN_OR_DIGIT = regex.compile(r"[\p{Script=Latin}" + _DIGITISH + "_]")
_LATIN = regex.compile(r"\p{Script=Latin}")
_ACRONYM = regex.compile(r"^[A-Z]{2,4}$")
_LOWER_WORD = regex.compile(r"^[a-z]+$")
_CJK = regex.compile("[\u4e00-\u9fff]")
_CJK_RUN = regex.compile("[\u4e00-\u9fff]+")

EN_STOPWORDS = frozenset([
    "the", "a", "an", "of", "in", "on", "at", "to", "for", "and", "or", "is", "are",
    "was", "were", "be", "been", "with", "by", "from", "that", "this", "as", "it",
    "its", "we", "our", "can", "using", "via", "based", "towards", "study",
])

# Single-character grammatical particles ignored as standalone CJK tokens.
ZH_STOPCHARS = frozenset([
    "的", "了", "在", "是", "我", "有", "和", "与", "及", "或", "就", "不", "人", "都", "一", "个", "也",
    "很", "到", "说", "要", "去", "你", "会", "着", "没", "之", "其", "该", "此", "所", "这", "那", "哪",
    "谁", "把", "被", "将", "从", "但", "而", "若", "则", "因", "由", "如", "何", "于", "为", "对", "中",
    "上", "下", "地", "得",
])

# Generic Chinese query and abstract boilerplate bigrams that inflate unrelated same-language matches.
ZH_FILLER_BIGRAMS = frozenset([
    "基于", "通过", "如何", "什么", "怎样", "一种", "本文", "研究", "分析", "方法", "探讨", "构建",
    "应用", "影响", "特征", "阶段", "问题", "实践", "路径", "状况", "规律", "现状", "进行", "可以",
    "以及", "相关", "之间", "作用", "结果", "提出", "采用", "利用", "结合",
])


def should_fold_digits(query: str, enabled: bool = False) -> bool:
    # An explicitly typed superscript or subscript keeps its exact meaning.
    return enabled and bool(_ASCII_DIGIT.search(query)) and not _SCRIPT_DIGIT.search(query)


# Per-word results are cached: a library repeats the same words millions of times, and preparing every passage
# for keyword matching is most of the work of a search.
_CACHE_LIMIT = 500_000
_lowered_words: dict[str, str] = {}
_word_tokens: dict[str, tuple[str, ...]] = {}


def _lower_word(token: str) -> str:
    # Short acronyms and letter/number identifiers retain their spelling.
    if _ACRONYM.match(token) or (_LATIN.search(token) and _ANY_DIGIT.search(token)):
        return token
    lowered = token.lower()
    # Keep every search offset valid in the original snippet.
    return lowered if len(lowered) == len(token) else token


def _lower_match(match: "regex.Match[str]") -> str:
    token = match.group(0)
    lowered = _lowered_words.get(token)
    if lowered is None:
        lowered = _lower_word(token)
        if len(_lowered_words) < _CACHE_LIMIT:
            _lowered_words[token] = lowered
    return lowered


def _lexical_text(text: str, fold_digits: bool) -> str:
    if fold_digits:
        text = _SCRIPT_DIGIT.sub(lambda m: str(_SCRIPT_DIGITS.index(m.group(0)) % 10), text)
    return _WORD_PART.sub(_lower_match, text)


def _light_stem_en(word: str) -> str:
    if len(word) <= 4:
        return word
    if word.endswith("ies") and len(word) > 5:
        return word[:-3] + "y"
    if word.endswith("ing") and len(word) > 6:
        return word[:-3]
    if word.endswith("ed") and len(word) > 5:
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def has_cjk(text: str) -> bool:
    return bool(_CJK.search(text))


def _latin_word_tokens(word: str) -> tuple[str, ...]:
    if (len(word) == 1 and not _ANY_DIGIT.search(word)) or word in EN_STOPWORDS:
        return ()
    if not _LOWER_WORD.match(word):
        return (word,)
    stemmed = _light_stem_en(word)
    return (word, stemmed) if stemmed != word and len(stemmed) >= 3 else (word,)


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []

    # Latin and alphanumeric tokens.
    for word in _LATIN_TOKEN.findall(text):
        found = _word_tokens.get(word)
        if found is None:
            found = _latin_word_tokens(word)
            if len(_word_tokens) < _CACHE_LIMIT:
                _word_tokens[word] = found
        tokens.extend(found)

    # CJK tokens: standalone single characters (except particles) or 2-3 character grams without filler noise.
    for run in _CJK_RUN.findall(text):
        chars = list(run)
        if len(chars) == 1:
            if chars[0] not in ZH_STOPCHARS:
                tokens.append(chars[0])
            continue
        for i in range(len(chars)):
            if i + 1 < len(chars):
                bigram = chars[i] + chars[i + 1]
                prev_filler = i > 0 and (chars[i - 1] + chars[i]) in ZH_FILLER_BIGRAMS
                next_filler = i + 2 < len(chars) and (chars[i + 1] + chars[i + 2]) in ZH_FILLER_BIGRAMS
                has_particle = (chars[i] == "的" or chars[i + 1] == "的") and bigram != "目的"
                both_stop = chars[i] in ZH_STOPCHARS and chars[i + 1] in ZH_STOPCHARS
                if (not has_particle and not both_stop and bigram not in ZH_FILLER_BIGRAMS
                        and not (prev_filler and next_filler)
                        and chars[i] != "了" and chars[i + 1] != "了"):
                    tokens.append(bigram)
            if i + 2 < len(chars) and len(chars) <= 48:
                trigram = chars[i] + chars[i + 1] + chars[i + 2]
                head_filler = trigram[:2] in ZH_FILLER_BIGRAMS
                tail_filler = trigram[1:3] in ZH_FILLER_BIGRAMS
                if "的" not in trigram and "了" not in trigram and not head_filler and not tail_filler:
                    tokens.append(trigram)

    return tokens


def tokenize_for_lexical(text: str) -> list[str]:
    return _tokenize(_lexical_text(text, False))


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance, reported as 4 once the lengths differ by more than 3."""
    m, n = len(a), len(b)
    if abs(m - n) > 3:
        return 4
    dp = list(range(n + 1))
    for i in range(1, m + 1):
        prev = dp[0]
        dp[0] = i
        for j in range(1, n + 1):
            temp = dp[j]
            if a[i - 1] == b[j - 1]:
                dp[j] = prev
            else:
                dp[j] = 1 + min(prev, dp[j], dp[j - 1])
            prev = temp
    return dp[n]


@dataclass(frozen=True)
class LexicalText:
    title: str
    combined: str
    doc_tokens: frozenset[str]
    title_tokens: frozenset[str]


def prepare_lexical_text(title: str = "", meta: str = "", body: str = "", fold_digits: bool = False) -> LexicalText:
    title_text = _lexical_text(title, fold_digits)
    combined = f"{title_text} {_lexical_text(meta, fold_digits)} {_lexical_text(body, fold_digits)}"
    return LexicalText(
        title=title_text,
        combined=combined,
        doc_tokens=frozenset(_tokenize(combined)),
        title_tokens=frozenset(_tokenize(title_text)),
    )


def _literal_match(text: str, term: str) -> bool:
    """Whether ``term`` occurs in ``text`` without being part of a longer Latin word or number."""
    if not term:
        return False
    check_left = bool(_LATIN_OR_DIGIT.match(term[0]))
    check_right = bool(_LATIN_OR_DIGIT.match(term[-1]))
    start = text.find(term)
    while start >= 0:
        end = start + len(term)
        if ((not check_left or start == 0 or not _LATIN_OR_DIGIT.match(text[start - 1]))
                and (not check_right or end == len(text) or not _LATIN_OR_DIGIT.match(text[end]))):
            return True
        start = text.find(term, end)
    return False


class LexicalScorer:
    """Scores prepared records against one query (``createLexicalScorer``).

    ``index_vocabulary`` lists the distinct tokens of the records that will be scored, so fuzzy matches can be
    found once up front. Without it they are found lazily, record by record, as the plugin does.
    """

    def __init__(self, query: str, fold_digits: bool = False, extra_terms: str = "",
                 index_vocabulary: Iterable[str] | None = None) -> None:
        self.phrase = _lexical_text(js_trim(query), fold_digits)
        self.tokens = list(dict.fromkeys(_tokenize(f"{self.phrase} {_lexical_text(extra_terms, fold_digits)}")))
        self.max_denominator = max(2.5, len(self.tokens) * 1.15)
        self._fuzzy_cache: dict[str, dict[str, bool]] = {
            token: {} for token in self.tokens if len(token) >= 5 and _LOWER_WORD.match(token)
        }
        self._fuzzy_sets: dict[str, frozenset[str]] | None = None
        if index_vocabulary is not None:
            vocabulary = list(index_vocabulary)
            self._fuzzy_sets = {
                token: frozenset(word for word in vocabulary if self._is_fuzzy(token, word, cache))
                for token, cache in self._fuzzy_cache.items()
            }

    @staticmethod
    def _is_fuzzy(target: str, word: str, cache: dict[str, bool]) -> bool:
        limit = 2 if len(target) >= 7 else 1
        if len(word) < 5 or abs(len(target) - len(word)) > limit:
            return False
        match = cache.get(word)
        if match is None:
            match = bool(_LOWER_WORD.match(word)) and edit_distance(target, word) <= limit
            cache[word] = match
        return match

    def _has_fuzzy_match(self, words: frozenset[str], target: str) -> bool:
        if self._fuzzy_sets is not None:
            return not self._fuzzy_sets[target].isdisjoint(words)
        cache = self._fuzzy_cache[target]
        return any(self._is_fuzzy(target, word, cache) for word in words)

    def score(self, prepared: LexicalText) -> float:
        if not self.tokens:
            return 0.0
        score = 0.0
        if utf16_len(self.phrase) >= 2:
            if _literal_match(prepared.title, self.phrase):
                score += 3.2
            elif _literal_match(prepared.combined, self.phrase):
                score += 1.8

        for token in self.tokens:
            if len(token) == 1 and has_cjk(token):
                if token in prepared.title:
                    score += 0.45
                elif token in prepared.combined:
                    score += 0.25
            elif token in prepared.title_tokens:
                score += 1.6
            elif token in prepared.doc_tokens:
                score += 0.95
            elif token in self._fuzzy_cache:
                if self._has_fuzzy_match(prepared.title_tokens, token):
                    score += 0.9
                elif self._has_fuzzy_match(prepared.doc_tokens, token):
                    score += 0.5

        return min(1.0, score / self.max_denominator)


def create_lexical_scorer(query: str, fold_digits: bool = False, extra_terms: str = "") -> Callable[[LexicalText], float]:
    return LexicalScorer(query, fold_digits, extra_terms).score
