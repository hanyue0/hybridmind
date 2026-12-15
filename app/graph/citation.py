"""引用图谱骨架：节点归并、PageRank/Centrality 与前端可序列化结构。

D1 只做「图数据结构 + 图算法 + 多版本归并」，引用边的抽取在 D6 接入；
这样后续无论边来自 PDF References、arXiv API 还是人工清单，上层算法与
前端协议都不需要改。

图方向约定：``citing -> cited``（A 引用 B，则 A → B）。PageRank 沿这个方向
流到被引用的工作，因此得分高的节点就是领域里的「基石论文」候选。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

import networkx as nx

from ..corpus import DEFAULT_MANIFEST, ROOT, base_arxiv, load_manifest

DEFAULT_EDGES = ROOT / "data" / "papers" / "citation_edges.json"


@dataclass
class CitationNode:
    key: str
    title: str
    authors: str = ""
    year: int = 0
    group: str = ""
    arxiv: str = ""
    versions: List[str] = field(default_factory=list)
    names: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.key,
            "title": self.title,
            "authors": self.authors,
            "year": self.year,
            "group": self.group,
            "arxiv": self.arxiv,
            "versions": self.versions,
            "names": self.names,
        }


class CitationGraph:
    def __init__(self) -> None:
        self.graph = nx.DiGraph()

    # ---------- 构建 ----------
    @classmethod
    def from_manifest(cls, path: str | Path = DEFAULT_MANIFEST) -> "CitationGraph":
        graph = cls()
        for meta in load_manifest(path):
            graph.add_work(meta)
        return graph

    @classmethod
    def from_files(
        cls,
        manifest_path: str | Path = DEFAULT_MANIFEST,
        edges_path: str | Path = DEFAULT_EDGES,
    ) -> "CitationGraph":
        graph = cls.from_manifest(manifest_path)
        if Path(edges_path).exists():
            graph.load_edges(edges_path)
        return graph

    def load_edges(self, path: str | Path) -> None:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        rows = data.get("edges", []) if isinstance(data, dict) else data
        for row in rows or []:
            source, target = str(row.get("source") or ""), str(row.get("target") or "")
            if source and target:
                attrs = {
                    key: value
                    for key, value in row.items()
                    if key not in ("source", "target", "weight", "kind")
                }
                self.add_citation(
                    source,
                    target,
                    weight=float(row.get("weight") or 1.0),
                    **attrs,
                )

    def add_work(self, meta: dict) -> str:
        key = base_arxiv(meta)
        node_data = self.graph.nodes.get(key)
        if node_data is None:
            node = CitationNode(
                key=key,
                title=meta.get("title", key),
                authors=meta.get("authors", ""),
                year=int(meta.get("year") or 0),
                group=meta.get("group", ""),
                arxiv=str(meta.get("arxiv", "")),
            )
            self.graph.add_node(key, work=node)
        else:
            node = node_data["work"]
        # 同一工作的不同版本归并到同一个节点；v7 的标题/年份作为主信息
        node.names.append(meta.get("name", ""))
        version = str(meta.get("version") or "")
        if version and version not in node.versions:
            node.versions.append(version)
        return key

    def add_citation(self, citing: str, cited: str, weight: float = 1.0, **attrs) -> None:
        """确认两个节点都存在后再加边，并保留含金量/上下文等附加信息。"""
        if citing not in self.graph or cited not in self.graph:
            raise KeyError(f"引用边端点不在图内：{citing} -> {cited}")
        if self.graph.has_edge(citing, cited):
            data = self.graph[citing][cited]
            data["weight"] += weight
            for key, value in attrs.items():
                if isinstance(value, list) and isinstance(data.get(key), list):
                    merged = list(data[key])
                    for item in value:
                        if item not in merged:
                            merged.append(item)
                    data[key] = merged
                elif key not in data:
                    data[key] = value
        else:
            self.graph.add_edge(citing, cited, weight=weight, kind="reference", **attrs)

    # ---------- 查询 ----------
    def resolve_node(self, name_or_id: str) -> str:
        """接受 base_arxiv、语料 name 或论文标题片段，返回图节点 id。"""
        value = (name_or_id or "").strip()
        if value in self.graph:
            return value
        for key, data in self.graph.nodes(data=True):
            work: CitationNode = data["work"]
            if value in work.names:
                return key
        low = value.lower()
        for key, data in self.graph.nodes(data=True):
            work: CitationNode = data["work"]
            if work.title.lower() == low:
                return key
        for key, data in self.graph.nodes(data=True):
            work: CitationNode = data["work"]
            if low and low in work.title.lower():
                return key
        raise KeyError(value)

    def node_info(self, key: str) -> dict:
        if key not in self.graph:
            raise KeyError(key)
        info = self.graph.nodes[key]["work"].to_dict()
        rank = {row["id"]: row for row in self.rank("pagerank")}
        info["pagerank"] = rank.get(key, {}).get("score", 0.0)
        info["in_degree"] = int(self.graph.in_degree(key))
        info["out_degree"] = int(self.graph.out_degree(key))
        info["degree"] = int(self.graph.degree(key))
        return info

    def nodes(self) -> List[dict]:
        return [self.graph.nodes[key]["work"].to_dict() for key in self.graph.nodes]

    def edges(self) -> List[dict]:
        rows = []
        for u, v, data in self.graph.edges(data=True):
            row = {"source": u, "target": v,
                   "weight": round(float(data.get("weight", 1.0)), 3),
                   "kind": data.get("kind", "reference")}
            for key, value in data.items():
                if key in ("weight", "kind"):
                    continue
                row[key] = value
            rows.append(row)
        return rows

    def rank(self, method: str = "pagerank", top_k: Optional[int] = None) -> List[dict]:
        if len(self.graph) == 0:
            return []
        if method == "pagerank":
            scores = nx.pagerank(self.graph, weight="weight")
        elif method in ("degree", "degree_centrality"):
            scores = nx.degree_centrality(self.graph)
        elif method == "in_degree":
            scores = nx.in_degree_centrality(self.graph)
        elif method == "out_degree":
            scores = nx.out_degree_centrality(self.graph)
        elif method == "betweenness":
            scores = nx.betweenness_centrality(self.graph, weight="weight")
        else:
            raise ValueError(f"未知的图算法：{method}")
        rows = []
        for key, score in sorted(scores.items(), key=lambda kv: (-kv[1], kv[0])):
            node = self.graph.nodes[key]["work"]
            rows.append({"id": key, "title": node.title, "score": round(float(score), 6),
                         "year": node.year, "group": node.group})
        return rows[:top_k] if top_k else rows

    def neighbors(
        self,
        key: str,
        direction: str = "both",
        limit: int = 20,
        min_quality: Optional[float] = None,
        exclude_perfunctory: bool = False,
        with_contexts: bool = False,
    ) -> dict:
        if key not in self.graph:
            raise KeyError(key)
        if direction == "references":
            pairs = [(other, "references", self.graph[key][other]) for other in self.graph.successors(key)]
        elif direction == "cited_by":
            pairs = [(other, "cited_by", self.graph[other][key]) for other in self.graph.predecessors(key)]
        elif direction == "both":
            pairs = [(other, "cited_by", self.graph[other][key]) for other in self.graph.predecessors(key)]
            pairs += [(other, "references", self.graph[key][other]) for other in self.graph.successors(key)]
        else:
            raise ValueError(f"未知方向：{direction}")
        rows = []
        seen = set()
        for other, relation, edge in pairs:
            if other in seen:
                continue
            seen.add(other)
            node = self.graph.nodes[other]["work"]
            quality = edge.get("quality") or {}
            score = float(edge.get("quality_score", quality.get("score", 0.0)) or 0.0)
            if min_quality is not None and score < float(min_quality):
                continue
            if exclude_perfunctory and bool(edge.get("perfunctory")):
                continue
            row = {
                "id": other,
                "title": node.title,
                "year": node.year,
                "relation": relation,
                "quality_score": round(score, 2),
                "quality_label": edge.get("quality_label") or quality.get("label", ""),
                "perfunctory": bool(edge.get("perfunctory")),
                "mentions": int(edge.get("mentions") or 0),
                "intext_mentions": int(edge.get("intext_mentions") or 0),
                "sections": list(edge.get("sections") or quality.get("sections") or []),
                "reference_indices": list(edge.get("reference_indices") or []),
                "reference_pages": list(edge.get("reference_pages") or []),
            }
            if with_contexts:
                row["contexts"] = list(edge.get("contexts") or [])
            rows.append(row)
        return {"id": key, "neighbors": rows[:limit]}

    def summary(self) -> dict:
        return {
            "nodes": self.graph.number_of_nodes(),
            "edges": self.graph.number_of_edges(),
            "top_pagerank": self.rank("pagerank", top_k=5),
            "top_degree": self.rank("degree", top_k=5),
            "top_betweenness": self.rank("betweenness", top_k=5),
        }

    def to_dict(self, rank_method: str = "pagerank") -> dict:
        scores = {row["id"]: row["score"] for row in self.rank(rank_method)}
        nodes = []
        for key in self.graph.nodes:
            item = self.graph.nodes[key]["work"].to_dict()
            item["score"] = scores.get(key, 0.0)
            item["in_degree"] = int(self.graph.in_degree(key))
            item["out_degree"] = int(self.graph.out_degree(key))
            nodes.append(item)
        return {
            "nodes": nodes,
            "edges": self.edges(),
            "metrics": {
                "rank_method": rank_method,
                "top_pagerank": self.rank("pagerank", top_k=5),
                "top_degree": self.rank("degree", top_k=5),
                "top_betweenness": self.rank("betweenness", top_k=5),
            },
            "summary": {"nodes": self.graph.number_of_nodes(), "edges": self.graph.number_of_edges()},
        }
