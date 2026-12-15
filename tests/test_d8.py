"""D8 测试：自动综述生成、证据来源、Agent 工具与规则规划。"""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path

from app.agent import RuleBasedPlanner, collect_evidence, classify_intent
from app.graph import CitationGraph
from app.rag.parser import Chunk, Paper
from app.rag.qa import PaperStore
from app.tools import CorpusIndex, ToolRegistry, register_survey_tools
from app.tools.arxiv import DEFAULT_TRACKING_CACHE, load_tracking_cache
from app.tools.future import DEFAULT_FUTURE_CACHE, load_future_work
from app.tools.survey import build_survey, citation_source_map, detect_themes

_EID = re.compile(r"\[E(\d+)\]")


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


def _paper(name: str, text: str) -> Paper:
    return Paper(name=name, path="", n_pages=3, chunks=[Chunk("S1", 1, text, section="Abstract")])


def _manifest(name: str, arxiv: str, title: str, year: int, group: str = "foundation") -> dict:
    return {
        "name": name,
        "arxiv": arxiv,
        "base_arxiv": arxiv,
        "title": title,
        "authors": "A. Author",
        "year": year,
        "group": group,
        "version": "latest",
    }


def _small_materials():
    manifests = {
        "a": _manifest("a", "1111.00001", "Retrieval Augmented Generation", 2020, "retrieval"),
        "b": _manifest("b", "2222.00002", "Attention Retrieval", 2021, "foundation"),
    }
    papers = {
        "a": _paper("a", "We study retrieval augmented generation with attention."),
        "b": _paper("b", "A related paper about attention and retrieval."),
    }
    index = _FakeIndex(papers, manifests)
    graph = CitationGraph()
    for meta in manifests.values():
        graph.add_work(meta)
    graph.add_citation("2222.00002", "1111.00001", quality_score=72.0, contexts=[{"sentence": "prior retrieval work"}])
    future = {
        "clusters": [
            {
                "cluster_id": "F1",
                "text": "Future work should study retrieval jointly with generation.",
                "paper": "a",
                "variants": [
                    {
                        "paper": "a",
                        "title": "Retrieval Augmented Generation",
                        "base_arxiv": "1111.00001",
                        "chunk_id": "S1",
                        "page": 1,
                        "section": "Future Work",
                        "text": "Future work should study retrieval jointly with generation.",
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
                "score": 6.0,
            }
        ],
        "resolved_count": 0,
        "similarity_threshold": 0.72,
        "resolved_threshold": 0.62,
        "mode": "embedding",
        "resolved_mode": "embedding",
    }
    tracking = {
        "generated_at": "2026-01-01T00:00:00+00:00",
        "paper_recommendations": {
            "1111.00001": {
                "results": [
                    {
                        "arxiv_id": "2401.00001",
                        "title": "Joint Retrieval and Generation",
                        "year": 2024,
                        "similarity": 0.81,
                    }
                ]
            }
        },
        "future_latest": {
            "F1": {
                "results": [
                    {
                        "arxiv_id": "2501.00002",
                        "title": "Retrieval Generation Frontier",
                        "year": 2025,
                        "similarity": 0.77,
                    }
                ]
            }
        },
    }
    return index, graph, future, tracking


class SurveyBuilderTest(unittest.TestCase):
    def test_structure_and_citations_are_closed(self):
        index, graph, future, tracking = _small_materials()
        survey = build_survey(index, graph, future, tracking, top_k=2, max_future=1, max_external=2)
        self.assertEqual(survey["stats"]["works"], 2)
        self.assertEqual(survey["stats"]["graph"]["nodes"], 2)
        self.assertEqual(survey["stats"]["graph"]["edges"], 1)
        self.assertEqual(survey["stats"]["future"]["clusters"], 1)
        self.assertEqual(survey["stats"]["future"]["resolved"], 0)
        self.assertEqual(len(survey["sections"]), 6)
        self.assertEqual([e["id"] for e in survey["evidence"]], [f"E{i}" for i in range(1, len(survey["evidence"]) + 1)])
        known = {e["id"] for e in survey["evidence"]}
        for section in survey["sections"]:
            for item in _EID.findall(section["body"]):
                self.assertIn(f"E{item}", known)

        self.assertIn("E1", survey["sections"][0]["body"])
        self.assertIn("奠基论文", survey["sections"][1]["title"])
        self.assertIn("开放方向", survey["markdown"])
        self.assertTrue(survey["markdown"].startswith("# "))

    def test_limits_and_cache_missing(self):
        index, graph, future, tracking = _small_materials()
        survey = build_survey(index, graph, future, tracking, top_k=1, max_future=1, max_external=1)
        self.assertEqual(len(survey["core_papers"]), 1)
        self.assertEqual(len(survey["future_directions"]), 1)
        self.assertEqual(len(survey["external_candidates"]), 1)

        empty = build_survey(index, graph, None, None, top_k=1, max_future=1, max_external=1)
        self.assertEqual(empty["stats"]["future"]["clusters"], 0)
        self.assertEqual(empty["stats"]["external_count"], 0)
        self.assertEqual(len(empty["sections"]), 6)
        self.assertEqual(len(empty["future_directions"]), 0)
        self.assertEqual(len(empty["external_candidates"]), 0)

    def test_themes_and_group_label(self):
        index, graph, future, tracking = _small_materials()
        themes = detect_themes(graph)
        self.assertEqual(len(themes), 1)
        self.assertEqual(themes[0]["paper_count"], 2)
        survey = build_survey(index, graph, future, tracking, top_k=1)
        self.assertEqual(survey["themes"][0]["theme_id"], "T1")
        self.assertTrue(survey["themes"][0]["label"])

    def test_source_links_and_summary(self):
        index, graph, future, tracking = _small_materials()
        survey = build_survey(index, graph, future, tracking, top_k=2, max_future=1, max_external=2)
        self.assertTrue(survey["summary"])
        core = [item for item in survey["evidence"] if item["kind"] == "core"]
        self.assertEqual(len(core), 2)
        self.assertTrue(any(item.get("href", "").startswith("/paper?paper=") for item in core))
        self.assertTrue(any(item["kind"] == "external" for item in survey["evidence"]))
        self.assertEqual(survey["stats"]["future"]["missing_external"], 0)


class SurveyToolTest(unittest.TestCase):
    def _registry(self, tracking_path=None, future_path=None):
        index, graph, future, tracking = _small_materials()
        registry = ToolRegistry()
        register_survey_tools(
            registry,
            index,
            graph,
            future_cache_path=future_path or Path(tempfile.gettempdir()) / "hm_d8_missing_future.json",
            arxiv_cache_path=tracking_path or Path(tempfile.gettempdir()) / "hm_d8_missing_tracking.json",
        )
        return registry

    def test_tool_registered_and_executes(self):
        registry = self._registry()
        self.assertIn("survey", registry.names())
        result = registry.execute("survey", {"top_k": 2, "max_future": 1, "max_external": 1})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(len(result.data["sections"]), 6)
        self.assertEqual(result.data["stats"]["graph"]["nodes"], 2)

    def test_rule_planner_routes_survey(self):
        self.assertEqual(classify_intent("帮我写一篇这个领域的综述"), "survey")
        self.assertEqual(classify_intent("这个领域有哪些基石论文"), "graph")
        planner = RuleBasedPlanner({"survey", "graph_rank", "search_corpus"})
        plan = planner.plan("生成一篇研究现状综述")
        self.assertEqual(plan.steps[0].tool, "survey")
        self.assertEqual(plan.intent, "survey")

    def test_collect_evidence_from_survey(self):
        index, graph, future, tracking = _small_materials()
        data = build_survey(index, graph, future, tracking, top_k=2, max_future=1, max_external=1)
        evidence = collect_evidence([{"tool": "survey", "ok": True, "data": data}])
        self.assertTrue(evidence)
        self.assertTrue(all(item.chunk_id.startswith("survey:") for item in evidence))
        self.assertTrue(any("核心论文" in item.title for item in evidence))
        self.assertTrue(any(item.section.startswith("survey") for item in evidence))

    def test_ai_citation_map_uses_id_and_chunk_id(self):
        survey_evidence = [
            {"id": "E7", "chunk_id": "survey:themes"},
            {"id": "E2", "chunk_id": "survey:core:1111.00001"},
        ]
        citations = [
            {"id": "E1", "chunk_id": "survey:themes", "title": "themes"},
            {"id": "E4", "chunk_id": "survey:core:1111.00001", "title": "core"},
        ]
        mapping = citation_source_map(citations, survey_evidence)
        self.assertEqual(mapping, {"E1": "E7", "E4": "E2"})


class SurveyRealArtifactTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not DEFAULT_FUTURE_CACHE.exists() or not DEFAULT_TRACKING_CACHE.exists():
            raise unittest.SkipTest("D6/D7 缓存未生成")
        cls.index = CorpusIndex(PaperStore())
        cls.graph = CitationGraph.from_files()
        cls.future = load_future_work(DEFAULT_FUTURE_CACHE)
        cls.tracking = load_tracking_cache(DEFAULT_TRACKING_CACHE)
        cls.survey = build_survey(cls.index, cls.graph, cls.future, cls.tracking)

    def test_real_survey_matches_documented_counts(self):
        survey = self.survey
        self.assertEqual(survey["stats"]["documents"], 20)
        self.assertEqual(survey["stats"]["works"], 19)
        self.assertEqual(survey["stats"]["pages"], 518)
        self.assertEqual(survey["stats"]["chunks"], 2670)
        self.assertEqual(survey["stats"]["references"], 1403)
        self.assertEqual(survey["stats"]["graph"]["edges"], 71)
        self.assertEqual(survey["stats"]["graph"]["with_contexts"], 67)
        self.assertEqual(survey["stats"]["graph"]["perfunctory"], 9)
        self.assertEqual(survey["stats"]["graph"]["context_sentences"], 167)
        self.assertEqual(survey["stats"]["future"]["clusters"], 34)
        self.assertEqual(survey["stats"]["future"]["resolved"], 0)
        self.assertEqual(survey["stats"]["future"]["missing_external"], 3)
        self.assertEqual(len(survey["themes"]), 3)
        self.assertEqual(survey["core_papers"][0]["id"], "1706.03762")

    def test_real_survey_has_traceable_sources(self):
        survey = self.survey
        self.assertEqual(len(survey["evidence"]), 10)
        self.assertEqual(len(survey["sections"]), 6)
        known = {item["id"] for item in survey["evidence"]}
        for section in survey["sections"]:
            for number in _EID.findall(section["body"]):
                self.assertIn(f"E{number}", known)
        self.assertEqual(survey["evidence_by_kind"]["stats"], ["E1"])
        self.assertEqual(len(survey["evidence_by_kind"]["core"]), 5)
        self.assertTrue(survey["stats"]["future"]["missing_external"] >= 0)
        self.assertIn("不是系统综述", survey["markdown"])


if __name__ == "__main__":
    unittest.main()
