"""Searching a store: the skill's counterparts of the plugin's MCP tools (``src/zotero/mcp/tools.ts``).

``search_papers``, ``find_related_papers`` and ``get_fulltext`` return what the plugin's tools of the same names
return, so an agent can use either. The skill reads the store on disk instead of the running plugin's index, and
covers every indexed library (the plugin's tools cover My Library); results from group libraries carry their
library and group links.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

import numpy as np

from .chunker import build_snippet
from .jsutil import js_trim
from .lexical import tokenize_for_lexical
from .pdf import extract_pdf_pages
from .search import ChunkHit, SearchChunk, SearchIndex, SearchItem, default_hybrid_weight
from .store import VectorStore
from .zotero_db import LibrarySnapshot, ZoteroReader

DEFAULT_PAPERS = 8
MAX_PAPERS = 40
MAX_RELATED = 20
PASSAGES_PER_PAPER = 2
MAX_FULLTEXT_PAGES = 64
ITEM_KEY = re.compile(r"^[A-Z0-9]{8}$")


class QueryError(ValueError):
    """A request the store cannot answer; the message is meant for the caller."""


def check_item_key(key: str, name: str = "item_key") -> str:
    if not ITEM_KEY.match(key or ""):
        raise QueryError(f"{name} must be 8 characters, capital letters and digits (got {key!r})")
    return key


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def matched_in(query: str, fields: list[tuple[str, str]]) -> list[str]:
    """Names of the fields that contain at least half of the query's distinct words (``matchedIn``)."""
    words = set(tokenize_for_lexical(query))
    if not words:
        return []
    out = []
    for name, text in fields:
        present = set(tokenize_for_lexical(text))
        if sum(1 for word in words if word in present) * 2 >= len(words):
            out.append(name)
    return out


@dataclass(frozen=True)
class LibraryInfo:
    library_id: int
    type: str
    group_id: int | None
    name: str

    def select_url(self, key: str) -> str:
        if self.type == "group" and self.group_id:
            return f"zotero://select/groups/{self.group_id}/items/{key}"
        return f"zotero://select/library/items/{key}"

    def pdf_url(self, key: str, page: int) -> str:
        if self.type == "group" and self.group_id:
            return f"zotero://open-pdf/groups/{self.group_id}/items/{key}?page={page}"
        return f"zotero://open-pdf/library/items/{key}?page={page}"


