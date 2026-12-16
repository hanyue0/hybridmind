"""D12 测试：公式候选抽取、Unicode→LaTeX 归一化、API 与离线 KaTeX 资源。"""

from __future__ import annotations

import unittest

from app.config import ROOT
from app.rag.formulas import (
    extract_formulas,
    extract_formulas_from_text,
    to_latex,
)
from app.rag.parser import Chunk, Paper
from app.rag.qa import PaperStore
from app.rag.reading import build_reading_data


class FormulaExtractionTest(unittest.TestCase):
    def test_synthetic_math_text_is_extracted_and_normalized(self):
        text = (
            "We minimize L = -∑ y_i log p_i and set α + β = γ. "
            "The quadratic solution is f(x) = √(x^2 + 1) for the test."
        )
        from_text = extract_formulas_from_text(text, page=7, chunk_id="S42", section="Method")
        self.assertTrue(from_text)
        loss = next(row for row in from_text if "∑" in row["source_text"])
        self.assertEqual(loss["chunk_id"], "S42")
        self.assertIn(r"\sum", loss["latex"])
        self.assertIn(r"\log", loss["latex"])
        self.assertIn("y_i", loss["latex"])
        greek = next(row for row in from_text if "α + β" in row["source_text"])
        self.assertEqual(greek["latex"], r"\alpha + \beta = \gamma")
        root = next(row for row in from_text if "√" in row["source_text"])
        self.assertIn(r"\sqrt{x^2 + 1}", root["latex"])
        for row in from_text:
            self.assertIn(row["source_text"], text)
            self.assertEqual(row["page"], 7)
            self.assertTrue(row["latex"])

        chunk = Chunk("S42", 7, text, section="Method")
        paper = Paper(name="toy", path="", n_pages=8, chunks=[chunk])
        rows = extract_formulas(paper.chunks)
        self.assertEqual(rows[0]["id"], "F1")
        self.assertEqual(rows[0]["page"], 7)
        self.assertEqual(chunk.text, text)

    def test_plain_prose_has_no_false_positives(self):
        prose = [
            "The Transformer uses attention and softmax layers; we trained for 100,000 steps on eight GPUs.",
            "The encoder is composed of a stack of N = 6 identical layers and achieves 87.3% accuracy.",
            "Our model improves the benchmark and reduces training cost without changing the architecture.",
        ]
        chunks = [Chunk(f"S{i}", i, text, section="Intro") for i, text in enumerate(prose, start=1)]
        self.assertEqual(extract_formulas(chunks), [])
        self.assertEqual(extract_formulas_from_text("Nothing mathematical is written here."), [])

    def test_function_equation_numbers_and_unicode_superscripts(self):
        text = "FFN(x) = max(0, xW1 + b1)W2 + b2 (2) While the linear layers are the same. Also x² + y² = z²."
        rows = extract_formulas_from_text(text, page=5, chunk_id="S31")
        ffn = next(row for row in rows if "FFN" in row["source_text"])
        self.assertEqual(ffn["kind"], "display")
        self.assertEqual(ffn["number"], "2")
        self.assertIn(r"\max", ffn["latex"])
        self.assertIn("W_2", ffn["latex"])
        self.assertIn("b_2", ffn["latex"])
        square = next(row for row in rows if "x²" in row["source_text"])
        self.assertIn("x^{2}", square["latex"])
        self.assertIn("z^{2}", square["latex"])

    def test_explicit_latex_delimiters_and_public_to_latex(self):
        text = r"Consider $E = mc^2$ and $$\frac{a}{b} + \alpha$$ for the derivation."
        rows = extract_formulas_from_text(text, page=2, chunk_id="S9")
        self.assertEqual([row["kind"] for row in rows], ["inline", "display"])
        self.assertIn(r"\frac{a}{b}", rows[1]["latex"])
        self.assertIn(r"\alpha", rows[1]["latex"])
        self.assertIn(r"\sqrt{d_k}", to_latex("√dk"))
        self.assertEqual(to_latex("α + β = γ"), r"\alpha + \beta = \gamma")


class AttentionPaperFormulaTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        store = PaperStore(ROOT / "data" / "papers")
        cls.paper = store.load("attention_1706.03762v7")
        cls.texts_before = [chunk.text for chunk in cls.paper.chunks]
        cls.formulas = extract_formulas(cls.paper.chunks)

    def test_main_attention_formula_found_with_page_and_chunk(self):
        self.assertTrue(self.formulas)
        main = next(
            row
            for row in self.formulas
            if "Attention" in row["source_text"] and "softmax" in row["source_text"]
        )
        self.assertEqual(main["page"], 4)
        self.assertEqual(main["chunk_id"], "S22")
        self.assertIn("Attention", main["latex"])
        self.assertIn("softmax", main["latex"])
        self.assertIn(r"\frac{QK^T}{\sqrt{d_k}}", main["latex"])
        chunk = next(c for c in self.paper.chunks if c.id == "S22")
        self.assertIn(main["source_text"], chunk.text)
        self.assertEqual(main["number"], "1")

    def test_candidates_keep_valid_sources_and_chunks_are_unchanged(self):
        chunks = {c.id: c for c in self.paper.chunks}
        for row in self.formulas:
            self.assertTrue(row["id"])
            self.assertIn(row["chunk_id"], chunks)
            self.assertEqual(row["page"], chunks[row["chunk_id"]].page)
            self.assertIn(row["source_text"], chunks[row["chunk_id"]].text)
            self.assertTrue(row["latex"])
            self.assertTrue(row["source_text"].strip())
        self.assertEqual([c.text for c in self.paper.chunks], self.texts_before)

    def test_reading_data_carries_formulas_and_stats(self):
        data = build_reading_data(self.paper, {}, {"title": "Attention"})
        self.assertEqual(data["formulas"], self.formulas)
        self.assertEqual(data["stats"]["formulas"], len(self.formulas))
        self.assertGreaterEqual(data["stats"]["chunks_with_formulas"], 1)


class FormulaApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient

        from app.web.main import app

        cls.client = TestClient(app)

    def test_formulas_endpoint_structure(self):
        response = self.client.get("/api/paper/attention_1706.03762v7/formulas")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["name"], "attention_1706.03762v7")
        self.assertEqual(data["count"], len(data["formulas"]))
        self.assertGreaterEqual(data["count"], 1)
        self.assertEqual(data["stats"]["formulas"], data["count"])
        self.assertGreaterEqual(data["stats"]["chunks_with_formulas"], 1)
        main = next(
            row
            for row in data["formulas"]
            if "Attention" in row["source_text"] and "softmax" in row["source_text"]
        )
        for key in ("page", "chunk_id", "source_text", "latex"):
            self.assertIn(key, main)
        self.assertEqual(main["page"], 4)
        self.assertEqual(main["chunk_id"], "S22")
        self.assertIn(r"\sqrt{d_k}", main["latex"])

    def test_reading_endpoint_formulas_match_dedicated_api(self):
        response = self.client.get("/api/paper/attention_1706.03762v7/reading")
        self.assertEqual(response.status_code, 200)
        reading = response.json()
        self.assertIsInstance(reading.get("formulas"), list)
        self.assertIn("formulas", reading["stats"])
        dedicated = self.client.get("/api/paper/attention_1706.03762v7/formulas").json()
        self.assertEqual(reading["formulas"], dedicated["formulas"])

    def test_unknown_paper_returns_404(self):
        response = self.client.get("/api/paper/__not_a_paper__/formulas")
        self.assertEqual(response.status_code, 404)

    def test_paper_page_and_vendored_katex_are_offline_ready(self):
        page = self.client.get("/paper")
        self.assertEqual(page.status_code, 200)
        self.assertIn("公式", page.text)
        self.assertIn("/static/vendor/katex/katex.min.css", page.text)
        script = self.client.get("/static/vendor/katex/katex.min.js")
        self.assertEqual(script.status_code, 200)
        self.assertIn("renderToString", script.text)
        style = self.client.get("/static/vendor/katex/katex.min.css")
        self.assertEqual(style.status_code, 200)
        self.assertIn("KaTeX_Main", style.text)
        font = self.client.get("/static/vendor/katex/KaTeX_Main-Regular-B22Nviop.woff2")
        self.assertEqual(font.status_code, 200)
        self.assertIn("font/woff2", font.headers.get("content-type", ""))


if __name__ == "__main__":
    unittest.main()
