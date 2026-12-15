"""D10 测试：CSV→Matplotlib + Caption、论文框架与学术翻译。"""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from app.agent import collect_evidence, verify_citations
from app.agent.planner import (
    RuleBasedPlanner,
    classify_intent,
    extract_chart_csv,
    framework_topic,
    translation_request,
)
from app.providers.base import Generation
from app.rag.translate import (
    clean_academic_output,
    clean_academic_text,
    translate_academic_text,
)
from app.tools import CorpusHit, ToolRegistry, register_data_viz_tools, register_writing_tools
from app.tools.data_viz import (
    make_caption,
    make_matplotlib,
    parse_csv,
    render_chart_png,
)
from app.tools.writing import build_paper_framework, framework_to_markdown


class FakeIndex:
    def __init__(self):
        self.by_name = {
            "paper_a": {
                "name": "paper_a",
                "title": "Paper A",
                "year": 2020,
                "arxiv": "2001.00001v1",
                "base_arxiv": "2001.00001",
                "group": "RAG",
            },
            "paper_b": {
                "name": "paper_b",
                "title": "Paper B",
                "year": 2021,
                "arxiv": "2101.00002v1",
                "base_arxiv": "2101.00002",
                "group": "RAG",
            },
        }
        self.hits = [
            CorpusHit(
                paper="paper_a", chunk_id="S1", page=1, section="Introduction",
                score=0.91, text="RAG combines retrieval and generation.", bbox=[],
                title="Paper A",
            ),
            CorpusHit(
                paper="paper_a", chunk_id="S2", page=2, section="Method",
                score=0.89, text="The retriever selects passages for RAG.", bbox=[],
                title="Paper A",
            ),
            CorpusHit(
                paper="paper_b", chunk_id="S3", page=3, section="Experiments",
                score=0.86, text="RAG improves answer accuracy on QASPER.", bbox=[],
                title="Paper B",
            ),
            CorpusHit(
                paper="paper_b", chunk_id="S4", page=4, section="Appendix",
                score=0.82, text="The appendix lists RAG implementation details.", bbox=[],
                title="Paper B",
            ),
        ]

    def available_names(self):
        return list(self.by_name)

    def search(self, query, k=6, paper=None):
        rows = [row for row in self.hits if not paper or row.paper == paper]
        return rows[:k]


class FakeProvider:
    model = "fake-academic"

    def generate(self, messages, **kwargs):
        return Generation(
            text="译文：\n\n第一段保留 [E1] 与公式 $x^2$。\n\n\n第二段保留结构。\n注：仅输出译文。",
            model=self.model,
            prompt_tokens=90,
            completion_tokens=30,
            latency_ms=11.0,
            cost_cny=0.0,
        )


