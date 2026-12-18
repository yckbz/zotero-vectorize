"""PDF page text normalization, passage chunking and metadata text.

Port of the plugin's ``src/core/chunker.ts``. Keep the two in step: an index is only interchangeable with the
plugin's while both cut passages the same way, which ``CHUNKER_VERSION`` records.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import regex

from .jsutil import (
    WS,
    drop_lone_surrogates,
    from_utf16_view,
    js_split,
    js_trim,
    js_trim_start,
    last_index_of,
    to_utf16_view,
)

DEFAULT_PDF_CHUNK_SIZE = 1024
DEFAULT_PDF_CHUNK_OVERLAP = 128
DEFAULT_MAX_PDF_PAGES = 64

# Same value as the plugin's CHUNKER_VERSION.
CHUNKER_VERSION = 2


def passage_layout_for(chunk_size: int, chunk_overlap: int) -> str:
    """The plugin's ``passageLayoutFor``: identifies how passages were cut."""
    return f"{CHUNKER_VERSION}:{chunk_size}:{chunk_overlap}"


def chunking_key_for(chunk_size: int, chunk_overlap: int, max_pdf_pages: int) -> str:
    """The plugin's ``chunkingKeyFor``: the passage layout plus the page limit."""
    return f"{passage_layout_for(chunk_size, chunk_overlap)}:{max_pdf_pages}"


@dataclass
class PdfPage:
    page_index: int  # 0-based
    page_label: str
    text: str


@dataclass
class Chunk:
    chunk_id: str
    item_key: str
    attachment_key: str
    attachment_title: str
    chunk_index: int
    page_index: int
    page_label: str
    char_start: int
    char_end: int
    text: str
    snippet: str


_LIGATURES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl"}
_INVISIBLE = regex.compile("[\u00ad\u200b-\u200d\ufeff]")
_HYPHEN_WRAP = regex.compile(r"([A-Za-z])-\n([a-z])")
_INLINE_SPACE = regex.compile("[ \t\u00a0]+")
_BLANK_LINES = regex.compile(r"\n{3,}")


def normalize_pdf_page_text(raw: str) -> str:
    """Normalize extracted PDF text while keeping paragraph breaks (``normalizePdfPageText``)."""
    if not raw:
        return ""
    text = raw.replace("\r\n", "\n").replace("\r", "\n")
    for ligature, letters in _LIGATURES.items():
        text = text.replace(ligature, letters)
    text = _INVISIBLE.sub("", text)
    text = _HYPHEN_WRAP.sub(r"\1\2", text)
    text = _INLINE_SPACE.sub(" ", text)
    text = "\n".join(js_trim(line) for line in text.split("\n"))
    text = _BLANK_LINES.sub("\n\n", text)
    return js_trim(text)


def pages_from_texts(raw_pages: list[str], first_page_index: int = 0) -> list[PdfPage]:
    """Normalize per-page text, dropping blank pages but keeping every page's real 0-based index.

    The plugin gets the same list by splitting Zotero's full text on form feeds (``splitPdfPagesFromFulltext``).
    """
    pages: list[PdfPage] = []
    for offset, raw in enumerate(raw_pages):
        cleaned = normalize_pdf_page_text(raw)
        if not cleaned:
            continue
        page_index = first_page_index + offset
        pages.append(PdfPage(page_index=page_index, page_label=str(page_index + 1), text=cleaned))
    return pages


# Latin terminators end a sentence only before a space, so decimals, DOIs, URLs and version numbers stay intact.
# CJK terminators end one immediately. The capture keeps the separator (" " or "").
_SENTENCE_BREAK = regex.compile(r"((?<=[.!?;]) |(?<=[。！？；]) ?)")
_NEWLINE_RUN = regex.compile(WS + r"*\n" + WS + "*")
_SPACE_RUN = regex.compile(WS + "{2,}")
_ANY_SPACE_RUN = regex.compile(WS + "+")
_PARAGRAPH_BREAK = regex.compile(r"\n{2,}")
# Han, kana, CJK punctuation and full-width forms: scripts that do not separate words with spaces.
_UNSPACED_CHAR = regex.compile(r"[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\u3000-\u303f\uff00-\uffef]")
_SPACE_CHAR = regex.compile(WS)
_LETTER_OR_NUMBER = regex.compile(r"[\p{L}\p{N}]")
_ONLY_DIGITS = regex.compile(r"^[0-9]+$")


# The functions below take and return UTF-16 views (see jsutil.to_utf16_view), so every length, offset and cut
# equals the plugin's, astral characters included.