class StoreIndex:
    """A store loaded for searching."""

    def __init__(self, store: VectorStore) -> None:
        self.store = store
        self.libraries: dict[int, LibraryInfo] = {}
        recorded = store.skill.get("libraries") if store.has_skill_state else None
        for library_id, info in (recorded or {}).items():
            if isinstance(info, dict):
                self.libraries[int(library_id)] = LibraryInfo(
                    int(library_id), str(info.get("type") or "user"), info.get("group_id"), str(info.get("name") or ""))

        items: dict[tuple[int, str], SearchItem] = {}
        for ref, record in store.items.items():
            entry = record.entry
            items[ref] = SearchItem(
                item_key=ref[1], library_id=ref[0], item_type=str(entry.get("item_type") or ""),
                title=str(entry.get("title") or ""), creators=str(entry.get("creators") or ""),
                year=str(entry.get("year") or ""), publication_title=str(entry.get("publication_title") or ""),
                doi=str(entry.get("doi") or ""), url=str(entry.get("url") or ""),
                tags=[str(tag) for tag in entry.get("tags") or []], abstract_note=str(entry.get("abstract") or ""),
                vector=record.vector, item_id=entry.get("item_id") if isinstance(entry.get("item_id"), int) else None,
            )
        chunks: list[SearchChunk] = []
        self.pdfs: dict[tuple[int, str], set[str]] = {}
        for att_ref, records in store.chunks.items():
            for record in records:
                entry = record.entry
                item_ref = (att_ref[0], str(entry.get("item_key") or ""))
                if item_ref not in items:
                    # Passages of an item whose metadata is not in the store (only full text was built).
                    items[item_ref] = SearchItem(item_key=item_ref[1], library_id=item_ref[0], item_type="",
                                                 title="", creators="", year="", publication_title="", doi="",
                                                 url="", tags=[], abstract_note="")
                self.pdfs.setdefault(item_ref, set()).add(att_ref[1])
                text = str(entry.get("text") or "")
                chunks.append(SearchChunk(
                    chunk_id=str(entry.get("chunk_id") or f"{att_ref[1]}#{entry.get('chunk_index')}"),
                    item_key=item_ref[1], library_id=item_ref[0], attachment_key=att_ref[1],
                    attachment_title=str(entry.get("attachment_title") or ""),
                    chunk_index=int(entry.get("chunk_index") or 0), page_index=int(entry.get("page_index") or 0),
                    text=text, snippet=str(entry.get("snippet") or build_snippet(text)), vector=record.vector,
                ))
        for key, state in (store.attachment_state.items() if store.has_skill_state else []):
            if isinstance(state, dict) and state.get("item_key"):
                library_id = int(key.partition("/")[0])
                self.pdfs.setdefault((library_id, str(state["item_key"])), set()).add(key.partition("/")[2])
        self.index = SearchIndex(items.values(), chunks)

    def library(self, library_id: int) -> LibraryInfo:
        return self.libraries.get(library_id) or LibraryInfo(library_id, "user", None, "")

    def resolve(self, item_key: str, library_id: int | None = None) -> SearchItem:
        check_item_key(item_key)
        matches = [item for item in self.index.items
                   if item.item_key == item_key and (library_id is None or item.library_id == library_id)]
        if not matches:
            raise QueryError("No paper with this item_key is in the store.")
        if len(matches) > 1:
            libraries = ", ".join(str(item.library_id) for item in matches)
            raise QueryError(f"This item_key exists in several libraries ({libraries}); pass --library-id.")
        return matches[0]

    def describe(self, item: SearchItem) -> dict:
        library = self.library(item.library_id)
        out = {
            "item_key": item.item_key,
            "title": item.title,
            "authors": item.creators,
            "year": item.year or None,
            "publication": item.publication_title or None,
            "doi": item.doi or None,
            "abstract": build_snippet(item.abstract_note, 1600) if item.abstract_note else None,
            "zotero_url": library.select_url(item.item_key),
            "has_pdf": bool(self.pdfs.get(item.ref)),
        }
        if library.type == "group":
            out["library"] = {"library_id": library.library_id, "group_id": library.group_id, "name": library.name}
        return out

    def filter_refs(self, author: str | None, year_from: int | None, year_to: int | None) -> set[tuple[int, str]] | None:
        if author is None and year_from is None and year_to is None:
            return None
        if year_from is not None and year_to is not None and year_from > year_to:
            raise QueryError("year_from is after year_to.")
        folded = _fold(author) if author else None
        refs = set()
        for item in self.index.items:
            if folded and folded not in _fold(item.creators):
                continue
            if year_from is not None or year_to is not None:
                year = int(item.year) if item.year.isdigit() else 0
                if not year or year < (year_from if year_from is not None else year) \
                        or year > (year_to if year_to is not None else year):
                    continue
            refs.add(item.ref)
        return refs

    def search_papers(
        self,
        query: str,
        query_vector: np.ndarray | None,
        *,
        match: str = "hybrid",
        author: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
        limit: int = DEFAULT_PAPERS,
        semantic_weight: float | None = None,
        normalize_notation: bool = False,
        skip_reference_passages: bool = False,
    ) -> dict:
        query = js_trim(query or "")
        if not query:
            raise QueryError("The query is empty.")
        if match not in ("hybrid", "keyword"):
            raise QueryError("match must be hybrid or keyword")
        if not 1 <= limit <= MAX_PAPERS:
            raise QueryError(f"limit must be between 1 and {MAX_PAPERS}")
        scope = self.filter_refs(author, year_from, year_to)
        alpha = 0.0 if match == "keyword" else (
            default_hybrid_weight(self.store.engine) if semantic_weight is None else semantic_weight)
        response = self.index.search(
            query, query_vector if alpha > 0 else None, top_k=limit, hybrid_alpha=alpha,
            normalize_notation=normalize_notation, skip_reference_passages=skip_reference_passages, filter_refs=scope,
        )
        papers = []
        for hit in response.hits:
            chunk_hits = [chunk for chunk in [hit.best_chunk, *hit.extra_hits] if chunk is not None]
            passages = self._passages(hit.item, chunk_hits)
            papers.append({
                **self.describe(hit.item),
                "matched_in": matched_in(query, [
                    ("title", hit.item.title), ("authors", hit.item.creators), ("abstract", hit.item.abstract_note),
                    ("fulltext", "\n".join(passage.pop("_text") for passage in passages)),
                ]),
                "passages": passages,
            })
        search = {
            "match": match,
            "semantic_used": response.vector_search_used,
            "indexed_papers": len(self.index.items),
            "indexed_passages": len(self.index.chunks),
        }
        if scope is not None:
            search["papers_matching_filters"] = len(scope)
        return {"papers": papers, "search": search}

    def _passages(self, item: SearchItem, chunk_hits: list[ChunkHit]) -> list[dict]:
        library = self.library(item.library_id)
        passages = []
        for chunk_hit in chunk_hits[:PASSAGES_PER_PAPER]:
            chunk = chunk_hit.chunk
            page = chunk.page_index + 1
            passages.append({"page": page, "excerpt": build_snippet(chunk.text, 650),
                             "zotero_url": library.pdf_url(chunk.attachment_key, page), "_text": chunk.text})
        return passages

    def find_related_papers(self, item_key: str, *, library_id: int | None = None, limit: int = DEFAULT_PAPERS,
                            normalize_notation: bool = False) -> dict:
        if not 1 <= limit <= MAX_RELATED:
            raise QueryError(f"limit must be between 1 and {MAX_RELATED}")
        source = self.resolve(item_key, library_id)
        similar = self.index.find_similar_items(source.ref, top_k=limit, normalize_notation=normalize_notation)
        if similar is None:
            raise QueryError("This paper is not in the search index yet.")
        return {"papers": [self.describe(item) for item, _ in similar]}


