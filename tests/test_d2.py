"""D2 测试：Function Calling 循环、引用边抽取、图谱与 Future Work 工具。"""

from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from app.agent import FunctionCallingRuntime, collect_evidence
from app.config import Price
from app.graph import CitationGraph
from app.graph.references import extract_edges_from_texts, reference_section
from app.providers import Generation, OpenAICompatProvider, ToolCall
from app.rag.parser import Chunk, Paper
from app.tools import ToolRegistry, ToolSpec, object_schema, register_insight_tools
from app.tools.insights import extract_future_items


class ReferenceExtractionTest(unittest.TestCase):
    def test_last_reference_heading_starts_section(self):
        text = "body\nReferences\n[1] old\n3 Experiments\nReferences\n[1] new"
        self.assertIn("new", reference_section(text))
        self.assertNotIn("old", reference_section(text))

    def test_extracts_only_internal_edges_and_dedupes_versions(self):
        papers = [
            {"name": "a_v1", "arxiv": "1111.00001v1", "base_arxiv": "1111.00001",
             "title": "Paper A", "year": 2020},
            {"name": "a_v2", "arxiv": "1111.00001v2", "base_arxiv": "1111.00001",
             "title": "Paper A", "year": 2021},
            {"name": "b", "arxiv": "2222.00002", "base_arxiv": "2222.00002",
             "title": "Paper B", "year": 2021},
            {"name": "c", "arxiv": "3333.00003", "base_arxiv": "3333.00003",
             "title": "Paper C", "year": 2022},
        ]
        texts = {
            "a_v1": "p\nReferences\n[1] B. arXiv:2222.00002",
            "a_v2": "p\nReferences\n[1] B. arXiv:2222.00002",
            "b": "p\nReferences\n[1] C. arXiv:3333.00003",
        }
        edges = extract_edges_from_texts(papers, texts)
        self.assertEqual(
            {(row["source"], row["target"]) for row in edges},
            {("1111.00001", "2222.00002"), ("2222.00002", "3333.00003")},
        )
        first = [row for row in edges if row["source"] == "1111.00001"][0]
        self.assertEqual(set(first["source_papers"]), {"a_v1", "a_v2"})

    def test_graph_neighbors_are_directional(self):
        graph = CitationGraph()
        graph.add_work({"name": "a", "arxiv": "1111.00001", "title": "A", "year": 2020})
        graph.add_work({"name": "b", "arxiv": "2222.00002", "title": "B", "year": 2021})
        graph.add_citation("1111.00001", "2222.00002")
        references = graph.neighbors("1111.00001", "references")
        cited_by = graph.neighbors("2222.00002", "cited_by")
        self.assertEqual(references["neighbors"][0]["id"], "2222.00002")
        self.assertEqual(cited_by["neighbors"][0]["id"], "1111.00001")


class FutureWorkTest(unittest.TestCase):
    def _index(self):
        class Store:
            def load(self, name):
                return Paper(
                    name=name,
                    path="",
                    n_pages=1,
                    chunks=[
                        Chunk(
                            "S1", 1,
                            "We plan to investigate retrieval and agent memory in future work. "
                            "This paper studies a narrow setting. ",
                            section="Future Work",
                        )
                    ],
                )

        class FakeIndex:
            def __init__(self):
                self.store = Store()
                self.by_name = {
                    "a": {"name": "a", "arxiv": "1111.00001", "base_arxiv": "1111.00001",
                          "title": "Paper A"},
                }

            def available_names(self):
                return ["a"]

        return FakeIndex()

    def test_extracts_future_sentence_with_location(self):
        items = extract_future_items(self._index(), "a", limit=2)
        self.assertTrue(items)
        self.assertIn("future work", items[0]["text"])
        self.assertEqual(items[0]["paper"], "a")
        self.assertEqual(items[0]["page"], 1)
        self.assertEqual(items[0]["chunk_id"], "S1")


class InsightToolTest(unittest.TestCase):
    def _registry(self):
        class Store:
            def load(self, name):
                return Paper(
                    name=name, path="", n_pages=1,
                    chunks=[Chunk(
                        "S1", 1,
                        "We plan to test this in future work. ",
                        section="Conclusion",
                    )],
                )

        class FakeIndex:
            def __init__(self):
                self.store = Store()
                self.by_name = {
                    "a": {"name": "a", "arxiv": "1111.00001", "base_arxiv": "1111.00001",
                          "title": "Paper A"},
                    "b": {"name": "b", "arxiv": "2222.00002", "base_arxiv": "2222.00002",
                          "title": "Paper B"},
                }

            def available_names(self):
                return ["a", "b"]

        index = FakeIndex()
        graph = CitationGraph()
        for name in ("a", "b"):
            meta = index.by_name[name]
            graph.add_work(meta)
        graph.add_citation("1111.00001", "2222.00002")
        registry = ToolRegistry()
        register_insight_tools(registry, index, graph)
        return registry

    def test_registry_exposes_four_plus_tools(self):
        registry = self._registry()
        self.assertIn("graph_neighbors", registry.names())
        self.assertIn("future_work", registry.names())
        result = registry.execute("graph_neighbors", {"paper": "a"})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["neighbors"][0]["id"], "2222.00002")
        result = registry.execute("future_work", {"paper": "a"})
        self.assertTrue(result.ok, result.error)
        self.assertGreaterEqual(result.data["count"], 1)

    def test_graph_result_is_citable_evidence(self):
        registry = self._registry()
        result = registry.execute("graph_neighbors", {"paper": "a"})
        evidence = collect_evidence([{"tool": "graph_neighbors", "ok": True,
                                      "data": result.data}])
        self.assertEqual(len(evidence), 1)
        self.assertTrue(evidence[0].chunk_id.startswith("graph:"))
        self.assertIn("Paper B", evidence[0].text)