def _split_paragraph_to_segments(paragraph: str, max_segment_len: int) -> list[str]:
    clean = js_trim(_SPACE_RUN.sub(" ", _NEWLINE_RUN.sub(" ", paragraph)))
    if not clean:
        return []
    if len(clean) <= max_segment_len:
        return [clean]

    segments: list[str] = []
    # Sentences alternate with the separator that followed them, so they are rejoined exactly as written.
    parts = js_split(_SENTENCE_BREAK, clean)
    buffer = ""
    pending_sep = ""
    for i in range(0, len(parts), 2):
        sentence = js_trim(parts[i] or "")
        sep_after = parts[i + 1] if i + 1 < len(parts) and parts[i + 1] is not None else " "
        if not sentence:
            continue
        if len(sentence) > max_segment_len:
            if buffer:
                segments.append(buffer)
                buffer = ""
            # Hard-split an oversized sentence, preferring whitespace in the latter half of the window.
            cursor = 0
            while cursor < len(sentence):
                end = min(cursor + max_segment_len, len(sentence))
                if end < len(sentence):
                    space_idx = last_index_of(sentence, " ", end)
                    if space_idx > cursor + math.floor(max_segment_len * 0.5):
                        end = space_idx
                    elif _is_high_surrogate(sentence[end - 1]):
                        # Never split a surrogate pair.
                        end -= 1
                piece = js_trim(sentence[cursor:end])
                if piece:
                    segments.append(piece)
                cursor = end
                while cursor < len(sentence) and sentence[cursor] == " ":
                    cursor += 1
            continue

        sep = pending_sep if buffer else ""
        if len(buffer) + len(sep) + len(sentence) <= max_segment_len:
            buffer += sep + sentence
        else:
            if buffer:
                segments.append(buffer)
            buffer = sentence
        pending_sep = sep_after
    if buffer:
        segments.append(buffer)
    return segments


def _is_high_surrogate(ch: str) -> bool:
    return "\ud800" <= ch <= "\udbff"


def _is_low_surrogate(ch: str) -> bool:
    return "\udc00" <= ch <= "\udfff"


def _is_word_char(ch: str | None) -> bool:
    """True for a character inside a space-delimited word, including its digits, dots, hyphens and slashes."""
    return ch is not None and not _SPACE_CHAR.match(ch) and not _UNSPACED_CHAR.match(ch)


def _is_noise_chunk(text: str) -> bool:
    trimmed = js_trim(text)
    if len(trimmed) < 25:
        return True
    # Pure numbers or punctuation, such as standalone page headers and numbers. The plugin counts code points.
    if len(_LETTER_OR_NUMBER.findall(from_utf16_view(trimmed))) < 12:
        return True
    return bool(_ONLY_DIGITS.match(trimmed))


def _build_snippet_view(text: str, max_chars: int) -> str:
    clean = js_trim(_ANY_SPACE_RUN.sub(" ", text))
    if len(clean) <= max_chars:
        return clean
    cut = max_chars
    # A period counts only when it ends a sentence, never a decimal point or a dot inside a DOI or URL.
    period = last_index_of(clean, ".", max_chars)
    while period > 0 and (period + 1 >= len(clean) or clean[period + 1] != " "):
        period = last_index_of(clean, ".", period - 1)
    punct = max(
        last_index_of(clean, " ", max_chars),
        last_index_of(clean, "。", max_chars),
        last_index_of(clean, "，", max_chars),
        period,
    )
    if punct > math.floor(max_chars * 0.65):
        cut = punct + (0 if clean[punct] == " " else 1)
    return js_trim(clean[:cut]) + "…"


def build_snippet(text: str, max_chars: int = 280) -> str:
    """Cut text at a word or sentence boundary near ``max_chars`` (``buildSnippet``).

    Where the plugin's cut would split a surrogate pair, the unpaired half is dropped.
    """
    return drop_lone_surrogates(_build_snippet_view(to_utf16_view(text), max_chars))


def _collapse(parts: list[str]) -> str:
    return js_trim(_SPACE_RUN.sub(" ", " ".join(parts)))


@dataclass
class _ViewChunk:
    page: PdfPage
    char_start: int
    char_end: int
    text: str  # UTF-16 view