MISSING_FILE = "The PDF file is not on this computer. Opening it in Zotero may download it."


def get_fulltext(
    reader: ZoteroReader,
    library: LibrarySnapshot,
    item_key: str,
    *,
    library_id: int | None = None,
    attachment_key: str | None = None,
    output: str = "text",
    start_page: int = 1,
    max_pages: int = MAX_FULLTEXT_PAGES,
) -> str:
    """A paper's PDF text page by page with page links, or its file path (the plugin's ``get_fulltext``)."""
    check_item_key(item_key)
    if attachment_key is not None:
        check_item_key(attachment_key, "attachment_key")
    if output not in ("text", "file_path"):
        raise QueryError("output must be text or file_path")
    if start_page < 1:
        raise QueryError("start_page must be 1 or more")
    if not 1 <= max_pages <= MAX_FULLTEXT_PAGES:
        raise QueryError(f"max_pages must be between 1 and {MAX_FULLTEXT_PAGES}")
    papers = [item for ref, item in library.items.items()
              if ref[1] == item_key and (library_id is None or ref[0] == library_id)]
    if not papers:
        raise QueryError("No paper with this item_key is in the Zotero library.")
    if len(papers) > 1:
        libraries = ", ".join(str(item.library_id) for item in papers)
        raise QueryError(f"This item_key exists in several libraries ({libraries}); pass --library-id.")
    paper = papers[0]
    links = LibraryInfo(paper.library_id, library.libraries[paper.library_id].type,
                        library.libraries[paper.library_id].group_id, library.libraries[paper.library_id].name)
    pdfs = reader.best_pdf_attachments(library, paper)
    pdf = next((att for att in pdfs if att.attachment_key == attachment_key), None) if attachment_key \
        else (pdfs[0] if pdfs else None)
    if pdf is None:
        raise QueryError("This paper has no PDF with this attachment_key." if attachment_key
                         else "This paper has no PDF.")
    if pdf.path is None or not pdf.path.is_file():
        raise QueryError(MISSING_FILE)

    header = [f"title: {paper.title}", f"item_key: {paper.item_key}", f"attachment_key: {pdf.attachment_key}"]
    others = [att for att in pdfs if att is not pdf]
    if others:
        header.append("other_pdfs: " + "; ".join(f"{att.attachment_key} ({att.title})" for att in others))
    if output == "file_path":
        return "\n".join([*header, f"file_path: {pdf.path}"])

    last = start_page + max_pages - 1
    extracted = extract_pdf_pages(pdf.path, last, min_text_length=1)
    total = extracted.total_pages
    if extracted.status == "missing":
        raise QueryError(MISSING_FILE)
    if extracted.status == "error" or total is None:
        raise QueryError(f"The PDF could not be read: {extracted.error or 'unknown error'}")
    if start_page > total:
        raise QueryError(f"start_page is after the last page ({total}).")
    end = min(last, total)
    # No text in the pages read says nothing about later pages, so only a read reaching the end covers the PDF.
    if extracted.status == "no_text" and end == total:
        raise QueryError("This PDF has no text layer, for example a scan without OCR.")
    header.append(f"pages: {start_page}-{end} of {total}")
    if end < total:
        header.append(f"next_start_page: {end + 1}")
    texts = {page.page_index: page.text for page in extracted.pages}
    pages = []
    for page in range(start_page, end + 1):
        text = js_trim(texts.get(page - 1, ""))
        pages.append(f"--- Page {page} ({links.pdf_url(pdf.attachment_key, page)}) ---\n"
                     f"{text or '[No extractable text on this page]'}")
    return "\n".join(header) + "\n\n" + "\n\n".join(pages)
