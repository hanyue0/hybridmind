"""检索层：BM25 + 离线双语索引，可选 Dense（ONNX）并用 RRF 融合。

为什么保留 BM25：
- 目标环境 2 vCPU / 8 GB、无 GPU，BM25 建索引是毫秒级，分数可逐条复算；
- 场景是「中文提问、英文论文」。BM25 是词面匹配，中文问句和英文段落的重合度是 0，
  解法是**建库期一次性**把每块译文写进索引（``data/papers/<name>.zh.json``），
  运行期中文问句命中译文、锚点仍回指英文原文的 chunk，运行期零额外调用；
- 115 题检索消融里，双语 BM25 的 chunk 级 hit@5 为 0.941，仍是强基线。

为什么加入 Dense：
- 词面匹配抓不住改述与语义相近的段落；多语言 embedding 可以直接匹配英文原文；
- Dense 单独只覆盖语义信号，所以默认 ``hybrid``：按排名做 RRF，而不是让两套
  分数直接相加；模型不可用时自动回退 BM25，评测 summary 会报告实际模式。
"""

from __future__ import annotations

import math
import re
import warnings
from collections import Counter
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from .parser import Chunk, Paper

_WORD = re.compile(r"[a-z0-9]+(?:[.\-][a-z0-9]+)*")
_CJK = re.compile(r"[\u4e00-\u9fff]+")

# 只挡最高频的功能词；剩下的交给 IDF
_EN_STOP = {
    "the", "a", "an", "of", "to", "in", "on", "for", "and", "or", "is", "are",
    "was", "were", "be", "been", "by", "with", "as", "that", "this", "these",
    "those", "it", "its", "we", "our", "they", "their", "which", "what", "how",
    "does", "do", "did", "from", "at", "than", "then", "also", "can", "may",
    "such", "not", "no", "has", "have", "had", "but", "if", "when", "where",
    "many", "much", "used", "uses", "using", "would", "could", "should", "there",
}
# 中文问句里的疑问词二元组，命中它们对定位证据没有帮助
_ZH_STOP = {
    "的是", "什么", "怎么", "如何", "为什", "么样", "这个", "那个", "多少",
    "请问", "这篇", "文章", "论文", "作者", "我们", "他们", "可以", "是否",
    "以及", "并且", "但是", "因为", "所以", "如果", "已经", "进行", "通过",
}

# 极简词干化：只处理最高频的屈折变化，不引入 nltk。
# 索引与查询走同一个函数，所以即使规则不完美，两侧仍是一致的。
_SUFFIX_RULES = (
    ("ization", "ize"),
    ("ations", "ate"),
    ("ation", "ate"),
    ("ings", ""),
    ("ing", ""),
    ("edly", ""),
    ("ed", ""),
    ("ies", "y"),
    ("es", ""),
    ("s", ""),
)
_NO_S = ("ss", "us", "is", "as")


def _stem(word: str) -> str:
    if len(word) <= 4:
        return word
    for suffix, repl in _SUFFIX_RULES:
        if not word.endswith(suffix):
            continue
        if suffix == "s" and word.endswith(_NO_S):
            continue
        if suffix == "ed" and word.endswith("eed"):
            continue
        stem = word[: -len(suffix)]
        if len(stem) < 3:
            continue
        return stem + repl
    return word


def tokenize_en(text: str) -> List[str]:
    out = []
    for m in _WORD.finditer(text.lower()):
        w = m.group(0).strip(".-")
        if len(w) < 2 or w in _EN_STOP:
            continue
        out.append(_stem(w))
    return out


def tokenize_zh(text: str) -> List[str]:
    """中文按字 bigram 切：不依赖分词器，术语也能命中。"""
    out: List[str] = []
    for run in _CJK.findall(text):
        if len(run) == 1:
            continue
        for i in range(len(run) - 1):
            big = run[i : i + 2]
            if big in _ZH_STOP:
                continue
            out.append(big)
    return out


def tokenize(text: str) -> List[str]:
    return tokenize_en(text) + tokenize_zh(text)


@dataclass
class RetrievalHit:
    chunk: Chunk
    score: float
    rank: int
    # D5：保留两路原始信号，便于评测消融与线上解释；旧调用方不传也能工作。
    bm25_score: float = 0.0
    dense_score: float = 0.0
    bm25_rank: int = 0
    dense_rank: int = 0


