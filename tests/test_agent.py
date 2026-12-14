"""D1 骨架测试：语料清单、规划器、工具协议、证据与 Agent 事件流。

不联网、不依赖真实 PDF、不调用云端模型；评委 clone 下来即可秒过。
"""

from __future__ import annotations

import unittest

from app.agent import (
    AgentRuntime,
    EvidenceSynthesizer,
    RuleBasedPlanner,
    classify_intent,
    collect_evidence,
    verify_citations,
)
from app.corpus import base_arxiv, load_manifest
from app.graph import CitationGraph
from app.providers import Generation
from app.tools import ToolRegistry, ToolSpec, object_schema


class ManifestTest(unittest.TestCase):
    def test_twenty_pdfs_nineteen_works(self):
        papers = load_manifest()
        self.assertEqual(len(papers), 20)
        self.assertEqual(len({p["name"] for p in papers}), 20)
        self.assertEqual(len({base_arxiv(p) for p in papers}), 19)

    def test_attention_versions_share_graph_node(self):
        papers = [p for p in load_manifest() if base_arxiv(p) == "1706.03762"]
        self.assertEqual({p["version"] for p in papers}, {"v1", "v7"})
        graph = CitationGraph.from_manifest()
        self.assertIn("1706.03762", graph.graph)
        self.assertEqual(len(graph.graph.nodes["1706.03762"]["work"].versions), 2)


class PlannerTest(unittest.TestCase):
    def test_intent_routing(self):
        self.assertEqual(classify_intent("对比 BERT 与 GPT-3 的参数量"), "compare")
        self.assertEqual(classify_intent("帮我画 CSV 折线图并写 caption"), "visualization")
        self.assertEqual(classify_intent("这个领域有哪些基石论文"), "graph")
        self.assertEqual(classify_intent("BERT 的预训练任务是什么"), "qa")

    def test_compare_plan_splits_into_two_searches(self):
        plan = RuleBasedPlanner({"search_corpus", "list_papers"}).plan("对比 BERT 与 Transformer Encoder 的差异")
        tools = [step.tool for step in plan.steps if step.kind == "tool"]
        self.assertEqual(tools, ["search_corpus", "search_corpus"])
        self.assertEqual(plan.steps[-1].kind, "synthesis")

    def test_listing_plan_uses_list_tool(self):
        plan = RuleBasedPlanner({"search_corpus", "list_papers"}).plan("语料库有哪些论文？")
        self.assertEqual(plan.steps[0].tool, "list_papers")

    def test_planner_never_uses_unavailable_tool(self):
        plan = RuleBasedPlanner(set()).plan("BERT 的作者是谁")
        self.assertTrue(all(step.kind == "synthesis" for step in plan.steps))


class ToolRegistryTest(unittest.TestCase):
    def test_missing_argument_is_reported_not_raised(self):
        registry = ToolRegistry([
            ToolSpec(
                "search_corpus",
                "demo",
                object_schema({"query": {"type": "string"}}, ["query"]),
                lambda args: {"query": args["query"]},
            )
        ])
        result = registry.execute("search_corpus", {})
        self.assertFalse(result.ok)
        self.assertIn("query", result.error)

    def test_unknown_tool_is_safe(self):
        registry = ToolRegistry()
        result = registry.execute("not_exists", {})
        self.assertFalse(result.ok)
        self.assertIn("未知工具", result.error)

    def test_openai_schema_shape(self):
        registry = ToolRegistry([
            ToolSpec("t", "demo", object_schema({}), lambda args: {})
        ])
        tool = registry.openai_tools()[0]
        self.assertEqual(tool["type"], "function")
        self.assertEqual(tool["function"]["name"], "t")


