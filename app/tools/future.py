"""Future Work 抽取、语义去重与时间线过滤（D6）。

D2 只做确定性句式抽取。D6 在抽取之上补三件事：

1. **语义去重**：用与检索相同的多语言 ONNX embedding 计算候选句子相似度，
   把「同一方向的不同表述」聚成一个 cluster；模型不可用时退回词面 Jaccard，
   评测与演示都不会因为缺模型而中断。
2. **时间线过滤**：把 cluster 与语料中**更晚**论文的标题/摘要比较，达到阈值
   就标记为「可能已被后续论文解决」，并给出后续论文与相似度；默认查询时排除。
3. **版本去重**：Attention v1/v7 这类同一工作的多版本只保留最新版的方向，
   避免同一句话在时间线上出现两次。

结果由 ``scripts/build_future_work.py`` 预计算到
``data/papers/future_work.json``，在线 Agent 只读缓存、不现场加载模型。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..config import ROOT, settings
from ..rag.embedding import get_embedder, get_vector_cache

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
_FUTURE_CUE = re.compile(
    r"\bfuture (work|research|directions?|stud(y|ies)|investigations?|extensions?|explorations?)\b"
    r"|\bremains? (an? )?open\b|\bopen (questions?|problems?)\b|\bwe leave\b"
    r"|\bfuture work\b|\bfuture research\b",
    re.IGNORECASE,
)
_LIMITATION = re.compile(r"limitation|limitations", re.IGNORECASE)
_DIRECTION_HINT = re.compile(
    r"\b(future|plan|plans|will|would|leave|open|promising|direction|directions|"
    r"investigate|study|explore|consider|extend|extensions?|generaliz\w*|"
    r"need|needs|require|requires|should|could|improv\w*|address|challenge|"
    r"limitations?|weakness\w*|expensive|cost|bottleneck|clear|mechanism|"
    r"transfer\w*|multi-?lingual|multi-?modal|paralleliz\w*)\b",
    re.IGNORECASE,
)
_META_SENTENCE = re.compile(
    r"^(we (discuss|describe|present|summarize) (the )?(limitations|future))"
    r"|related work|appendix"
    r"|we (hope|expect) (that )?(our|this) work (will )?(inspire|lead to|encourage)"
    r"|there are (many|several|various|a number of) (directions|future works?|opportunities)"
    r"|below we (describe|list|discuss|summarize)"
    r"|to facilitate future work"
    r"|we (also )?(anticipate|discuss) (future|directions)"
    r"|gpt-\d+ and our analysis of it have a number of limitations"
    r"|in this section,? we (introduce|discuss)"
    r"|discussion and future prospects despite",
    re.IGNORECASE,
)
_TOKEN = re.compile(r"[a-z0-9][a-z0-9\-]+")
_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "with", "by",
    "is", "are", "be", "as", "at", "from", "that", "this", "these", "those",
    "we", "our", "us", "it", "its", "they", "their", "can", "could", "would",
    "should", "may", "might", "will", "also", "more", "most", "such", "than",
    "into", "over", "under", "between", "how", "what", "which", "when", "where",
    "future", "work", "research", "direction", "directions", "further", "plan",
    "propose", "investigate", "study", "explore", "promising", "possible",
    "potential", "approach", "approaches", "method", "methods", "problem",
    "problems", "task", "tasks", "model", "models", "paper", "present",
}

DEFAULT_FUTURE_CACHE = ROOT / "data" / "papers" / "future_work.json"
DEFAULT_SIMILARITY_THRESHOLD = 0.72
DEFAULT_RESOLVED_THRESHOLD = 0.62


def _sentences(text: str) -> List[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text or "") if len(s.strip()) >= 35]


def _future_score(sentence: str, section: str) -> tuple[float, str]:
    section_l = (section or "").lower()
    if "future" in section_l or "展望" in section_l:
        if _FUTURE_CUE.search(sentence):
            return 6.0, "future_section"
        if _DIRECTION_HINT.search(sentence):
            return 3.0, "future_section_hint"
        return 0.0, ""
    if _LIMITATION.search(section):
        if _FUTURE_CUE.search(sentence):
            return 4.0, "limitation_section"
        if _DIRECTION_HINT.search(sentence):
            return 2.0, "limitation_hint"
        return 0.0, ""
    if "conclusion" in section_l or "discussion" in section_l or "结论" in section_l:
        if _FUTURE_CUE.search(sentence):
            return 3.0, "conclusion_cue"
        return 0.0, ""
    if _FUTURE_CUE.search(sentence):
        return 2.0, "cue"
    return 0.0, ""


def _is_low_information(sentence: str) -> bool:
    if _META_SENTENCE.match(sentence):
        return True
    tokens = [t for t in _TOKEN.findall(sentence.lower()) if t not in _STOPWORDS]
    # 「We plan to investigate this approach further in future work.」这类句子
    # 去掉停用词和泛化动词后几乎没有可比较的技术信息。
    return len(tokens) < 1


def extract_future_items(
    index: Any,
    paper: str,
    limit: int = 6,
) -> List[dict]:
    """从单篇论文抽取 Future Work 候选，保留页码/chunk/章节依据。"""
    from .base import ToolError

    if paper not in index.available_names():
        raise ToolError(f"论文不存在或未下载：{paper}")
    loaded = index.store.load(paper)
    meta = index.by_name.get(paper, {})
    base = str(meta.get("base_arxiv") or meta.get("arxiv") or paper)
    year = int(meta.get("year") or 0)
    out: List[dict] = []
    seen = set()
    for chunk in loaded.chunks:
        for sentence in _sentences(chunk.text):
            if sentence[:1].islower() or _is_low_information(sentence):
                continue
            score, kind = _future_score(sentence, chunk.section)
            if score <= 0 or sentence in seen:
                continue
            seen.add(sentence)
            out.append(
                {
                    "paper": paper,
                    "title": meta.get("title", paper),
                    "year": year,
                    "base_arxiv": base,
                    "chunk_id": chunk.id,
                    "page": chunk.page,
                    "section": chunk.section,
                    "text": sentence,
                    "kind": kind,
                    "score": round(score, 2),
                }
            )
    out.sort(key=lambda row: (-row["score"], row["page"], row["chunk_id"]))
    return out[: max(1, int(limit))]


def _latest_version_name(index: Any, names: Sequence[str]) -> str:
    def version_key(name: str) -> tuple:
        meta = index.by_name.get(name, {})
        version = str(meta.get("version") or "")
        numbers = [int(x) for x in re.findall(r"\d+", version)]
        return (tuple(numbers), name)

    return sorted(names, key=version_key)[-1]


def selected_paper_names(index: Any, dedupe_versions: bool = True) -> List[str]:
    """返回参与全语料 Future Work 提取的论文名（可按 base_arxiv 去版本）。"""
    names = list(index.available_names())
    if not dedupe_versions:
        return names
    groups: Dict[str, List[str]] = {}
    for name in names:
        meta = index.by_name.get(name, {})
        base = str(meta.get("base_arxiv") or meta.get("arxiv") or name)
        groups.setdefault(base, []).append(name)
    return sorted(_latest_version_name(index, group) for group in groups.values())


def all_future_items(
    index: Any,
    limit: int = 12,
    per_paper: int = 4,
    dedupe_versions: bool = True,
) -> List[dict]:
    """全语料抽取；同一 base 的 v1/v7 只保留最新版本。"""
    rows: List[dict] = []
    for name in selected_paper_names(index, dedupe_versions=dedupe_versions):
        try:
            rows.extend(extract_future_items(index, name, limit=per_paper))
        except Exception:  # 单篇损坏不影响其它论文
            continue
    rows.sort(key=lambda row: (-row["score"], -(row.get("year") or 0), row["paper"], row["page"]))
    return rows[:limit]


# ---------------- 语义相似度与聚类 ----------------


def _tokens(text: str) -> set:
    return {token for token in _TOKEN.findall((text or "").lower()) if token not in _STOPWORDS}


def lexical_similarity(left: str, right: str) -> float:
    a, b = _tokens(left), _tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _embeddings(
    texts: Sequence[str],
    embedder: Any = None,
    vector_cache: Any = None,
) -> Optional[Any]:
    try:
        if embedder is None:
            embedder = get_embedder()
        if vector_cache is None:
            vector_cache = get_vector_cache(embedder)
        return vector_cache.vectors_for(list(texts))
    except Exception:
        return None


def _cluster_from_similarity(
    items: Sequence[dict],
    similarity: Any,
    threshold: float,
) -> List[List[int]]:
    count = len(items)
    parent = list(range(count))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(count):
        for j in range(i + 1, count):
            if float(similarity[i][j]) >= threshold:
                union(i, j)
    groups: Dict[int, List[int]] = {}
    for i in range(count):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


def cluster_items(
    items: Sequence[dict],
    threshold: Optional[float] = None,
    embedder: Any = None,
    vector_cache: Any = None,
) -> Tuple[List[dict], str]:
    """按语义相似度聚类，返回 (clusters, mode)。

    mode 为 ``embedding`` 或 ``lexical``。clusters 里的代表句优先取信息量/
    章节分数最高的表述，并按年份从新到旧排列 variants。
    """
    items = list(items)
    threshold = float(threshold if threshold is not None else settings.future_similarity_threshold)
    if not items:
        return [], "embedding"
    matrix = _embeddings([str(row.get("text") or "") for row in items], embedder, vector_cache)
    if matrix is not None:
        mode = "embedding"
        similarity = matrix @ matrix.T
    else:
        mode = "lexical"
        similarity = [
            [lexical_similarity(str(a.get("text") or ""), str(b.get("text") or "")) for b in items]
            for a in items
        ]
    groups = _cluster_from_similarity(items, similarity, threshold)
    clusters: List[dict] = []
    for indices in groups:
        variants = sorted(
            (dict(items[i]) for i in indices),
            key=lambda row: (
                -(float(row.get("score") or 0.0)),
                -(int(row.get("year") or 0)),
                str(row.get("paper") or ""),
                int(row.get("page") or 0),
                str(row.get("chunk_id") or ""),
            ),
        )
        representative = variants[0]
        years = sorted({int(row.get("year") or 0) for row in variants if row.get("year")})
        clusters.append(
            {
                "text": representative.get("text", ""),
                "paper": representative.get("paper", ""),
                "title": representative.get("title", ""),
                "year": representative.get("year", 0),
                "chunk_id": representative.get("chunk_id", ""),
                "page": representative.get("page", 0),
                "section": representative.get("section", ""),
                "kind": representative.get("kind", ""),
                "score": representative.get("score", 0.0),
                "variants": variants,
                "count": len(variants),
                "year_min": years[0] if years else 0,
                "year_max": years[-1] if years else 0,
                "papers": sorted({str(row.get("paper") or "") for row in variants}),
                "status": "open",
                "resolved_by": [],
            }
        )
    clusters.sort(
        key=lambda row: (
            -float(row.get("score") or 0.0),
            -int(row.get("year_max") or 0),
            str(row.get("paper") or ""),
        )
    )
    for number, cluster in enumerate(clusters, start=1):
        cluster["cluster_id"] = f"F{number}"
    return clusters, mode


# ---------------- 时间线 ----------------


def abstract_text(paper: Any, max_chars: int = 1600) -> str:
    chunks = list(getattr(paper, "chunks", []) or [])
    parts = [
        str(chunk.text or "")
        for chunk in chunks
        if (chunk.section or "").strip().lower().startswith("abstract")
    ]
    if not parts:
        # 有些 PDF 没有识别出 Abstract 标题：取前两个正文块，通常就是摘要。
        parts = [str(chunk.text or "") for chunk in chunks[:2]]
    return re.sub(r"\s+", " ", " ".join(parts))[:max_chars]


def collect_works(index: Any, dedupe_versions: bool = True) -> List[dict]:
    """收集语料中每篇独立工作的年份、标题与摘要，供时间线比较。"""
    rows: List[dict] = []
    for name in selected_paper_names(index, dedupe_versions=dedupe_versions):
        meta = index.by_name.get(name, {})
        try:
            paper = index.store.load(name)
            abstract = abstract_text(paper)
        except Exception:
            abstract = ""
        rows.append(
            {
                "paper": name,
                "base_arxiv": str(meta.get("base_arxiv") or meta.get("arxiv") or name),
                "title": str(meta.get("title") or name),
                "year": int(meta.get("year") or 0),
                "abstract": abstract,
            }
        )
    rows.sort(key=lambda row: (int(row.get("year") or 0), row["paper"]))
    return rows


def resolve_clusters(
    clusters: Sequence[dict],
    works: Sequence[dict],
    threshold: Optional[float] = None,
    embedder: Any = None,
    vector_cache: Any = None,
) -> Tuple[List[dict], str]:
    """把 Future Work cluster 与更晚论文的标题/摘要做语义比较。

    ``resolved_by`` 非空表示该方向可能已被后续论文解决；默认查询会排除。
    只比较年份严格更晚、且不是同一 base 的工作，避免「自己解决自己」。
    """
    threshold = float(threshold if threshold is not None else settings.future_resolved_threshold)
    rows = list(clusters)
    if not rows or not works:
        return rows, "embedding"
    work_texts = [
        f"{item.get('title', '')}. {item.get('abstract', '')}".strip() for item in works
    ]
    matrix = _embeddings(work_texts, embedder, vector_cache)
    cluster_texts = [
        " ".join(str(row.get("text") or "") for row in cluster.get("variants") or [cluster])
        for cluster in rows
    ]
    if matrix is None:
        mode = "lexical"
        for cluster, cluster_text in zip(rows, cluster_texts):
            matches = []
            nearest = None
            for work, work_text in zip(works, work_texts):
                if int(work.get("year") or 0) <= int(cluster.get("year_max") or 0):
                    continue
                if any(
                    str(variant.get("base_arxiv") or "") == str(work.get("base_arxiv") or "")
                    for variant in cluster.get("variants") or []
                ):
                    continue
                similarity = lexical_similarity(cluster_text, work_text)
                if nearest is None or similarity > nearest[0]:
                    nearest = (similarity, work)
                if similarity >= threshold:
                    matches.append((similarity, work))
            matches.sort(key=lambda pair: -pair[0])
            cluster["resolved_by"] = [
                {
                    "paper": work.get("paper"),
                    "title": work.get("title"),
                    "year": work.get("year"),
                    "similarity": round(float(similarity), 3),
                    "abstract_snippet": str(work.get("abstract") or "")[:320],
                }
                for similarity, work in matches[:3]
            ]
            cluster["nearest_later"] = (
                {
                    "paper": nearest[1].get("paper"),
                    "title": nearest[1].get("title"),
                    "year": nearest[1].get("year"),
                    "similarity": round(float(nearest[0]), 3),
                }
                if nearest
                else None
            )
            cluster["status"] = "resolved" if cluster["resolved_by"] else "open"
        return rows, mode

    cluster_matrix = _embeddings(cluster_texts, embedder, vector_cache)
    if cluster_matrix is None:
        cluster_matrix = matrix[: len(rows)] if len(matrix) >= len(rows) else matrix
    similarity = cluster_matrix @ matrix.T if cluster_matrix is not None else None
    for row, cluster in enumerate(rows):
        matches = []
        nearest = None
        if similarity is not None:
            for col, work in enumerate(works):
                if int(work.get("year") or 0) <= int(cluster.get("year_max") or 0):
                    continue
                if any(
                    str(variant.get("base_arxiv") or "") == str(work.get("base_arxiv") or "")
                    for variant in cluster.get("variants") or []
                ):
                    continue
                score = float(similarity[row][col])
                if nearest is None or score > nearest[0]:
                    nearest = (score, work)
                if score >= threshold:
                    matches.append((score, work))
        matches.sort(key=lambda pair: -pair[0])
        cluster["resolved_by"] = [
            {
                "paper": work.get("paper"),
                "title": work.get("title"),
                "year": work.get("year"),
                "similarity": round(float(score), 3),
                "abstract_snippet": str(work.get("abstract") or "")[:320],
            }
            for score, work in matches[:3]
        ]
        cluster["nearest_later"] = (
            {
                "paper": nearest[1].get("paper"),
                "title": nearest[1].get("title"),
                "year": nearest[1].get("year"),
                "similarity": round(float(nearest[0]), 3),
            }
            if nearest
            else None
        )
        cluster["status"] = "resolved" if cluster["resolved_by"] else "open"
    return rows, "embedding"


def build_future_work_data(
    index: Any,
    per_paper: int = 6,
    similarity_threshold: Optional[float] = None,
    resolved_threshold: Optional[float] = None,
    embedder: Any = None,
    vector_cache: Any = None,
) -> dict:
    """抽取 → 语义聚类 → 时间线过滤，返回可落盘的字典。"""
    items: List[dict] = []
    for name in selected_paper_names(index, dedupe_versions=True):
        try:
            items.extend(extract_future_items(index, name, limit=per_paper))
        except Exception:
            continue
    items.sort(key=lambda row: (-row["score"], -(row.get("year") or 0), row["paper"], row["page"]))
    clusters, mode = cluster_items(
        items,
        threshold=similarity_threshold,
        embedder=embedder,
        vector_cache=vector_cache,
    )
    works = collect_works(index, dedupe_versions=True)
    clusters, resolved_mode = resolve_clusters(
        clusters,
        works,
        threshold=resolved_threshold,
        embedder=embedder,
        vector_cache=vector_cache,
    )
    return {
        "description": "20 篇语料的 Future Work 语义聚类与时间线过滤；由 scripts/build_future_work.py 生成。",
        "version": 1,
        "embedding_model": getattr(embedder, "model_name", None) or settings.dense_model,
        "similarity_threshold": float(
            similarity_threshold if similarity_threshold is not None else settings.future_similarity_threshold
        ),
        "resolved_threshold": float(
            resolved_threshold if resolved_threshold is not None else settings.future_resolved_threshold
        ),
        "mode": mode,
        "resolved_mode": resolved_mode,
        "item_count": len(items),
        "cluster_count": len(clusters),
        "resolved_count": sum(1 for row in clusters if row.get("resolved_by")),
        "clusters": clusters,
    }


def save_future_work(data: dict, path: str | Path = DEFAULT_FUTURE_CACHE) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_future_work(path: str | Path = DEFAULT_FUTURE_CACHE) -> Optional[dict]:
    target = Path(path)
    if not target.exists():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return None


def cache_has_work(cache: dict, paper: Optional[str] = None, base_arxiv: Optional[str] = None) -> bool:
    for cluster in cache.get("clusters") or []:
        for variant in cluster.get("variants") or []:
            if (paper and variant.get("paper") == paper) or (
                base_arxiv and variant.get("base_arxiv") == base_arxiv
            ):
                return True
    return False


def future_items_from_cache(
    cache: dict,
    paper: Optional[str] = None,
    base_arxiv: Optional[str] = None,
    limit: int = 8,
    exclude_resolved: bool = True,
) -> dict:
    """把预计算缓存整理成 Agent 工具输出。"""
    rows: List[dict] = []
    excluded = 0
    for cluster in cache.get("clusters") or []:
        all_variants = list(cluster.get("variants") or [])
        all_papers = sorted(
            {str(row.get("paper") or "") for row in all_variants if row.get("paper")}
        )
        variants = list(all_variants)
        if paper or base_arxiv:
            variants = [
                row
                for row in variants
                if (paper and row.get("paper") == paper)
                or (base_arxiv and row.get("base_arxiv") == base_arxiv)
            ]
            if not variants:
                continue
            primary = variants[0]
        else:
            primary = variants[0] if variants else cluster
        if exclude_resolved and cluster.get("resolved_by"):
            excluded += 1
            continue
        rows.append(
            {
                "cluster_id": cluster.get("cluster_id"),
                "text": primary.get("text"),
                "paper": primary.get("paper"),
                "title": primary.get("title"),
                "year": primary.get("year"),
                "base_arxiv": primary.get("base_arxiv"),
                "chunk_id": primary.get("chunk_id"),
                "page": primary.get("page"),
                "section": primary.get("section"),
                "kind": primary.get("kind"),
                "score": primary.get("score"),
                "cluster_size": cluster.get("count", len(all_variants)),
                "paper_count": len(all_papers),
                "cross_paper_duplicate": len(all_papers) > 1,
                "papers": all_papers,
                "variants": [
                    {
                        "paper": row.get("paper"),
                        "title": row.get("title"),
                        "year": row.get("year"),
                        "page": row.get("page"),
                        "chunk_id": row.get("chunk_id"),
                        "text": row.get("text"),
                    }
                    for row in variants[:6]
                ],
                "status": cluster.get("status", "open"),
                "resolved_by": list(cluster.get("resolved_by") or []),
                "nearest_later": cluster.get("nearest_later"),
                "year_min": cluster.get("year_min"),
                "year_max": cluster.get("year_max"),
            }
        )
    rows.sort(
        key=lambda row: (
            -(float(row.get("score") or 0.0)),
            -(int(row.get("year_max") or 0)),
            str(row.get("paper") or ""),
        )
    )
    return {
        "items": rows[: max(1, int(limit))],
        "total_clusters": len(cache.get("clusters") or []),
        "excluded_resolved": excluded,
        "mode": cache.get("mode", "embedding"),
        "resolved_mode": cache.get("resolved_mode", "embedding"),
        "similarity_threshold": cache.get("similarity_threshold"),
        "resolved_threshold": cache.get("resolved_threshold"),
        "embedding_model": cache.get("embedding_model"),
    }
