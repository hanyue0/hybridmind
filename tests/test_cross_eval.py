"""D13/P2-1 测试：独立跨论文评测集、人工金标和规范化判分。"""

from __future__ import annotations

import json
import re
import unittest
from collections import Counter, defaultdict
from pathlib import Path

from app.config import ROOT
from app.eval.run_eval_cross import _gold_group_coverage, facts_match, normalize_fact

DATASET = ROOT / "data" / "eval_cross.jsonl"


def _rows() -> list[dict]:
    return [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines() if line.strip()]


class CrossDatasetTest(unittest.TestCase):
    def test_dataset_shape_and_coverage(self):
        rows = _rows()
        self.assertEqual(len(rows), 17)
        self.assertEqual(len({r["id"] for r in rows}), 17)
        self.assertEqual(Counter(r["type"] for r in rows), {"comparison": 10, "single_fact": 7})
        for row in rows:
            self.assertTrue(row["id"].startswith("cross_"))
            self.assertTrue(row["answer"].strip())
            self.assertTrue(row["required_facts"])
            self.assertTrue(row["papers"])
            self.assertTrue(row["gold_sources"])
            self.assertTrue(row.get("answerable", True))
        # 至少覆盖 10 篇不同的论文，且比较题里有多个不同目标论文
        self.assertGreaterEqual(len({p for r in rows for p in r["papers"]}), 10)
        self.assertTrue(all(len(r["papers"]) >= 2 for r in rows if r["type"] == "comparison"))

    def test_gold_sources_point_to_existing_chunk_and_quote(self):
        cache = {}
        for row in _rows():
            for gold in row["gold_sources"]:
                paper = gold["paper"]
                if paper not in cache:
                    data = json.loads((ROOT / "data" / "papers" / f"{paper}.chunks.json").read_text(encoding="utf-8"))
                    cache[paper] = {c["id"]: c for c in data["chunks"]}
                chunk = cache[paper].get(gold["chunk_id"])
                self.assertIsNotNone(chunk, f"{row['id']} 来源 chunk 不存在")
                self.assertEqual(chunk["page"], gold["page"], f"{row['id']} 来源页不一致")
                self.assertEqual(re.sub(r"\s+", " ", chunk["text"]).strip(), gold["quote"])

    def test_every_reference_answer_matches_its_required_facts(self):
        for row in _rows():
            self.assertTrue(facts_match(row["answer"], row["required_facts"]), row["id"])

    def test_facts_match_normalizes_format_and_requires_all_groups(self):
        self.assertEqual(normalize_fact("GPT-3 175.0B / BERT-base 110M"), "gpt31750bbertbase110m")
        self.assertTrue(
            facts_match(
                "BERT-base 为 110M 参数 [S6]，BERT-large 为 340M [S6]，GPT-3 为 175.0B [S9]。",
                [["110M"], ["340M"], ["175B", "175.0B"]],
            )
        )
        self.assertFalse(facts_match("BERT-base 110M，BERT-large 340M", [["110M"], ["340M"], ["175B"]]))
        self.assertTrue(facts_match("匹配或略提升下游性能", [["match", "匹配"], ["略提升", "slightly improve"]]))
        self.assertFalse(facts_match("GPT-3 175B", [["110M"], ["175B"]]))

    def test_gold_group_coverage_requires_each_paper(self):
        item = {
            "gold_sources": [
                {"paper": "bert", "chunk_id": "S75"},
                {"paper": "gpt3", "chunk_id": "S51"},
            ]
        }
        self.assertEqual(_gold_group_coverage(item, [("bert", "S75")]), (1, 2))
        self.assertEqual(_gold_group_coverage(item, [("bert", "S75"), ("gpt3", "S51")]), (2, 2))
        grouped = defaultdict(set)
        for gold in item["gold_sources"]:
            grouped[gold["paper"]].add(gold["chunk_id"])
        self.assertEqual(len(grouped), 2)


if __name__ == "__main__":
    unittest.main()