class Retriever:
    """BM25（k1=1.5, b=0.75）+ 可选 Dense 的 RRF 混合检索。

    - BM25 索引英文原文 + 建库期中文译文（中文问英文论文的桥）；
    - Dense 只索引英文原文（多语言模型直接做跨语言语义匹配）；
    - ``mode="bm25"`` 保持旧基线；``"dense"`` 只用向量；``"hybrid"`` 用
      ``w_b/(k+rank_b) + w_d/(k+rank_d)`` 融合两路排名。分数会按理论最大值
      归一化到 [0,1] 后写进 ``RetrievalHit.score``。
    """

    def __init__(
        self,
        chunks: Sequence[Chunk],
        zh: Optional[Dict[str, str]] = None,
        k1: float = 1.5,
        b: float = 0.75,
        embedder=None,
        mode: str = "bm25",
        rrf_k: int = 60,
        bm25_weight: float = 1.5,
        dense_weight: float = 1.0,
        batch_size: int = 16,
        vector_cache=None,
    ) -> None:
        self.chunks = list(chunks)
        self._pos = {c.id: i for i, c in enumerate(self.chunks)}
        self.zh = zh or {}
        self.k1 = k1
        self.b = b
        self._tf: List[Counter] = []
        self._len: List[int] = []
        df: Counter = Counter()
        for c in self.chunks:
            toks = tokenize(c.text) + tokenize_zh(self.zh.get(c.id, ""))
            tf = Counter(toks)
            self._tf.append(tf)
            self._len.append(max(1, len(toks)))
            df.update(tf.keys())
        self._df = df
        self._n = max(1, len(self.chunks))
        self._avgdl = max(1.0, sum(self._len) / self._n)
        self._idf = {
            t: math.log(1 + (self._n - d + 0.5) / (d + 0.5)) for t, d in df.items()
        }
        self.requested_mode = (mode or "bm25").lower()
        self.effective_mode = "bm25"
        self.rrf_k = max(1, int(rrf_k))
        self.bm25_weight = max(0.0, float(bm25_weight))
        self.dense_weight = max(0.0, float(dense_weight))
        self.dense_model = ""
        self.dense_error = ""
        self.dense_fallbacks = 0
        self._embedder = embedder
        self._dense: Optional[np.ndarray] = None
        if self.requested_mode in ("hybrid", "dense") and embedder is not None and self.chunks:
            try:
                if vector_cache is None:
                    from .embedding import get_vector_cache

                    cache = get_vector_cache(embedder)
                else:
                    cache = vector_cache
                matrix = cache.vectors_for([c.text for c in self.chunks], batch_size=batch_size)
                if matrix.shape[0] != len(self.chunks):
                    raise ValueError(
                        f"embedding 数量不匹配：{matrix.shape[0]} != {len(self.chunks)}"
                    )
                self._dense = matrix
                self.effective_mode = self.requested_mode
                self.dense_model = embedder.model_name
            except Exception as exc:  # 模型缺失/下载失败 → 回退 BM25，不让整站挂掉
                self.dense_error = f"{type(exc).__name__}: {exc}"
                warnings.warn(
                    f"dense 检索不可用，已回退 BM25：{self.dense_error}",
                    RuntimeWarning,
                    stacklevel=2,
                )
                self.effective_mode = "bm25"
        elif self.requested_mode in ("hybrid", "dense"):
            self.effective_mode = "bm25"
            if not embedder:
                self.dense_error = "未提供 embedding 后端（EmbeddingUnavailable）"

    # ---- 建索引时的最大可得分数，用于把分数归一化到 [0,1] ----
    def _norm(self, qterms: Iterable[str]) -> float:
        return max(1e-6, sum(self._idf.get(t, 0.0) * (self.k1 + 1) for t in set(qterms)))

    def _bm25_ranked(self, query: str) -> List[Tuple[int, float]]:
        """保留 D1–D4 的 BM25 排序口径（含 query 词重复计分），避免改坏旧基线。"""
        qterms = tokenize(query)
        if not qterms:
            return []
        uniq = [t for t in qterms if t in self._idf]
        scores: List[Tuple[int, float]] = []
        for i, tf in enumerate(self._tf):
            s = 0.0
            dl = self._len[i]
            for t in uniq:
                f = tf.get(t, 0)
                if not f:
                    continue
                idf = self._idf[t]
                s += idf * (f * (self.k1 + 1)) / (
                    f + self.k1 * (1 - self.b + self.b * dl / self._avgdl)
                )
            if s > 0:
                scores.append((i, s))
        scores.sort(key=lambda x: -x[1])
        return scores

    def _bm25_hits(self, query: str, k: int) -> List[RetrievalHit]:
        scores = self._bm25_ranked(query)
        if not scores:
            return []
        qterms = tokenize(query)
        uniq = [t for t in qterms if t in self._idf]
        norm = self._norm(uniq)
        hits = []
        for rank, (i, s) in enumerate(scores[:k], start=1):
            value = round(s / norm, 4)
            hits.append(
                RetrievalHit(
                    self.chunks[i], value, rank,
                    bm25_score=value, bm25_rank=rank,
                )
            )
        return hits

    def _dense_scores(self, query: str) -> np.ndarray:
        assert self._dense is not None and self._embedder is not None
        qvec = self._embedder.embed_query(query)
        return self._dense @ qvec

    def search(self, query: str, k: int = 5) -> List[RetrievalHit]:
        if k <= 0:
            return []
        mode = self.effective_mode
        if mode == "bm25" or self._dense is None or self._embedder is None:
            return self._bm25_hits(query, k)
        try:
            dense_scores = self._dense_scores(query)
        except Exception as exc:
            self.dense_error = f"{type(exc).__name__}: {exc}"
            self.dense_fallbacks += 1
            warnings.warn(
                f"dense 查询失败，本次回退 BM25：{self.dense_error}",
                RuntimeWarning,
                stacklevel=2,
            )
            return self._bm25_hits(query, k)

        dense_order = np.argsort(-dense_scores, kind="stable")
        dense_ranks = np.empty(len(self.chunks), dtype=np.int64)
        dense_ranks[dense_order] = np.arange(1, len(self.chunks) + 1, dtype=np.int64)

        if mode == "dense":
            hits = []
            for rank, index in enumerate(dense_order[:k], start=1):
                i = int(index)
                hits.append(
                    RetrievalHit(
                        self.chunks[i],
                        round(float(dense_scores[i]), 4),
                        rank,
                        dense_score=round(float(dense_scores[i]), 4),
                        dense_rank=rank,
                    )
                )
            return hits

        bm25_scores = self._bm25_ranked(query)
        bm25_rank = {i: rank for rank, (i, _) in enumerate(bm25_scores, 1)}
        bm25_map = {i: score for i, score in bm25_scores}
        qterms = tokenize(query)
        norm = self._norm([t for t in qterms if t in self._idf])

        fused = np.zeros(len(self.chunks), dtype=np.float64)
        for i, rank in bm25_rank.items():
            fused[i] += self.bm25_weight / (self.rrf_k + rank)
        fused += self.dense_weight / (self.rrf_k + dense_ranks)
        order = sorted(
            range(len(self.chunks)),
            key=lambda i: (-fused[i], bm25_rank.get(i, len(self.chunks) + 1), int(dense_ranks[i])),
        )
        max_fused = (self.bm25_weight + self.dense_weight) / (self.rrf_k + 1)
        norm_fused = max_fused if max_fused > 0 else 1.0
        hits = []
        for rank, i in enumerate(order[:k], start=1):
            hits.append(
                RetrievalHit(
                    self.chunks[i],
                    round(float(fused[i] / norm_fused), 4),
                    rank,
                    bm25_score=round(bm25_map.get(i, 0.0) / norm, 4),
                    dense_score=round(float(dense_scores[i]), 4),
                    bm25_rank=bm25_rank.get(i, 0),
                    dense_rank=int(dense_ranks[i]),
                )
            )
        return hits

    # ---- 路由要用的 4 维检索特征 ----
    def features(self, query: str, hits: Sequence[RetrievalHit]) -> Dict[str, float]:
        if not hits:
            return {
                "top1_score": 0.0,
                "score_gap": 0.0,
                "n_pages_hit": 0.0,
                "coverage": 0.0,
            }
        top1 = hits[0].score
        top2 = hits[1].score if len(hits) > 1 else 0.0
        pages = {h.chunk.page for h in hits}
        qterms = set(tokenize(query))
        covered = set()
        for h in hits:
            tf = self._tf[self._pos[h.chunk.id]]
            covered.update(t for t in qterms if t in tf)
        coverage = len(covered) / max(1, len(qterms))
        return {
            "top1_score": round(top1, 4),
            "score_gap": round(max(0.0, top1 - top2), 4),
            "n_pages_hit": float(len(pages)),
            "coverage": round(coverage, 4),
        }


