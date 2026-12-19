"""Hybrid search over an index, ported from the plugin's ``src/core/search-engine.ts`` (``VectorSearchIndex``).

Scores, thresholds and the order of results follow the plugin, so a query ranks papers the same way here as in
Zotero. Vectors are scored with numpy, which only changes float rounding.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import numpy as np

from .jsutil import js_trim
from .lexical import LexicalScorer, LexicalText, has_cjk, prepare_lexical_text, should_fold_digits
from .reference_passages import is_bibliography_passage

# Semantic weight used until the user sets one (the plugin's defaultHybridWeight).
LOCAL_ONNX_HYBRID_WEIGHT = 0.35
REMOTE_HYBRID_WEIGHT = 0.85


def default_hybrid_weight(engine: str) -> float:
    return LOCAL_ONNX_HYBRID_WEIGHT if engine == "local-onnx" else REMOTE_HYBRID_WEIGHT


@dataclass
class SearchItem:
    item_key: str
    library_id: int
    item_type: str
    title: str
    creators: str
    year: str
    publication_title: str
    doi: str
    url: str
    tags: list[str]
    abstract_note: str
    vector: np.ndarray | None = None
    item_id: int | None = None

    @property
    def ref(self) -> tuple[int, str]:
        return (self.library_id, self.item_key)


@dataclass
class SearchChunk:
    chunk_id: str
    item_key: str
    library_id: int
    attachment_key: str
    attachment_title: str
    chunk_index: int
    page_index: int
    text: str
    snippet: str
    vector: np.ndarray | None = None

    @property
    def ref(self) -> tuple[int, str]:
        return (self.library_id, self.item_key)


@dataclass
class ChunkHit:
    chunk: SearchChunk
    semantic_score: float
    lexical_score: float
    score: float = 0.0


@dataclass
class SearchHit:
    item: SearchItem
    score: float
    semantic_score: float
    lexical_score: float
    cross_lingual_matched: bool
    best_chunk: ChunkHit | None
    extra_hits: list[ChunkHit] = field(default_factory=list)
    extra_hits_count: int = 0


@dataclass
class SearchResponse:
    hits: list[SearchHit]
    vector_search_used: bool
    lexical_fallback_used: bool
    total_indexed_items: int
    total_indexed_chunks: int


def _normalize(vector: np.ndarray | None) -> np.ndarray | None:
    """The plugin's l2Normalize, after its finiteness check (non-finite vectors are left out)."""
    if vector is None or vector.size == 0 or not np.all(np.isfinite(vector)):
        return None
    out = vector.astype(np.float32, copy=True)
    norm_sq = float(np.dot(out.astype(np.float64), out.astype(np.float64)))
    if norm_sq > 1e-12:
        out *= np.float32(1 / np.sqrt(norm_sq))
    return out


def _cosines(query: np.ndarray, vectors: list[np.ndarray | None]) -> list[float | None]:
    """Dot products of the normalized query with each vector of the same dimension; None where incompatible."""
    scores: list[float | None] = [None] * len(vectors)
    rows = [i for i, vector in enumerate(vectors) if vector is not None and vector.shape[0] == query.shape[0]]
    if rows:
        matrix = np.stack([vectors[i] for i in rows]).astype(np.float32)
        for i, value in zip(rows, matrix @ query):
            scores[i] = float(value)
    return scores


