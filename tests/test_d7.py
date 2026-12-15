"""D7 测试：arXiv 检索、推荐、追踪缓存与下载/入库。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.agent import RuleBasedPlanner, collect_evidence
from app.rag.parser import Chunk, Paper
from app.tools import ToolRegistry, register_arxiv_tools
from app.tools.arxiv import (
    DEFAULT_TRACKING_CACHE,
    attach_external_latest,
    load_tracking_cache,
    parse_arxiv_feed,
    recommend_papers,
    search_arxiv,
    search_arxiv_grouped,
    select_query_terms,
    select_terms,
    validate_arxiv_id,
)
from app.tools.arxiv import keyword_expression
from app.tools.insights import register_insight_tools
from app.graph import CitationGraph

SAMPLE_XML = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <opensearch:totalResults>2</opensearch:totalResults>
  <entry>
    <id>http://arxiv.org/abs/2601.00001v2</id>
    <updated>2026-01-02T00:00:00Z</updated>
    <published>2026-01-01T00:00:00Z</published>
    <title>Efficient LoRA Adaptation</title>
    <summary>A new  method for  efficient LoRA adaptation.</summary>
    <author><name>Alice Author</name></author>
    <author><name>Bob Builder</name></author>
    <category term="cs.CL"/>
    <link href="http://arxiv.org/abs/2601.00001v2" rel="alternate" type="text/html"/>
    <link href="http://arxiv.org/pdf/2601.00001v2" rel="related" title="pdf" type="application/pdf"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2405.00002v1</id>
    <published>2024-05-02T00:00:00Z</published>
    <title>Greedy Decoding Revisited</title>
    <summary>We study decoding.</summary>
    <author><name>Carol Coder</name></author>
    <category term="cs.LG"/>
    <link href="http://arxiv.org/abs/2405.00002v1" rel="alternate" type="text/html"/>
  </entry>
</feed>
"""


def _paper(name: str, title: str, abstract: str, year: int = 2020) -> Paper:
    return Paper(
        name=name,
        path="",
        n_pages=1,
        chunks=[Chunk("S1", 1, abstract, section="Abstract")],
    )


class ArxivParsingTest(unittest.TestCase):
    def test_parse_feed(self):
        rows = parse_arxiv_feed(SAMPLE_XML)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["arxiv_id"], "2601.00001")
        self.assertEqual(rows[0]["version"], "v2")
        self.assertEqual(rows[0]["year"], 2026)
        self.assertEqual(rows[0]["title"], "Efficient LoRA Adaptation")
        self.assertEqual(rows[0]["authors"], ["Alice Author", "Bob Builder"])
        self.assertIn("pdf", rows[0]["pdf_url"])
        self.assertEqual(rows[1]["arxiv_id"], "2405.00002")

    def test_id_validation(self):
        self.assertEqual(validate_arxiv_id("1706.03762v7"), "1706.03762v7")
        with self.assertRaises(Exception):
            validate_arxiv_id("../../etc/passwd")
        with self.assertRaises(Exception):
            validate_arxiv_id("not-a-paper")

    def test_term_selection_and_expression(self):
        terms = select_terms("Attention Is All You Need: attention and transformer models", max_terms=5)
        self.assertEqual(terms[0], "attention")
        self.assertNotIn("all", terms)
        self.assertNotIn("need", terms)
        self.assertEqual(
            keyword_expression(["lora", "adaptation"], "or"),
            '(all:"lora" OR all:"adaptation")',
        )
        query_terms = select_query_terms("帮我找 2024 年以来关于 RAG joint training 的最新论文")
        self.assertIn("rag", query_terms)
        self.assertIn("joint", query_terms)
        self.assertIn("training", query_terms)

    def test_grouped_search_expands_rag_and_joint(self):
        captured = {}

        def fake_raw(expression, **kwargs):
            captured["expression"] = expression
            return {"query": expression, "results": [], "count": 0, "total_results": 0}

        with patch("app.tools.arxiv.search_arxiv_raw", side_effect=fake_raw):
            result = search_arxiv_grouped(["rag", "joint"], mode="and", year_from=2024)
        expression = captured["expression"]
        self.assertIn('all:"retrieval-augmented"', expression)
        self.assertIn('all:"end-to-end"', expression)
        self.assertIn(" AND ", expression)
        self.assertEqual(result["mode"], "and")
        self.assertEqual(result["terms"], ["rag", "joint"])

    def test_search_uses_date_filter_and_parses_results(self):
        captured = {}

        def fake_get(url, timeout=30.0, retries=2):
            captured["url"] = url
            return SAMPLE_XML.encode("utf-8")

        with patch("app.tools.arxiv._http_get", side_effect=fake_get):
            result = search_arxiv(["lora", "adaptation"], max_results=5, mode="and", year_from=2024)
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["total_results"], 2)
        self.assertIn("submittedDate%3A", captured["url"])
        self.assertIn("202401010000", captured["url"])
        self.assertIn("AND", result["query"])