def _embedder_for(mode: str):
    if mode not in ("hybrid", "dense"):
        return None
    try:
        from .embedding import get_embedder

        return get_embedder()
    except Exception as exc:  # 缺依赖时仍允许以 BM25 启动
        warnings.warn(
            f"无法初始化 embedding 后端，将回退 BM25：{type(exc).__name__}: {exc}",
            RuntimeWarning,
            stacklevel=2,
        )
        return None


def build_retriever(chunks: Sequence[Chunk], zh: Optional[Dict[str, str]] = None,
                    mode: Optional[str] = None) -> Retriever:
    """按全局配置构造检索器；默认 hybrid，模型不可用时自动回退 BM25。"""
    from ..config import settings

    requested = (mode or settings.retrieval_mode or "bm25").lower()
    embedder = _embedder_for(requested)
    return Retriever(
        chunks,
        zh=zh,
        embedder=embedder,
        mode=requested,
        rrf_k=settings.rrf_k,
        bm25_weight=settings.rrf_bm25_weight,
        dense_weight=settings.rrf_dense_weight,
        batch_size=settings.dense_batch_size,
    )


def build_index(paper: Paper, zh: Optional[Dict[str, str]] = None,
                mode: Optional[str] = None) -> Retriever:
    return build_retriever(paper.chunks, zh=zh, mode=mode)
