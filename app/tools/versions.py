"""版本差异工具：对同一论文的 v1 / v7 做结构化对比。

D3 先做确定性文本对比，不请大模型判断「改了哪里」：
- 摘要：从 PDF 前两页抽取 Abstract，去掉脚注/会议信息；
- 章节：按 parser 缓存的 section 聚合，比较共有/新增/缺失；
- 相似度：difflib.SequenceMatcher，完全可复算；
- 输出：相似度、摘要增删句、章节相似度、版本新旧建议。
"""

from __future__ import annotations

import difflib
import re
from typing import Dict, List

import pymupdf

from ..corpus import base_arxiv
from .base import ToolError, ToolRegistry, ToolSpec, object_schema
from .corpus import CorpusIndex, resolve_paper_name

_ABSTRACT_START = re.compile(r"\bAbstract\b", re.IGNORECASE)
_ABSTRACT_END = re.compile(
    r"\n\s*(?:(?:\d+(?:\.\d+)*)\s+)?(?:Introduction|引言)\b"
    r"|\n\s*[*∗†‡]\s*"
    r"|\n\s*(?:Equal contribution|Work performed|Proceedings|Conference on|arXiv:|Keywords?)\b",
    re.IGNORECASE,
)
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+")


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip().lower()


def _sentences(text: str) -> List[str]:
    return [s.strip() for s in _SENT_SPLIT.split(text or "") if len(s.strip()) > 10]


def extract_abstract(full_text: str) -> str:
    match = _ABSTRACT_START.search(full_text or "")
    if not match:
        return ""
    tail = full_text[match.end():]
    end = _ABSTRACT_END.search(tail)
    if end:
        tail = tail[: end.start()]
    tail = re.sub(r"\s+", " ", tail).strip()
    return tail[:4000]


def _pdf_first_pages_text(path, pages: int = 2) -> str:
    doc = pymupdf.open(str(path))
    try:
        return "\n".join(doc[i].get_text("text") for i in range(min(pages, doc.page_count)))
    finally:
        doc.close()


def _sections(paper) -> Dict[str, str]:
    grouped: Dict[str, List[str]] = {}
    for chunk in paper.chunks:
        section = (chunk.section or "").strip()
        if not section:
            continue
        grouped.setdefault(section, []).append(chunk.text)
    return {key: " ".join(values) for key, values in grouped.items()}


def _sentence_changes(a: str, b: str, limit: int = 8) -> dict:
    left, right = _sentences(a), _sentences(b)
    matcher = difflib.SequenceMatcher(
        None, [_normalize(item) for item in left], [_normalize(item) for item in right]
    )
    removed: List[str] = []
    added: List[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        removed.extend(left[i1:i2])
        added.extend(right[j1:j2])
    return {
        "removed": removed[:limit],
        "added": added[:limit],
        "removed_total": len(removed),
        "added_total": len(added),
    }


def _version_number(meta: dict) -> int:
    match = re.search(r"(\d+)$", str(meta.get("version") or ""))
    return int(match.group(1)) if match else 0


def compare_papers(
    index: CorpusIndex,
    paper_a: str,
    paper_b: str,
) -> dict:
    name_a = resolve_paper_name(index, paper_a)
    name_b = resolve_paper_name(index, paper_b)
    loaded_a = index.store.load(name_a)
    loaded_b = index.store.load(name_b)
    meta_a = index.by_name.get(name_a, {})
    meta_b = index.by_name.get(name_b, {})
    sections_a = _sections(loaded_a)
    sections_b = _sections(loaded_b)

    abstract_a = ""
    abstract_b = ""
    for name, target in ((name_a, "a"), (name_b, "b")):
        try:
            text = _pdf_first_pages_text(index.store.resolve(name, ".pdf"))
            value = extract_abstract(text)
        except Exception:
            value = ""
        if not value:
            value = ""
        if target == "a":
            abstract_a = value
        else:
            abstract_b = value

    if not abstract_a:
        abstract_a = sections_a.get("Abstract") or sections_a.get("ABSTRACT") or ""
    if not abstract_b:
        abstract_b = sections_b.get("Abstract") or sections_b.get("ABSTRACT") or ""

    norm_a, norm_b = _normalize(abstract_a), _normalize(abstract_b)
    abstract_similarity = (
        round(difflib.SequenceMatcher(None, norm_a, norm_b).ratio(), 4)
        if norm_a and norm_b
        else 0.0
    )
    common = [key for key in sections_a if key in sections_b]
    changed_sections = []
    for key in common:
        if key.lower() in ("abstract", "attention is all you need"):
            continue
        left, right = _normalize(sections_a[key]), _normalize(sections_b[key])
        ratio = difflib.SequenceMatcher(None, left, right).ratio()
        changed_sections.append(
            {
                "section": key,
                "similarity": round(ratio, 4),
                "chars_a": len(sections_a[key]),
                "chars_b": len(sections_b[key]),
            }
        )
    changed_sections.sort(key=lambda row: row["similarity"])

    same_work = base_arxiv(meta_a) == base_arxiv(meta_b)
    newer = ""
    if same_work:
        newer = name_b if _version_number(meta_b) >= _version_number(meta_a) else name_a

    return {
        "paper_a": name_a,
        "paper_b": name_b,
        "title_a": meta_a.get("title", name_a),
        "title_b": meta_b.get("title", name_b),
        "same_work": same_work,
        "version_a": meta_a.get("version"),
        "version_b": meta_b.get("version"),
        "newer": newer,
        "abstract": {
            "a": abstract_a[:1800],
            "b": abstract_b[:1800],
            "similarity": abstract_similarity,
            **_sentence_changes(abstract_a, abstract_b),
        },
        "sections": {
            "only_a": [key for key in sections_a if key not in sections_b],
            "only_b": [key for key in sections_b if key not in sections_a],
            "changed": changed_sections[:12],
        },
        "length": {
            "chars_a": sum(len(value) for value in sections_a.values()),
            "chars_b": sum(len(value) for value in sections_b.values()),
            "pages_a": loaded_a.n_pages,
            "pages_b": loaded_b.n_pages,
        },
        "recommendation": (
            f"同一工作的不同版本；建议保留更新版本 {newer}，旧版留作差异对比。"
            if same_work and newer
            else ("两篇标题/版本高度相似，建议人工确认是否为同一工作。" if abstract_similarity > 0.8 else "未发现同一版本的证据。")
        ),
    }


def register_version_tools(registry: ToolRegistry, index: CorpusIndex) -> None:
    def compare_versions(args: dict) -> dict:
        return compare_papers(index, str(args["paper_a"]), str(args["paper_b"]))

    registry.register(
        ToolSpec(
            name="compare_versions",
            description=(
                "对比两篇论文（或同一论文两个版本）的摘要、章节与长度差异；"
                "返回可复算的相似度和摘要增删句，适合 v1 vs v7 版本审计。"
            ),
            parameters=object_schema(
                {
                    "paper_a": {"type": "string", "description": "论文 name 或 arXiv id"},
                    "paper_b": {"type": "string", "description": "论文 name 或 arXiv id"},
                },
                required=["paper_a", "paper_b"],
            ),
            handler=compare_versions,
            read_only=True,
        )
    )
