"""D7：arXiv 自动检索、内容推荐与下钻下载。

设计目标：
- 运行期可离线演示：推荐与 Future Work 最新进展读 ``data/papers/arxiv_tracking.json``；
- 需要实时检索时用 arXiv Atom API（无需 API Key），并用 3 秒限速；
- 推荐按「主题相似度」排序，而不是只按发布时间；
- 下载只接受合法 arXiv id，落盘到 ``data/papers/uploads/`` 并解析成可精读论文，
  不改动 20 篇评测语料与 manifest。

外部检索结果永远只是候选：相似度低不等于「已解决」，工具会保留 score 与原始链接，
把最终判断留给 Agent / 用户，避免把弱相关论文误判成「前沿进展已解决」。
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Sequence

from ..config import ROOT, settings
from ..corpus import base_arxiv
from ..rag.embedding import get_embedder, get_vector_cache
from .base import ToolError, ToolRegistry, ToolSpec, object_schema
from .corpus import CorpusIndex, resolve_paper_name
from .future import _STOPWORDS, abstract_text, lexical_similarity

ARXIV_API = "https://export.arxiv.org/api/query"
ARXIV_PDF = "https://arxiv.org/pdf"
DEFAULT_TRACKING_CACHE = ROOT / "data" / "papers" / "arxiv_tracking.json"
USER_AGENT = "HybridMind/0.1 (AI4S research demo; local)"

_NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
_TOKEN = re.compile(r"[a-z][a-z0-9\-]*[a-z0-9]")
_HYPHEN_BREAK = re.compile(
    r"(?<=[A-Za-z])-\s+(?!(?:a|an|and|as|at|by|for|from|in|is|of|on|or|the|to|with|zero)\b)(?=[A-Za-z])"
)
_ARXIV_ID = re.compile(r"^\s*(\d{4}\.\d{4,5})(v\d+)?\s*$", re.IGNORECASE)

# 检索词里最容易把「主题」冲淡的泛化词；保留方法/领域词（如 lora、cuda、rag）。
_EXTRA_STOP = {
    "all", "you", "need", "new", "using", "used", "based", "through", "via",
    "towards", "toward", "among", "without", "within", "across", "over", "under",
    "between", "into", "onto", "upon", "per", "vs", "versus", "show", "shows",
    "shown", "demonstrate", "demonstrates", "demonstrated", "propose", "proposes",
    "proposed", "present", "presents", "presented", "introduce", "introduces",
    "introduced", "paper", "papers", "result", "results", "method", "methods",
    "approach", "approaches", "model", "models", "task", "tasks", "data",
    "dataset", "datasets", "language", "learning", "training", "study", "studies",
    "investigate", "investigation", "explore", "exploration", "future", "further",
    "direction", "directions", "potential", "potentially", "promising", "important",
    "open", "current", "currently", "make", "makes", "making", "build", "building",
    "require", "requires", "required", "use", "uses", "leave", "left", "hope",
    "expect", "expects", "anticipate", "additionally", "emphasizing", "tackle",
    "tackles", "challenges", "components", "component", "combined", "combining",
    "large", "large-scale", "system", "systems", "provide", "provides", "leverage",
    "leveraging", "investigating", "exploring", "achieve", "achieves", "achieving",
    "trying", "try", "tries", "worlds", "world", "best", "both", "each", "writing",
    "write", "written", "other", "others", "number", "particular", "absolute",
    "reporting", "evaluation", "evaluate", "parameter", "parameters", "metric",
    "metrics", "support", "supports", "supported", "similar", "fruitful", "another",
    "scratch", "several", "many", "much", "well", "even", "only", "first",
    "second", "third", "two", "three", "four", "five", "generating", "generated",
    "outputs", "output", "can", "could", "should", "would", "may", "might", "will",
    "does", "do", "has", "have", "had", "not", "no", "yes", "fewor", "providing",
    "provided", "improvement", "improvements", "improve", "improves", "improved",
    "help", "helps", "following", "follow", "along", "usage", "either",
    "vein", "include", "includes", "including", "few", "might",
}

_BASE_STOP = {
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for", "with", "by",
    "as", "at", "is", "are", "was", "were", "be", "been", "being", "from", "that",
    "this", "these", "those", "it", "its", "we", "our", "us", "they", "their",
    "can", "could", "should", "would", "will", "may", "might", "not", "no",
    "more", "most", "such", "than", "into", "over", "under", "about", "after",
    "before", "between", "through", "during", "within", "without", "how", "what",
    "which", "when", "where", "why", "who", "all", "any", "some", "also", "than",
    "latest", "recent", "new", "paper", "papers", "find", "search", "please",
    "help", "me", "related", "since", "year", "years", "using", "used", "use",
    "based", "via", "towards", "toward",
}

# 只做少量常见的领域同义扩展，避免用户用缩写/简称时检索不到。
_SYNONYMS = {
    "rag": ["retrieval-augmented", "generation"],
    "lora": ["low-rank", "adaptation"],
    "joint": ["jointly", "end-to-end"],
    "training": ["train", "trained", "fine-tuning"],
    "efficient": ["efficiency"],
    "efficiency": ["efficient"],
    "adaptation": ["adapter"],
    "attention": ["flashattention"],
    "cuda": ["gpu"],
    "kernel": ["kernels"],
    "decoding": ["decoder"],
    "few-shot": ["in-context"],
    "cot": ["chain-of-thought"],
    "gpt-3": ["gpt3"],
}

_MIN_INTERVAL = 3.0
_REQUEST_LOCK = threading.Lock()
_LAST_REQUEST = 0.0


class ArxivError(RuntimeError):
    """arXiv API / PDF 下载失败。"""


def clean_query_text(text: str) -> str:
    value = _HYPHEN_BREAK.sub("", text or "")
    return re.sub(r"\s+", " ", value).strip()


def _tokens(text: str) -> List[str]:
    value = clean_query_text(text).lower()
    rows = []
    for raw in _TOKEN.findall(value):
        token = raw.strip("-")
        if (
            len(token) >= 3
            and token not in _STOPWORDS
            and token not in _EXTRA_STOP
        ):
            rows.append(token)
    return rows


def tokenize(text: str) -> List[str]:
    return list(_tokens(text))


def expand_terms(terms: Sequence[str]) -> List[str]:
    """给检索词补轻量词形/复合词变体，提升召回（只用于查询，不改变展示词）。"""
    out: List[str] = []
    for term in terms:
        candidates = [term]
        if term.endswith("ly") and len(term) > 4:
            candidates.append(term[:-2])
        if term.endswith("ed") and len(term) > 4:
            candidates.append(term[:-2])
        if term.endswith("ing") and len(term) > 5:
            candidates.append(term[:-3])
        if "-" in term:
            candidates.extend(part for part in term.split("-") if len(part) >= 4)
        for candidate in candidates:
            candidate = candidate.strip("-")
            if len(candidate) < 3 or candidate in _STOPWORDS or candidate in _EXTRA_STOP:
                continue
            if candidate not in out:
                out.append(candidate)
    return out


def _token_counts(text: str) -> Counter:
    return Counter(_tokens(text))


def _idf_map(reference_texts: Sequence[str]) -> Dict[str, float]:
    docs = list(reference_texts)
    count = max(1, len(docs))
    df: Counter = Counter()
    for text in docs:
        for token in set(_tokens(text)):
            df[token] += 1
    return {
        token: math.log(1.0 + (count + 1.0) / (freq + 1.0))
        for token, freq in df.items()
    }


def select_query_terms(text: str, max_terms: int = 6) -> List[str]:
    """用户实时检索用的轻量分词：保留 training/learning 等 ML 常用词。"""
    out: List[str] = []
    for raw in _TOKEN.findall(clean_query_text(text).lower()):
        token = raw.strip("-")
        if len(token) < 3 or token in _BASE_STOP:
            continue
        if token not in out:
            out.append(token)
    return out[: max(1, int(max_terms))]


def select_terms(
    text: str,
    max_terms: int = 5,
    idf: Optional[Dict[str, float]] = None,
) -> List[str]:
    """从文本选检索词；可传入语料 IDF 压低泛化词、抬高领域词。"""
    counts = _token_counts(text)
    if not counts:
        return []
    scored = []
    for token, freq in counts.items():
        weight = float(freq) * (idf.get(token, 1.0) if idf else 1.0)
        scored.append((weight, len(token), token))
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return [item[2] for item in scored[: max(1, int(max_terms))]]


def _field_expr(terms: Sequence[str], mode: str = "or") -> str:
    parts = [f'all:"{term}"' for term in terms if term]
    joiner = " AND " if str(mode).lower() == "and" else " OR "
    return "(" + joiner.join(parts) + ")"


def _http_get(url: str, timeout: float = 30.0, retries: int = 2) -> bytes:
    global _LAST_REQUEST
    with _REQUEST_LOCK:
        wait = _MIN_INTERVAL - (time.time() - _LAST_REQUEST)
        if wait > 0:
            time.sleep(min(wait, _MIN_INTERVAL))
        _LAST_REQUEST = time.time()
    last_error: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            request = urllib.request.Request(
                url,
                headers={"User-Agent": USER_AGENT, "Accept": "application/atom+xml,application/xml,text/xml,*/*"},
            )
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except Exception as exc:  # 网络抖动/限流时退避重试
            last_error = exc
            if attempt < retries:
                time.sleep(3.0 * (attempt + 1))
    raise ArxivError(f"arXiv 请求失败：{last_error}")


def parse_arxiv_feed(xml_text: str, max_abstract: int = 1200) -> List[dict]:
    root = ET.fromstring(xml_text)
    rows: List[dict] = []
    for entry in root.findall("a:entry", _NS):
        id_url = (entry.findtext("a:id", default="", namespaces=_NS) or "").strip()
        match = re.search(r"abs/([^v\s]+)(v\d+)?", id_url, flags=re.IGNORECASE)
        arxiv_id = match.group(1) if match else id_url.rstrip("/").split("/")[-1]
        version = match.group(2) if match and match.group(2) else ""
        title = " ".join(
            (entry.findtext("a:title", default="", namespaces=_NS) or "").split()
        )
        summary = " ".join(
            (entry.findtext("a:summary", default="", namespaces=_NS) or "").split()
        )
        published = (entry.findtext("a:published", default="", namespaces=_NS) or "").strip()
        updated = (entry.findtext("a:updated", default="", namespaces=_NS) or "").strip()
        authors = [
            (node.findtext("a:name", default="", namespaces=_NS) or "").strip()
            for node in entry.findall("a:author", _NS)
        ]
        authors = [name for name in authors if name]
        links = {}
        for link in entry.findall("a:link", _NS):
            rel = link.get("rel") or ""
            title_attr = link.get("title") or ""
            if title_attr == "pdf":
                links["pdf"] = link.get("href") or ""
            elif rel == "alternate":
                links["abs"] = link.get("href") or ""
        categories = [
            node.get("term") or ""
            for node in entry.findall("a:category", _NS)
            if node.get("term")
        ]
        primary = entry.find("arxiv:primary_category", _NS)
        year = int(published[:4]) if published[:4].isdigit() else 0
        rows.append(
            {
                "arxiv_id": arxiv_id,
                "version": version,
                "title": title,
                "authors": authors,
                "authors_text": ", ".join(authors[:8]) + (" et al." if len(authors) > 8 else ""),
                "year": year,
                "published": published,
                "updated": updated,
                "summary": summary[:max_abstract],
                "categories": categories,
                "primary_category": primary.get("term") if primary is not None else "",
                "abs_url": links.get("abs") or (f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else ""),
                "pdf_url": links.get("pdf") or (f"{ARXIV_PDF}/{arxiv_id}" if arxiv_id else ""),
            }
        )
    return rows


def _date_range(year_from: int, year_to: Optional[int]) -> str:
    end_year = int(year_to or datetime.now().year)
    if end_year < year_from:
        end_year = year_from
    return f"{int(year_from)}01010000 TO {end_year}12312359"


def _fetch_search(query: str, max_results: int, sort_by: str, timeout: float) -> dict:
    url = ARXIV_API + "?" + urllib.parse.urlencode(
        {
            "search_query": query,
            "start": 0,
            "max_results": max(1, min(50, int(max_results))),
            "sortBy": sort_by,
            "sortOrder": "descending",
        }
    )
    xml_text = _http_get(url, timeout=timeout).decode("utf-8", errors="replace")
    rows = parse_arxiv_feed(xml_text)
    total = 0
    match = re.search(r"<opensearch:totalResults[^>]*>(\d+)</opensearch:totalResults>", xml_text)
    if match:
        total = int(match.group(1))
    return {"query": query, "results": rows, "count": len(rows), "total_results": total}


def search_arxiv_raw(
    query_expression: str,
    max_results: int = 20,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    sort_by: str = "relevance",
    timeout: float = 30.0,
) -> dict:
    """用自定义 arXiv 表达式（不含日期）检索，自动拼上年份区间。"""
    expression = str(query_expression or "").strip()
    if not expression:
        raise ArxivError("空的 arXiv 检索表达式")
    if sort_by not in ("relevance", "submittedDate", "lastUpdatedDate"):
        raise ArxivError("sort_by 只能是 relevance / submittedDate / lastUpdatedDate")
    start_year = int(year_from or settings.arxiv_year_from)
    query = f"({expression}) AND submittedDate:[{_date_range(start_year, year_to)}]"
    payload = _fetch_search(query, max_results, sort_by, timeout)
    payload.update(
        {
            "year_from": start_year,
            "year_to": int(year_to or datetime.now().year),
            "sort_by": sort_by,
        }
    )
    return payload


def search_arxiv(
    terms: Sequence[str],
    max_results: int = 20,
    mode: str = "or",
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    sort_by: str = "relevance",
    timeout: float = 30.0,
) -> dict:
    """按关键词搜 arXiv Atom API，返回带年份、摘要、链接的结果。"""
    terms = [str(term).strip() for term in terms if str(term).strip()]
    if not terms:
        raise ArxivError("没有可用的 arXiv 检索词")
    if mode not in ("or", "and"):
        raise ArxivError("mode 只能是 or 或 and")
    payload = search_arxiv_raw(
        _field_expr(terms, mode),
        max_results=max_results,
        year_from=year_from,
        year_to=year_to,
        sort_by=sort_by,
        timeout=timeout,
    )
    payload.update({"terms": terms, "mode": mode})
    return payload


def _synonym_groups(terms: Sequence[str]) -> List[str]:
    groups = []
    for term in terms:
        alternatives = [term] + list(_SYNONYMS.get(term, []))
        parts = []
        for alternative in alternatives:
            if alternative not in parts:
                parts.append(alternative)
        groups.append("(" + " OR ".join(f'all:"{part}"' for part in parts) + ")")
    return groups


def search_arxiv_grouped(
    terms: Sequence[str],
    max_results: int = 20,
    mode: str = "and",
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    sort_by: str = "relevance",
    timeout: float = 30.0,
) -> dict:
    """按词组分组的检索：组内做同义扩展，组间 AND/OR。"""
    terms = [str(term).strip() for term in terms if str(term).strip()]
    if not terms:
        raise ArxivError("没有可用的 arXiv 检索词")
    if mode not in ("or", "and"):
        raise ArxivError("mode 只能是 or 或 and")
    groups = _synonym_groups(terms)
    joiner = " AND " if mode == "and" else " OR "
    expression = joiner.join(groups)
    payload = search_arxiv_raw(
        expression,
        max_results=max_results,
        year_from=year_from,
        year_to=year_to,
        sort_by=sort_by,
        timeout=timeout,
    )
    payload.update({"terms": terms, "mode": mode, "groups": groups})
    return payload


def validate_arxiv_id(value: str) -> str:
    match = _ARXIV_ID.match(value or "")
    if not match:
        raise ToolError("arXiv id 不合法；应类似 1706.03762 或 1706.03762v7")
    return match.group(1) + (match.group(2) or "")


def corpus_arxiv_ids(index: CorpusIndex) -> set:
    ids = set()
    for meta in index.by_name.values():
        base = str(meta.get("base_arxiv") or meta.get("arxiv") or "")
        if base:
            ids.add(re.sub(r"v\d+$", "", base, flags=re.IGNORECASE))
        arxiv = str(meta.get("arxiv") or "")
        if arxiv:
            ids.add(re.sub(r"v\d+$", "", arxiv, flags=re.IGNORECASE))
    return ids


def _reference_texts(index: CorpusIndex) -> List[str]:
    rows = []
    for name in index.available_names():
        meta = index.by_name.get(name, {})
        try:
            paper = index.store.load(name)
            abstract = abstract_text(paper)
        except Exception:
            abstract = ""
        rows.append(f"{meta.get('title', name)} {abstract}")
    return rows


def _similarity_scores(source_text: str, texts: Sequence[str]) -> List[float]:
    candidates = [str(text or "") for text in texts]
    if not candidates:
        return []
    try:
        embedder = get_embedder()
        cache = get_vector_cache(embedder)
        vectors = cache.vectors_for([source_text] + candidates)
        scores = vectors[0] @ vectors[1:].T
        return [float(score) for score in scores]
    except Exception:
        return [lexical_similarity(source_text, text) for text in candidates]


def recommend_papers(
    index: CorpusIndex,
    paper: str,
    limit: int = 5,
    year_from: Optional[int] = None,
    max_results: int = 25,
    timeout: float = 30.0,
) -> dict:
    """按论文标题+摘要检索近年 arXiv，再用向量相似度重排。"""
    name = resolve_paper_name(index, paper)
    meta = index.by_name.get(name, {})
    loaded = index.store.load(name)
    title = str(meta.get("title") or name)
    abstract = abstract_text(loaded)
    source_text = f"{title} {abstract}".strip()
    idf = _idf_map(_reference_texts(index))
    terms = select_terms(source_text, max_terms=5, idf=idf)
    if not terms:
        raise ArxivError("论文标题/摘要没有可用检索词")
    start_year = int(year_from or max(settings.arxiv_year_from, int(meta.get("year") or 0) + 1))
    result = search_arxiv(
        expand_terms(terms),
        max_results=max_results,
        mode="or",
        year_from=start_year,
        timeout=timeout,
    )
    known = corpus_arxiv_ids(index)
    self_base = base_arxiv(meta)
    rows = []
    for row in result.get("results") or []:
        base = re.sub(r"v\d+$", "", str(row.get("arxiv_id") or ""), flags=re.IGNORECASE)
        if not base or base in known or base == self_base:
            continue
        if not row.get("title"):
            continue
        rows.append(row)
    scores = _similarity_scores(
        source_text, [f"{row.get('title', '')}. {row.get('summary', '')}" for row in rows]
    )
    for row, score in zip(rows, scores):
        row["similarity"] = round(float(score), 4)
    rows.sort(key=lambda row: (-float(row.get("similarity") or 0.0), -int(row.get("year") or 0), str(row.get("arxiv_id") or "")))
    selected = rows[: max(1, int(limit))]
    return {
        "paper": name,
        "title": title,
        "query_terms": terms,
        "year_from": start_year,
        "count": len(selected),
        "candidates": len(rows),
        "results": selected,
    }


def download_arxiv_pdf(
    arxiv_id: str,
    target_dir: str | Path,
    force: bool = False,
    timeout: float = 60.0,
    max_bytes: int = 80 * 1024 * 1024,
) -> Path:
    """下载 arXiv PDF 到指定目录；只允许合法 id，且限制最大体积。"""
    clean_id = validate_arxiv_id(arxiv_id)
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^0-9A-Za-z.\-]+", "_", clean_id)
    path = target / f"arxiv_{safe}.pdf"
    if path.exists() and not force:
        return path
    data = _http_get(f"{ARXIV_PDF}/{clean_id}.pdf", timeout=timeout)
    if len(data) > max_bytes:
        raise ArxivError(f"PDF 超过 {max_bytes // (1024 * 1024)} MB，已拒绝下载")
    if not data.startswith(b"%PDF"):
        raise ArxivError("下载内容不是 PDF（可能被 arXiv 限流或 id 不存在）")
    path.write_bytes(data)
    return path


def import_arxiv_pdf(
    arxiv_id: str,
    upload_dir: str | Path,
    force: bool = False,
    with_tables: bool = True,
    with_ocr: bool = False,
) -> dict:
    """下载 + 解析进上传库；不修改 manifest 与 20 篇评测语料。"""
    from ..rag.parser import parse_pdf

    clean_id = validate_arxiv_id(arxiv_id)
    upload_root = Path(upload_dir)
    safe = re.sub(r"[^0-9A-Za-z.\-]+", "_", clean_id)
    name = f"arxiv_{safe}"
    path = download_arxiv_pdf(clean_id, upload_root, force=force)
    cache = upload_root / f"{name}.chunks.json"
    if cache.exists() and not force:
        return {
            "name": name,
            "arxiv_id": clean_id,
            "status": "already_imported",
            "pdf": str(path),
        }
    paper = parse_pdf(
        path,
        name=name,
        with_tables=with_tables,
        with_ocr=with_ocr,
    )
    cache.write_text(json.dumps(paper.to_dict(), ensure_ascii=False), encoding="utf-8")
    return {
        "name": name,
        "arxiv_id": clean_id,
        "status": "imported",
        "pages": paper.n_pages,
        "chunks": len(paper.chunks),
        "outline": len(paper.outline),
        "references": len(paper.references),
        "tables": len(paper.tables),
        "pdf": str(path),
        "note": "已进入上传库，可在 /paper 中打开；不会改动 20 篇评测语料与 manifest。",
    }


# ---------------- 缓存与 Future Work 外部最新进展 ----------------


def load_tracking_cache(path: str | Path = DEFAULT_TRACKING_CACHE) -> Optional[dict]:
    target = Path(path)
    if not target.exists():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_tracking_cache(data: dict, path: str | Path = DEFAULT_TRACKING_CACHE) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def attach_external_latest(items: Sequence[dict], tracking: Optional[dict]) -> None:
    """给 Future Work 工具输出附上 arXiv 最新候选（不改语义、不宣称已解决）。"""
    latest = (tracking or {}).get("future_latest") or {}
    for item in items:
        record = latest.get(str(item.get("cluster_id") or ""))
        if not record:
            continue
        item["external_latest"] = list(record.get("results") or [])[:3]
        item["external_query_terms"] = list(record.get("query_terms") or [])


def recommendation_from_cache(
    tracking: Optional[dict],
    paper: str,
    base: str,
) -> Optional[dict]:
    records = (tracking or {}).get("paper_recommendations") or {}
    record = records.get(base) or records.get(paper)
    return record if record else None


# ---------------- Agent 工具 ----------------


def register_arxiv_tools(
    registry: ToolRegistry,
    index: CorpusIndex,
    tracking_cache_path: Optional[str | Path] = None,
    upload_dir: Optional[str | Path] = None,
) -> None:
    cache_path = Path(tracking_cache_path or DEFAULT_TRACKING_CACHE)
    upload_root = Path(upload_dir or (ROOT / "data" / "papers" / "uploads"))
    cache_holder: dict = {}

    def _cache() -> Optional[dict]:
        if "data" not in cache_holder:
            cache_holder["data"] = load_tracking_cache(cache_path)
        return cache_holder["data"]

    def arxiv_search(args: dict) -> dict:
        query = str(args.get("query") or "").strip()
        terms = select_query_terms(query, max_terms=int(args.get("max_terms") or 6))
        if not terms:
            raise ToolError("检索词为空或全部为停用词")
        mode = str(args.get("mode") or "and")
        common = {
            "max_results": int(args.get("max_results") or 10),
            "year_from": int(args.get("year_from") or settings.arxiv_year_from),
            "sort_by": str(args.get("sort_by") or "relevance"),
        }
        result = search_arxiv_grouped(terms, mode=mode, **common)
        # 默认 AND 精确检索；完全没有结果时自动放宽为 OR，避免用户只得到空列表。
        if mode == "and" and int(result.get("count") or 0) == 0:
            result = search_arxiv_grouped(terms, mode="or", **common)
            result["fallback"] = "and_empty_to_or"
        return {"query": query, **result}

    def recommend_tool(args: dict) -> dict:
        raw = str(args.get("paper") or "").strip()
        name = resolve_paper_name(index, raw)
        meta = index.by_name.get(name, {})
        base = str(meta.get("base_arxiv") or meta.get("arxiv") or name)
        limit = int(args.get("limit") or 5)
        year_from = args.get("year_from")
        if not bool(args.get("refresh")):
            cached = recommendation_from_cache(_cache(), name, base)
            if cached:
                results = list(cached.get("results") or [])
                if year_from:
                    results = [row for row in results if int(row.get("year") or 0) >= int(year_from)]
                return {
                    "paper": name,
                    "title": cached.get("title", meta.get("title", name)),
                    "mode": "cache",
                    "query_terms": cached.get("query_terms", []),
                    "year_from": cached.get("year_from"),
                    "count": len(results[:limit]),
                    "results": results[:limit],
                }
        try:
            live = recommend_papers(index, name, limit=limit, year_from=year_from)
            return {"mode": "live", **live}
        except Exception as exc:
            cached = recommendation_from_cache(_cache(), name, base)
            if cached:
                results = list(cached.get("results") or [])
                return {
                    "paper": name,
                    "title": cached.get("title", meta.get("title", name)),
                    "mode": "cache_fallback",
                    "note": f"实时检索失败：{exc}",
                    "query_terms": cached.get("query_terms", []),
                    "count": len(results[:limit]),
                    "results": results[:limit],
                }
            raise

    def download_tool(args: dict) -> dict:
        arxiv_id = validate_arxiv_id(str(args.get("arxiv_id") or ""))
        result = import_arxiv_pdf(
            arxiv_id,
            upload_root,
            force=bool(args.get("force")),
        )
        if hasattr(index.store, "invalidate"):
            index.store.invalidate(result["name"])
        return result

    def arxiv_status(_: dict) -> dict:
        tracking = _cache() or {}
        latest = tracking.get("future_latest") or {}
        recs = tracking.get("paper_recommendations") or {}
        return {
            "cache_exists": bool(tracking),
            "generated_at": tracking.get("generated_at"),
            "year_from": tracking.get("year_from"),
            "paper_recommendations": len(recs),
            "future_clusters": len(latest),
            "paper_candidates": sum(len(row.get("results") or []) for row in recs.values() if isinstance(row, dict)),
            "future_candidates": sum(len(row.get("results") or []) for row in latest.values() if isinstance(row, dict)),
        }

    registry.register(
        ToolSpec(
            name="arxiv_search",
            description=(
                "实时检索 arXiv（无需 API Key）：输入自然语言关键词，返回近年论文的标题、作者、年份、"
                "摘要、abs/pdf 链接。用于「自动检索/追踪最新论文」。会访问外网，结果仅作为候选。"
            ),
            parameters=object_schema(
                {
                    "query": {"type": "string", "description": "自然语言关键词，如 lora efficient adaptation"},
                    "max_terms": {"type": "integer", "minimum": 1, "maximum": 8},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
                    "mode": {"type": "string", "description": "or=召回优先；and=精确优先", "enum": ["or", "and"]},
                    "year_from": {"type": "integer", "description": "最早发表年份，默认 2024", "minimum": 2015, "maximum": 2030},
                    "sort_by": {
                        "type": "string",
                        "description": "relevance / submittedDate / lastUpdatedDate",
                        "enum": ["relevance", "submittedDate", "lastUpdatedDate"],
                    },
                },
                required=["query"],
            ),
            handler=arxiv_search,
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="recommend_papers",
            description=(
                "按一篇本地论文的标题+摘要，从 arXiv 找近年相关论文并按主题相似度排序；"
                "优先读预计算缓存，refresh=true 时实时检索。返回相似度、年份、摘要与链接。"
            ),
            parameters=object_schema(
                {
                    "paper": {"type": "string", "description": "论文 name / arXiv id / 标题片段"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                    "year_from": {"type": "integer", "minimum": 2015, "maximum": 2030},
                    "refresh": {"type": "boolean", "description": "是否强制实时检索（默认 false，优先缓存）"},
                },
                required=["paper"],
            ),
            handler=recommend_tool,
            read_only=True,
        )
    )
    registry.register(
        ToolSpec(
            name="download_arxiv",
            description=(
                "按 arXiv id 下载 PDF 并解析进上传库（不修改 20 篇 manifest）；"
                "成功后可在 /paper 中打开。会访问外网并写入本地 uploads。"
            ),
            parameters=object_schema(
                {
                    "arxiv_id": {"type": "string", "description": "如 1706.03762 或 1706.03762v7"},
                    "force": {"type": "boolean", "description": "是否强制重新下载/解析"},
                },
                required=["arxiv_id"],
            ),
            handler=download_tool,
            read_only=False,
        )
    )
    registry.register(
        ToolSpec(
            name="arxiv_status",
            description="查看 arXiv 追踪缓存状态：生成时间、推荐论文数、Future Work 聚类数、候选数。",
            parameters=object_schema({}, required=[]),
            handler=arxiv_status,
            read_only=True,
        )
    )


def keyword_expression(terms: Sequence[str], mode: str = "or") -> str:
    return _field_expr(terms, mode)


def build_idf(reference_texts: Sequence[str]) -> Dict[str, float]:
    return _idf_map(reference_texts)


def similarity_scores(source_text: str, texts: Sequence[str]) -> List[float]:
    return _similarity_scores(source_text, texts)


__all__ = [
    "ARXIV_API",
    "ArxivError",
    "DEFAULT_TRACKING_CACHE",
    "attach_external_latest",
    "build_idf",
    "download_arxiv_pdf",
    "expand_terms",
    "import_arxiv_pdf",
    "keyword_expression",
    "load_tracking_cache",
    "parse_arxiv_feed",
    "recommend_papers",
    "register_arxiv_tools",
    "save_tracking_cache",
    "search_arxiv",
    "search_arxiv_grouped",
    "search_arxiv_raw",
    "select_query_terms",
    "select_terms",
    "similarity_scores",
    "tokenize",
    "validate_arxiv_id",
]
