"""D13/P1-1 测试：上传时同源版本识别、差异摘要与不覆盖约束。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from app.corpus import load_manifest
from app.rag.parser import Chunk, Paper
from app.upload_versions import (
    classify_version_relation,
    compare_uploaded_with_existing,
    extract_upload_identity,
    find_version_candidates,
    format_diff_headline,
    paper_front_text,
    read_upload_metadata,
    recommendation_text,
    remove_uploaded_paper,
    unique_upload_stem,
    write_upload_metadata,
)


def _paper(name: str, abstract: str, intro: str) -> Paper:
    return Paper(
        name=name,
        path="",
        n_pages=2,
        chunks=[
            Chunk("S1", 1, f"Abstract\n{abstract}", section="Abstract"),
            Chunk("S2", 2, f"Introduction\n{intro}", section="Introduction"),
        ],
    )


class UploadVersionMatchTest(unittest.TestCase):
    def test_arxiv_identity_prefers_pdf_text_and_uses_filename_version_if_needed(self):
        a = extract_upload_identity("1706.03762v1.pdf", "arXiv:1706.03762v7 [cs.CL]")
        self.assertEqual(a["base_arxiv"], "1706.03762")
        self.assertEqual(a["version_number"], 7)
        b = extract_upload_identity("1706.03762.pdf", "arXiv:1706.03762v1 [cs.CL]")
        self.assertEqual(b["version_number"], 1)
        c = extract_upload_identity("1706.03762v7.pdf", "no arxiv stamp here")
        self.assertEqual(c["base_arxiv"], "1706.03762")
        self.assertEqual(c["version_number"], 7)
        d = extract_upload_identity("renamed.pdf", "arXiv:2106.09685v2")
        self.assertEqual((d["base_arxiv"], d["version_number"]), ("2106.09685", 2))

    def test_find_same_work_by_arxiv_returns_both_attention_versions(self):
        identity = extract_upload_identity("new.pdf", "arXiv:1706.03762v1 [cs.CL]")
        rows = find_version_candidates(identity, "", load_manifest())
        names = {row["name"] for row in rows}
        self.assertEqual(names, {"attention_1706.03762v1", "attention_1706.03762v7"})
        self.assertEqual({row["version"] for row in rows}, {"v1", "v7"})
        self.assertTrue(all(row["source"] == "corpus" for row in rows))
        self.assertTrue(all(row["replaceable"] is False for row in rows))

    def test_title_fallback_finds_same_work_without_arxiv_id(self):
        identity = extract_upload_identity("unknown.pdf", "no id")
        rows = find_version_candidates(
            identity,
            "Attention Is All You Need\nAbstract ...",
            load_manifest(),
        )
        self.assertEqual({row["name"] for row in rows}, {"attention_1706.03762v1", "attention_1706.03762v7"})

    def test_upload_metadata_can_join_candidates_but_corpus_origin_remains(self):
        identity = extract_upload_identity("1706.03762v8.pdf", "arXiv:1706.03762v8")
        uploaded = {"name": "my_upload", "title": "Attention Is All You Need", "base_arxiv": "1706.03762", "version": "v8", "version_number": 8, "source": "upload"}
        rows = find_version_candidates(identity, "", load_manifest(), [uploaded])
        sources = {row["name"]: row["source"] for row in rows}
        self.assertEqual(sources.get("my_upload"), "uploaded")
        self.assertEqual(sources.get("attention_1706.03762v7"), "corpus")
        self.assertFalse(next(r for r in rows if r["name"] == "attention_1706.03762v7")["replaceable"])


class VersionRelationTest(unittest.TestCase):
    def test_relation_old_incoming_against_newer_existing_recommends_keep_new(self):
        cands = [
            {"name": "v7", "source": "corpus", "version": "v7", "version_number": 7},
            {"name": "v1", "source": "corpus", "version": "v1", "version_number": 1},
        ]
        r = classify_version_relation(1, cands)
        self.assertEqual(r["relation"], "same_version")  # v1 已在库中
        self.assertEqual(r["recommended_action"], "cancel")
        self.assertFalse(r["can_replace"])
        cands_only_newer = [cands[0]]
        r2 = classify_version_relation(1, cands_only_newer)
        self.assertEqual(r2["relation"], "incoming_older")
        self.assertEqual(r2["recommended_action"], "cancel")
        self.assertFalse(r2["can_replace"])
        self.assertIn("建议保留库内新版", recommendation_text("incoming_older", "v1", cands_only_newer, False))

    def test_newer_upload_can_replace_only_uploaded_versions(self):
        builtin = {"name": "b_v1", "source": "corpus", "version": "v1", "version_number": 1, "title": "Work", "name": "b_v1"}
        uploaded = {"name": "u_v1", "source": "uploaded", "version": "v1", "version_number": 1, "title": "Work", "name": "u_v1"}
        r = classify_version_relation(2, [builtin, uploaded])
        self.assertEqual(r["relation"], "incoming_newer")
        self.assertTrue(r["can_replace"])
        self.assertEqual(r["replace_targets"], ["u_v1"])
        self.assertEqual(r["recommended_action"], "replace")
        only_builtin = classify_version_relation(2, [builtin])
        self.assertEqual(only_builtin["recommended_action"], "keep_both")
        self.assertFalse(only_builtin["can_replace"])

    def test_same_version_uploaded_can_be_explicitly_replaced_but_corpus_cannot(self):
        up = {"name": "u_v1", "source": "uploaded", "version": "v1", "version_number": 1, "title": "Work", "name": "u_v1"}
        self.assertTrue(classify_version_relation(1, [up])["can_replace"])
        self.assertEqual(classify_version_relation(1, [up])["replace_targets"], ["u_v1"])
        corpus = {"name": "c_v1", "source": "corpus", "version": "v1", "version_number": 1, "title": "Work", "name": "c_v1"}
        self.assertFalse(classify_version_relation(1, [corpus])["can_replace"])

    def test_version_unknown_does_not_invent_a_version(self):
        r = classify_version_relation(None, [{"name": "a", "source": "corpus", "version": "latest", "version_number": None}])
        self.assertEqual(r["relation"], "unknown")
        self.assertEqual(r["recommended_action"], "keep_both")


class DiffAndStorageTest(unittest.TestCase):
    def test_diff_uses_abstract_and_section_boundaries(self):
        old = _paper("old", "We propose a small model. It is faster. Our experiments show gains.", "We compare on three tasks.")
        new = _paper("new", "We propose a small model. It is faster. A new paragraph discusses limitations.", "We compare on four tasks. We include one more dataset.")
        diff = compare_uploaded_with_existing(new, old)
        self.assertGreater(diff["abstract"]["similarity"], 0.0)
        self.assertGreaterEqual(diff["abstract"]["added_total"], 1)
        self.assertGreaterEqual(diff["abstract"]["removed_total"], 1)
        self.assertTrue(diff["abstract"]["added"])
        self.assertEqual(diff["length"]["pages_incoming"], 2)
        self.assertIn("摘要相似度", format_diff_headline(diff))
        self.assertIn("Introduction", {row["section"] for row in diff["sections"]["changed"]})
        self.assertTrue(paper_front_text(new).startswith("Abstract"))

    def test_unique_stem_never_overwrites_existing_uploads_or_builtin_names(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "foo.pdf").write_bytes(b"old")
            self.assertEqual(unique_upload_stem("foo", root, [{"name": "foo"}], extra_taken={"foo"}), "foo_2")
            (root / "foo_2.pdf").write_bytes(b"old2")
            self.assertEqual(unique_upload_stem("foo", root, [{"name": "foo"}], extra_taken={"foo"}), "foo_3")
            self.assertNotEqual(unique_upload_stem("attention_1706.03762v1", root, [], extra_taken={"attention_1706.03762v1"}), "attention_1706.03762v1")

    def test_sidecar_roundtrip_and_missing_pdf_is_ignored(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            write_upload_metadata(root, "good", {"name": "good", "title": "A Work", "base_arxiv": "1234.56789", "version": "v2", "version_number": 2})
            (root / "good.pdf").write_bytes(b"%PDF-1.4\n")
            write_upload_metadata(root, "stale", {"name": "stale", "title": "Stale"})
            rows = read_upload_metadata(root)
            self.assertEqual([m["name"] for m in rows], ["good"])
            self.assertEqual(rows[0]["version_number"], 2)

    def test_remove_uploaded_paper_only_removes_safe_upload_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for suffix in (".pdf", ".chunks.json", ".zh.json", ".meta.json"):
                (root / f"paper{suffix}").write_text("x", encoding="utf-8")
            removed = remove_uploaded_paper(root, "paper")
            self.assertEqual(len(removed), 4)
            self.assertFalse((root / "paper.pdf").exists())
            self.assertFalse((root / "paper.meta.json").exists())
            with self.assertRaises(ValueError):
                remove_uploaded_paper(root, "../escape")


if __name__ == "__main__":
    unittest.main()