def chunk_document_pages(
    pages: list[PdfPage],
    *,
    item_key: str,
    attachment_key: str,
    attachment_title: str,
    chunk_size: int = DEFAULT_PDF_CHUNK_SIZE,
    chunk_overlap: int = DEFAULT_PDF_CHUNK_OVERLAP,
    min_chunk_size: int = 60,
) -> list[Chunk]:
    """Cut pages into paragraph-aware, overlapping passages that keep their page (``chunkDocumentPages``).

    Offsets count UTF-16 units, as the plugin's do.
    """
    chunk_size = max(180, chunk_size)
    chunk_overlap = max(0, min(math.floor(chunk_size * 0.5), chunk_overlap))
    min_chunk_size = max(25, min_chunk_size)

    chunks: list[_ViewChunk] = []
    global_offset = 0

    for page in pages:
        paragraphs = [p for p in (js_trim(p) for p in _PARAGRAPH_BREAK.split(to_utf16_view(page.text))) if p]
        max_segment = chunk_size - chunk_overlap - 1 if chunk_overlap > 0 else chunk_size
        units: list[str] = []
        for paragraph in paragraphs:
            units.extend(_split_paragraph_to_segments(paragraph, max_segment))

        current_parts: list[str] = []
        current_len = 0
        chunk_start = global_offset
        overlap_prefix = ""

        def flush_chunk() -> None:
            text = _collapse(current_parts)
            if not text or _is_noise_chunk(text):
                return
            chunks.append(_ViewChunk(page=page, char_start=chunk_start, char_end=chunk_start + len(text), text=text))

        for unit in units:
            added_len = (1 if current_parts else 0) + len(unit)
            if current_parts and current_len + added_len > chunk_size:
                flush_chunk()
                overlap_prefix = ""
                if chunk_overlap > 0:
                    previous = " ".join(current_parts)
                    start = max(0, len(previous) - chunk_overlap)
                    if start < len(previous) and _is_low_surrogate(previous[start]):
                        start += 1
                    # Start the overlap after the word it would cut, so it never opens with a fragment. A word ends
                    # at a space or at text written without spaces (CJK), which is cut where it falls.
                    if (start > 0 and _is_word_char(previous[start - 1])
                            and _is_word_char(previous[start] if start < len(previous) else None)):
                        end = start
                        while end < len(previous) and _is_word_char(previous[end]):
                            end += 1
                        if end < len(previous):
                            start = end
                    overlap_prefix = js_trim_start(previous[start:])
                current_parts = [overlap_prefix] if overlap_prefix else []
                current_len = len(overlap_prefix)
                chunk_start = global_offset - (len(overlap_prefix) + 1 if overlap_prefix else 0)

            current_parts.append(unit)
            current_len += (1 if len(current_parts) > 1 else 0) + len(unit)
            global_offset += len(unit) + 1

        # Flush the rest of the page: merge a short tail into the previous passage or emit it if meaningful.
        if current_parts:
            tail_text = _collapse(current_parts)
            new_tail = tail_text[len(overlap_prefix) + 1:] if overlap_prefix else tail_text
            if not _is_noise_chunk(tail_text):
                previous_chunk = chunks[-1] if chunks else None
                if (len(new_tail) < min_chunk_size and previous_chunk is not None
                        and previous_chunk.page.page_index == page.page_index
                        and len(previous_chunk.text) + len(new_tail) + 1 <= chunk_size):
                    previous_chunk.text = js_trim(f"{previous_chunk.text} {new_tail}")
                    previous_chunk.char_end += len(new_tail) + 1
                else:
                    flush_chunk()

    return [Chunk(
        chunk_id=f"{attachment_key}#{index}",
        item_key=item_key,
        attachment_key=attachment_key,
        attachment_title=attachment_title,
        chunk_index=index,
        page_index=chunk.page.page_index,
        page_label=chunk.page.page_label,
        char_start=chunk.char_start,
        char_end=chunk.char_end,
        text=from_utf16_view(chunk.text),
        snippet=drop_lone_surrogates(_build_snippet_view(chunk.text, 280)),
    ) for index, chunk in enumerate(chunks)]


def compose_metadata_text(
    *,
    title: str,
    creators: str,
    year: str,
    publication_title: str,
    tags: list[str],
    abstract_note: str,
    doi: str,
) -> str:
    """The text embedded for an item's metadata (``composeMetadataText``)."""
    parts: list[str] = []
    if title:
        parts.append(f"Title: {title}")
    if creators:
        parts.append(f"Authors: {creators}")
    if year:
        parts.append(f"Year: {year}")
    if publication_title:
        parts.append(f"Venue: {publication_title}")
    if tags:
        parts.append(f"Tags: {', '.join(tags)}")
    if abstract_note:
        parts.append(f"Abstract: {abstract_note}")
    if doi:
        parts.append(f"DOI: {doi}")
    return js_trim("\n".join(parts))
