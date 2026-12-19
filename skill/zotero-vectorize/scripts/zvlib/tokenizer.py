"""Tokenizer for local ONNX models, ported from the plugin's ``src/core/tokenizer.ts``.

The plugin does not use the Hugging Face tokenizers library: it reads ``tokenizer.json`` with its own code
(Unigram, WordPiece and BPE models, a subset of the normalizers and pre-tokenizers). Porting that code, rather
than using the library, gives the token ids the plugin feeds the model, so both produce the same vectors.
"""

from __future__ import annotations

import json
import math
import unicodedata
from pathlib import Path

import numpy as np
import regex

from .jsutil import JS_WHITESPACE, WS, from_utf16_view, js_trim, to_utf16_view

METASPACE = "\u2581"

_CONTROL = regex.compile("[\\u0000-\\u0008\\u000b\\u000c\\u000e-\\u001f\\u007f\\ufffd]")
_WHITESPACE_RUN = regex.compile(WS + "+")
_PUNCTUATION = regex.compile(r"[\p{P}\p{S}]")
_COMBINING_MARK = regex.compile("[\\u0300-\\u036f]")
_LONE_SURROGATE = regex.compile("[\\ud800-\\udfff]")
_NOT_SPACE_LETTER_NUMBER = "[^" + regex.escape(JS_WHITESPACE) + r"\p{L}\p{N}]"
_BYTE_LEVEL_PIECE = regex.compile(
    r"'s|'t|'re|'ve|'m|'ll|'d| ?\p{L}+| ?\p{N}+| ?" + _NOT_SPACE_LETTER_NUMBER + "+|"
    + WS + "+(?!" + "[^" + regex.escape(JS_WHITESPACE) + "]" + ")|" + WS + "+"
)
_JS_REPLACEMENT = regex.compile(r"\$(\$|&|`|'|[0-9]{1,2}|<[^>]*>)")

_CJK_RANGES = (
    (0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0x20000, 0x2A6DF), (0x2A700, 0x2B73F),
    (0x2B740, 0x2B81F), (0x2B820, 0x2CEAF), (0xF900, 0xFAFF), (0x2F800, 0x2FA1F),
)


def _is_cjk(cp: int) -> bool:
    return any(lo <= cp <= hi for lo, hi in _CJK_RANGES)


def _is_punctuation(ch: str) -> bool:
    cp = ord(ch)
    if 33 <= cp <= 47 or 58 <= cp <= 64 or 91 <= cp <= 96 or 123 <= cp <= 126:
        return True
    return bool(_PUNCTUATION.match(ch))


def _byte_to_unicode() -> dict[int, str]:
    bs = list(range(33, 127)) + list(range(161, 173)) + list(range(174, 256))
    cs = list(bs)
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return {b: chr(c) for b, c in zip(bs, cs)}


_BYTE_TO_UNICODE = _byte_to_unicode()


def _flatten(node) -> list[dict]:
    if not node:
        return []
    if node.get("type") == "Sequence":
        for key in ("normalizers", "pretokenizers", "processors"):
            if isinstance(node.get(key), list):
                return [leaf for child in node[key] for leaf in _flatten(child)]
    return [node]


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _expand_js_replacement(match: "regex.Match[str]", template: str) -> str:
    """Expand ``$&``, ``$1`` and the other patterns of a ``String.prototype.replace`` replacement string."""
    def expand(token: "regex.Match[str]") -> str:
        code = token.group(1)
        if code == "$":
            return "$"
        if code == "&":
            return match.group(0)
        if code == "`":
            return match.string[:match.start()]
        if code == "'":
            return match.string[match.end():]
        if code.startswith("<"):
            try:
                return match.group(code[1:-1]) or ""
            except (IndexError, regex.error):
                return token.group(0)
        number = int(code)
        groups = len(match.groups())
        if 1 <= number <= groups:
            return match.group(number) or ""
        if len(code) == 2 and 1 <= int(code[0]) <= groups:
            return (match.group(int(code[0])) or "") + code[1]
        return token.group(0)

    return _JS_REPLACEMENT.sub(expand, template)