class EvidenceTest(unittest.TestCase):
    def test_dedup_and_ids(self):
        obs = [
            {"tool": "search_corpus", "ok": True, "data": {"hits": [
                {"paper": "a", "title": "A", "chunk_id": "S1", "page": 1, "section": "",
                 "text": "x", "score": 0.9},
                {"paper": "a", "title": "A", "chunk_id": "S1", "page": 1, "section": "",
                 "text": "x", "score": 0.8},
            ]}},
            {"tool": "read_section", "ok": True, "data": {
                "paper": "b", "title": "B", "chunks": [
                    {"chunk_id": "S2", "page": 3, "section": "Intro", "text": "y"}
                ],
            }},
        ]
        evidence = collect_evidence(obs)
        self.assertEqual([e.eid for e in evidence], ["E1", "E2"])
        self.assertEqual({e.paper for e in evidence}, {"a", "b"})

    def test_invalid_citation_is_flagged(self):
        obs = [{"tool": "search_corpus", "ok": True, "data": {"hits": [
            {"paper": "a", "title": "A", "chunk_id": "S1", "page": 1, "text": "x", "score": 1.0}
        ]}}]
        evidence = collect_evidence(obs)
        report = verify_citations("结论 [E1] 和 [E9]", evidence)
        self.assertEqual(report["cited_ids"], ["E1"])
        self.assertEqual(report["invalid_refs"], ["E9"])
        self.assertFalse(report["citation_valid"])


class FakeProvider:
    model = "fake-model"

    def generate(self, messages, max_tokens=512, temperature=0.2):
        return Generation(
            text="BERT 的预训练任务包括 MLM [E1]。",
            model=self.model,
            prompt_tokens=100,
            completion_tokens=20,
            latency_ms=12.0,
            cost_cny=0.0,
        )


class AgentRuntimeTest(unittest.TestCase):
    def _registry(self):
        def search(args):
            return {"query": args["query"], "count": 1, "hits": [
                {"paper": "bert_1810.04805", "title": "BERT", "chunk_id": "S1",
                 "page": 1, "section": "Introduction", "text": "BERT uses masked language modeling.",
                 "score": 1.0}
            ]}

        return ToolRegistry([
            ToolSpec(
                "search_corpus", "demo search",
                object_schema({"query": {"type": "string"}, "k": {"type": "integer"}}, ["query"]),
                search,
            )
        ])

    def test_stream_contains_plan_tool_and_done(self):
        runtime = AgentRuntime(
            self._registry(),
            planner=RuleBasedPlanner(["search_corpus"]),
            synthesizer=EvidenceSynthesizer(FakeProvider()),
        )
        events = list(runtime.stream("BERT 的预训练任务是什么？"))
        types = [event["type"] for event in events]
        self.assertEqual(types[:3], ["plan", "tool_call", "tool_result"])
        self.assertIn("token", types)
        self.assertEqual(types[-1], "done")
        done = events[-1]
        self.assertIn("[E1]", done["answer"])
        self.assertTrue(done["guardrails"]["citation_valid"])
        self.assertEqual(done["tool_trace"][0]["tool"], "search_corpus")

    def test_run_aggregates_tokens_and_errors(self):
        runtime = AgentRuntime(
            self._registry(),
            planner=RuleBasedPlanner(["search_corpus"]),
            synthesizer=EvidenceSynthesizer(FakeProvider()),
        )
        result = runtime.run("BERT 的预训练任务是什么？")
        self.assertEqual(result["answer"], "BERT 的预训练任务包括 MLM [E1]。")
        self.assertEqual(result["errors"], [])
        self.assertEqual(result["events"][-1], "done")

    def test_listing_question_returns_paper_list(self):
        registry = ToolRegistry([
            ToolSpec(
                "list_papers", "demo list", object_schema({}),
                lambda args: {"count": 1, "papers": [
                    {"name": "bert_1810.04805", "title": "BERT", "year": 2018}
                ]},
            )
        ])
        runtime = AgentRuntime(registry)
        result = runtime.run("语料库有哪些论文？")
        self.assertIn("BERT", result["answer"])
        self.assertEqual(result["model"], "tool-summary")


if __name__ == "__main__":
    unittest.main()
