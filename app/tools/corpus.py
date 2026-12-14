"""语料工具：让 Agent 能列出、跨论文检索并按章节读取 20 篇语料。

与 ``app.rag.qa.PaperQA`` 的分工：
- 单篇精读继续走 ``PaperQA``（证据门控 + 行级锚点）；
- 本模块服务跨论文任务，把 20 篇论文的 chunk 合并成一个可检索语料库，
  结果里保留「论文名 / 页码 / chunk 编号」，后续问答、综述、图谱都能复用。

chunk 在全局索引里的 id 形如 ``bert_1810.04805::S3``；工具返回时同时给出
``paper`` 与 ``chunk_id``（去掉前缀），不改变原有单篇接口的 S1/S2 编号。
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from ..corpus import DEFAULT_MANIFEST, base_arxiv, load_manifest, manifest_by_name
from ..rag.parser import Chunk
from ..rag.qa import PaperStore
from ..rag.retriever import Retriever, build_retriever
from .base import ToolError, ToolRegistry, ToolSpec, object_schema


@dataclass
class CorpusHit:
    paper: str
    chunk_id: str
    page: int
    section: str
    score: float
    text: str
    bbox: List[float]
    title: str = ""

    def to_dict(self) -> dict:
        return {
            "paper": self.paper,
            "title": self.title,
            "chunk_id": self.chunk_id,
            "page": self.page,
            "section": self.section,
            "score": round(float(self.score), 4),
            "text": self.text,
            "bbox": self.bbox,
        }


class CorpusIndex:
    """20 篇语料的合并 BM25 索引（英文原文 + 建库期中文译文）。"""

    def __init__(
        self,
        store: Optional[PaperStore] = None,
        manifest_path: str | Path = DEFAULT_MANIFEST,
    ) -> None:
        self.store = store or PaperStore()
        self.manifest = load_manifest(manifest_path)
        self.by_name = manifest_by_name(manifest_path)
        self._available: Optional[List[str]] = None
        self._retriever: Optional[Retriever] = None
        self._mapping: Dict[str, tuple[str, Chunk]] = {}
        self._lock = threading.Lock()

    # ---------- 目录 ----------
    def available_names(self) -> List[str]:
        if self._available is None:
            names = [name for name in self.by_name if name in set(self.store.names())]
            self._available = sorted(names)
        return self._available

    def meta(self, name: str) -> dict:
        if name not in self.by_name:
            raise ToolError(f"语料清单中没有论文：{name}")
        meta = dict(self.by_name[name])
        try:
            paper = self.store.load(name)
            meta["pages"] = paper.n_pages
            meta["chunks"] = len(paper.chunks)
        except FileNotFoundError:
            meta["pages"] = None
            meta["chunks"] = None
        meta["indexed_zh"] = bool(self.store.zh_map(name))
        return meta

    def list_papers(self) -> List[dict]:
        out = []
        for name in self.available_names():
            meta = self.meta(name)
            zh = self.store.zh_map(name)
            chunks = meta.get("chunks") or 0
            meta["zh_coverage"] = round(len([v for v in zh.values() if v]) / max(1, chunks), 3)
            out.append(meta)
        return out

    # ---------- 全局索引 ----------
    def _ensure(self) -> None:
        if self._retriever is not None:
            return
        with self._lock:
            if self._retriever is not None:  # 并发首请求只建一次全局索引
                return
            all_chunks: List[Chunk] = []
            zh_all: Dict[str, str] = {}
            mapping: Dict[str, tuple[str, Chunk]] = {}
            for name in self.available_names():
                paper = self.store.load(name)
                zh = self.store.zh_map(name)
                for chunk in paper.chunks:
                    global_id = f"{name}::{chunk.id}"
                    all_chunks.append(
                        Chunk(
                            id=global_id,
                            page=chunk.page,
                            text=chunk.text,
                            bbox=chunk.bbox,
                            section=chunk.section,
                            lines=list(chunk.lines),
                        )
                    )
                    mapping[global_id] = (name, chunk)
                    if zh.get(chunk.id):
                        zh_all[global_id] = zh[chunk.id]
            self._mapping = mapping
            self._retriever = build_retriever(all_chunks, zh=zh_all)

    def search(self, query: str, k: int = 6, paper: Optional[str] = None) -> List[CorpusHit]:
        if k < 1:
            raise ToolError("k 必须大于 0")
        if paper:
            if paper not in self.available_names():
                raise ToolError(f"论文不存在或未下载：{paper}")
            retriever = self.store.retriever(paper)
            raw = retriever.search(query, k=min(k, 20))
            hits = []
            for hit in raw:
                meta = self.by_name.get(paper, {})
                hits.append(
                    CorpusHit(
                        paper=paper,
                        chunk_id=hit.chunk.id,
                        page=hit.chunk.page,
                        section=hit.chunk.section,
                        score=hit.score,
                        text=hit.chunk.text,
                        bbox=list(hit.chunk.bbox),
                        title=meta.get("title", paper),
                    )
                )
            return hits

        self._ensure()
        assert self._retriever is not None
        out = []
        for hit in self._retriever.search(query, k=min(k, 30)):
            paper, original = self._mapping.get(hit.chunk.id, ("", hit.chunk))
            meta = self.by_name.get(paper, {})
            out.append(
                CorpusHit(
                    paper=paper,
                    chunk_id=original.id,
                    page=original.page,
                    section=original.section,
                    score=hit.score,
                    text=original.text,
                    bbox=list(original.bbox),
                    title=meta.get("title", paper),
                )
            )
        return out

    # ---------- 章节树与结构化参考文献（D5） ----------
    def outline(self, paper: str, include_chunks: bool = False) -> dict:
        if paper not in self.available_names():
            raise ToolError(f"论文不存在或未下载：{paper}")
        loaded = self.store.load(paper)
        sections: List[dict] = []
        for chunk in loaded.chunks:
            name = (chunk.section or "").strip() or "（无章节标题）"
            if not sections or sections[-1]["section"] != name:
                sections.append(
                    {
                        "section": name,
                        "page_start": chunk.page,
                        "page_end": chunk.page,
                        "chunk_count": 0,
                        "chunk_ids": [],
                    }
                )
            row = sections[-1]
            row["page_end"] = chunk.page
            row["chunk_count"] += 1
            if include_chunks:
                row["chunk_ids"].append(chunk.id)
        for row in sections:
            if not include_chunks:
                row.pop("chunk_ids", None)
        return {
            "paper": paper,
            "title": self.by_name.get(paper, {}).get("title", paper),
            "outline": loaded.outline,
            "sections": sections,
            "references_count": len(loaded.references),
        }

    def references(
        self,
        paper: str,
        limit: int = 20,
        offset: int = 0,
        query: str = "",
        arxiv_only: bool = False,
    ) -> dict:
        if paper not in self.available_names():
            raise ToolError(f"论文不存在或未下载：{paper}")
        loaded = self.store.load(paper)
        rows = list(loaded.references)
        needle = (query or "").strip().lower()
        if needle:
            rows = [row for row in rows if needle in str(row.get("raw") or "").lower()]
        if arxiv_only:
            rows = [row for row in rows if row.get("arxiv_id")]
        start = max(0, int(offset))
        size = max(1, min(int(limit), 50))
        selected = rows[start : start + size]
        return {
            "paper": paper,
            "title": self.by_name.get(paper, {}).get("title", paper),
            "total": len(loaded.references),
            "filtered": len(rows),
            "offset": start,
            "count": len(selected),
            "references": [
                {
                    "index": row.get("index"),
                    "label": row.get("label", ""),
                    "page": row.get("page"),
                    "year": row.get("year"),
                    "arxiv_id": row.get("arxiv_id", ""),
                    "url": row.get("url", ""),
                    "raw": row.get("raw", ""),
                }
                for row in selected
            ],
        }

    # ---------- 按章节/页读原文 ----------
    def read_section(
        self,
        paper: str,
        section: str = "",
        page: int = 0,
        limit: int = 4,
    ) -> dict:
        if paper not in self.available_names():
            raise ToolError(f"论文不存在或未下载：{paper}")
        loaded = self.store.load(paper)
        chunks: Sequence[Chunk] = loaded.chunks
        needle = (section or "").strip().lower()
        if needle:
            selected = [c for c in chunks if needle in (c.section or "").lower()]
            if not selected:
                selected = [c for c in chunks if needle in c.text.lower()]
        elif page:
            selected = [c for c in chunks if c.page == int(page)]
        else:
            selected = list(chunks)
        if not selected:
            raise ToolError(f"《{paper}》中没有找到章节/页：{section or page}")
        return {
            "paper": paper,
            "title": self.by_name.get(paper, {}).get("title", paper),
            "section": section,
            "page": page,
            "chunks": [
                {
                    "chunk_id": c.id,
                    "page": c.page,
                    "section": c.section,
                    "text": c.text,
                    "bbox": list(c.bbox),
                }
                for c in selected[: max(1, min(limit, 12))]
            ],
        }


def resolve_paper_name(index: CorpusIndex, value: str) -> str:
    """把 name / arXiv id / 标题片段统一解析成语料清单里的 name。"""
    raw = (value or "").strip()
    if not raw:
        raise ToolError("论文名不能为空")
    for meta in index.by_name.values():
        if raw in (meta.get("name"), meta.get("arxiv"), base_arxiv(meta)):
            return str(meta["name"])
    # 允许模型自然语言写法：「Attention Is All You Need v1」「Attention v7」
    version_match = re.match(r"^(.*?)[\s_\-]*(v\d+)$", raw, flags=re.IGNORECASE)
    if version_match:
        title_part = version_match.group(1).strip(" _-").lower()
        wanted = version_match.group(2).lower()
        candidates = []
        if title_part:
            for name, meta in index.by_name.items():
                if str(meta.get("version") or "").lower() != wanted:
                    continue
                title = str(meta.get("title") or "").lower()
                if title_part in title or title in title_part:
                    candidates.append(name)
        if len(candidates) == 1:
            return candidates[0]
    low = raw.lower()
    for name, meta in index.by_name.items():
        if low in str(meta.get("title", "")).lower():
            return name
    raise ToolError(f"未找到论文：{value}")


def build_corpus_registry(index: CorpusIndex) -> ToolRegistry:
    """注册 D1 的三个基础工具；D2 在此继续注册图谱/版本/CSV 工具。"""

    def list_papers(_: dict) -> dict:
        papers = index.list_papers()
        return {"count": len(papers), "papers": papers}

    def search_corpus(args: dict) -> dict:
        hits = index.search(
            str(args["query"]),
            k=int(args.get("k", 6)),
            paper=args.get("paper") or None,
        )
        return {"query": args["query"], "count": len(hits), "hits": [h.to_dict() for h in hits]}

    def read_section(args: dict) -> dict:
        return index.read_section(
            str(args["paper"]),
            section=str(args.get("section") or ""),
            page=int(args.get("page") or 0),
            limit=int(args.get("limit") or 4),
        )

    def read_outline(args: dict) -> dict:
        paper = resolve_paper_name(index, str(args["paper"]))
        return index.outline(paper, include_chunks=bool(args.get("include_chunks")))

    def read_references(args: dict) -> dict:
        paper = resolve_paper_name(index, str(args["paper"]))
        return index.references(
            paper,
            limit=int(args.get("limit") or 20),
            offset=int(args.get("offset") or 0),
            query=str(args.get("query") or ""),
            arxiv_only=bool(args.get("arxiv_only")),
        )

    specs = [
        ToolSpec(
            name="list_papers",
            description="列出语料库中的论文（标题、作者、年份、页数、是否已建中文索引）。",
            parameters=object_schema({}),
            handler=list_papers,
            read_only=True,
        ),
        ToolSpec(
            name="search_corpus",
            description=(
                "在全部或指定论文中做混合检索（BM25 中英索引 + Dense 英文语义 + RRF 融合），"
                "返回带论文名、页码、章节和原文的片段。回答任何跨文献问题前应先调用它。"
            ),
            parameters=object_schema(
                {
                    "query": {"type": "string", "description": "检索问题或关键词"},
                    "k": {"type": "integer", "description": "返回片段数（1-20）", "minimum": 1, "maximum": 20},
                    "paper": {"type": "string", "description": "可选：只在指定论文内检索"},
                },
                required=["query"],
            ),
            handler=search_corpus,
            read_only=True,
        ),
        ToolSpec(
            name="read_section",
            description="按章节名、页码或默认开头，读取某篇论文的连续原文片段。",
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "语料中的论文 name"},
                    "section": {"type": "string", "description": "章节名，例如 Introduction / References"},
                    "page": {"type": "integer", "description": "可选：指定页码", "minimum": 1},
                    "limit": {"type": "integer", "description": "最多返回片段数（1-12）", "minimum": 1, "maximum": 12},
                },
                required=["paper"],
            ),
            handler=read_section,
            read_only=True,
        ),
        ToolSpec(
            name="read_outline",
            description=(
                "读取某篇论文的标题树/章节结构和各章节对应的页码、chunk 数；"
                "遇到「论文有哪些章节」「目录/标题树」问题时使用。"
            ),
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "论文 name 或 arXiv id"},
                    "include_chunks": {
                        "type": "boolean",
                        "description": "是否返回每章包含的 chunk 编号（默认 false）",
                    },
                },
                required=["paper"],
            ),
            handler=read_outline,
            read_only=True,
        ),
        ToolSpec(
            name="read_references",
            description=(
                "读取某篇论文的结构化 References：序号/标签、页码、年份、arXiv id、URL 与原文。"
                "可按关键词或是否含 arXiv id 过滤；不要用模型记忆编造参考文献。"
            ),
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "论文 name 或 arXiv id"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "description": "最多返回条数（默认 20）"},
                    "offset": {"type": "integer", "minimum": 0, "description": "从第几条开始（默认 0）"},
                    "query": {"type": "string", "description": "可选：在参考文献原文中过滤的关键词"},
                    "arxiv_only": {"type": "boolean", "description": "可选：只返回带 arXiv id 的条目"},
                },
                required=["paper"],
            ),
            handler=read_references,
            read_only=True,
        ),
    ]
    return ToolRegistry(specs)