class SearchIndex:
    """Items and passages of one index, with their vectors normalized as the plugin does when loading them."""

    def __init__(self, items: Iterable[SearchItem], chunks: Iterable[SearchChunk]) -> None:
        self.items: list[SearchItem] = []
        self.items_by_ref: dict[tuple[int, str], SearchItem] = {}
        for item in items:
            item.vector = _normalize(item.vector)
            self.items_by_ref[item.ref] = item
            self.items.append(item)
        self.chunks: list[SearchChunk] = []
        for chunk in chunks:
            chunk.vector = _normalize(chunk.vector)
            self.chunks.append(chunk)
        self._prepared: dict[tuple[str, int, bool], LexicalText] = {}
        self._bibliography: dict[int, bool] = {}

    def has_vectors(self) -> bool:
        return any(item.vector is not None for item in self.items) or any(c.vector is not None for c in self.chunks)

    def _item_text(self, item: SearchItem, fold_digits: bool) -> LexicalText:
        key = ("item", id(item), fold_digits)
        prepared = self._prepared.get(key)
        if prepared is None:
            prepared = prepare_lexical_text(
                title=item.title,
                meta=f"{item.creators} {item.year} {item.publication_title} {item.doi} {' '.join(item.tags)}",
                body=item.abstract_note,
                fold_digits=fold_digits,
            )
            self._prepared[key] = prepared
        return prepared

    def _chunk_text(self, chunk: SearchChunk, fold_digits: bool) -> LexicalText:
        key = ("chunk", id(chunk), fold_digits)
        prepared = self._prepared.get(key)
        if prepared is None:
            prepared = prepare_lexical_text(body=chunk.text, fold_digits=fold_digits)
            self._prepared[key] = prepared
        return prepared

    def _is_bibliography(self, chunk: SearchChunk) -> bool:
        flagged = self._bibliography.get(id(chunk))
        if flagged is None:
            flagged = is_bibliography_passage(chunk.text)
            self._bibliography[id(chunk)] = flagged
        return flagged

    def search(
        self,
        query: str,
        query_vector: np.ndarray | None,
        *,
        top_k: int = 12,
        hybrid_alpha: float = REMOTE_HYBRID_WEIGHT,
        normalize_notation: bool = False,
        skip_reference_passages: bool = False,
        filter_refs: set[tuple[int, str]] | None = None,
    ) -> SearchResponse:
        """Hybrid search over metadata and passages, as the plugin's ``scoreSearch`` in ``hybrid`` mode."""
        query = js_trim(query or "")
        top_k = max(1, min(50, top_k))
        alpha = max(0.0, min(1.0, hybrid_alpha))
        if not query:
            return SearchResponse([], False, False, len(self.items), len(self.chunks))

        usable_query = None if alpha == 0 or query_vector is None else _normalize(np.asarray(query_vector))
        fold_digits = should_fold_digits(query, normalize_notation)
        query_is_cjk = has_cjk(query)

        items = [item for item in self.items if filter_refs is None or item.ref in filter_refs]
        chunks = [chunk for chunk in self.chunks if filter_refs is None or chunk.ref in filter_refs]
        if skip_reference_passages:
            chunks = [chunk for chunk in chunks if not self._is_bibliography(chunk)]

        item_texts = [self._item_text(item, fold_digits) for item in items]
        chunk_texts = [self._chunk_text(chunk, fold_digits) for chunk in chunks]
        vocabulary: set[str] = set()
        for prepared in (*item_texts, *chunk_texts):
            vocabulary.update(prepared.doc_tokens)
            vocabulary.update(prepared.title_tokens)
        scorer = LexicalScorer(query, fold_digits, index_vocabulary=vocabulary)

        item_sems = _cosines(usable_query, [item.vector for item in items]) if usable_query is not None else [None] * len(items)
        chunk_sems = _cosines(usable_query, [c.vector for c in chunks]) if usable_query is not None else [None] * len(chunks)
        vector_search_used = False
        lexical_fallback_used = False

        # 1. Metadata.
        meta_scores: dict[tuple[int, str], tuple[float, float, bool, bool]] = {}
        for item, prepared, raw in zip(items, item_texts, item_sems):
            semantic = 0.0
            compatible = raw is not None
            if compatible:
                semantic = max(0.0, min(1.0, raw))
                vector_search_used = True
            lexical = scorer.score(prepared)
            cross_lingual = compatible and semantic >= 0.38 and query_is_cjk != has_cjk(item.title)
            meta_scores[item.ref] = (semantic, lexical, cross_lingual, compatible)

        # 2. Passages.
        chunks_by_parent: dict[tuple[int, str], list[ChunkHit]] = {}
        for chunk, prepared, raw in zip(chunks, chunk_texts, chunk_sems):
            semantic = 0.0
            compatible = raw is not None
            if compatible:
                semantic = max(0.0, min(1.0, raw))
                vector_search_used = True
            lexical = scorer.score(prepared)
            if not compatible and lexical > 0:
                lexical_fallback_used = True
            # Prune clearly irrelevant passages early.
            if alpha * semantic < 0.04 and semantic < 0.12 and lexical <= 0:
                continue
            chunks_by_parent.setdefault(chunk.ref, []).append(ChunkHit(chunk, semantic, lexical))

        if not vector_search_used and (meta_scores or chunks_by_parent):
            lexical_fallback_used = True

        # 3. Stretch the semantic range so dense scores blend cleanly with lexical ones.
        raw_min = float("inf")
        raw_max = float("-inf")
        raw_count = 0
        for semantic, _lexical, _cross, compatible in meta_scores.values():
            if compatible:
                raw_min = min(raw_min, semantic)
                raw_max = max(raw_max, semantic)
                raw_count += 1
        for hits in chunks_by_parent.values():
            strongest = max((hit.semantic_score for hit in hits), default=0.0)
            strongest = max(0.0, strongest)
            if strongest > 0:
                raw_min = min(raw_min, strongest)
                raw_max = max(raw_max, strongest)
                raw_count += 1
        min_sem = raw_min if raw_count > 1 else 0.0
        max_sem = raw_max if raw_count > 0 else 1.0
        sem_span = max(0.08, max_sem - min_sem)

        def stretch(raw: float) -> float:
            if raw <= 0:
                return 0.0
            rel = max(0.0, min(1.0, (raw - min_sem) / sem_span))
            return 0.55 * raw + 0.45 * rel

        lexical_weight = 1 - alpha if vector_search_used else 1.0

        def blend(semantic: float, lexical: float) -> float:
            return alpha * stretch(semantic) + lexical_weight * lexical

        for hits in chunks_by_parent.values():
            for hit in hits:
                hit.score = blend(hit.semantic_score, hit.lexical_score)
            # Stable sort, like JavaScript's, keeps index order among equal scores.
            hits.sort(key=lambda hit: -hit.score)

        # 4. One result per item, combining its metadata with its best passage.
        candidate_refs = list(dict.fromkeys([*meta_scores.keys(), *chunks_by_parent.keys()]))
        results: list[SearchHit] = []
        for ref in candidate_refs:
            item = self.items_by_ref.get(ref)
            if item is None:
                continue
            meta = meta_scores.get(ref)
            chunk_list = chunks_by_parent.get(ref, [])
            best = chunk_list[0] if chunk_list else None
            cross_lingual = meta[2] if meta else False

            meta_sem = meta[0] if meta else 0.0
            meta_lex = meta[1] if meta else 0.0
            meta_total = blend(meta_sem, meta_lex)
            chunk_sem = best.semantic_score if best else 0.0
            chunk_lex = best.lexical_score if best else 0.0
            chunk_total = best.score if best else 0.0
            semantic_score = max(meta_sem, chunk_sem)
            lexical_score = max(meta_lex, chunk_lex)
            strongest = max(meta_total, chunk_total)
            corroboration = min(meta_total, chunk_total)
            final_score = 0.65 * strongest + 0.35 * corroboration
            if best and query_is_cjk != has_cjk(best.chunk.text) and best.semantic_score >= 0.38:
                cross_lingual = True

            # In lexical-only search (or with no semantic weight), drop records without matching words.
            if (not vector_search_used or alpha == 0) and lexical_score <= 0:
                continue
            if vector_search_used and alpha == 1 and final_score <= 0:
                continue
            # Even with vectors, drop the obviously irrelevant tail.
            if vector_search_used and final_score <= 0.05 and lexical_score <= 0 and semantic_score < 0.15:
                continue
            results.append(SearchHit(
                item=item,
                score=min(1.0, max(0.0, final_score)),
                semantic_score=semantic_score,
                lexical_score=lexical_score,
                cross_lingual_matched=cross_lingual,
                best_chunk=best,
                extra_hits=chunk_list[1:4],
                extra_hits_count=max(0, len(chunk_list) - 1),
            ))

        results.sort(key=lambda hit: (-hit.score, -hit.semantic_score, -hit.lexical_score))
        return SearchResponse(
            hits=results[:top_k],
            vector_search_used=vector_search_used,
            lexical_fallback_used=lexical_fallback_used,
            total_indexed_items=len(self.items),
            total_indexed_chunks=len(self.chunks),
        )

    def find_similar_items(
        self,
        ref: tuple[int, str],
        *,
        top_k: int = 5,
        filter_refs: set[tuple[int, str]] | None = None,
        normalize_notation: bool = False,
    ) -> list[tuple[SearchItem, float]] | None:
        """Items whose metadata resembles the given item's (``findSimilarItems``); None if it is not indexed."""
        source = self.items_by_ref.get(ref)
        if source is None:
            return None
        top_k = max(1, min(20, top_k))
        scored: list[tuple[SearchItem, float]] = []
        candidates = [item for item in self.items
                      if item.ref != ref and (filter_refs is None or item.ref in filter_refs)]
        if source.vector is not None:
            sims = _cosines(source.vector, [item.vector for item in candidates])
            for item, raw in zip(candidates, sims):
                if raw is None:
                    continue
                similarity = max(0.0, min(1.0, raw))
                if similarity > 0.2:
                    scored.append((item, similarity))
        elif source.title:
            tags = " ".join(source.tags)
            fold_digits = should_fold_digits(f"{source.title} {tags}", normalize_notation)
            scorer = LexicalScorer(source.title, fold_digits, tags)
            for item in candidates:
                lexical = scorer.score(prepare_lexical_text(
                    title=item.title,
                    meta=f"{item.creators} {' '.join(item.tags)}",
                    body=item.abstract_note,
                    fold_digits=fold_digits,
                ))
                if lexical > 0.12:
                    scored.append((item, lexical))
        scored.sort(key=lambda entry: -entry[1])
        return scored[:top_k]
