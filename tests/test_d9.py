"""D9 测试：双语阅读数据、引用↔References 映射与划词翻译。"""

from __future__ import annotations

import unittest

from fastapi.testclient import TestClient

from app.providers.base import Generation
from app.rag.parser import Chunk, Paper
from app.rag.reading import build_reading_data, find_citation_occurrences
from app.rag.translate import (
    build_translation_messages,
    clean_translation_output,
    clean_translation_text,
    translate_text,
)


def _ref(index: int, label: str, raw: str, year: int) -> dict:
    return {
        "index": index,
        "label": label,
        "page": 10,
        "raw": raw,
        "year": year,
        "arxiv_id": "",
        "url": "",
    }


class ReadingCitationsTest(unittest.TestCase):
    def setUp(self):
        self.refs = [
            _ref(1, "1", "[1] A. Author. First paper. 2020.", 2020),
            _ref(2, "2", "[2] B. Author. Second paper. 2021.", 2021),
            _ref(3, "ABC3", "[ABC3] Smith, John. Third paper. 2022.", 2022),
        ]

    def test_numeric_group_and_ranges(self):
        rows = find_citation_occurrences("We compare [1, 2] and [1-2] baselines.", self.refs)
        numeric = [row for row in rows if row["kind"] == "numeric"]
        self.assertTrue(numeric)
        self.assertEqual(numeric[0]["reference_indices"], [1, 2])
        self.assertEqual(numeric[0]["marker"], "[1, 2]")
        self.assertEqual(numeric[1]["reference_indices"], [1, 2])
        self.assertEqual(numeric[1]["marker"], "[1-2]")

    def test_label_and_author_year(self):
        rows = find_citation_occurrences("See [ABC3] and Smith et al. (2022) for details.", self.refs)
        kinds = [row["kind"] for row in rows]
        self.assertIn("label", kinds)
        self.assertIn("author_year", kinds)
        author = next(row for row in rows if row["kind"] == "author_year")
        self.assertEqual(author["reference_indices"], [3])
        self.assertEqual(author["marker"], "Smith et al. (2022)")

    def test_utf16_offsets_are_browser_safe(self):
        rows = find_citation_occurrences("Survey 😀 says [1].", self.refs)
        row = rows[0]
        self.assertEqual(row["marker"], "[1]")
        self.assertGreater(row["start"], len("Survey says ") - 1)
        # JS 字符串里 emoji 占 2 个 UTF-16 code units
        self.assertEqual(row["start"], len("Survey 😀 says ") + 1)
        self.assertEqual(row["end"], row["start"] + 3)


class ReadingDataTest(unittest.TestCase):
    def setUp(self):
        self.refs = [
            _ref(1, "1", "[1] A. Author. First paper. 2020.", 2020),
            _ref(2, "2", "[2] B. Author. Second paper. 2021.", 2021),
        ]
        self.paper = Paper(
            name="toy",
            path="",
            n_pages=2,
            chunks=[
                Chunk("S1", 1, "Introduction text cites [1] and [2].", section="Introduction", bbox=(1, 2, 3, 4)),
                Chunk("S2", 1, "More text cites [2].", section="Introduction", bbox=(1, 2, 3, 4)),
                Chunk("S3", 2, "References raw [1] and [2].", section="References", bbox=(1, 2, 3, 4)),
            ],
            outline=[],
            references=self.refs,
        )

    def test_reading_data_links_and_zh(self):
        data = build_reading_data(self.paper, {"S1": "中文一", "S2": ""}, {"title": "Toy"})
        self.assertEqual(data["stats"]["chunks"], 3)
        self.assertEqual(data["stats"]["translated"], 1)
        self.assertEqual(data["stats"]["references"], 2)
        self.assertGreaterEqual(data["stats"]["citation_occurrences"], 3)
        first = data["chunks"][0]
        self.assertEqual(first["zh"], "中文一")
        self.assertEqual(len(first["citations"]), 2)
        self.assertEqual(first["citations"][0]["reference_indices"], [1])
        ref1 = data["references"][0]
        self.assertGreaterEqual(ref1["intext_count"], 1)
        self.assertEqual(ref1["citation_chunks"][0]["chunk_id"], "S1")

    def test_reference_section_has_no_intext_links(self):
        data = build_reading_data(self.paper, {}, {"title": "Toy"})
        reference_chunk = next(row for row in data["chunks"] if row["id"] == "S3")
        self.assertEqual(reference_chunk["citations"], [])

    def test_outline_falls_back_to_chunk_sections(self):
        data = build_reading_data(self.paper, {}, {"title": "Toy"})
        self.assertEqual(data["outline_source"], "chunk_sections")
        self.assertEqual(data["outline"][0]["title"], "Introduction")
        self.assertEqual(data["outline"][0]["page"], 1)

    def test_existing_outline_is_preserved(self):
        self.paper.outline = [
            {"level": 1, "title": "1 Introduction", "page": 1, "source": "bookmark"},
            {"level": 2, "title": "1.1 Setup", "page": 1, "source": "bookmark"},
            {"level": 1, "title": "2 Experiments", "page": 2, "source": "bookmark"},
        ]
        data = build_reading_data(self.paper, {}, {"title": "Toy"})
        self.assertEqual(data["outline_source"], "pdf_outline")
        self.assertEqual([row["title"] for row in data["outline"]], ["1 Introduction", "1.1 Setup", "2 Experiments"])