class _FakeStore:
    def __init__(self, papers):
        self.papers = papers

    def load(self, name):
        return self.papers[name]


class _FakeIndex:
    def __init__(self, papers, manifests):
        self.store = _FakeStore(papers)
        self.by_name = manifests

    def available_names(self):
        return list(self.by_name)


def _manifest(name, arxiv, title, year):
    return {
        "name": name,
        "arxiv": arxiv,
        "base_arxiv": arxiv,
        "title": title,
        "authors": "A. Author",
        "year": year,
        "version": "latest",
    }


class ArxivRecommendationTest(unittest.TestCase):
    def _index(self):
        papers = {
            "a": _paper("a", "A", "We study retrieval augmented generation with attention.", 2020),
            "b": _paper("b", "B", "A related paper about attention and retrieval.", 2021),
        }
        manifests = {
            "a": _manifest("a", "1111.00001", "Retrieval Augmented Generation", 2020),
            "b": _manifest("b", "2222.00002", "Related Attention", 2021),
        }
        return _FakeIndex(papers, manifests)

    def test_recommend_excludes_corpus_and_sorts_by_similarity(self):
        index = self._index()
        fake_search = {
            "query": "x",
            "terms": ["attention"],
            "mode": "or",
            "year_from": 2024,
            "results": [
                {
                    "arxiv_id": "2401.00001",
                    "title": "Relevant recent paper",
                    "summary": "attention and retrieval",
                    "year": 2024,
                    "authors_text": "A. Author",
                },
                {
                    "arxiv_id": "1111.00001",
                    "title": "Already in corpus",
                    "summary": "should be filtered",
                    "year": 2024,
                },
                {
                    "arxiv_id": "2401.00002",
                    "title": "Less relevant",
                    "summary": "something else",
                    "year": 2025,
                },
            ],
        }
        with patch("app.tools.arxiv.search_arxiv", return_value=fake_search), patch(
            "app.tools.arxiv._similarity_scores", return_value=[0.9, 0.8, 0.2]
        ):
            result = recommend_papers(index, "a", limit=2)
        ids = [row["arxiv_id"] for row in result["results"]]
        self.assertEqual(ids, ["2401.00001", "2401.00002"])
        self.assertEqual(result["results"][0]["similarity"], 0.9)
        self.assertTrue(
            {"retrieval", "augmented", "generation"}.issubset(set(result["query_terms"]))
        )

    def test_external_latest_attach(self):
        rows = [{"cluster_id": "F1", "text": "x"}]
        tracking = {
            "future_latest": {
                "F1": {
                    "query_terms": ["lora"],
                    "results": [
                        {"arxiv_id": "2401.00001", "title": "Latest", "year": 2024, "similarity": 0.6}
                    ],
                }
            }
        }
        attach_external_latest(rows, tracking)
        self.assertEqual(rows[0]["external_latest"][0]["arxiv_id"], "2401.00001")
        self.assertEqual(rows[0]["external_query_terms"], ["lora"])


class ArxivToolsTest(unittest.TestCase):
    def _registry(self, tracking_path=None):
        index = ArxivRecommendationTest()._index()
        registry = ToolRegistry()
        register_arxiv_tools(
            registry,
            index,
            tracking_cache_path=tracking_path,
            upload_dir=Path(tempfile.gettempdir()) / "hybridmind_test_uploads",
        )
        return registry, index

    def test_tools_are_registered_and_search_works(self):
        registry, _ = self._registry()
        names = registry.names()
        for name in ("arxiv_search", "recommend_papers", "download_arxiv", "arxiv_status"):
            self.assertIn(name, names)
        fake = {
            "query": "q",
            "terms": ["lora"],
            "mode": "or",
            "year_from": 2024,
            "results": [{"arxiv_id": "2401.00001", "title": "T", "year": 2024}],
            "count": 1,
            "total_results": 1,
        }
        with patch("app.tools.arxiv.search_arxiv_grouped", return_value=fake):
            result = registry.execute("arxiv_search", {"query": "lora efficient"})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["count"], 1)

    def test_recommend_prefers_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache_path = Path(tmp) / "tracking.json"
            cache = {
                "paper_recommendations": {
                    "1111.00001": {
                        "paper": "a",
                        "title": "Retrieval Augmented Generation",
                        "query_terms": ["retrieval"],
                        "year_from": 2024,
                        "results": [
                            {"arxiv_id": "2401.00001", "title": "Cached", "year": 2024, "similarity": 0.8}
                        ],
                    }
                }
            }
            cache_path.write_text(json.dumps(cache), encoding="utf-8")
            registry, _ = self._registry(cache_path)
            result = registry.execute("recommend_papers", {"paper": "a"})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["mode"], "cache")
        self.assertEqual(result.data["results"][0]["title"], "Cached")

    def test_download_tool_invalidates_and_returns_result(self):
        registry, index = self._registry()
        with patch("app.tools.arxiv.import_arxiv_pdf", return_value={"name": "arxiv_2401.00001", "arxiv_id": "2401.00001", "pages": 5, "chunks": 10}):
            result = registry.execute("download_arxiv", {"arxiv_id": "2401.00001"})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["name"], "arxiv_2401.00001")

    def test_evidence_for_arxiv_and_future_external(self):
        data = {
            "results": [
                {
                    "arxiv_id": "2401.00001",
                    "title": "Latest LoRA paper",
                    "year": 2024,
                    "authors_text": "A. Author",
                    "summary": "abstract",
                    "similarity": 0.7,
                }
            ]
        }
        ev = collect_evidence([{"tool": "arxiv_search", "ok": True, "data": data}])
        self.assertEqual(ev[0].section, "arxiv")
        self.assertEqual(ev[0].chunk_id, "arxiv:2401.00001")
        self.assertIn("Latest LoRA paper", ev[0].text)
        future_data = {
            "mode": "semantic_dedup",
            "items": [
                {
                    "paper": "a",
                    "chunk_id": "S1",
                    "cluster_id": "F1",
                    "title": "A",
                    "page": 1,
                    "section": "Future Work",
                    "text": "Future work on LoRA.",
                    "status": "open",
                    "cluster_size": 1,
                    "nearest_later": None,
                    "external_latest": data["results"],
                }
            ],
        }
        ev2 = collect_evidence([{"tool": "future_work", "ok": True, "data": future_data}])
        self.assertIn("arXiv 最新候选", ev2[0].text)


