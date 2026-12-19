"""The Python ports must return what the plugin's TypeScript returns for the same input."""

from __future__ import annotations

import unittest

import numpy as np

from _support import plugin_parity

from zvlib import chunker, embedding, hashing, lexical, reference_passages, search
from zvlib.tokenizer import Tokenizer


class ChunkerParityTest(unittest.TestCase):
    def test_constants(self) -> None:
        constants = plugin_parity()["constants"]
        self.assertEqual(chunker.CHUNKER_VERSION, constants["chunker_version"])
        self.assertEqual(chunker.DEFAULT_PDF_CHUNK_SIZE, constants["default_chunk_size"])
        self.assertEqual(chunker.DEFAULT_PDF_CHUNK_OVERLAP, constants["default_chunk_overlap"])
        self.assertEqual(chunker.passage_layout_for(1024, 128), constants["passage_layout"])
        self.assertEqual(chunker.chunking_key_for(1024, 128, 64), constants["chunking_key"])

    def test_normalize_pdf_page_text(self) -> None:
        for case in plugin_parity()["normalize"]:
            self.assertEqual(chunker.normalize_pdf_page_text(case["raw"]), case["expected"])

    def test_build_snippet(self) -> None:
        for case in plugin_parity()["snippets"]:
            self.assertEqual(chunker.build_snippet(case["text"], case["max_chars"]), case["expected"])

    def test_chunk_document_pages(self) -> None:
        for number, case in enumerate(plugin_parity()["chunking"]):
            with self.subTest(case=number, layout=(case["chunk_size"], case["chunk_overlap"])):
                pages = chunker.pages_from_texts(case["raw_pages"], case["first_page_index"])
                self.assertEqual(
                    [{"page_index": p.page_index, "page_label": p.page_label, "text": p.text} for p in pages],
                    case["expected_pages"],
                )
                chunks = chunker.chunk_document_pages(
                    pages, item_key="ITEMKEY1", attachment_key="ATTKEY01", attachment_title="Full Text PDF",
                    chunk_size=case["chunk_size"], chunk_overlap=case["chunk_overlap"],
                )
                self.assertEqual([{
                    "chunk_id": c.chunk_id, "chunk_index": c.chunk_index, "page_index": c.page_index,
                    "page_label": c.page_label, "char_start": c.char_start, "char_end": c.char_end,
                    "text": c.text, "snippet": c.snippet,
                } for c in chunks], case["expected_chunks"])


class MetadataParityTest(unittest.TestCase):
    def test_metadata_text_and_hash(self) -> None:
        for case in plugin_parity()["metadata"]:
            fields = case["fields"]
            kwargs = dict(
                title=fields["title"], creators=fields["creators"], year=fields["year"],
                publication_title=fields["publicationTitle"], doi=fields["doi"], tags=fields["tags"],
                abstract_note=fields["abstractNote"],
            )
            self.assertEqual(chunker.compose_metadata_text(**kwargs), case["expected_text"])
            self.assertEqual(hashing.hash_metadata_fields(**kwargs), case["expected_hash"])

    def test_fnv1a64(self) -> None:
        for case in plugin_parity()["fnv"]:
            self.assertEqual(hashing.fnv1a64(case["text"]), case["expected"])

    def test_model_fingerprint(self) -> None:
        for case in plugin_parity()["fingerprints"]:
            self.assertEqual(hashing.build_model_fingerprint(case["engine"], case["model"], case["dim"]), case["expected"])


class LexicalParityTest(unittest.TestCase):
    def test_reference_passages(self) -> None:
        for case in plugin_parity()["reference_passages"]:
            self.assertEqual(reference_passages.is_bibliography_passage(case["text"]), case["expected"], case["text"])

    def test_tokenize(self) -> None:
        for case in plugin_parity()["tokenize"]:
            self.assertEqual(lexical.tokenize_for_lexical(case["text"]), case["expected"])

    def test_lexical_scores(self) -> None:
        for case in plugin_parity()["lexical_scores"]:
            fields = case["fields"]
            fold = lexical.should_fold_digits(case["query"], case["normalize_notation"])
            prepared = lexical.prepare_lexical_text(fields["title"], fields["meta"], fields["body"], fold)
            lazy = lexical.create_lexical_scorer(case["query"], fold)(prepared)
            eager = lexical.LexicalScorer(
                case["query"], fold, index_vocabulary=prepared.doc_tokens | prepared.title_tokens,
            ).score(prepared)
            self.assertAlmostEqual(lazy, case["expected"], places=12)
            self.assertAlmostEqual(eager, case["expected"], places=12)


