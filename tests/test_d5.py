"""D5 测试：References 结构化、章节树工具、Dense+RRF 检索。"""

from __future__ import annotations

import tempfile
import unittest
import warnings
from pathlib import Path

import numpy as np
import pymupdf

import json

from app.agent import collect_evidence
from app.rag.embedding import EmbeddingCache
from app.rag.parser import Chunk, Paper
from app.rag.references import extract_references_from_pdf
from app.rag.retriever import Retriever
from app.tools import CorpusIndex, build_corpus_registry


def _write_ref_pdf(path: str, lines: list[tuple[float, float, str, float]]) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=600)
    for x, y, text, size in lines:
        page.insert_text((x, y), text, fontsize=size)
    doc.save(path)
    doc.close()


class ReferenceParsingTest(unittest.TestCase):
    def test_numbered_labels_and_appendix_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/numbered.pdf"
            _write_ref_pdf(
                path,
                [
                    (40, 50, "References", 14),
                    (40, 80, "[1] Alice Author. A Numbered Paper. arXiv:1111.22222, 2020.", 10),
                    (40, 95, "[2] Bob Builder. Another Paper. In Proc. of ACL, 2021.", 10),
                    (40, 120, "Appendix A: Extra Material", 14),
                    (40, 145, "This line must not be parsed as a reference.", 10),
                ],
            )
            entries = extract_references_from_pdf(path)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["label"], "1")
        self.assertEqual(entries[0]["arxiv_id"], "1111.22222")
        self.assertEqual(entries[0]["year"], 2020)
        self.assertNotIn("must not", " ".join(row["raw"] for row in entries))

    def test_alphanumeric_labels(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/labels.pdf"
            _write_ref_pdf(
                path,
                [
                    (40, 50, "REFERENCES", 14),
                    (40, 80, "[ADG+16] Marcin Author. Learning to Learn. 2016.", 10),
                    (40, 95, "[AI19] WeChat AI. A Lab Report. 2019.", 10),
                ],
            )
            entries = extract_references_from_pdf(path)
        self.assertEqual(len(entries), 2)
        self.assertEqual([row["label"] for row in entries], ["ADG+16", "AI19"])

    def test_unnumbered_hanging_indent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/hanging.pdf"
            _write_ref_pdf(
                path,
                [
                    (40, 50, "References", 14),
                    (40, 80, "Alan Turing. A paper about machines. arXiv:1111.22222, 1950.", 10),
                    (50, 93, "Continuation line of the first reference.", 10),
                    (40, 115, "Grace Hopper. Another paper. arXiv:3333.44444, 1953.", 10),
                    (50, 128, "Continuation line of the second reference.", 10),
                ],
            )
            entries = extract_references_from_pdf(path)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["arxiv_id"], "1111.22222")
        self.assertEqual(entries[1]["arxiv_id"], "3333.44444")
        self.assertIn("Continuation line", entries[0]["raw"])
        self.assertNotIn("Grace Hopper", entries[0]["raw"])

    def test_paper_from_dict_defaults_references(self):
        paper = Paper.from_dict(
            {"name": "x", "path": "", "n_pages": 1, "chunks": [], "outline": []}
        )
        self.assertEqual(paper.references, [])