class ArxivPlannerTest(unittest.TestCase):
    def test_rule_planner_routes_external_search_and_download(self):
        planner = RuleBasedPlanner(
            {"search_corpus", "arxiv_search", "download_arxiv"}
        )
        plan = planner.plan("搜索最新 arXiv 论文")
        self.assertEqual(plan.steps[0].tool, "arxiv_search")
        plan = planner.plan("把 arXiv 2302.13971 下载下来")
        self.assertEqual(plan.steps[0].tool, "download_arxiv")
        local = planner.plan("检索 BERT 的预训练任务")
        self.assertEqual(local.steps[0].tool, "search_corpus")


class ArxivInsightIntegrationTest(unittest.TestCase):
    def test_future_work_tool_attaches_external_latest(self):
        index = ArxivRecommendationTest()._index()
        graph = CitationGraph()
        for meta in index.by_name.values():
            graph.add_work(meta)
        with tempfile.TemporaryDirectory() as tmp:
            future_path = Path(tmp) / "future.json"
            future_path.write_text(
                json.dumps(
                    {
                        "clusters": [
                            {
                                "cluster_id": "F1",
                                "text": "Future work on attention.",
                                "paper": "a",
                                "variants": [
                                    {
                                        "paper": "a",
                                        "title": "Retrieval Augmented Generation",
                                        "base_arxiv": "1111.00001",
                                        "chunk_id": "S1",
                                        "page": 1,
                                        "section": "Future Work",
                                        "text": "Future work on attention.",
                                        "score": 6.0,
                                        "year": 2020,
                                    }
                                ],
                                "count": 1,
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
                ),
                encoding="utf-8",
            )
            tracking_path = Path(tmp) / "tracking.json"
            tracking_path.write_text(
                json.dumps(
                    {
                        "future_latest": {
                            "F1": {
                                "query_terms": ["attention"],
                                "results": [
                                    {
                                        "arxiv_id": "2401.00001",
                                        "title": "Recent attention",
                                        "year": 2024,
                                        "similarity": 0.6,
                                    }
                                ],
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            registry = ToolRegistry()
            register_insight_tools(
                registry,
                index,
                graph,
                future_cache_path=future_path,
                arxiv_cache_path=tracking_path,
            )
            result = registry.execute("future_work", {"limit": 3})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["mode"], "semantic_dedup")
        self.assertEqual(result.data["items"][0]["external_latest"][0]["title"], "Recent attention")


class ArxivDataArtifactTest(unittest.TestCase):
    def test_tracking_cache_shape(self):
        if not DEFAULT_TRACKING_CACHE.exists():
            self.skipTest("arxiv_tracking.json 未生成")
        data = load_tracking_cache(DEFAULT_TRACKING_CACHE)
        self.assertIsNotNone(data)
        self.assertEqual(len(data.get("paper_recommendations") or {}), 19)
        self.assertEqual(len(data.get("future_latest") or {}), 34)
        for record in (data.get("paper_recommendations") or {}).values():
            self.assertIn("results", record)
        for record in (data.get("future_latest") or {}).values():
            self.assertIn("results", record)
            self.assertIn("specific_terms", record)
        self.assertTrue(
            any(
                row.get("similarity", 0) > 0.6
                for record in (data.get("future_latest") or {}).values()
                for row in (record.get("results") or [])
            )
        )


if __name__ == "__main__":
    unittest.main()