class D10VisualizationTest(unittest.TestCase):
    TEXT = "model,accuracy\nBERT,0.71\nRoBERTa,0.78\nDeBERTa,0.80\n"

    def test_caption_only_states_computable_statistics(self):
        parsed = parse_csv(self.TEXT)
        caption = make_caption(parsed, chart_type="bar", figure_number=2)
        self.assertIn("图 2", caption)
        self.assertIn("共 3 组数据", caption)
        self.assertIn("最高为 0.8（DeBERTa）", caption)
        self.assertIn("最低为 0.71（BERT）", caption)
        self.assertNotIn("显著", caption)
        english = make_caption(parsed, language="en", figure_number=3)
        self.assertTrue(english.startswith("Figure 3."))
        self.assertIn("n=3", english)

    def test_line_caption_describes_first_last_change(self):
        parsed = parse_csv("year,accuracy\n2021,0.71\n2022,0.78\n2023,0.86\n")
        caption = make_caption(parsed)
        self.assertIn("整体上升", caption)
        self.assertIn("首值为 0.71", caption)
        self.assertIn("末值为 0.86", caption)

    def test_matplotlib_script_embeds_parsed_values_and_caption(self):
        parsed = parse_csv(self.TEXT)
        result = make_matplotlib(
            parsed,
            chart_type="bar",
            title="Accuracy", caption_hint="模型准确率对比", figure_number=1,
        )
        self.assertEqual(result["format"], "matplotlib")
        self.assertEqual(result["chart_type"], "bar")
        self.assertIn("labels = [", result["code"])
        self.assertIn("RoBERTa", result["code"])
        self.assertIn("figure.png", result["code"])
        self.assertIn(result["caption"], result["code"])
        self.assertIn("模型准确率对比", result["caption"])

    def test_tool_registration_and_png_render(self):
        registry = ToolRegistry()
        register_data_viz_tools(registry)
        self.assertIn("csv_to_matplotlib", registry.names())
        result = registry.execute(
            "csv_to_matplotlib",
            {
                "csv_text": self.TEXT,
                "chart_type": "bar",
                "caption_hint": "模型准确率对比",
                "caption_language": "zh",
            },
        )
        self.assertTrue(result.ok, result.error)
        self.assertIn("Figure caption", result.data["code"])
        png = render_chart_png(parse_csv(self.TEXT), chart_type="bar", title="Accuracy")
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(png), 1000)

    def test_matplotlib_result_is_evidence_with_caption(self):
        registry = ToolRegistry()
        register_data_viz_tools(registry)
        result = registry.execute("csv_to_matplotlib", {"csv_text": self.TEXT, "chart_type": "bar"})
        evidence = collect_evidence([
            {"tool": "csv_to_matplotlib", "ok": True, "data": result.data}
        ])
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0].section, "generated_code")
        self.assertIn("图注：", evidence[0].text)
        self.assertIn("plt", evidence[0].text)

    def test_chart_plan_extracts_csv_and_chart_type(self):
        question = (
            "把这段 CSV 转成 Matplotlib 柱状图并写图注：model,bleu\n"
            "BERT,27.4\nRoBERTa,31.0"
        )
        self.assertEqual(classify_intent(question), "visualization")
        csv_text = extract_chart_csv(question)
        self.assertIn("BERT,27.4", csv_text)
        plan = RuleBasedPlanner(
            {"csv_to_matplotlib", "csv_to_tikz", "csv_to_mermaid", "search_corpus"}
        ).plan(question)
        self.assertEqual(plan.steps[0].tool, "csv_to_matplotlib")
        self.assertEqual(plan.steps[0].arguments["chart_type"], "bar")
        self.assertIn("RoBERTa,31.0", plan.steps[0].arguments["csv_text"])


