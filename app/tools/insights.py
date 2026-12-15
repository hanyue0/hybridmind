"""图谱、引用上下文与 Future Work 工具（D2 起，D6 增强）。

- ``graph_neighbors``：查询施引/被引关系，支持按引用含金量过滤、带出正文上下文；
- ``citation_context``：查看「谁在什么章节、哪句话里引用了谁」，回答引用含金量问题；
- ``graph_rank``：用 PageRank / 度数 / 介数挖核心基石论文并给出可解释理由；
- ``future_work``：D6 起优先读语义聚类 + 时间线过滤后的缓存，自动排除疑似已被
  后续论文解决的方向；缓存缺失时回退到 D2 的规则抽取。
"""

from __future__ import annotations

from typing import List, Optional
from pathlib import Path

from ..graph import CitationGraph
from .arxiv import DEFAULT_TRACKING_CACHE, attach_external_latest, load_tracking_cache
from .base import ToolError, ToolRegistry, ToolSpec, object_schema
from .corpus import CorpusIndex, resolve_paper_name
from .future import (
    DEFAULT_FUTURE_CACHE,
    all_future_items,
    cache_has_work,
    extract_future_items,
    future_items_from_cache,
    load_future_work,
)


def _edge_rows(graph: CitationGraph, node: str, direction: str, args: dict) -> List[dict]:
    """把 graph.neighbors 的结果整理成带引用质量的边列表。"""
    neighbors = graph.neighbors(
        node,
        direction=direction,
        limit=int(args.get("limit") or 20),
        min_quality=args.get("min_quality"),
        exclude_perfunctory=bool(args.get("exclude_perfunctory")),
        with_contexts=True,
    )
    info = graph.node_info(node)
    rows = []
    for row in neighbors.get("neighbors") or []:
        if direction == "cited_by":
            source, target = row["id"], node
            source_title, target_title = row.get("title", ""), info.get("title", "")
        else:
            source, target = node, row["id"]
            source_title, target_title = info.get("title", ""), row.get("title", "")
        rows.append(
            {
                "source": source,
                "target": target,
                "source_title": source_title,
                "target_title": target_title,
                "relation": row.get("relation"),
                "quality_score": row.get("quality_score", 0.0),
                "quality_label": row.get("quality_label", ""),
                "perfunctory": row.get("perfunctory", False),
                "mentions": row.get("mentions", 0),
                "intext_mentions": row.get("intext_mentions", 0),
                "sections": row.get("sections", []),
                "reference_indices": row.get("reference_indices", []),
                "reference_pages": row.get("reference_pages", []),
                "contexts": row.get("contexts", []),
            }
        )
    return rows


def _rank_reason(graph: CitationGraph, row: dict, method: str = "") -> str:
    info = graph.node_info(row["id"])
    method_label = {
        "pagerank": "PageRank",
        "degree": "Degree 中心性",
        "in_degree": "入度中心性",
        "out_degree": "出度中心性",
        "betweenness": "Betweenness 介数",
    }.get(method, method or "图算法")
    parts = [
        f"{row['title']}（{row['year']}）",
        f"{method_label}={float(row.get('score') or 0.0):.4f}",
    ]
    if method != "pagerank":
        parts.append(f"PageRank={info.get('pagerank', 0.0):.4f}")
    parts.extend(
        [
            f"库内被引 {info.get('in_degree', 0)} 次",
            f"引用库内 {info.get('out_degree', 0)} 篇",
        ]
    )
    return "，".join(parts)