class ProviderToolParseTest(unittest.TestCase):
    def test_generate_sends_tools_and_parses_tool_calls(self):
        class Response:
            def raise_for_status(self):
                return None

            def json(self):
                return {
                    "choices": [{
                        "message": {
                            "content": None,
                            "tool_calls": [{
                                "id": "call_1",
                                "type": "function",
                                "function": {
                                    "name": "search_corpus",
                                    "arguments": "{\"query\": \"BERT\"}",
                                },
                            }],
                        }
                    }],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                }

        provider = OpenAICompatProvider(
            "https://example.test/v1", "test-key", "test-model", Price(1.0, 2.0)
        )
        with patch("app.providers.openai_provider.httpx.post", return_value=Response()) as post:
            generation = provider.generate(
                [{"role": "user", "content": "hi"}],
                tools=[{"type": "function", "function": {"name": "search_corpus", "parameters": {}}}],
                tool_choice="auto",
            )
        self.assertEqual(generation.tool_calls[0].name, "search_corpus")
        self.assertIn("BERT", generation.tool_calls[0].arguments)
        payload = post.call_args.kwargs["json"]
        self.assertIn("tools", payload)
        self.assertEqual(payload["tool_choice"], "auto")


class FakeToolProvider:
    """第一轮调用工具，第二轮 READY，最终用 stream 产出引用答案。"""

    model = "fake-tool-model"

    def __init__(self):
        self.round = 0
        self.messages_seen = []

    def generate(self, messages, max_tokens=512, temperature=0.2, tools=None, tool_choice=None):
        self.round += 1
        if self.round == 1:
            return Generation(
                text="",
                model=self.model,
                prompt_tokens=100,
                completion_tokens=10,
                latency_ms=5.0,
                tool_calls=[
                    ToolCall(
                        id="call_1",
                        name="search_corpus",
                        arguments=json.dumps({"query": "BERT 预训练任务", "k": 1}),
                    )
                ],
            )
        self.messages_seen = list(messages)
        return Generation(
            text="READY",
            model=self.model,
            prompt_tokens=120,
            completion_tokens=2,
            latency_ms=4.0,
        )

    def stream(self, messages, max_tokens=512, temperature=0.2):
        yield {"type": "delta", "text": "BERT 使用 MLM [E1]。"}
        yield {
            "type": "done",
            "prompt_tokens": 80,
            "completion_tokens": 12,
            "latency_ms": 3.0,
        }


class FunctionCallingRuntimeTest(unittest.TestCase):
    def _registry(self):
        return ToolRegistry([
            ToolSpec(
                "search_corpus", "demo search",
                object_schema(
                    {"query": {"type": "string"}, "k": {"type": "integer"}},
                    ["query"],
                ),
                lambda args: {
                    "query": args["query"],
                    "count": 1,
                    "hits": [{
                        "paper": "bert_1810.04805",
                        "title": "BERT",
                        "chunk_id": "S1",
                        "page": 1,
                        "section": "Introduction",
                        "text": "BERT uses masked language modeling.",
                        "score": 1.0,
                    }],
                },
            )
        ])

    def test_tool_loop_reaches_done_with_evidence_citation(self):
        runtime = FunctionCallingRuntime(self._registry(), FakeToolProvider())
        events = list(runtime.stream("BERT 的预训练任务是什么？"))
        types = [event["type"] for event in events]
        self.assertEqual(types[0], "plan")
        self.assertIn("tool_call", types)
        self.assertIn("tool_result", types)
        self.assertIn("token", types)
        self.assertEqual(types[-1], "done")
        done = events[-1]
        self.assertEqual(done["planner"], "function_calling")
        self.assertIn("[E1]", done["answer"])
        self.assertTrue(done["guardrails"]["citation_valid"])
        self.assertEqual(done["tool_trace"][0]["tool"], "search_corpus")
        self.assertGreaterEqual(done["usage"]["prompt_tokens"], 100)

    def test_tool_messages_are_passed_back_to_model(self):
        provider = FakeToolProvider()
        runtime = FunctionCallingRuntime(self._registry(), provider)
        runtime.run("BERT 的预训练任务是什么？")
        self.assertTrue(any(message.get("role") == "tool" for message in provider.messages_seen))


if __name__ == "__main__":
    unittest.main()