class D10FrameworkTest(unittest.TestCase):
    def test_framework_maps_sections_and_marks_gaps(self):
        result = build_paper_framework(FakeIndex(), "RAG retrieval", max_sources=4)
        sections = {row["id"]: row for row in result["sections"]}
        self.assertEqual(result["source_count"], 4)
        self.assertEqual(sections["intro"]["source_ids"], ["S1"])
        self.assertEqual(sections["method"]["source_ids"], ["S2"])
        self.assertEqual(sections["experiment"]["source_ids"], ["S3"])
        self.assertTrue(sections["related"]["gaps"])
        self.assertTrue(sections["discussion"]["gaps"])
        self.assertEqual(sections["supplemental"]["source_ids"], ["S4"])
        self.assertTrue(result["gaps"])
        self.assertIn("## 1 引言", result["markdown"])
        self.assertIn("[S1]", result["markdown"])
        self.assertIn("Paper A", result["reference_candidates"][0]["title"])
        self.assertEqual(len(result["reference_candidates"]), 2)

    def test_framework_filters_unrelated_topic_without_fake_sources(self):
        result = build_paper_framework(FakeIndex(), "quantum computing", max_sources=4)
        self.assertEqual(result["source_count"], 0)
        self.assertEqual(result["sources"], [])
        self.assertEqual(len(result["gaps"]), 6)
        self.assertIn("没有检索到", result["markdown"])

    def test_reference_lists_are_not_used_as_evidence(self):
        index = FakeIndex()
        index.hits = [
            CorpusHit(
                paper="paper_a", chunk_id="S9", page=9, section="References",
                score=0.9, text="RAG survey. 2023. [1] A. Author. arXiv:2301.00001.",
                bbox=[], title="Paper A",
            ),
            CorpusHit(
                paper="paper_a", chunk_id="S10", page=10,
                section="Language Models: A Survey", score=0.9,
                text=(
                    "tomated evaluation of retrieval augmented generation, arXiv preprint "
                    "arXiv:2309.15217, 2023. [165] J. Saad-Falcon et al. Ares. 2023. "
                    "[166] C. Jarvis. Survey. 2023."
                ),
                bbox=[], title="Paper A",
            ),
        ]
        result = build_paper_framework(index, "RAG", max_sources=4)
        self.assertEqual(result["source_count"], 0)
        self.assertEqual(result["filtered_sources"], 2)

    def test_framework_accepts_focus_paper_and_reference_metadata(self):
        result = build_paper_framework(
            FakeIndex(), "RAG", paper="paper_b", max_sources=3
        )
        self.assertEqual({row["paper"] for row in result["sources"]}, {"paper_b"})
        self.assertEqual(result["paper"]["name"], "paper_b")
        self.assertEqual(result["paper"]["title"], "Paper B")

    def test_topic_extraction_for_writing_intent(self):
        self.assertEqual(
            framework_topic("帮我生成一篇关于 RAG 检索增强生成的论文框架"),
            "RAG 检索增强生成",
        )
        self.assertEqual(
            framework_topic("以 LoRA 微调为主题生成论文提纲"),
            "LoRA 微调",
        )
        plan = RuleBasedPlanner({"paper_framework", "search_corpus"}).plan(
            "帮我生成一篇关于 RAG 的论文框架"
        )
        self.assertEqual(plan.intent, "writing")
        self.assertEqual(plan.steps[0].tool, "paper_framework")
        self.assertEqual(plan.steps[0].arguments["topic"], "RAG")

    def test_framework_tool_and_evidence(self):
        registry = ToolRegistry()
        register_writing_tools(registry, FakeIndex(), provider=FakeProvider())
        self.assertIn("paper_framework", registry.names())
        result = registry.execute("paper_framework", {"topic": "RAG", "max_sources": 4})
        self.assertTrue(result.ok, result.error)
        self.assertIn("format", result.data)
        self.assertEqual(result.data["format"], "paper_framework")
        evidence = collect_evidence([
            {"tool": "paper_framework", "ok": True, "data": result.data}
        ])
        self.assertEqual(evidence[0].section, "generated_outline")
        self.assertIn("[S1]", evidence[0].text)
        self.assertTrue(any(item.section == "Introduction" for item in evidence))
        markdown = framework_to_markdown(result.data)
        self.assertIn("# 关于“RAG”的论文框架", markdown)