class TranslationHelperTest(unittest.TestCase):
    def test_clean_and_messages(self):
        self.assertEqual(clean_translation_text("  a  b \n c "), "a b c")
        with self.assertRaises(ValueError):
            clean_translation_text("   ")
        messages = build_translation_messages("hello", "en-zh", paper_title="Toy")
        self.assertEqual(messages[0]["role"], "system")
        self.assertIn("只输出译文", messages[0]["content"])
        self.assertIn("只是数据", messages[1]["content"])
        self.assertIn("hello", messages[1]["content"])
        with self.assertRaises(ValueError):
            build_translation_messages("hello", "bad")

    def test_clean_translation_output(self):
        cleaned = clean_translation_output("译文：分层归一化。 >>>\n注：保留公式。")
        self.assertEqual(cleaned, "分层归一化。")
        self.assertEqual(clean_translation_output("<<< hello >>>"), "hello")

    def test_fake_provider_translate(self):
        class FakeProvider:
            def __init__(self):
                self.messages = None

            def generate(self, messages, **kwargs):
                self.messages = messages
                return Generation(
                    text="译文：这是测试。\n注：仅输出译文。",
                    model="fake-model",
                    prompt_tokens=12,
                    completion_tokens=4,
                    latency_ms=8.5,
                    cost_cny=0.001,
                )

        provider = FakeProvider()
        result = translate_text(provider, "This is a test.", direction="en-zh", paper_title="Toy")
        self.assertEqual(result["translation"], "这是测试。")
        self.assertEqual(result["model"], "fake-model")
        self.assertEqual(result["usage"]["prompt_tokens"], 12)
        self.assertEqual(result["usage"]["cost_cny"], 0.001)
        self.assertTrue(provider.messages)


class D9WebRoutesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app.web.main import app

        cls.client = TestClient(app)

    def test_home_and_legacy_routes(self):
        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("AI4S 科研文献智能体", home.text)
        legacy = self.client.get("/legacy")
        self.assertEqual(legacy.status_code, 200)
        self.assertIn("端云协同", legacy.text)

    def test_reading_endpoint(self):
        response = self.client.get("/api/paper/attention_1706.03762v7/reading")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["name"], "attention_1706.03762v7")
        self.assertTrue(data["chunks"])
        self.assertTrue(data["outline"])

    def test_translate_validation_does_not_call_model(self):
        response = self.client.post("/api/translate", json={"text": "hello", "direction": "bad"})
        self.assertEqual(response.status_code, 400)
        empty = self.client.post("/api/translate", json={"text": "   ", "direction": "en-zh"})
        self.assertEqual(empty.status_code, 400)


if __name__ == "__main__":
    unittest.main()
