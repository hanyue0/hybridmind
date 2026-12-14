"""图谱与 Future Work 工具（D2）。

- ``graph_neighbors``：在 20 篇语料的本地引用图上查「引用了谁 / 被谁引用」；
- ``future_work``：从论文的 Future Work / Limitations / Conclusion 段落中
  用确定性句式规则抽取未来方向候选。去重与跨论文时间线判断在 D7 做。

两者都对模型输出做防护：论文不在清单里就返回清晰错误，不静默编造节点。
"""

from __future__ import annotations

import re
from typing import List

from ..corpus import base_arxiv
from ..graph import CitationGraph
from .base import ToolError, ToolRegistry, ToolSpec, object_schema
from .corpus import CorpusIndex

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_FUTURE_CUE = re.compile(
    r"\bfuture (work|research|directions?|stud(y|ies)|investigations?|extensions?|explorations?)\b"
    r"|\bremains? (an? )?open\b|\bopen (questions?|problems?)\b|\bwe leave\b"
    r"|\bfuture work\b|\bfuture research\b",
    re.IGNORECASE,
)
_LIMITATION = re.compile(r"limitation|limitations", re.IGNORECASE)
_META_SENTENCE = re.compile(
    r"^(we (discuss|describe|present|summarize) (the )?(limitations|future)|related work|appendix)",
    re.IGNORECASE,
)


def _sentences(text: str) -> List[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text or "") if len(s.strip()) >= 35]


def _future_score(sentence: str, section: str) -> tuple[float, str]:
    section_l = (section or "").lower()
    if "future" in section_l or "展望" in section_l:
        return 4.0 + (2.0 if _FUTURE_CUE.search(sentence) else 0.0), "future_section"
    if _LIMITATION.search(section):
        return 2.5 + (1.5 if _FUTURE_CUE.search(sentence) else 0.0), "limitation_section"
    if "conclusion" in section_l or "discussion" in section_l or "结论" in section_l:
        if _FUTURE_CUE.search(sentence):
            return 3.0, "conclusion_cue"
        return 0.0, ""
    if _FUTURE_CUE.search(sentence):
        return 2.0, "cue"
    return 0.0, ""


def extract_future_items(
    index: CorpusIndex,
    paper: str,
    limit: int = 4,
) -> List[dict]:
    if paper not in index.available_names():
        raise ToolError(f"论文不存在或未下载：{paper}")
    loaded = index.store.load(paper)
    meta = index.by_name.get(paper, {})
    out: List[dict] = []
    seen = set()
    for chunk in loaded.chunks:
        for sentence in _sentences(chunk.text):
            if sentence[:1].islower() or _META_SENTENCE.match(sentence):
                continue
            score, kind = _future_score(sentence, chunk.section)
            if score <= 0 or sentence in seen:
                continue
            seen.add(sentence)
            out.append(
                {
                    "paper": paper,
                    "title": meta.get("title", paper),
                    "chunk_id": chunk.id,
                    "page": chunk.page,
                    "section": chunk.section,
                    "text": sentence,
                    "kind": kind,
                    "score": round(score, 2),
                }
            )
    out.sort(key=lambda row: (-row["score"], row["page"], row["chunk_id"]))
    return out[:limit]


def all_future_items(index: CorpusIndex, limit: int = 12) -> List[dict]:
    rows: List[dict] = []
    for name in index.available_names():
        try:
            rows.extend(extract_future_items(index, name, limit=2))
        except Exception:  # 单篇损坏不影响其它论文
            continue
    rows.sort(key=lambda row: (-row["score"], row["paper"], row["page"]))
    return rows[:limit]


def _resolve_paper(index: CorpusIndex, paper: str) -> str:
    value = (paper or "").strip()
    for meta in index.by_name.values():
        if value == meta.get("name") or value == meta.get("arxiv") or value == base_arxiv(meta):
            return meta["name"]
    for name, meta in index.by_name.items():
        if value.lower() in str(meta.get("title", "")).lower():
            return name
    raise ToolError(f"未找到论文：{paper}")


def register_insight_tools(registry: ToolRegistry, index: CorpusIndex, graph: CitationGraph) -> None:
    def graph_neighbors(args: dict) -> dict:
        raw = str(args["paper"])
        name = _resolve_paper(index, raw)
        node = graph.resolve_node(name)
        info = graph.node_info(node)
        direction = str(args.get("direction") or "both")
        limit = int(args.get("limit") or 10)
        neighbors = graph.neighbors(node, direction=direction, limit=limit)
        return {
            "paper": name,
            "node": node,
            "info": info,
            "direction": direction,
            **neighbors,
        }

    def future_work(args: dict) -> dict:
        paper = str(args.get("paper") or "").strip()
        limit = int(args.get("limit") or 6)
        if paper:
            items = extract_future_items(index, _resolve_paper(index, paper), limit=limit)
        else:
            items = all_future_items(index, limit=limit)
        return {"paper": paper, "count": len(items), "items": items}

    registry.register(
        ToolSpec(
            name="graph_neighbors",
            description=(
                "查询 20 篇论文的本地引用图谱：某篇论文引用了哪些库内论文（references），"
                "或被哪些库内论文引用（cited_by）。"
            ),
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "论文 name 或 arXiv id"},
                    "direction": {
                        "type": "string",
                        "description": "both / references / cited_by",
                        "enum": ["both", "references", "cited_by"],
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                },
                required=["paper"],
            ),
            handler=graph_neighbors,
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="future_work",
            description=(
                "从论文的 Future Work / Limitations / Conclusion 段落抽取未来方向候选；"
                "返回论文名、页码、原文句子和抽取依据，不编造。"
            ),
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "可选：论文 name 或 arXiv id"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 30},
                },
                required=[],
            ),
            handler=future_work,
            read_only=True,
        )
    )
