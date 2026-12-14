"""从本地 PDF 的 References 段抽取「语料内部」引用边。

D2 先用确定性规则打通图谱，不请大模型当裁判：
1. 取 PDF 最后一次出现的 ``References`` / ``Bibliography`` 标题之后的文本；
2. 如果被引工作的 arXiv id 或标题前 6 个实词出现，则判定为引用；
3. 同一工作的 v1/v7 合并到 base_arxiv 节点，去重后输出边。

这条规则只解决「语料内 20 篇彼此引没引」，不追求完整参考文献解析；
D6 会在此基础上补：引用含金量、被引上下文、与外部检索结果的融合。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Iterable, List, Sequence

import pymupdf

from ..corpus import base_arxiv

_REF_HEADING = re.compile(
    r"(?im)^\s*(?:\d+(?:\.\d+)*\s+)?(references|bibliography)\s*$"
)
_NON_WORD = re.compile(r"[^a-z0-9]+")


def normalize_text(text: str) -> str:
    return _NON_WORD.sub(" ", (text or "").lower()).strip()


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
    texts: Dict[str, str] = {}
    for meta in papers:
        pdf = root / f"{meta['name']}.pdf"
        if pdf.exists():
            texts[meta["name"]] = pdf_text(pdf)
    return extract_edges_from_texts(papers, texts)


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
