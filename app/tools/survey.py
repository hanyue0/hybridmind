"""D8：基于本地引用图谱与缓存的自动综述生成。

这一层不重新抽 PDF、不重新调 arXiv、不改变评测语料与 115 题链路；它把
D6/D7 已经确认的几类结构化事实汇总成一篇可追溯的领域综述草稿：

- 语料与引用图统计（节点、边、被引上下文、含金量）；
- PageRank 头部论文与「为什么是基石」的可解释指标；
- 引用图社区（networkx 贪心模块度）与启发式主题标签；
- Future Work 语义聚类、时间线解决阈值与 2024+ arXiv 外部候选；
- 明确的局限说明。

所有段落都带 ``[E#]`` 来源编号，来源卡片包含论文名/页码或缓存位置。
外部 arXiv 结果只作为「最新进展候选」，不会在综述里被写成已解决。
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import networkx as nx

from ..graph import CitationGraph
from .arxiv import DEFAULT_TRACKING_CACHE, attach_external_latest, load_tracking_cache
from .base import ToolRegistry, ToolSpec, object_schema
from .corpus import CorpusIndex
from .future import (
    DEFAULT_FUTURE_CACHE,
    future_items_from_cache,
    load_future_work,
    selected_paper_names,
)

GROUP_LABELS = {
    "foundation": "基础模型与架构",
    "retrieval": "检索增强生成",
    "long_context": "长上下文建模",
    "reasoning": "推理与工具使用",
    "adaptation": "参数高效适配",
}


def _short_title(title: str, limit: int = 66) -> str:
    value = " ".join(str(title or "").split())
    if ":" in value:
        left = value.split(":", 1)[0].strip()
        if len(left) >= 8:
            value = left
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _source(
    kind: str,
    title: str,
    text: str,
    *,
    paper: str = "citation_graph",
    chunk_id: str = "",
    section: str = "survey",
    page: int = 0,
    score: float = 0.9,
    href: str = "",
) -> dict:
    return {
        "kind": kind,
        "title": title,
        "text": text,
        "paper": paper,
        "page": int(page),
        "section": section,
        "chunk_id": chunk_id or f"survey:{section}:{title[:60]}",
        "score": round(float(score), 3),
        "href": href,
    }


def _paper_map(index: CorpusIndex) -> Dict[str, dict]:
    """base_arxiv → 最新语料版本的可展示信息。"""
    rows: Dict[str, dict] = {}
    try:
        names = selected_paper_names(index, dedupe_versions=True)
    except Exception:
        names = list(index.available_names())
    for name in names:
        meta = index.by_name.get(name, {})
        base = str(meta.get("base_arxiv") or meta.get("arxiv") or name)
        try:
            paper = index.store.load(name)
            pages = int(getattr(paper, "n_pages", 0) or 0)
            chunks = len(getattr(paper, "chunks", []) or [])
            references = len(getattr(paper, "references", []) or [])
        except Exception:
            pages = chunks = references = 0
        rows[base] = {
            "name": name,
            "title": str(meta.get("title") or name),
            "year": int(meta.get("year") or 0),
            "group": str(meta.get("group") or ""),
            "pages": pages,
            "chunks": chunks,
            "references": references,
        }
    return rows


def _corpus_stats(index: CorpusIndex, graph: CitationGraph) -> dict:
    names = list(index.available_names())
    pages = chunks = references = zh_chunks = 0
    documents = 0
    for name in names:
        try:
            paper = index.store.load(name)
        except Exception:
            continue
        documents += 1
        pages += int(getattr(paper, "n_pages", 0) or 0)
        chunks += len(getattr(paper, "chunks", []) or [])
        references += len(getattr(paper, "references", []) or [])
        try:
            zh = index.store.zh_map(name)
            zh_chunks += len([value for value in zh.values() if value])
        except Exception:
            pass
    years = [
        int(node.get("year") or 0)
        for node in graph.nodes()
        if int(node.get("year") or 0) > 0
    ]
    return {
        "documents": documents,
        "works": graph.graph.number_of_nodes(),
        "pages": pages,
        "chunks": chunks,
        "zh_chunks": zh_chunks,
        "references": references,
        "year_min": min(years) if years else 0,
        "year_max": max(years) if years else 0,
    }


def _graph_stats(graph: CitationGraph) -> dict:
    edges = graph.edges()
    qualities = [float(edge.get("quality_score") or 0.0) for edge in edges]
    return {
        "nodes": graph.graph.number_of_nodes(),
        "edges": graph.graph.number_of_edges(),
        "with_contexts": sum(
            1 for edge in edges if edge.get("intext_mentions") or edge.get("contexts")
        ),
        "context_sentences": sum(len(edge.get("contexts") or []) for edge in edges),
        "perfunctory": sum(1 for edge in edges if edge.get("perfunctory")),
        "avg_quality": round(sum(qualities) / max(1, len(qualities)), 2),
        "high_quality": sum(1 for quality in qualities if quality >= 65),
    }


def _theme_label(group_counts: Counter) -> str:
    ordered = sorted(group_counts.items(), key=lambda item: (-item[1], item[0]))
    if not ordered:
        return "未分组"
    primary = ordered[0][0]
    if primary == "foundation":
        extras = {name for name, _ in ordered[1:3]}
        if "retrieval" in extras:
            return "基础模型与检索增强"
        if extras & {"long_context", "adaptation"}:
            return "基础模型、长上下文与高效适配"
        return "基础模型与架构"
    return GROUP_LABELS.get(primary, primary or "未分组")


def detect_themes(graph: CitationGraph, max_themes: int = 5) -> List[dict]:
    """在引用图无向化后做贪心模块度社区发现；主题标签只是启发式命名。"""
    undirected = graph.graph.to_undirected()
    if undirected.number_of_nodes() == 0:
        return []
    if undirected.number_of_edges() == 0:
        communities = [set(undirected.nodes())]
    else:
        try:
            communities = list(
                nx.community.greedy_modularity_communities(undirected, weight="weight")
            )
        except Exception:  # 极端小图/缺边时退化为整图一个社区
            communities = [set(undirected.nodes())]
    communities = sorted(
        communities,
        key=lambda members: (-len(members), sorted(members)[0] if members else ""),
    )
    if len(communities) > max(1, int(max_themes)):
        head = communities[: max(0, int(max_themes) - 1)]
        tail = set().union(*communities[max(0, int(max_themes) - 1) :])
        communities = head + ([tail] if tail else [])

    themes: List[dict] = []
    for number, members in enumerate(communities, start=1):
        works = [graph.graph.nodes[key]["work"] for key in members]
        groups = Counter(str(work.group or "") for work in works)
        years = [int(work.year or 0) for work in works if int(work.year or 0) > 0]
        ordered = sorted(
            works,
            key=lambda work: (int(work.year or 0), str(work.title or "")),
        )
        themes.append(
            {
                "theme_id": f"T{number}",
                "label": _theme_label(groups),
                "paper_count": len(works),
                "year_min": min(years) if years else 0,
                "year_max": max(years) if years else 0,
                "groups": [
                    {"group": group, "count": count}
                    for group, count in sorted(groups.items(), key=lambda item: (-item[1], item[0]))
                ],
                "papers": [
                    {
                        "id": str(work.key),
                        "title": str(work.title or ""),
                        "year": int(work.year or 0),
                        "group": str(work.group or ""),
                    }
                    for work in ordered
                ],
            }
        )
    return themes


def _core_rows(
    graph: CitationGraph,
    papers: Dict[str, dict],
    top_k: int,
) -> List[dict]:
    rows = []
    for rank_row in graph.rank("pagerank", top_k=max(1, int(top_k))):
        node = str(rank_row["id"])
        info = graph.node_info(node)
        record = papers.get(node, {})
        incoming_quality = []
        for predecessor in graph.graph.predecessors(node):
            edge = graph.graph.get_edge_data(predecessor, node) or {}
            incoming_quality.append(float(edge.get("quality_score") or 0.0))
        rows.append(
            {
                "id": node,
                "title": str(info.get("title") or record.get("title") or node),
                "year": int(info.get("year") or record.get("year") or 0),
                "group": str(info.get("group") or record.get("group") or ""),
                "pagerank": round(float(info.get("pagerank") or 0.0), 4),
                "in_degree": int(info.get("in_degree") or 0),
                "out_degree": int(info.get("out_degree") or 0),
                "share": round(float(rank_row.get("score") or 0.0), 4),
                "avg_incoming_quality": round(
                    sum(incoming_quality) / max(1, len(incoming_quality)), 2
                ),
                "name": str(record.get("name") or ""),
                "pages": int(record.get("pages") or 0),
                "chunks": int(record.get("chunks") or 0),
            }
        )
    return rows


def _future_rows(
    future_cache: Optional[dict],
    tracking_cache: Optional[dict],
    max_future: int,
) -> dict:
    if not future_cache:
        return {
            "available": False,
            "total_clusters": 0,
            "resolved_count": 0,
            "resolved_threshold": None,
            "items": [],
            "missing_external": [],
        }
    payload = future_items_from_cache(
        future_cache,
        limit=200,
        exclude_resolved=True,
    )
    all_items = list(payload.get("items") or [])
    attach_external_latest(all_items, tracking_cache)
    missing = [
        str(item.get("cluster_id") or "")
        for item in all_items
        if not item.get("external_latest")
    ]
    ordered = sorted(
        all_items,
        key=lambda item: (
            bool(item.get("external_latest")),
            int(item.get("year_max") or 0),
            float(item.get("score") or 0.0),
            str(item.get("cluster_id") or ""),
        ),
        reverse=True,
    )
    return {
        "available": True,
        "total_clusters": int(payload.get("total_clusters") or 0),
        "resolved_count": int(future_cache.get("resolved_count") or 0),
        "resolved_threshold": future_cache.get("resolved_threshold"),
        "similarity_threshold": future_cache.get("similarity_threshold"),
        "mode": payload.get("mode"),
        "resolved_mode": payload.get("resolved_mode"),
        "excluded_resolved": int(payload.get("excluded_resolved") or 0),
        "items": ordered[: max(1, int(max_future))],
        "missing_external": [cluster_id for cluster_id in missing if cluster_id],
    }


def _external_rows(
    tracking_cache: Optional[dict],
    max_external: int,
) -> List[dict]:
    rows: Dict[str, dict] = {}
    if not tracking_cache:
        return []
    for base, record in (tracking_cache.get("paper_recommendations") or {}).items():
        for row in (record or {}).get("results") or []:
            arxiv_id = str(row.get("arxiv_id") or "")
            if not arxiv_id:
                continue
            candidate = dict(row)
            candidate["source_kind"] = "paper_recommendation"
            candidate["source_key"] = str(base)
            rows.setdefault(arxiv_id, candidate)
    for cluster_id, record in (tracking_cache.get("future_latest") or {}).items():
        for row in (record or {}).get("results") or []:
            arxiv_id = str(row.get("arxiv_id") or "")
            if not arxiv_id:
                continue
            candidate = dict(row)
            candidate["source_kind"] = "future_latest"
            candidate["source_key"] = str(cluster_id)
            existing = rows.get(arxiv_id)
            if existing is None or float(candidate.get("similarity") or 0.0) > float(
                existing.get("similarity") or 0.0
            ):
                rows[arxiv_id] = candidate
    ordered = sorted(
        rows.values(),
        key=lambda row: (
            -int(row.get("year") or 0),
            -float(row.get("similarity") or 0.0),
            str(row.get("arxiv_id") or ""),
        ),
    )
    return ordered[: max(1, int(max_external))]


def _section(section_id: str, title: str, body: str, eids: Sequence[str]) -> dict:
    return {
        "id": section_id,
        "title": title,
        "body": body.strip(),
        "eids": list(eids),
    }


def build_survey(
    index: CorpusIndex,
    graph: CitationGraph,
    future_cache: Optional[dict] = None,
    tracking_cache: Optional[dict] = None,
    top_k: int = 5,
    max_future: int = 5,
    max_external: int = 5,
) -> dict:
    """生成可落盘/可返回的结构化领域综述。不访问网络、不调用模型。"""
    top_k = max(1, min(10, int(top_k)))
    max_future = max(1, min(10, int(max_future)))
    max_external = max(1, min(10, int(max_external)))
    papers = _paper_map(index)
    corpus = _corpus_stats(index, graph)
    graph_stats = _graph_stats(graph)
    themes = detect_themes(graph)
    core = _core_rows(graph, papers, top_k)
    future = _future_rows(future_cache, tracking_cache, max_future)
    external = _external_rows(tracking_cache, max_external)

    evidence: List[dict] = []
    by_kind: Dict[str, List[str]] = {}

    def add(item: dict, kind: str) -> str:
        eid = f"E{len(evidence) + 1}"
        evidence.append({"id": eid, **item})
        by_kind.setdefault(kind, []).append(eid)
        return eid

    stats_eid = add(
        _source(
            "stats",
            "语料与引用图统计",
            (
                f"语料 {corpus['documents']} 份 PDF、{corpus['works']} 篇独立工作、"
                f"{corpus['pages']} 页、{corpus['chunks']} 个片段，"
                f"中文索引 {corpus['zh_chunks']}/{corpus['chunks']}；"
                f"结构化 References {corpus['references']} 条。"
                f"引用图 {graph_stats['nodes']} 节点 / {graph_stats['edges']} 条有向边，"
                f"其中 {graph_stats['with_contexts']} 条有正文被引句子"
                f"（共 {graph_stats['context_sentences']} 个句子），"
                f"{graph_stats['perfunctory']} 条应付式引用；"
                f"平均引用含金量 {graph_stats['avg_quality']}（0–100），"
                f"{graph_stats['high_quality']} 条不低于 65。"
                f"Future Work 语义聚类 {future['total_clusters']} 组，"
                f"达到「已解决」阈值的 {future['resolved_count']} 组。"
            ),
            chunk_id="survey:stats",
            section="survey_stats",
            score=0.99,
            href="/graph",
        ),
        "stats",
    )

    core_eids: List[str] = []
    for row in core:
        eid = add(
            _source(
                "core",
                f"核心论文：{row['title']}",
                (
                    f"《{row['title']}》（{row['year'] or '?'}，"
                    f"{GROUP_LABELS.get(row['group'], row['group'] or '未分组')}）："
                    f"PageRank {row['pagerank']:.4f}，库内被引 {row['in_degree']} 次、"
                    f"引用库内 {row['out_degree']} 篇；"
                    f"库内被引边平均含金量 {row['avg_incoming_quality']:.1f}。"
                    + (f"本地缓存 {row['pages']} 页 / {row['chunks']} 块。" if row["pages"] else "")
                ),
                paper=row["name"] or row["id"],
                chunk_id=f"survey:core:{row['id']}",
                section="survey_core",
                page=1,
                score=0.90,
                href=f"/paper?paper={row['name']}" if row["name"] else "/graph",
            ),
            "core",
        )
        core_eids.append(eid)

    theme_lines = []
    for theme in themes:
        titles = "、".join(_short_title(paper["title"]) for paper in theme["papers"][:6])
        if theme["paper_count"] > 6:
            titles += f" 等 {theme['paper_count']} 篇"
        theme_lines.append(
            f"- {theme['theme_id']} {theme['label']}"
            f"（{theme['paper_count']} 篇，{theme['year_min']}–{theme['year_max']}）：{titles}"
        )
    theme_eid = add(
        _source(
            "themes",
            "引用图主题社区",
            (
                f"对 {graph_stats['nodes']} 节点引用图无向化后做贪心模块度社区发现，"
                f"得到 {len(themes)} 个主题社区；社区名称是按语料清单中的 group 标签"
                "做的启发式命名，不代表人工主题标注。\n" + "\n".join(theme_lines)
            ),
            chunk_id="survey:themes",
            section="survey_themes",
            score=0.97,
            href="/graph",
        ),
        "themes",
    )

    future_eid = ""
    future_intro = (
        f"Future Work 共 {future['total_clusters']} 组（已解决阈值 "
        f"{future['resolved_threshold']}，当前 {future['resolved_count']} 组达到）；"
        f"下面优先展示有 2024+ 外部候选的开放方向："
        if future["available"]
        else "Future Work 缓存未生成，暂不能给出开放方向。"
    )
    future_item_lines: List[str] = []
    for item in future.get("items") or []:
        line = (
            f"- {item.get('cluster_id')}（{item.get('year_min')}–{item.get('year_max')}，"
            f"同簇 {item.get('cluster_size', 1)} 条）："
            f"{str(item.get('text') or '')[:220]}"
        )
        latest = item.get("external_latest") or []
        if latest:
            best = latest[0]
            line += (
                f"；2024+ 候选：《{_short_title(best.get('title', best.get('arxiv_id', '')))}》"
                f"（{best.get('year') or '?'}，相似度 {best.get('similarity')}）"
            )
        else:
            line += "；暂无达到门槛的 2024+ 候选"
        future_item_lines.append(line)
    future_missing_line = ""
    if future["available"]:
        missing = future.get("missing_external") or []
        if missing:
            future_missing_line = (
                f"尚未检索到达到门槛的 2024+ 候选的开放方向共 {len(missing)} 组："
                + "、".join(missing[:12])
                + "。这表示当前过滤链偏保守，需人工进一步核查，不等同于「无人研究」。"
            )
    future_lines = [future_intro] + future_item_lines + ([future_missing_line] if future_missing_line else [])
    future_eid = add(
        _source(
            "future",
            "Future Work 开放方向（D6 聚类 + D7 外部候选）",
            "\n".join(future_lines),
            chunk_id="survey:future",
            section="survey_future",
            page=0,
            score=0.98,
            href="/tracking",
        ),
        "future",
    )

    external_intro = (
        f"以下 {len(external)} 条是 2024 年以来按年份、相似度排序的 arXiv 外部候选"
        f"（缓存生成时间：{(tracking_cache or {}).get('generated_at') or '未知'}）："
    )
    external_item_lines: List[str] = []
    for row in external:
        source = "Future Work 最新进展" if row.get("source_kind") == "future_latest" else "按论文推荐"
        external_item_lines.append(
            f"- 《{_short_title(row.get('title', row.get('arxiv_id', '')))}》"
            f"（{row.get('year') or '?'}，arXiv:{row.get('arxiv_id')}，"
            f"相似度 {row.get('similarity')}，来源：{source}）"
        )
    external_note = (
        "尚无 2024+ 外部候选缓存。"
        if not external
        else "这些结果只是标题/摘要级相似度候选，未做全文核验，不能据此断言某个旧方向已被解决。"
    )
    external_lines = [external_intro] + external_item_lines + [external_note]
    external_eid = add(
        _source(
            "external",
            "2024+ arXiv 外部最新进展",
            "\n".join(external_lines),
            chunk_id="survey:external",
            section="survey_external",
            page=0,
            score=0.96,
            href="/tracking",
        ),
        "external",
    )

    limitation_lines = [
        "本综述由本地引用图、Future Work 缓存与 arXiv 缓存自动汇总，是领域综述草稿，不是系统综述（systematic review）。",
        f"引用图仅覆盖语料内的 {graph_stats['nodes']} 个工作与 {graph_stats['edges']} 条边；"
        "边来自 References 确定性抽取，存在漏检，含金量是启发式权重。",
        f"Future Work 的「已解决」判断只基于语料内更晚论文的标题+摘要相似度，"
        f"当前 {future['resolved_count']} 组达到 {future['resolved_threshold']}；"
        "外部候选只作最新进展，不参与自动排除。",
        "主题社区使用图社区发现 + 语料 group 标签的启发式命名，可能存在主题粒度偏差。",
    ]
    limitation_eid = add(
        _source(
            "limitations",
            "综述范围与局限",
            "\n".join(limitation_lines),
            chunk_id="survey:limitations",
            section="survey_limitations",
            page=0,
            score=0.86,
            href="/graph",
        ),
        "limitations",
    )

    top_title = core[0]["title"] if core else "本地语料"
    top_theme_labels = "、".join(theme["label"] for theme in themes[:2]) if themes else "未识别"
    title = "HybridMind 语料库自动综述：引用图谱、核心论文与开放方向"
    summary = (
        f"以本地 {corpus['works']} 篇独立工作、{graph_stats['edges']} 条引用边为骨架，"
        f"以 PageRank 识别核心论文，以引用图社区组织主题，并把 {future['total_clusters']} 组 "
        f"Future Work 与 {len(external)} 条 2024+ 外部候选放到时间线上；"
        f"当前最高 PageRank 论文是《{_short_title(top_title, 72)}》，主要主题为 {top_theme_labels}。"
    )

    core_lines = []
    for row, eid in zip(core, core_eids):
        core_lines.append(
            f"- 《{row['title']}》（{row['year'] or '?'}）：PageRank {row['pagerank']:.4f}，"
            f"库内被引 {row['in_degree']} 次，引用 {row['out_degree']} 篇，"
            f"被引边平均含金量 {row['avg_incoming_quality']:.1f} [{eid}]"
        )
    sections = [
        _section(
            "overview",
            "1. 语料与图谱概览",
            (
                f"本综述覆盖 {corpus['documents']} 份 PDF、{corpus['works']} 篇独立工作，"
                f"共 {corpus['pages']} 页、{corpus['chunks']} 个可检索片段，"
                f"其中 {corpus['zh_chunks']} 个片段已有中文索引；"
                f"结构化 References {corpus['references']} 条。"
                f"引用图包含 {graph_stats['nodes']} 个节点和 {graph_stats['edges']} 条有向引用边，"
                f"{graph_stats['with_contexts']} 条在正文定位到了被引句子"
                f"（共 {graph_stats['context_sentences']} 句），"
                f"{graph_stats['perfunctory']} 条被标为应付式引用；"
                f"平均引用含金量 {graph_stats['avg_quality']}，"
                f"{graph_stats['high_quality']} 条不低于 65 [{stats_eid}]。\n\n"
                f"语料时间跨度为 {corpus['year_min']}–{corpus['year_max']} 年。"
                "本稿由引用图、Future Work 与 arXiv 缓存自动汇总，"
                "不把外部候选或弱相关论文当作原文证据。"
            ),
            [stats_eid],
        ),
        _section(
            "core",
            "2. 奠基论文与知识骨架",
            (
                "PageRank 把引用边上的权重累积到被大量引用、且被核心论文反复引用的工作。"
                f"本地引用图中的前 {len(core)} 名为：\n\n"
                + "\n".join(core_lines)
                + f"\n\n这些排名反映的是**当前 {corpus['documents']} 份 PDF 的局部引用图**，"
                "不是全学术界的全局 PageRank；引用含金量低的边仍会贡献结构位置。"
            ),
            core_eids,
        ),
        _section(
            "themes",
            "3. 主题社区与演化路径",
            (
                f"把引用图无向化后做贪心模块度社区发现，得到 {len(themes)} 个主题社区。"
                "社区名称来自论文 group 标签的启发式汇总，用于帮助阅读，不是人工主题标注：\n\n"
                + "\n".join(theme_lines)
                + (
                    f"\n\n规模最大的社区是 {themes[0]['theme_id']} {themes[0]['label']}"
                    f"（{themes[0]['paper_count']} 篇）；其余社区："
                    + "、".join(
                        f"{theme['theme_id']} {theme['label']}（{theme['paper_count']} 篇）"
                        for theme in themes[1:]
                    )
                    if themes
                    else "\n\n没有发现可划分的主题社区。"
                )
                + f" [{theme_eid}]。"
            ),
            [theme_eid],
        ),
        _section(
            "future",
            "4. 开放方向与解决时间线",
            (
                f"Future Work 抽取结果经语义聚类后有 {future['total_clusters']} 组；"
                f"按语料内更晚论文标题+摘要相似度判断，达到 "
                f"{future['resolved_threshold']} 的「疑似已解决」方向为 {future['resolved_count']} 组。"
                f"下面优先列出有 2024+ 外部候选的开放方向（最多 {max_future} 组）"
                f" [{future_eid}]：\n\n"
                + (
                    "\n".join(future_item_lines + ([future_missing_line] if future_missing_line else []))
                    if future["available"]
                    else future_intro
                )
            ),
            [future_eid],
        ),
        _section(
            "external",
            "5. 外部最新进展（2024+）",
            (
                f"从 arXiv 追踪缓存中按年份和主题相似度挑选 {len(external)} 条最新候选"
                f" [{external_eid}]：\n\n"
                + (
                    "\n".join(external_item_lines + [external_note])
                    if external
                    else external_intro
                )
            ),
            [external_eid],
        ),
        _section(
            "limitations",
            "6. 范围与局限",
            (
                f"阅读本综述时需注意以下边界 [{limitation_eid}]：\n\n"
                + "\n".join(f"- {line}" for line in limitation_lines)
            ),
            [limitation_eid],
        ),
    ]

    markdown_lines = [f"# {title}", "", f"> {summary}", ""]
    for section in sections:
        markdown_lines += [f"## {section['title']}", "", section["body"], ""]
    markdown_lines += ["## 证据来源", ""]
    for item in evidence:
        location = f" p.{item['page']}" if item["page"] else ""
        markdown_lines.append(f"- **{item['id']}** {item['title']}{location}：{item['text'][:300]}")
    markdown = "\n".join(markdown_lines)

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "title": title,
        "summary": summary,
        "topic": f"本地 {corpus['documents']} 份 PDF / {corpus['works']} 篇独立工作",
        "stats": {
            **corpus,
            "graph": graph_stats,
            "future": {
                "clusters": future["total_clusters"],
                "resolved": future["resolved_count"],
                "resolved_threshold": future["resolved_threshold"],
                "similarity_threshold": future.get("similarity_threshold"),
                "missing_external": len(future["missing_external"]),
            },
            "theme_count": len(themes),
            "external_count": len(external),
            "arxiv_generated_at": (tracking_cache or {}).get("generated_at"),
        },
        "themes": themes,
        "core_papers": core,
        "future_directions": future.get("items") or [],
        "external_candidates": external,
        "sections": sections,
        "evidence": evidence,
        "limitations": limitation_lines,
        "markdown": markdown,
        "evidence_by_kind": by_kind,
    }


def citation_source_map(citations: Sequence[dict], survey_evidence: Sequence[dict]) -> Dict[str, str]:
    """把证据合成器重排后的 AI 引用编号映射回综述来源编号。

    ``EvidenceSynthesizer.collect_evidence`` 会对工具证据按分数重排并重新编号，
    而综述页面右侧的来源卡片使用的是综述自身的 E#。两端通过 chunk_id 对齐，
    这样 AI 综述稿里的角标仍然能跳到同一份来源卡片。
    """
    by_chunk = {
        str(item.get("chunk_id") or ""): str(item.get("id") or "")
        for item in survey_evidence
        if item.get("chunk_id") and item.get("id")
    }
    mapping: Dict[str, str] = {}
    for citation in citations or []:
        ai_id = citation.get("id") or citation.get("eid")
        source_id = by_chunk.get(str(citation.get("chunk_id") or ""))
        if ai_id and source_id:
            mapping[str(ai_id)] = source_id
    return mapping


def register_survey_tools(
    registry: ToolRegistry,
    index: CorpusIndex,
    graph: CitationGraph,
    future_cache_path: Optional[str | Path] = None,
    arxiv_cache_path: Optional[str | Path] = None,
) -> None:
    future_path = Path(future_cache_path or DEFAULT_FUTURE_CACHE)
    tracking_path = Path(arxiv_cache_path or DEFAULT_TRACKING_CACHE)

    def survey_tool(args: dict) -> dict:
        future_cache = load_future_work(future_path)
        tracking_cache = load_tracking_cache(tracking_path)
        return build_survey(
            index,
            graph,
            future_cache=future_cache,
            tracking_cache=tracking_cache,
            top_k=int(args.get("top_k") or 5),
            max_future=int(args.get("max_future") or 5),
            max_external=int(args.get("max_external") or 5),
        )

    registry.register(
        ToolSpec(
            name="survey",
            description=(
                "生成领域自动综述：综合本地引用图谱的 PageRank/中心性、主题社区、"
                "Future Work 语义聚类和 2024+ arXiv 最新候选，返回结构化章节、"
                "[E#] 证据与 Markdown 草稿。适合「写一篇领域综述/研究现状总结」；"
                "外部候选只是最新进展，不能据此断言旧方向已被解决。"
            ),
            parameters=object_schema(
                {
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 10, "description": "核心论文数量（默认 5）"},
                    "max_future": {"type": "integer", "minimum": 1, "maximum": 10, "description": "展示的开放方向数量（默认 5）"},
                    "max_external": {"type": "integer", "minimum": 1, "maximum": 10, "description": "展示的 2024+ arXiv 候选数量（默认 5）"},
                },
                required=[],
            ),
            handler=survey_tool,
            read_only=True,
        )
    )


__all__ = [
    "build_survey",
    "citation_source_map",
    "detect_themes",
    "register_survey_tools",
]