class D10TranslationTest(unittest.TestCase):
    def test_academic_text_preserves_paragraphs_and_validation(self):
        source = "Paragraph one.\n\nParagraph two with [1]."
        self.assertEqual(clean_academic_text(source), source)
        with self.assertRaises(ValueError):
            clean_academic_text("   ")
        raw = "译文：\n\n第一段 [E1]。\n\n\n第二段。\n注：保持公式。"
        cleaned = clean_academic_output(raw)
        self.assertEqual(cleaned, "第一段 [E1]。\n\n第二段。")

    def test_academic_translate_with_fake_provider(self):
        result = translate_academic_text(
            FakeProvider(),
            "Attention is all you need.\n\nIt uses [1].",
            direction="en-zh",
            paper_title="Toy",
        )
        self.assertEqual(result["mode"], "academic")
        self.assertIn("第一段", result["translation"])
        self.assertIn("[E1]", result["translation"])
        self.assertNotIn("注：", result["translation"])
        self.assertEqual(result["usage"]["prompt_tokens"], 90)

    def test_translation_tool_and_generated_evidence(self):
        registry = ToolRegistry()
        register_writing_tools(registry, FakeIndex(), provider=FakeProvider())
        self.assertIn("academic_translate", registry.names())
        result = registry.execute(
            "academic_translate",
            {"text": "Attention is all you need.", "direction": "en-zh"},
        )
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["translation"], "第一段保留 [E1] 与公式 $x^2$。\n\n第二段保留结构。")
        evidence = collect_evidence([
            {"tool": "academic_translate", "ok": True, "data": result.data}
        ])
        self.assertEqual(evidence[0].section, "generated_translation")
        report = verify_citations("这是译文。", evidence)
        self.assertFalse(report["missing_citations"])
        self.assertTrue(report["citation_valid"])
        self.assertTrue(report["missing_citations"] is False)

    def test_mixed_evidence_still_requires_citations(self):
        translation = collect_evidence([
            {"tool": "academic_translate", "ok": True,
             "data": {"direction": "en-zh", "translation": "译文"}}
        ])
        source = collect_evidence([
            {"tool": "search_corpus", "ok": True, "data": {"hits": [
                {"paper": "a", "title": "A", "chunk_id": "S1", "page": 1,
                 "section": "", "text": "x", "score": 1.0}
            ]}}
        ])
        report = verify_citations("没有引用的回答", [*translation, *source])
        self.assertTrue(report["missing_citations"])

    def test_translation_plan_extracts_body_and_direction(self):
        question = "请把这段摘要翻译成英文：Retrieval-augmented generation combines retrieval and generation."
        self.assertEqual(classify_intent(question), "translation")
        body, direction = translation_request(question)
        self.assertEqual(direction, "zh-en")
        self.assertTrue(body.startswith("Retrieval-augmented generation"))
        plan = RuleBasedPlanner({"academic_translate", "search_corpus"}).plan(question)
        self.assertEqual(plan.steps[0].tool, "academic_translate")
        self.assertEqual(plan.steps[0].arguments["direction"], "zh-en")


class D10WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.web.main import app

        cls.client = TestClient(app)

    def test_writing_page_route(self):
        response = self.client.get("/writing")
        self.assertEqual(response.status_code, 200)
        self.assertIn("科研写作 Copilot", response.text)
        self.assertIn("CSV → 图表并写图注", response.text)

    def test_visualize_api_returns_caption_code_and_png(self):
        response = self.client.post(
            "/api/visualize/csv",
            json={
                "csv_text": "model,accuracy\nBERT,0.71\nRoBERTa,0.80\n",
                "chart_type": "bar",
                "caption_hint": "模型准确率对比",
                "figure_number": 2,
            },
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIn("图 2", data["caption"])
        self.assertIn("plt", data["code"])
        self.assertTrue(data["image_data_url"].startswith("data:image/png;base64,"))
        self.assertEqual(data["chart_type"], "bar")

    def test_visualize_rejects_invalid_input(self):
        bad_csv = self.client.post(
            "/api/visualize/csv",
            json={"csv_text": "name,note\nA,x\nB,y\n"},
        )
        self.assertEqual(bad_csv.status_code, 400)
        bad_type = self.client.post(
            "/api/visualize/csv",
            json={"csv_text": "a,b\nx,1\n", "chart_type": "pie"},
        )
        self.assertEqual(bad_type.status_code, 400)

    def test_writing_api_validation_does_not_call_model(self):
        bad_direction = self.client.post(
            "/api/writing/translate",
            json={"text": "hello", "direction": "bad"},
        )
        self.assertEqual(bad_direction.status_code, 400)
        blank = self.client.post("/api/writing/outline", json={"topic": "   "})
        self.assertEqual(blank.status_code, 400)


if __name__ == "__main__":
    unittest.main()