def _index(fixture: dict) -> search.SearchIndex:
    def vector(values):
        return None if values is None else np.asarray(values, dtype=np.float32)

    items = [search.SearchItem(
        item_key=i["itemKey"], library_id=i["libraryID"], item_type=i["itemType"], title=i["title"],
        creators=i["creators"], year=i["year"], publication_title=i["publicationTitle"], doi=i["doi"], url=i["url"],
        tags=i["tags"], abstract_note=i["abstractNote"], vector=vector(i["vector"]), item_id=i["itemID"],
    ) for i in fixture["items"]]
    chunks = [search.SearchChunk(
        chunk_id=c["chunkId"], item_key=c["itemKey"], library_id=1, attachment_key=c["attachmentKey"],
        attachment_title=c["attachmentTitle"], chunk_index=c["chunkIndex"], page_index=c["pageIndex"],
        text=c["text"], snippet=c["snippet"], vector=vector(c["vector"]),
    ) for c in fixture["chunks"]]
    return search.SearchIndex(items, chunks)


class SearchParityTest(unittest.TestCase):
    def test_hybrid_search(self) -> None:
        fixture = plugin_parity()["search"]
        index = _index(fixture)
        for number, case in enumerate(fixture["searches"]):
            with self.subTest(case=number, query=case["query"], alpha=case["alpha"]):
                filter_refs = None if case["filter_keys"] is None else {(1, key) for key in case["filter_keys"]}
                query_vector = None if case["query_vector"] is None else np.asarray(case["query_vector"], np.float32)
                response = index.search(
                    case["query"], query_vector, top_k=case["top_k"], hybrid_alpha=case["alpha"],
                    normalize_notation=case["normalize_notation"],
                    skip_reference_passages=case["skip_reference_passages"], filter_refs=filter_refs,
                )
                expected = case["expected"]
                self.assertEqual(response.vector_search_used, expected["vector_search_used"])
                self.assertEqual(response.lexical_fallback_used, expected["lexical_fallback_used"])
                self.assertEqual([h.item.item_key for h in response.hits], [h["item_key"] for h in expected["hits"]])
                for hit, want in zip(response.hits, expected["hits"]):
                    self.assertAlmostEqual(hit.score, want["score"], places=5)
                    self.assertAlmostEqual(hit.semantic_score, want["semantic_score"], places=5)
                    self.assertAlmostEqual(hit.lexical_score, want["lexical_score"], places=12)
                    self.assertEqual(hit.cross_lingual_matched, want["cross_lingual"])
                    self.assertEqual(hit.best_chunk.chunk.chunk_id if hit.best_chunk else None, want["best_chunk"])
                    self.assertEqual([e.chunk.chunk_id for e in hit.extra_hits], want["extra_chunks"])
                    self.assertEqual(hit.extra_hits_count, want["extra_hits_count"])

    def test_find_similar_items(self) -> None:
        fixture = plugin_parity()["search"]
        index = _index(fixture)
        for case in fixture["similar"]:
            found = index.find_similar_items((1, case["item_key"]), top_k=6)
            self.assertEqual([item.item_key for item, _ in found], [e["item_key"] for e in case["expected"]])
            for (_, score), want in zip(found, case["expected"]):
                self.assertAlmostEqual(score, want["score"], places=5)


class EmbeddingParityTest(unittest.TestCase):
    def test_model_presets(self) -> None:
        expected = {p["id"]: p for p in plugin_parity()["constants"]["model_presets"]}
        self.assertEqual(set(embedding.MODEL_PRESETS), set(expected))
        for model_id, preset in embedding.MODEL_PRESETS.items():
            want = expected[model_id]
            self.assertEqual(
                (preset.dimensions, preset.onnx_file, preset.pooling, preset.max_seq_length),
                (want["dimensions"], want["onnx_file"], want["pooling"], want["max_seq_length"]),
            )

    def test_format_text_for_model(self) -> None:
        for case in plugin_parity()["formatting"]:
            self.assertEqual(
                embedding.format_text_for_model(case["text"], case["role"], case["model"]), case["expected"], case,
            )

    def test_tokenizers(self) -> None:
        for fixture in plugin_parity()["tokenizers"]:
            tokenizer = Tokenizer(fixture["config"])
            for case in fixture["cases"]:
                with self.subTest(tokenizer=fixture["name"], text=case["text"], max_length=case["max_length"]):
                    self.assertEqual(tokenizer.encode(case["text"], case["max_length"]), case["expected"])
            batch = fixture["batch"]
            input_ids, attention = tokenizer.encode_batch(batch["texts"], batch["max_length"])
            self.assertEqual(input_ids.shape, (len(batch["texts"]), batch["seq_length"]))
            self.assertEqual(input_ids.ravel().tolist(), batch["input_ids"])
            self.assertEqual(attention.ravel().tolist(), batch["attention_mask"])

    def test_embedding_profile_id(self) -> None:
        for case in plugin_parity()["profiles"]:
            self.assertEqual(
                embedding.embedding_profile_id(case["model"], case["max_seq_length"], case["revision"]), case["expected"],
            )


if __name__ == "__main__":
    unittest.main()