class Tokenizer:
    """Encodes text as the plugin does (``HuggingFaceTokenizer``)."""

    def __init__(self, data: dict) -> None:
        model = data.get("model") if isinstance(data, dict) else None
        if not isinstance(model, dict) or model.get("vocab") is None:
            raise ValueError("Invalid tokenizer.json: missing model.vocab")
        vocab = model["vocab"]
        merges = model.get("merges")
        if model.get("type") == "Unigram" or isinstance(vocab, list):
            self.model_type = "Unigram"
        elif model.get("type") == "BPE" or isinstance(merges, list):
            self.model_type = "BPE"
        else:
            self.model_type = "WordPiece"

        self.vocab: dict[str, int] = {}
        self.unigram_scores: dict[str, float] = {}
        if isinstance(vocab, list):
            for index, (token, score) in enumerate(vocab):
                self.vocab[token] = index
                self.unigram_scores[token] = score if _is_number(score) and math.isfinite(score) else -10
        else:
            self.vocab.update(vocab)
        for token in data.get("added_tokens") or []:
            if isinstance(token, dict) and isinstance(token.get("content"), str) and _is_number(token.get("id")):
                self.vocab[token["content"]] = token["id"]

        self.bpe_ranks: dict[str, int] = {}
        if isinstance(merges, list):
            for rank, merge in enumerate(merges):
                key = f"{merge[0]}\0{merge[1]}" if isinstance(merge, list) else merge.replace(" ", "\0", 1)
                self.bpe_ranks[key] = rank

        prefix = model.get("continuing_subword_prefix")
        self.continuing_prefix = prefix if prefix is not None else "##"
        max_chars = model.get("max_input_chars_per_word")
        self.max_word_chars = max_chars if max_chars is not None else 100

        self.normalizers = _flatten(data.get("normalizer"))
        pre_tokenizers = _flatten(data.get("pre_tokenizer"))

        lowercase = False
        strip_accents = False
        norm_form: str | None = None
        handle_chinese = False
        for node in self.normalizers:
            kind = node.get("type")
            if kind == "Lowercase":
                lowercase = True
            if kind == "StripAccents":
                strip_accents = True
            if kind in ("NFKC", "Precompiled"):
                norm_form = "NFKC"
            if kind == "NFC" and not norm_form:
                norm_form = "NFC"
            if kind == "NFD" and not norm_form:
                norm_form = "NFD"
            if kind == "BertNormalizer":
                if "lowercase" in node:
                    lowercase = bool(node["lowercase"])
                if node.get("strip_accents") is not None:
                    strip_accents = bool(node["strip_accents"])
                elif lowercase:
                    strip_accents = True
                if "handle_chinese_chars" in node:
                    handle_chinese = bool(node["handle_chinese_chars"])
        self.lowercase = lowercase
        self.strip_accents = strip_accents
        self.norm_form = norm_form

        has_metaspace = False
        metaspace_add_prefix = True
        has_byte_level = False
        for node in pre_tokenizers:
            kind = node.get("type")
            if kind == "Metaspace":
                has_metaspace = True
                if node.get("add_prefix_space") is False or node.get("prepend_scheme") == "never":
                    metaspace_add_prefix = False
            if kind == "ByteLevel":
                has_byte_level = True
            if kind == "BertPreTokenizer":
                handle_chinese = True
        if (self.model_type == "Unigram" and not has_metaspace and not has_byte_level
                and f"{METASPACE}the" in self.vocab):
            has_metaspace = True
        self.has_metaspace = has_metaspace
        self.metaspace_add_prefix = metaspace_add_prefix
        self.has_byte_level = has_byte_level
        self.handle_chinese = handle_chinese or self.model_type == "WordPiece"

        unk_token = model.get("unk_token")
        if unk_token is None:
            unk_token = "<unk>" if "<unk>" in self.vocab else "[UNK]" if "[UNK]" in self.vocab else "<unk>"
        self.unk_id = model["unk_id"] if _is_number(model.get("unk_id")) else self.vocab.get(unk_token, 0)
        self.cls_id, self.sep_id = self._special_tokens(data.get("post_processor"))
        self.pad_id = next((self.vocab[t] for t in ("<pad>", "[PAD]") if t in self.vocab), 1)

    @classmethod
    def from_file(cls, path: Path | str) -> "Tokenizer":
        with open(path, encoding="utf-8") as f:
            return cls(json.load(f))

    def _special_tokens(self, post_processor) -> tuple[int, int]:
        if isinstance(post_processor, dict):
            special = post_processor.get("special_tokens")
            if isinstance(special, dict):
                cls_entry = special.get("[CLS]") if special.get("[CLS]") is not None else special.get("<s>")
                sep_entry = special.get("[SEP]") if special.get("[SEP]") is not None else special.get("</s>")
                if (isinstance(cls_entry, dict) and cls_entry.get("ids")
                        and isinstance(sep_entry, dict) and sep_entry.get("ids")):
                    return cls_entry["ids"][0], sep_entry["ids"][0]
            cls_pair, sep_pair = post_processor.get("cls"), post_processor.get("sep")
            if isinstance(cls_pair, list) and len(cls_pair) > 1 and isinstance(sep_pair, list) and len(sep_pair) > 1:
                return cls_pair[1], sep_pair[1]

        def first(*tokens: str, default: int) -> int:
            return next((self.vocab[t] for t in tokens if t in self.vocab), default)

        return first("[CLS]", "<s>", default=0), first("[SEP]", "</s>", default=2)

    def _normalize(self, text: str) -> str:
        out = _CONTROL.sub("", text)
        for node in self.normalizers:
            if node.get("type") != "Replace" or not isinstance(node.get("content"), str):
                continue
            pattern = node.get("pattern") or {}
            if isinstance(pattern.get("String"), str):
                needle = pattern["String"]
                if needle:
                    out = out.replace(needle, node["content"])
                else:  # JavaScript's split('') cuts between UTF-16 units.
                    out = from_utf16_view(node["content"].join(to_utf16_view(out)))
            elif pattern.get("Regex"):
                try:
                    compiled = regex.compile(pattern["Regex"])
                except regex.error:
                    continue  # The plugin ignores patterns its regex engine rejects.
                content = node["content"]
                out = compiled.sub(lambda m: _expand_js_replacement(m, content), out)
        if self.norm_form:
            out = unicodedata.normalize(self.norm_form, out)
        if self.lowercase:
            out = out.lower()
        if self.strip_accents:
            out = unicodedata.normalize("NFC", _COMBINING_MARK.sub("", unicodedata.normalize("NFD", out)))
        return out

    def _pre_tokenize_word_piece(self, text: str) -> list[str]:
        buffered = []
        for ch in text:
            if (self.handle_chinese and _is_cjk(ord(ch))) or _is_punctuation(ch):
                buffered.append(f" {ch} ")
            else:
                buffered.append(ch)
        return [word for word in _WHITESPACE_RUN.split(js_trim("".join(buffered))) if word]

    def _word_piece(self, word: str) -> list[int]:
        chars = list(word)
        if len(chars) > self.max_word_chars:
            return [self.unk_id]
        ids: list[int] = []
        start = 0
        while start < len(chars):
            end = len(chars)
            matched = None
            while start < end:
                piece = "".join(chars[start:end])
                if start > 0:
                    piece = self.continuing_prefix + piece
                matched = self.vocab.get(piece)
                if matched is not None:
                    break
                end -= 1
            if matched is None:
                return [self.unk_id]
            ids.append(matched)
            start = end
        return ids

    def _unigram(self, segment: str) -> list[int]:
        chars = list(segment)
        n = len(chars)
        if n == 0:
            return []
        # Viterbi over code points: best[i] is the best log-probability of chars[:i].
        best = [-math.inf] * (n + 1)
        previous = [-1] * (n + 1)
        chosen = [self.unk_id] * (n + 1)
        best[0] = 0.0
        vocab, scores = self.vocab, self.unigram_scores
        for i in range(n):
            if not math.isfinite(best[i]):
                continue
            piece = ""
            found = False
            for j in range(i, min(n, i + 32)):
                piece += chars[j]
                token_id = vocab.get(piece)
                if token_id is not None:
                    found = True
                    candidate = best[i] + scores.get(piece, -10)
                    if candidate > best[j + 1]:
                        best[j + 1] = candidate
                        previous[j + 1] = i
                        chosen[j + 1] = token_id
            # Single unknown character, penalized so that any valid piece wins.
            if not found or best[i + 1] == -math.inf:
                fallback = best[i] - 50
                if fallback > best[i + 1]:
                    best[i + 1] = fallback
                    previous[i + 1] = i
                    chosen[i + 1] = self.unk_id
        out: list[int] = []
        position = n
        while position > 0:
            out.append(chosen[position])
            position = previous[position]
            if position < 0:
                break
        out.reverse()
        # Collapse runs of <unk>, as SentencePiece does.
        collapsed: list[int] = []
        for token_id in out:
            if token_id == self.unk_id and collapsed and collapsed[-1] == self.unk_id:
                continue
            collapsed.append(token_id)
        return collapsed

    def _bpe(self, token: str) -> list[int]:
        if self.has_byte_level:
            # TextEncoder writes an unpaired surrogate as U+FFFD.
            data = _LONE_SURROGATE.sub("\ufffd", token).encode("utf-8")
            symbols = [_BYTE_TO_UNICODE[b] for b in data]
        else:
            symbols = list(token)
        if not symbols:
            return []
        while len(symbols) > 1:
            best_index = -1
            best_rank = math.inf
            for i in range(len(symbols) - 1):
                rank = self.bpe_ranks.get(f"{symbols[i]}\0{symbols[i + 1]}")
                if rank is not None and rank < best_rank:
                    best_rank = rank
                    best_index = i
            if best_index == -1:
                break
            symbols[best_index:best_index + 2] = [symbols[best_index] + symbols[best_index + 1]]
        return [self.vocab.get(symbol, self.unk_id) for symbol in symbols]

    def encode(self, text: str, max_length: int = 512) -> list[int]:
        """Token ids with the leading and trailing special tokens, at most ``max_length`` of them."""
        clean = js_trim(self._normalize(text))
        if not clean:
            return [self.cls_id, self.sep_id]
        limit = max_length - 2
        content: list[int] = []
        if self.model_type == "Unigram":
            words = [word for word in _WHITESPACE_RUN.split(clean) if word]
            for index, word in enumerate(words):
                if self.has_metaspace and (index > 0 or self.metaspace_add_prefix):
                    word = METASPACE + word
                content.extend(self._unigram(word))
                if len(content) >= limit:
                    break
        elif self.model_type == "BPE":
            pieces = (_BYTE_LEVEL_PIECE.findall(clean) or [clean]) if self.has_byte_level \
                else self._pre_tokenize_word_piece(clean)
            for piece in pieces:
                content.extend(self._bpe(piece))
                if len(content) >= limit:
                    break
        else:
            for word in self._pre_tokenize_word_piece(clean):
                content.extend(self._word_piece(word))
                if len(content) >= limit:
                    break
        return [self.cls_id, *content[:max(0, limit)], self.sep_id]

    def encode_batch(self, texts: list[str], max_length: int = 512) -> tuple[np.ndarray, np.ndarray]:
        """Right-padded ``input_ids`` and ``attention_mask`` arrays (int64)."""
        sequences = [self.encode(text, max_length) for text in texts]
        seq_length = max(1, max(len(sequence) for sequence in sequences))
        input_ids = np.full((len(sequences), seq_length), self.pad_id, dtype=np.int64)
        attention = np.zeros((len(sequences), seq_length), dtype=np.int64)
        for row, sequence in enumerate(sequences):
            input_ids[row, :len(sequence)] = sequence
            attention[row, :len(sequence)] = 1
        return input_ids, attention
