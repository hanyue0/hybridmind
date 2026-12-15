"""D6 测试：引用含金量/被引上下文与 Future Work 语义去重/时间线。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np

from app.agent import RuleBasedPlanner, collect_evidence
from app.graph import CitationGraph
from app.graph.citation_context import (
    annotate_edges,
    clean_pdf_text,
    edge_contexts,
    extract_contexts_for_entries,
    quality_for_edge,
    section_weight,
)
from app.rag.references import _entry_fields
from app.rag.parser import Chunk, Paper
from app.tools import ToolRegistry
from app.tools.future import (
    DEFAULT_FUTURE_CACHE,
    build_future_work_data,
    cluster_items,
    future_items_from_cache,
    load_future_work,
    resolve_clusters,
    selected_paper_names,
)
from app.tools.insights import register_insight_tools


def _paper(name: str, chunks: list[Chunk], references: list[dict] | None = None) -> Paper:
    return Paper(
        name=name,
        path="",
        n_pages=max((chunk.page for chunk in chunks), default=1),
        chunks=chunks,
        references=list(references or []),
    )


class _FakeEmbedder:
    model_name = "fake-keyword-embedder"

    def embed_passages(self, texts, batch_size=16):
        rows = []
        for text in texts:
            low = str(text).lower()
            if "retrieval" in low:
                rows.append([1.0, 0.0, 0.0])
            elif "cuda" in low:
                rows.append([0.0, 1.0, 0.0])
            else:
                rows.append([0.0, 0.0, 1.0])
        matrix = np.asarray(rows, dtype=np.float32)
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
        return matrix / norms


class _FakeVectorCache:
    def __init__(self, embedder=None):
        self.embedder = embedder or _FakeEmbedder()

    def vectors_for(self, texts, batch_size=16):
        return self.embedder.embed_passages(texts, batch_size=batch_size)


class ReferenceYearFixTest(unittest.TestCase):
    def test_year_ignores_arxiv_identifier(self):
        fields = _entry_fields("Alice Author. A paper. 2020. ArXiv, abs/1910.10683.")
        self.assertEqual(fields["year"], 2020)
        self.assertEqual(fields["arxiv_id"], "1910.10683")

    def test_year_ignores_url(self):
        fields = _entry_fields(
            "Bob Builder. Another paper. 2019. https://arxiv.org/abs/2005.14165"
        )
        self.assertEqual(fields["year"], 2019)


class CitationContextTest(unittest.TestCase):
    def _target(self):
        return {
            "name": "bert",
            "title": "BERT",
            "authors": "J. Devlin, M.-W. Chang, K. Lee, K. Toutanova",
            "year": 2018,
        }

    def test_numeric_marker_and_section_sorting(self):
        entries = [
            {
                "index": 1,
                "label": "8",
                "year": 2019,
                "raw": "[8] Jacob Devlin et al. BERT. 2019.",
            }
        ]
        chunks = [
            Chunk("S1", 2, "We build on BERT [8] and apply it to retrieval.", section="Methods"),
            Chunk("S2", 1, "Recent work [8] shows strong results.", section="Introduction"),
            Chunk("S3", 3, "We compare with [8] on three datasets.", section="Results"),
        ]
        contexts = extract_contexts_for_entries(chunks, entries, self._target(), limit=4)
        self.assertEqual(len(contexts), 3)
        self.assertEqual(contexts[0]["section"], "Methods")
        self.assertEqual(contexts[0]["match_kind"], "numeric")
        self.assertEqual({row["match_label"] for row in contexts}, {"[8]"})

    def test_author_year_and_two_authors(self):
        entries = [
            {
                "index": 1,
                "label": "",
                "year": 2019,
                "raw": "Jacob Devlin, Ming-Wei Chang, Kenton Lee, and Kristina Toutanova. 2019. BERT.",
            }
        ]
        chunks = [
            Chunk("S1", 1, "We use BERT (Devlin et al., 2018) as the encoder.", section="Methods")
        ]
        contexts = extract_contexts_for_entries(chunks, entries, self._target(), limit=2)
        self.assertEqual(len(contexts), 1)
        self.assertEqual(contexts[0]["match_kind"], "author_year")

        two_author_entries = [
            {
                "index": 1,
                "label": "",
                "year": 2020,
                "raw": "Gautier Izacard and Edouard Grave. 2020. Leveraging passage retrieval.",
            }
        ]
        two_author_target = {
            "title": "FiD",
            "authors": "G. Izacard, E. Grave",
            "year": 2020,
        }
        two_chunks = [
            Chunk("S2", 2, "Recent work (Izacard and Grave, 2020) combines passages.", section="Related Work")
        ]
        contexts = extract_contexts_for_entries(
            two_chunks, two_author_entries, two_author_target, limit=2
        )
        self.assertEqual(len(contexts), 1)
        self.assertIn("Izacard and Grave", contexts[0]["sentence"])

    def test_dehyphenates_broken_author_names(self):
        self.assertIn("Raffel", clean_pdf_text("T5 (Raf- fel et al., 2019) is used."))
        entries = [
            {
                "index": 1,
                "label": "",
                "year": 2019,
                "raw": "Colin Raffel et al. 2019. Exploring the limits.",
            }
        ]
        target = {"title": "T5", "authors": "C. Raffel, N. Shazeer", "year": 2019}
        chunks = [Chunk("S1", 1, "We build on T5 (Raf- fel et al., 2019) for transfer.", section="Methods")]
        contexts = extract_contexts_for_entries(chunks, entries, target, limit=2)
        self.assertEqual(len(contexts), 1)

    def test_reference_only_and_quality(self):
        entries = [
            {"index": 1, "label": "", "year": 2019, "raw": "Jacob Devlin et al. 2019. BERT."}
        ]
        chunks = [Chunk("S1", 1, "We use transformers for retrieval.", section="Methods")]
        contexts = extract_contexts_for_entries(chunks, entries, self._target(), limit=2)
        self.assertEqual(contexts, [])
        reference_only = quality_for_edge([], target_pagerank=0.1, max_pagerank=0.2)
        self.assertEqual(reference_only["label"], "reference_only")
        self.assertTrue(reference_only["perfunctory"])
        substantive = quality_for_edge(
            [
                {
                    "section": "Methods",
                    "section_weight": section_weight("Methods"),
                    "sentence": "A sufficiently long sentence about the method. " * 3,
                }
            ],
            target_pagerank=0.1,
            max_pagerank=0.2,
        )
        background = quality_for_edge(
            [
                {
                    "section": "Introduction",
                    "section_weight": section_weight("Introduction"),
                    "sentence": "A short related-work mention.",
                }
            ],
            target_pagerank=0.1,
            max_pagerank=0.2,
        )
        self.assertEqual(substantive["label"], "substantive")
        self.assertFalse(substantive["perfunctory"])
        self.assertEqual(background["label"], "background")
        self.assertTrue(background["perfunctory"])
        self.assertGreater(substantive["score"], background["score"])
        self.assertGreater(background["score"], reference_only["score"])

    def test_annotate_edges_adds_context_and_source_paper(self):
        source = _paper(
            "src",
            [
                Chunk("S1", 2, "We build on BERT [8] for retrieval.", section="Methods"),
            ],
            [
                {
                    "index": 1,
                    "label": "8",
                    "year": 2019,
                    "raw": "[8] Jacob Devlin et al. BERT. 2019.",
                }
            ],
        )
        papers_by_name = {
            "src": {
                "name": "src",
                "arxiv": "1111.00001",
                "base_arxiv": "1111.00001",
                "title": "Source",
                "year": 2020,
            },
            "tgt": {
                "name": "tgt",
                "arxiv": "2222.00002",
                "base_arxiv": "2222.00002",
                "title": "BERT",
                "authors": "J. Devlin, M.-W. Chang",
                "year": 2018,
            },
        }
        edges = [
            {
                "source": "1111.00001",
                "target": "2222.00002",
                "source_papers": ["src"],
                "target_papers": ["tgt"],
                "reference_indices": [1],
                "mentions": 1,
                "weight": 1.0,
                "source_title": "Source",
                "target_title": "BERT",
            }
        ]
        rows = annotate_edges(
            edges,
            papers_by_name,
            lambda name: source,
            pagerank={"1111.00001": 0.1, "2222.00002": 0.2},
        )
        self.assertEqual(rows[0]["intext_mentions"], 1)
        self.assertEqual(rows[0]["contexts"][0]["paper"], "src")
        self.assertEqual(rows[0]["quality_label"], "substantive")
        self.assertEqual(rows[0]["sections"], ["Methods"])
        self.assertFalse(rows[0]["perfunctory"])


class CitationGraphMetadataTest(unittest.TestCase):
    def _graph(self):
        graph = CitationGraph()
        graph.add_work(
            {"name": "a", "arxiv": "1111.00001", "title": "A", "year": 2020}
        )
        graph.add_work(
            {"name": "b", "arxiv": "2222.00002", "title": "B", "year": 2021}
        )
        graph.add_work(
            {"name": "c", "arxiv": "3333.00003", "title": "C", "year": 2022}
        )
        graph.add_citation(
            "1111.00001",
            "2222.00002",
            quality_score=88.0,
            quality_label="substantive",
            perfunctory=False,
            intext_mentions=3,
            mentions=2,
            sections=["Methods"],
            reference_indices=[1],
            intext_contexts=[
                {"sentence": "ctx", "page": 2, "section": "Methods", "chunk_id": "S1"}
            ],
            contexts=[
                {"sentence": "ctx", "page": 2, "section": "Methods", "chunk_id": "S1"}
            ],
        )
        graph.add_citation(
            "3333.00003",
            "2222.00002",
            quality_score=12.0,
            quality_label="reference_only",
            perfunctory=True,
            intext_mentions=0,
            mentions=1,
            sections=[],
            reference_indices=[2],
            contexts=[],
        )
        return graph

    def test_neighbors_filters_and_contexts(self):
        graph = self._graph()
        all_rows = graph.neighbors("2222.00002", "cited_by", limit=10)
        self.assertEqual(len(all_rows["neighbors"]), 2)
        strong = graph.neighbors(
            "2222.00002",
            "cited_by",
            limit=10,
            min_quality=50,
            exclude_perfunctory=True,
            with_contexts=True,
        )
        self.assertEqual([row["id"] for row in strong["neighbors"]], ["1111.00001"])
        self.assertEqual(strong["neighbors"][0]["quality_score"], 88.0)
        self.assertEqual(strong["neighbors"][0]["contexts"][0]["chunk_id"], "S1")

    def test_node_info_and_edge_metadata(self):
        graph = self._graph()
        info = graph.node_info("2222.00002")
        self.assertEqual(info["in_degree"], 2)
        self.assertEqual(info["out_degree"], 0)
        self.assertIn("pagerank", info)
        edges = graph.edges()
        self.assertTrue(any(row.get("quality_label") == "substantive" for row in edges))
        self.assertTrue(any(row.get("contexts") for row in edges))
        summary = graph.summary()
        self.assertIn("top_pagerank", summary)
        self.assertIn("top_degree", summary)
        self.assertIn("top_betweenness", summary)


class _FakeStore:
    def __init__(self, papers):
        self.papers = papers

    def load(self, name):
        if name not in self.papers:
            raise FileNotFoundError(name)
        return self.papers[name]


class _FakeIndex:
    def __init__(self, papers, manifests):
        self.store = _FakeStore(papers)
        self.by_name = manifests

    def available_names(self):
        return list(self.by_name)


def _manifest(name, arxiv, title, year, authors="") -> dict:
    return {
        "name": name,
        "arxiv": arxiv,
        "base_arxiv": arxiv,
        "title": title,
        "authors": authors,
        "year": year,
        "version": "latest",
    }


class _D6ToolIndexTest(unittest.TestCase):
    def _bundle(self, future_cache_path=None):
        source = _paper(
            "a",
            [
                Chunk("S1", 2, "We build on B [1] in the method.", section="Methods"),
                Chunk("S2", 1, "Related work cites B [1].", section="Introduction"),
            ],
            [{"index": 1, "label": "1", "year": 2020, "raw": "[1] B. 2020."}],
        )
        target = _paper(
            "b",
            [Chunk("T1", 1, "We propose method B.", section="Abstract")],
            [],
        )
        index = _FakeIndex(
            {"a": source, "b": target},
            {
                "a": _manifest("a", "1111.00001", "Paper A", 2020),
                "b": _manifest("b", "2222.00002", "Paper B", 2021, "A. Author"),
            },
        )
        graph = CitationGraph()
        graph.add_work(index.by_name["a"])
        graph.add_work(index.by_name["b"])
        graph.add_citation(
            "1111.00001",
            "2222.00002",
            quality_score=70.0,
            quality_label="substantive",
            perfunctory=False,
            intext_mentions=2,
            mentions=1,
            sections=["Methods"],
            contexts=[
                {
                    "paper": "a",
                    "chunk_id": "S1",
                    "page": 2,
                    "section": "Methods",
                    "sentence": "We build on B [1] in the method.",
                }
            ],
        )
        registry = ToolRegistry()
        register_insight_tools(
            registry, index, graph, future_cache_path=future_cache_path
        )
        return registry

    def test_graph_rank_and_citation_context_tools(self):
        registry = self._bundle()
        rank = registry.execute("graph_rank", {"method": "pagerank", "top_k": 2})
        self.assertTrue(rank.ok, rank.error)
        self.assertEqual(rank.data["rows"][0]["id"], "2222.00002")
        self.assertIn("reason", rank.data["rows"][0])

        context = registry.execute(
            "citation_context", {"paper": "a", "target": "b", "direction": "references"}
        )
        self.assertTrue(context.ok, context.error)
        self.assertEqual(context.data["count"], 1)
        edge = context.data["edges"][0]
        self.assertEqual(edge["contexts"][0]["chunk_id"], "S1")
        self.assertEqual(edge["quality_score"], 70.0)

        filtered = registry.execute(
            "graph_neighbors", {"paper": "b", "min_quality": 65}
        )
        self.assertTrue(filtered.ok, filtered.error)
        self.assertEqual(len(filtered.data["neighbors"]), 1)

    def test_new_tools_are_citable_evidence(self):
        registry = self._bundle()
        rank = registry.execute("graph_rank", {"method": "pagerank", "top_k": 2})
        context = registry.execute("citation_context", {"paper": "a"})
        evidence = collect_evidence(
            [
                {"tool": "graph_rank", "ok": True, "data": rank.data},
                {"tool": "citation_context", "ok": True, "data": context.data},
            ]
        )
        sections = {item.section for item in evidence}
        self.assertIn("citation_rank", sections)
        self.assertIn("Methods", sections)
        self.assertTrue(any(item.chunk_id.startswith("graph:rank:") for item in evidence))
        self.assertTrue(any(item.chunk_id == "S1" for item in evidence))

    def test_future_work_uses_cache_and_excludes_resolved(self):
        payload = {
            "description": "test",
            "version": 1,
            "embedding_model": "fake",
            "similarity_threshold": 0.72,
            "resolved_threshold": 0.62,
            "mode": "embedding",
            "resolved_mode": "embedding",
            "item_count": 2,
            "cluster_count": 2,
            "resolved_count": 1,
            "clusters": [
                {
                    "cluster_id": "F1",
                    "text": "Future work on retrieval from later paper.",
                    "variants": [
                        {
                            "paper": "a",
                            "title": "Paper A",
                            "year": 2020,
                            "base_arxiv": "1111.00001",
                            "chunk_id": "S1",
                            "page": 2,
                            "section": "Future Work",
                            "text": "Future work on retrieval.",
                            "score": 6.0,
                            "kind": "future_section",
                        }
                    ],
                    "count": 1,
                    "year_min": 2020,
                    "year_max": 2020,
                    "status": "resolved",
                    "resolved_by": [
                        {"paper": "b", "title": "Paper B", "year": 2023, "similarity": 0.8}
                    ],
                    "nearest_later": {
                        "paper": "b",
                        "title": "Paper B",
                        "year": 2023,
                        "similarity": 0.8,
                    },
                },
                {
                    "cluster_id": "F2",
                    "text": "Future work on CUDA kernels.",
                    "variants": [
                        {
                            "paper": "b",
                            "title": "Paper B",
                            "year": 2021,
                            "base_arxiv": "2222.00002",
                            "chunk_id": "T1",
                            "page": 1,
                            "section": "Future Work",
                            "text": "Future work on CUDA kernels.",
                            "score": 6.0,
                            "kind": "future_section",
                        }
                    ],
                    "count": 1,
                    "year_min": 2021,
                    "year_max": 2021,
                    "status": "open",
                    "resolved_by": [],
                    "nearest_later": {
                        "paper": "b",
                        "title": "Paper B",
                        "year": 2023,
                        "similarity": 0.1,
                    },
                },
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "future.json"
            cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            registry = self._bundle(future_cache_path=cache_path)

            excluded = registry.execute("future_work", {"paper": "a"})
            self.assertTrue(excluded.ok, excluded.error)
            self.assertEqual(excluded.data["mode"], "semantic_dedup")
            self.assertEqual(excluded.data["count"], 0)
            self.assertEqual(excluded.data["excluded_resolved"], 1)

            included = registry.execute(
                "future_work", {"paper": "a", "exclude_resolved": False}
            )
            self.assertTrue(included.ok, included.error)
            self.assertEqual(included.data["count"], 1)
            self.assertEqual(included.data["items"][0]["status"], "resolved")

            open_item = registry.execute("future_work", {"paper": "b"})
            self.assertTrue(open_item.ok, open_item.error)
            self.assertEqual(open_item.data["count"], 1)
            self.assertEqual(open_item.data["items"][0]["cluster_id"], "F2")


class FutureWorkD6Test(unittest.TestCase):
    def test_cluster_items_merges_semantic_paraphrase(self):
        items = [
            {"paper": "a", "title": "A", "year": 2020, "text": "retrieval augmented memory", "score": 4.0},
            {"paper": "b", "title": "B", "year": 2021, "text": "retrieval augmented memory method", "score": 3.0},
            {"paper": "c", "title": "C", "year": 2022, "text": "writing cuda kernels", "score": 4.0},
        ]
        embedder = _FakeEmbedder()
        clusters, mode = cluster_items(
            items, threshold=0.72, embedder=embedder, vector_cache=_FakeVectorCache(embedder)
        )
        self.assertEqual(mode, "embedding")
        self.assertEqual(len(clusters), 2)
        merged = [row for row in clusters if row["count"] == 2]
        self.assertEqual(len(merged), 1)
        self.assertEqual(set(merged[0]["papers"]), {"a", "b"})

    def test_resolve_clusters_uses_only_later_papers(self):
        items = [
            {
                "paper": "a",
                "title": "A",
                "year": 2020,
                "text": "retrieval augmented generation",
                "score": 4.0,
            }
        ]
        embedder = _FakeEmbedder()
        cache = _FakeVectorCache(embedder)
        clusters, _ = cluster_items(
            items, threshold=0.72, embedder=embedder, vector_cache=cache
        )
        works = [
            {
                "paper": "old",
                "base_arxiv": "old",
                "title": "Old retrieval work",
                "year": 2019,
                "abstract": "retrieval augmented",
            },
            {
                "paper": "new",
                "base_arxiv": "new",
                "title": "New retrieval work",
                "year": 2023,
                "abstract": "retrieval augmented generation solved",
            },
        ]
        rows, mode = resolve_clusters(
            clusters, works, threshold=0.62, embedder=embedder, vector_cache=cache
        )
        self.assertEqual(mode, "embedding")
        self.assertEqual(rows[0]["status"], "resolved")
        self.assertEqual(rows[0]["resolved_by"][0]["paper"], "new")
        self.assertNotEqual(rows[0]["resolved_by"][0]["paper"], "old")
        self.assertEqual(rows[0]["nearest_later"]["paper"], "new")

    def test_build_future_work_data_pipeline(self):
        papers = {
            "a": _paper(
                "a",
                [
                    Chunk(
                        "S1",
                        1,
                        "We plan to study retrieval augmented generation with sparse memory in future work.",
                        section="Future Work",
                    )
                ],
            ),
            "b": _paper(
                "b",
                [
                    Chunk(
                        "T1",
                        1,
                        "Future work will investigate retrieval-augmented generation using sparse memory.",
                        section="Future Work",
                    )
                ],
            ),
            "c": _paper(
                "c",
                [
                    Chunk(
                        "U1",
                        1,
                        "We present retrieval augmented generation with sparse memory and achieve strong results.",
                        section="Abstract",
                    )
                ],
            ),
        }
        manifests = {
            "a": _manifest("a", "1111.00001", "Paper A", 2020),
            "b": _manifest("b", "2222.00002", "Paper B", 2022),
            "c": _manifest("c", "3333.00003", "Paper C", 2023),
        }
        index = _FakeIndex(papers, manifests)
        embedder = _FakeEmbedder()
        data = build_future_work_data(
            index,
            per_paper=4,
            similarity_threshold=0.72,
            resolved_threshold=0.62,
            embedder=embedder,
            vector_cache=_FakeVectorCache(embedder),
        )
        self.assertEqual(data["item_count"], 2)
        self.assertEqual(data["cluster_count"], 1)
        self.assertEqual(data["resolved_count"], 1)
        cluster = data["clusters"][0]
        self.assertEqual(cluster["count"], 2)
        self.assertEqual(cluster["year_max"], 2022)
        self.assertEqual(cluster["resolved_by"][0]["paper"], "c")

    def test_meta_sentences_are_filtered(self):
        paper = _paper(
            "a",
            [
                Chunk(
                    "S1",
                    1,
                    "We hope our work inspires future work in this direction. "
                    "We plan to investigate retrieval and agent memory in future work.",
                    section="Future Work",
                )
            ],
        )
        index = _FakeIndex(
            {"a": paper}, {"a": _manifest("a", "1111.00001", "Paper A", 2020)}
        )
        from app.tools.future import extract_future_items

        items = extract_future_items(index, "a", limit=4)
        self.assertTrue(items)
        self.assertTrue(all("inspire" not in item["text"] for item in items))

    def test_version_dedup_keeps_latest(self):
        papers = {}
        manifests = {}
        for name, arxiv, base, version in (
            ("a_v1", "1111.00001v1", "1111.00001", "v1"),
            ("a_v2", "1111.00001v2", "1111.00001", "v2"),
            ("b", "2222.00002", "2222.00002", "latest"),
        ):
            papers[name] = _paper(name, [Chunk("S1", 1, "text", section="Abstract")])
            manifests[name] = {
                **_manifest(name, arxiv, "A" if name.startswith("a") else "B", 2020),
                "base_arxiv": base,
                "version": version,
            }
        index = _FakeIndex(papers, manifests)
        names = selected_paper_names(index, dedupe_versions=True)
        self.assertIn("a_v2", names)
        self.assertNotIn("a_v1", names)


class D6EvidenceTest(unittest.TestCase):
    def test_future_work_evidence_not_shadowed_by_search_chunk(self):
        observations = [
            {
                "tool": "search_corpus",
                "ok": True,
                "data": {
                    "hits": [
                        {
                            "paper": "a",
                            "chunk_id": "S1",
                            "title": "A",
                            "page": 1,
                            "section": "Methods",
                            "text": "A raw chunk.",
                            "score": 0.91,
                        }
                    ]
                },
            },
            {
                "tool": "future_work",
                "ok": True,
                "data": {
                    "mode": "semantic_dedup",
                    "items": [
                        {
                            "paper": "a",
                            "chunk_id": "S1",
                            "cluster_id": "F1",
                            "title": "A",
                            "page": 1,
                            "section": "Future Work",
                            "text": "Future work on retrieval.",
                            "status": "open",
                            "cluster_size": 2,
                            "nearest_later": {
                                "title": "Later paper",
                                "year": 2023,
                                "similarity": 0.5,
                            },
                        }
                    ],
                },
            },
        ]
        evidence = collect_evidence(observations)
        sections = [item.section for item in evidence]
        self.assertIn("Methods", sections)
        self.assertIn("Future Work", sections)
        future = [item for item in evidence if item.section == "Future Work"][0]
        self.assertIn("时间线提示", future.text)
        self.assertEqual(future.score, 0.97)


class D6PlannerTest(unittest.TestCase):
    def test_rule_planner_uses_graph_rank_and_future_work(self):
        planner = RuleBasedPlanner({"search_corpus", "graph_rank", "future_work"})
        rank_plan = planner.plan("这个领域有哪些基石论文")
        self.assertEqual(rank_plan.steps[0].tool, "graph_rank")
        future_plan = planner.plan("跨论文看哪些 Future Work 方向重复出现")
        self.assertEqual(future_plan.steps[0].tool, "future_work")


class D6DataArtifactTest(unittest.TestCase):
    def test_citation_edges_have_context_and_quality(self):
        path = Path("data/papers/citation_edges.json")
        if not path.exists():
            self.skipTest("citation_edges.json 未生成")
        data = json.loads(path.read_text(encoding="utf-8"))
        edges = data.get("edges") or []
        self.assertEqual(data.get("edge_count"), len(edges))
        self.assertTrue(edges)
        self.assertTrue(all("quality_score" in row for row in edges))
        self.assertTrue(all("contexts" in row for row in edges))
        self.assertTrue(any(row.get("intext_mentions", 0) > 0 for row in edges))

    def test_future_work_cache_is_semantically_clustered(self):
        if not DEFAULT_FUTURE_CACHE.exists():
            self.skipTest("future_work.json 未生成")
        data = load_future_work(DEFAULT_FUTURE_CACHE)
        self.assertIsNotNone(data)
        self.assertGreater(data["item_count"], 0)
        self.assertLess(data["cluster_count"], data["item_count"])
        self.assertIn(data["mode"], ("embedding", "lexical"))
        self.assertTrue(all("nearest_later" in row for row in data["clusters"]))

    def test_future_items_from_cache_shape(self):
        cache = {
            "clusters": [
                {
                    "cluster_id": "F1",
                    "text": "x",
                    "variants": [
                        {
                            "paper": "a",
                            "base_arxiv": "1111.00001",
                            "text": "x",
                            "score": 6.0,
                            "year": 2020,
                        },
                        {
                            "paper": "c",
                            "base_arxiv": "3333.00003",
                            "text": "x variant",
                            "score": 5.0,
                            "year": 2022,
                        },
                    ],
                    "count": 2,
                    "year_min": 2020,
                    "year_max": 2020,
                    "status": "open",
                    "resolved_by": [],
                    "nearest_later": None,
                }
            ],
            "mode": "embedding",
            "resolved_mode": "embedding",
            "similarity_threshold": 0.72,
            "resolved_threshold": 0.62,
        }
        payload = future_items_from_cache(cache, paper="a", exclude_resolved=True)
        self.assertEqual(len(payload["items"]), 1)
        self.assertEqual(payload["items"][0]["cluster_size"], 2)
        self.assertTrue(payload["items"][0]["cross_paper_duplicate"])
        self.assertEqual(payload["items"][0]["paper_count"], 2)
        self.assertEqual(payload["items"][0]["nearest_later"], None)


if __name__ == "__main__":
    unittest.main()
