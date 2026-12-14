"""D4 测试：OCR 接入点、标题树与表格抽取。"""

from __future__ import annotations

import tempfile
import unittest
from unittest.mock import patch

import pymupdf

from app.agent import collect_evidence
from app.rag.parser import Paper, _Line, parse_pdf
from app.rag.tables import table_to_markdown
from app.tools import ToolRegistry, register_table_tools


def _make_text_and_table_pdf(path: str) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=360)
    page.insert_text((50, 45), "1 Introduction", fontsize=16)
    page.insert_text((50, 70), "This is body text for the outline test. " * 5, fontsize=9)
    page.insert_text((50, 110), "2 Method", fontsize=16)
    page.insert_text((50, 135), "Another paragraph of body text. " * 6, fontsize=9)
    x0, y0, width, height = 50, 175, 100, 30
    for row in range(3):
        page.draw_line((x0, y0 + row * height), (x0 + 3 * width, y0 + row * height))
    for col in range(4):
        page.draw_line((x0 + col * width, y0), (x0 + col * width, y0 + 2 * height))
    for col, text in enumerate(["model", "bleu", "year"]):
        page.insert_text((x0 + col * width + 5, y0 + 20), text, fontsize=10)
    for col, text in enumerate(["BERT", "31.0", "2018"]):
        page.insert_text((x0 + col * width + 5, y0 + 50), text, fontsize=10)
    doc.save(path)
    doc.close()


class TitleTreeTest(unittest.TestCase):
    def test_outline_from_font_sizes_when_no_bookmarks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/outline.pdf"
            _make_text_and_table_pdf(path)
            paper = parse_pdf(path, with_ocr=False)
        titles = [row["title"] for row in paper.outline]
        self.assertIn("1 Introduction", titles)
        self.assertIn("2 Method", titles)
        self.assertTrue(any(row.get("source") == "font" for row in paper.outline))

    def test_bookmark_outline_is_preferred(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/bookmark.pdf"
            doc = pymupdf.open()
            page = doc.new_page()
            page.insert_text((50, 50), "1 Introduction", fontsize=16)
            doc.set_toc([[1, "1 Introduction", 1], [2, "1.1 Detail", 1]])
            doc.save(path)
            doc.close()
            paper = parse_pdf(path, with_ocr=False)
        self.assertEqual([row["level"] for row in paper.outline], [1, 2])
        self.assertTrue(all(row["source"] == "bookmark" for row in paper.outline))


class TableTest(unittest.TestCase):
    def test_markdown_normalizes_empty_cells(self):
        md = table_to_markdown([["model", ""], ["BERT", "31.0"]])
        self.assertIn("| model |  |", md)
        self.assertIn("| --- | --- |", md)
        self.assertIn("| BERT | 31.0 |", md)

    def test_parse_pdf_with_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/table.pdf"
            _make_text_and_table_pdf(path)
            paper = parse_pdf(path, with_ocr=False, with_tables=True)
        self.assertTrue(paper.tables)
        markdown = paper.tables[0]["markdown"]
        self.assertIn("model", markdown)
        self.assertIn("BERT", markdown)
        self.assertIn("31.0", markdown)

    def test_read_tables_tool(self):
        class Store:
            def load(self, name):
                return Paper(
                    name=name, path="", n_pages=1,
                    tables=[{"page": 1, "bbox": [0, 0, 1, 1],
                             "markdown": "| a | b |\n| --- | --- |\n| 1 | 2 |"}],
                )

        class FakeIndex:
            def __init__(self):
                self.store = Store()
                self.by_name = {
                    "a": {"name": "a", "arxiv": "1111.00001", "base_arxiv": "1111.00001",
                          "title": "Paper A"}
                }

            def available_names(self):
                return ["a"]

        registry = ToolRegistry()
        register_table_tools(registry, FakeIndex())
        result = registry.execute("read_tables", {"paper": "a"})
        self.assertTrue(result.ok, result.error)
        self.assertEqual(result.data["count"], 1)
        self.assertIn("| 1 | 2 |", result.data["tables"][0]["markdown"])

    def test_table_result_is_citable(self):
        evidence = collect_evidence([
            {"tool": "read_tables", "ok": True, "data": {
                "paper": "a", "count": 1,
                "tables": [{"page": 2, "markdown": "| a | b |\n| --- | --- |\n| 1 | 2 |"}],
            }}
        ])
        self.assertEqual(len(evidence), 1)
        self.assertEqual(evidence[0].section, "table")
        self.assertTrue(evidence[0].chunk_id.startswith("table:a:p2"))


class OcrIntegrationTest(unittest.TestCase):
    def test_blank_page_uses_ocr_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/scan.pdf"
            source = pymupdf.open()
            source.new_page().insert_text((50, 50), "fake scan", fontsize=12)
            image = source[0].get_pixmap(dpi=72).tobytes("png")
            source.close()
            doc = pymupdf.open()
            page = doc.new_page()
            page.insert_image(page.rect, stream=image)
            doc.save(path)
            doc.close()
            fake_lines = [
                _Line(
                    page=1,
                    text="This paragraph was produced by a mocked OCR engine and contains enough text to become a chunk. " * 2,
                    bbox=(10, 10, 400, 40),
                    size=10.0,
                    bold=False,
                )
            ]
            with patch("app.rag.parser._ocr_lines_for_page", return_value=fake_lines):
                paper = parse_pdf(path, with_ocr=True, min_chars=40)
        self.assertEqual(paper.ocr_pages, [1])
        self.assertTrue(paper.chunks)
        self.assertIn("mocked OCR", paper.chunks[0].text)


if __name__ == "__main__":
    unittest.main()