def register_insight_tools(
    registry: ToolRegistry,
    index: CorpusIndex,
    graph: CitationGraph,
    future_cache_path: Optional[str | Path] = None,
    arxiv_cache_path: Optional[str | Path] = None,
) -> None:
    cache_path = Path(future_cache_path or DEFAULT_FUTURE_CACHE)
    tracking_path = Path(arxiv_cache_path or DEFAULT_TRACKING_CACHE)
    cache_holder: dict = {}

    def _future_cache() -> Optional[dict]:
        if "data" not in cache_holder:
            cache_holder["data"] = load_future_work(cache_path)
        return cache_holder["data"]

    def _tracking_cache() -> Optional[dict]:
        if "tracking" not in cache_holder:
            cache_holder["tracking"] = load_tracking_cache(tracking_path)
        return cache_holder["tracking"]

    def graph_neighbors(args: dict) -> dict:
        raw = str(args["paper"])
        name = resolve_paper_name(index, raw)
        node = graph.resolve_node(name)
        info = graph.node_info(node)
        direction = str(args.get("direction") or "both")
        limit = int(args.get("limit") or 10)
        neighbors = graph.neighbors(
            node,
            direction=direction,
            limit=limit,
            min_quality=args.get("min_quality"),
            exclude_perfunctory=bool(args.get("exclude_perfunctory")),
            with_contexts=bool(args.get("with_contexts")),
        )
        return {
            "paper": name,
            "node": node,
            "info": info,
            "direction": direction,
            "neighbors": neighbors.get("neighbors", []),
            "filters": {
                "min_quality": args.get("min_quality"),
                "exclude_perfunctory": bool(args.get("exclude_perfunctory")),
            },
        }

    def citation_context(args: dict) -> dict:
        raw = str(args["paper"])
        name = resolve_paper_name(index, raw)
        node = graph.resolve_node(name)
        direction = str(args.get("direction") or "references")
        if direction not in ("references", "cited_by"):
            raise ToolError("direction 只能是 references 或 cited_by")
        target = str(args.get("target") or "").strip()
        args_for_edges = dict(args)
        if target:
            args_for_edges["limit"] = 50
        rows = _edge_rows(graph, node, direction, args_for_edges)
        if target:
            target_node = graph.resolve_node(resolve_paper_name(index, target))
            rows = [row for row in rows if row.get("target") == target_node or row.get("source") == target_node]
        rows = rows[: max(1, int(args.get("limit") or 6))]
        return {
            "paper": name,
            "node": node,
            "direction": direction,
            "target": target,
            "count": len(rows),
            "edges": rows,
        }

    def graph_rank(args: dict) -> dict:
        method = str(args.get("method") or "pagerank")
        top_k = int(args.get("top_k") or 5)
        rows = graph.rank(method, top_k=top_k)
        for row in rows:
            row["reason"] = _rank_reason(graph, row, method)
        return {
            "method": method,
            "top_k": top_k,
            "rows": rows,
            "summary": graph.summary(),
        }

    def future_work(args: dict) -> dict:
        paper = str(args.get("paper") or "").strip()
        limit = int(args.get("limit") or 6)
        exclude_resolved = bool(args.get("exclude_resolved", True))
        semantic = bool(args.get("semantic_dedup", True))
        name = resolve_paper_name(index, paper) if paper else ""
        base = ""
        if name:
            meta = index.by_name.get(name, {})
            base = str(meta.get("base_arxiv") or meta.get("arxiv") or name)
        cache = _future_cache() if semantic else None
        if cache:
            matched = bool(cache_has_work(cache, paper=name or None, base_arxiv=base or None))
            if matched or not name:
                payload = future_items_from_cache(
                    cache,
                    paper=name or None,
                    base_arxiv=base or None,
                    limit=limit,
                    exclude_resolved=exclude_resolved,
                )
                attach_external_latest(payload["items"], _tracking_cache())
                return {
                    "paper": paper,
                    "count": len(payload["items"]),
                    "exclude_resolved": exclude_resolved,
                    **{
                        key: value
                        for key, value in payload.items()
                        if key not in ("items", "mode")
                    },
                    "mode": "semantic_dedup",
                    "similarity_mode": payload.get("mode"),
                    "items": payload["items"],
                }
        if name:
            items = extract_future_items(index, name, limit=limit)
        else:
            items = all_future_items(index, limit=limit)
        return {
            "paper": paper,
            "count": len(items),
            "exclude_resolved": exclude_resolved,
            "mode": "raw",
            "excluded_resolved": 0,
            "items": items,
        }

    registry.register(
        ToolSpec(
            name="graph_neighbors",
            description=(
                "查询 20 篇论文的本地引用图谱：某篇论文引用了哪些库内论文（references），"
                "或被哪些库内论文引用（cited_by）。可按引用含金量/是否应付式引用过滤，"
                "并可带出正文被引上下文。"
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
                    "min_quality": {
                        "type": "number",
                        "description": "只保留引用含金量 >= 该分值（0-100）的边",
                        "minimum": 0,
                        "maximum": 100,
                    },
                    "exclude_perfunctory": {
                        "type": "boolean",
                        "description": "是否剔除正文无上下文或只在引言/相关工作中被顺带提一句的应付式引用",
                    },
                    "with_contexts": {
                        "type": "boolean",
                        "description": "是否返回每条边的正文被引句子（页码/章节/原文）",
                    },
                },
                required=["paper"],
            ),
            handler=graph_neighbors,
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="citation_context",
            description=(
                "查看某一篇论文（paper）引用库内其他论文（direction=references）或"
                "被库内其他论文引用（direction=cited_by）时的正文上下文与引用含金量；"
                "可用 target 指定另一篇论文。返回章节、页码、被引句子、含金量与应付式引用标记。"
            ),
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "论文 name 或 arXiv id"},
                    "target": {"type": "string", "description": "可选：对方论文 name 或 arXiv id"},
                    "direction": {
                        "type": "string",
                        "description": "references=paper 引用了谁；cited_by=谁引用了 paper",
                        "enum": ["references", "cited_by"],
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                    "min_quality": {
                        "type": "number",
                        "description": "只保留含金量 >= 该分值的边",
                        "minimum": 0,
                        "maximum": 100,
                    },
                    "exclude_perfunctory": {
                        "type": "boolean",
                        "description": "是否剔除应付式引用",
                    },
                },
                required=["paper"],
            ),
            handler=citation_context,
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="graph_rank",
            description=(
                "用 PageRank / degree / in_degree / out_degree / betweenness 对 20 篇论文的"
                "本地引用图排序，找出核心基石论文；返回分数、库内被引/引用次数与可解释理由。"
            ),
            parameters=object_schema(
                {
                    "method": {
                        "type": "string",
                        "description": "图算法",
                        "enum": ["pagerank", "degree", "in_degree", "out_degree", "betweenness"],
                    },
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 20},
                },
                required=[],
            ),
            handler=graph_rank,
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="future_work",
            description=(
                "从论文的 Future Work / Limitations / Conclusion 段落抽取未来方向候选；"
                "D6 起默认读取语义聚类缓存，合并同一方向的不同表述，并结合时间线排除"
                "疑似已被更晚论文解决的方向。返回论文、年份、页码、原文句子、聚类与解决证据。"
            ),
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "可选：论文 name 或 arXiv id"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 30},
                    "exclude_resolved": {
                        "type": "boolean",
                        "description": "是否排除疑似已被更晚论文解决的方向（默认 true）",
                    },
                    "semantic_dedup": {
                        "type": "boolean",
                        "description": "是否使用语义去重缓存（默认 true）",
                    },
                },
                required=[],
            ),
            handler=future_work,
            read_only=True,
        )
    )


__all__ = [
    "all_future_items",
    "extract_future_items",
    "register_insight_tools",
    "future_items_from_cache",
]