class StructureToolTest(unittest.TestCase):
    def _registry(self):
        class Store:
            def load(self, name):
                return Paper(
                    name=name,
                    path="",
                    n_pages=3,
                    chunks=[
                        Chunk("S1", 1, "abstract text", section="Abstract"),
                        Chunk("S2", 2, "intro text", section="1 Introduction"),
                        Chunk("S3", 3, "more intro text", section="1 Introduction"),
                    ],
                    outline=[
                        {"level": 1, "title": "1 Introduction", "page": 2},
                    ],
                    references=[
                        {
                            "index": 1, "label": "1", "page": 3, "year": 2020,
                            "arxiv_id": "1111.00001", "url": "",
                            "raw": "[1] Alice. A Paper. arXiv:1111.00001, 2020.",
                        },
                        {
                            "index": 2, "label": "2", "page": 3, "year": None,
                            "arxiv_id": "", "url": "",
                            "raw": "[2] Bob. A Book. 2021.",
                        },
                    ],
                )

        class StoreWithNames(Store):
            def names(self):
                return ["a"]

        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "corpus.json"
            manifest.write_text(
                json.dumps(
                    {
                        "papers": [
                            {
                                "name": "a",
                                "arxiv": "1111.00001",
                                "base_arxiv": "1111.00001",
                                "title": "Paper A",
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            index = CorpusIndex(store=StoreWithNames(), manifest_path=manifest)
            return build_corpus_registry(index)

    def test_read_outline_and_references(self):
        registry = self._registry()
        outline = registry.execute("read_outline", {"paper": "a"})
        self.assertTrue(outline.ok, outline.error)
        self.assertEqual(outline.data["outline"][0]["title"], "1 Introduction")
        sections = outline.data["sections"]
        self.assertEqual(sections[0]["section"], "Abstract")
        self.assertEqual(sections[1]["chunk_count"], 2)
        self.assertEqual(outline.data["references_count"], 2)

        refs = registry.execute("read_references", {"paper": "a", "arxiv_only": True})
        self.assertTrue(refs.ok, refs.error)
        self.assertEqual(refs.data["filtered"], 1)
        self.assertEqual(refs.data["references"][0]["arxiv_id"], "1111.00001")

        page = registry.execute("read_references", {"paper": "a", "limit": 1, "offset": 1})
        self.assertTrue(page.ok, page.error)
        self.assertEqual(page.data["count"], 1)
        self.assertEqual(page.data["references"][0]["index"], 2)

    def test_new_tools_are_citable_evidence(self):
        registry = self._registry()
        outline = registry.execute("read_outline", {"paper": "a"})
        refs = registry.execute("read_references", {"paper": "a"})
        evidence = collect_evidence(
            [
                {"tool": "read_outline", "ok": True, "data": outline.data},
                {"tool": "read_references", "ok": True, "data": refs.data},
            ]
        )
        self.assertEqual(len(evidence), 2)
        self.assertEqual({item.section for item in evidence}, {"outline", "references"})
        self.assertTrue(all(item.chunk_id for item in evidence))


class _FakeEmbedder:
    model_name = "fake-embedder"

    def __init__(self, passages=None, query=None, fail_passages=False, fail_query=False):
        self.passages = passages or {}
        self.query = query
        self.fail_passages = fail_passages
        self.fail_query = fail_query
        self.embedded: list[str] = []

    def embed_passages(self, texts, batch_size=16):
        if self.fail_passages:
            raise RuntimeError("passage embed failed")
        self.embedded.extend(texts)
        rows = []
        for text in texts:
            vector = self.passages.get(text)
            if vector is None:
                vector = np.array([0.1, 0.1, 0.1], dtype=np.float32)
            rows.append(vector)
        matrix = np.asarray(rows, dtype=np.float32)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return matrix / norms

    def embed_query(self, text):
        if self.fail_query:
            raise RuntimeError("query embed failed")
        vector = self.query if self.query is not None else np.array([1.0, 0.0, 0.0], dtype=np.float32)
        return np.asarray(vector, dtype=np.float32) / max(1e-6, np.linalg.norm(vector))


class _Cache:
    def __init__(self, embedder):
        self.embedder = embedder

    def vectors_for(self, texts, batch_size=16):
        return self.embedder.embed_passages(texts, batch_size=batch_size)


class HybridRetrieverTest(unittest.TestCase):
    def _chunks(self):
        return [
            Chunk("S1", 1, "alpha beta gamma"),
            Chunk("S2", 2, "beta gamma delta"),
            Chunk("S3", 3, "epsilon zeta eta"),
        ]

    def test_rrf_fuses_both_rankings(self):
        embedder = _FakeEmbedder(
            passages={
                "alpha beta gamma": np.array([1.0, 0.0, 0.0], dtype=np.float32),
                "beta gamma delta": np.array([0.0, 1.0, 0.0], dtype=np.float32),
                "epsilon zeta eta": np.array([0.0, 0.0, 1.0], dtype=np.float32),
            },
            query=np.array([1.0, 0.0, 0.0], dtype=np.float32),
        )
        retriever = Retriever(
            self._chunks(),
            embedder=embedder,
            mode="hybrid",
            rrf_k=60,
            bm25_weight=1.5,
            dense_weight=1.0,
            vector_cache=_Cache(embedder),
        )
        self.assertEqual(retriever.effective_mode, "hybrid")
        hits = retriever.search("alpha", k=3)
        self.assertEqual(hits[0].chunk.id, "S1")
        self.assertEqual(hits[0].bm25_rank, 1)
        self.assertEqual(hits[0].dense_rank, 1)
        self.assertLessEqual(hits[0].score, 1.0)
        self.assertGreater(hits[0].score, hits[1].score)

    def test_dense_can_bring_second_candidate(self):
        embedder = _FakeEmbedder(
            passages={
                "alpha beta gamma": np.array([0.8, 0.2, 0.0], dtype=np.float32),
                "beta gamma delta": np.array([1.0, 0.0, 0.0], dtype=np.float32),
                "epsilon zeta eta": np.array([0.0, 0.0, 1.0], dtype=np.float32),
            },
            query=np.array([1.0, 0.0, 0.0], dtype=np.float32),
        )
        retriever = Retriever(
            self._chunks(),
            embedder=embedder,
            mode="hybrid",
            vector_cache=_Cache(embedder),
        )
        hits = retriever.search("alpha", k=2)
        self.assertEqual({hit.chunk.id for hit in hits}, {"S1", "S2"})
        self.assertTrue(any(hit.dense_rank == 1 for hit in hits))

    def test_embedding_failure_falls_back_to_bm25(self):
        embedder = _FakeEmbedder(fail_passages=True)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            retriever = Retriever(
                self._chunks(), embedder=embedder, mode="hybrid",
                vector_cache=_Cache(embedder),
            )
        self.assertEqual(retriever.effective_mode, "bm25")
        self.assertIn("passage embed failed", retriever.dense_error)
        self.assertEqual(retriever.search("alpha", k=1)[0].chunk.id, "S1")

    def test_query_failure_falls_back_per_request(self):
        embedder = _FakeEmbedder(
            passages={
                "alpha beta gamma": np.array([1.0, 0.0, 0.0], dtype=np.float32),
                "beta gamma delta": np.array([0.0, 1.0, 0.0], dtype=np.float32),
                "epsilon zeta eta": np.array([0.0, 0.0, 1.0], dtype=np.float32),
            },
            fail_query=True,
        )
        retriever = Retriever(
            self._chunks(), embedder=embedder, mode="hybrid",
            vector_cache=_Cache(embedder),
        )
        self.assertEqual(retriever.effective_mode, "hybrid")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            hits = retriever.search("alpha", k=2)
        self.assertEqual(hits[0].chunk.id, "S1")
        self.assertEqual(retriever.dense_fallbacks, 1)

    def test_embedding_cache_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "vectors.npz"
            embedder = _FakeEmbedder(
                passages={
                    "a": np.array([1.0, 0.0, 0.0], dtype=np.float32),
                    "b": np.array([0.0, 1.0, 0.0], dtype=np.float32),
                }
            )
            cache = EmbeddingCache(path, embedder)
            first = cache.vectors_for(["a", "b"])
            self.assertEqual(embedder.embedded, ["a", "b"])
            self.assertEqual(first.shape, (2, 3))
            reloaded_embedder = _FakeEmbedder()
            second_cache = EmbeddingCache(path, reloaded_embedder)
            second = second_cache.vectors_for(["a", "b"])
            self.assertEqual(reloaded_embedder.embedded, [])
            np.testing.assert_allclose(first, second)


if __name__ == "__main__":
    unittest.main()
