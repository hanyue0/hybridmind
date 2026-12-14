"""从本地 PDF 的 References 段抽取「语料内部」引用边。

D2 先用确定性规则打通图谱，不请大模型当裁判：
1. 取 PDF 最后一次出现的 ``References`` / ``Bibliography`` 标题之后的文本；
2. 如果被引工作的 arXiv id 或标题前 6 个实词出现，则判定为引用；
3. 同一工作的 v1/v7 合并到 base_arxiv 节点，去重后输出边。

D5 起优先使用 ``app.rag.references`` 的结构化条目逐条匹配：可以记录
命中条目序号/页码/标签，并避免附录标题造成的误判；旧版整段文本匹配保留
给没有条目的输入与回归测试。D6 会在此基础上补引用含金量与被引上下文。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence

import pymupdf

from ..corpus import base_arxiv
from ..rag.references import extract_references_from_pdf

_REF_HEADING = re.compile(
    r"(?im)^\s*(?:\d+(?:\.\d+)*\s+)?(references|bibliography)\s*$"
)
_NON_WORD = re.compile(r"[^a-z0-9]+")


def normalize_text(text: str) -> str:
    return _NON_WORD.sub(" ", (text or "").lower()).strip()


def compact_text(text: str) -> str:
    """去掉所有非字母数字，用于容忍 PDF 断行/连字符造成的标题差异。"""
    return _NON_WORD.sub("", (text or "").lower())


def reference_section(full_text: str) -> str:
    """返回最后一个 References 标题之后的文本；没有则返回空串。"""
    matches = list(_REF_HEADING.finditer(full_text or ""))
    if not matches:
        return ""
    return full_text[matches[-1].end():]


def pdf_text(path: str | Path) -> str:
    doc = pymupdf.open(str(path))
    try:
        return "\n".join(page.get_text("text") for page in doc)
    finally:
        doc.close()


def _title_fragment(title: str, words: int = 6) -> str:
    return " ".join(normalize_text(title).split()[:words])


def _match_entry(raw: str, target: dict, source_base: str) -> tuple[bool, bool]:
    """在一条参考文献里匹配目标工作，返回 (arxiv 命中, 标题命中)。"""
    target_base = base_arxiv(target)
    ref_low = (raw or "").lower()
    arxiv_hit = bool(
        target_base
        and re.search(rf"(?<!\d){re.escape(target_base)}(?!\d)", ref_low, flags=re.IGNORECASE)
    )
    fragment = _title_fragment(target.get("title", ""))
    compact_fragment = compact_text(fragment)
    title_hit = bool(
        (len(fragment) > 15 and fragment in normalize_text(raw))
        or (len(compact_fragment) > 12 and compact_fragment in compact_text(raw))
    )
    return arxiv_hit, title_hit


def extract_edges_from_entries(
    papers: Sequence[dict],
    entries_by_name: Dict[str, Sequence[dict]],
    texts: Optional[Dict[str, str]] = None,
) -> List[dict]:
    """用结构化 References 条目抽取语料内引用边。

    与旧版「整段 References 文本里搜标题/arXiv id」相比，这里逐条匹配：
    - 可以记录命中条目在参考文献中的序号、页码；
    - 避免附录/正文里偶然出现标题造成的误判；
    - 有多个条目命中同一目标时合并成一条边并记录 mentions。
    """
    grouped: Dict[tuple[str, str], dict] = {}
    for source in papers:
        source_name = source["name"]
        source_base = base_arxiv(source)
        entries = list(entries_by_name.get(source_name) or [])
        if not entries and texts and texts.get(source_name):
            # 兼容没有解析出条目的旧论文：退化为单条整段匹配。
            entries = [{"index": 0, "page": 0, "raw": reference_section(texts[source_name])}]
        for entry in entries:
            raw = str(entry.get("raw") or "")
            if not raw:
                continue
            for target in papers:
                target_base = base_arxiv(target)
                if not target_base or target_base == source_base:
                    continue
                arxiv_hit, title_hit = _match_entry(raw, target, source_base)
                if not (arxiv_hit or title_hit):
                    continue
                key = (source_base, target_base)
                row = grouped.setdefault(
                    key,
                    {
                        "source": source_base,
                        "target": target_base,
                        "source_papers": [],
                        "target_papers": [],
                        "evidence": set(),
                        "reference_indices": set(),
                        "reference_pages": set(),
                        "reference_labels": set(),
                        "mentions": 0,
                    },
                )
                if source_name not in row["source_papers"]:
                    row["source_papers"].append(source_name)
                if target["name"] not in row["target_papers"]:
                    row["target_papers"].append(target["name"])
                row["evidence"].add(
                    ",".join(
                        part
                        for part, hit in (("arxiv", arxiv_hit), ("title", title_hit))
                        if hit
                    )
                )
                if int(entry.get("index") or 0) > 0:
                    row["reference_indices"].add(int(entry["index"]))
                if int(entry.get("page") or 0) > 0:
                    row["reference_pages"].add(int(entry["page"]))
                if entry.get("label"):
                    row["reference_labels"].add(str(entry["label"]))
                row["mentions"] += 1
    edges = []
    for row in grouped.values():
        edges.append(
            {
                "source": row["source"],
                "target": row["target"],
                "source_papers": sorted(row["source_papers"]),
                "target_papers": sorted(row["target_papers"]),
                "evidence": ",".join(sorted(row["evidence"])),
                "kind": "reference",
                "weight": 1.0,
                "mentions": row["mentions"],
                "reference_indices": sorted(row["reference_indices"]),
                "reference_pages": sorted(row["reference_pages"]),
                "reference_labels": sorted(row["reference_labels"]),
            }
        )
    edges.sort(key=lambda item: (item["source"], item["target"]))
    return edges


def extract_edges_from_texts(papers: Sequence[dict], texts: Dict[str, str]) -> List[dict]:
    """输入论文清单与 {name: full_text}，输出去重后的引用边。"""
    grouped: Dict[tuple[str, str], dict] = {}
    for source in papers:
        source_name = source["name"]
        source_base = base_arxiv(source)
        ref = reference_section(texts.get(source_name, ""))
        if not ref:
            continue
        ref_low = ref.lower()
        ref_norm = normalize_text(ref)
        for target in papers:
            target_base = base_arxiv(target)
            if not target_base or target_base == source_base:
                continue
            arxiv_hit = re.search(
                rf"(?<!\d){re.escape(target_base)}(?!\d)", ref_low, flags=re.IGNORECASE
            )
            fragment = _title_fragment(target.get("title", ""))
            title_hit = len(fragment) > 15 and fragment in ref_norm
            if not (arxiv_hit or title_hit):
                continue
            evidence = ",".join(
                part for part, hit in (("arxiv", bool(arxiv_hit)), ("title", title_hit)) if hit
            )
            key = (source_base, target_base)
            row = grouped.setdefault(
                key,
                {
                    "source": source_base,
                    "target": target_base,
                    "source_papers": [],
                    "target_papers": [],
                    "evidence": set(),
                },
            )
            if source_name not in row["source_papers"]:
                row["source_papers"].append(source_name)
            if target["name"] not in row["target_papers"]:
                row["target_papers"].append(target["name"])
            row["evidence"].add(evidence)
        # 一个 source 文档处理完后再落到下一份
    edges = []
    for row in grouped.values():
        rows = sorted(row["evidence"])
        edges.append(
            {
                "source": row["source"],
                "target": row["target"],
                "source_papers": sorted(row["source_papers"]),
                "target_papers": sorted(row["target_papers"]),
                "evidence": ",".join(rows),
                "kind": "reference",
                "weight": 1.0,
            }
        )
    edges.sort(key=lambda item: (item["source"], item["target"]))
    return edges


def extract_edges_from_pdfs(papers: Sequence[dict], papers_dir: str | Path) -> List[dict]:
    root = Path(papers_dir)
    entries: Dict[str, List[dict]] = {}
    texts: Dict[str, str] = {}
    for meta in papers:
        pdf = root / f"{meta['name']}.pdf"
        if pdf.exists():
            parsed = extract_references_from_pdf(pdf)
            if parsed:
                entries[meta["name"]] = parsed
            # 无条目时保留整段文本兜底，不要因为结构化解析失败而丢失一条边。
            if not parsed:
                texts[meta["name"]] = pdf_text(pdf)
    return extract_edges_from_entries(papers, entries, texts=texts)


def save_edges(edges: Iterable[dict], path: str | Path) -> None:
    import json

    rows = list(edges)
    target = Path(path)
    target.write_text(
        json.dumps(
            {
                "description": "本地 20 篇语料的语料内引用边；由 scripts/build_citation_graph.py 生成。",
                "edge_count": len(rows),
                "edges": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
