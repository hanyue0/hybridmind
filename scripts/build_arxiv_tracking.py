"""生成 arXiv 自动追踪缓存（D7）。

用法：
    python scripts/build_arxiv_tracking.py
    python scripts/build_arxiv_tracking.py --future-only --refresh
    python scripts/build_arxiv_tracking.py --papers-only --per-work 3

内容：
- paper_recommendations：对 19 篇独立工作，找 2024 年后的相关论文（按主题相似度重排）；
- future_latest：对 D6 的 Future Work 语义聚类，按「源论文标题词 + 未来方向词」检索
  2024 年后的论文，作为“最新进展候选”；
- 只写元数据、摘要与链接，不下载 PDF；不修改 20 篇语料与 115 题评测。

构建过程会访问 arXiv Atom API，按 3 秒间隔限速；arXiv 偶尔超时会自动重试。
缓存可断点续跑，脚本每完成一条记录就落盘。最终结果只是“候选”，不宣称已解决。
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.rag.qa import PaperStore  # noqa: E402
from app.tools import CorpusIndex  # noqa: E402
from app.tools.arxiv import (  # noqa: E402
    DEFAULT_TRACKING_CACHE,
    build_idf,
    corpus_arxiv_ids,
    expand_terms,
    keyword_expression,
    load_tracking_cache,
    recommend_papers,
    save_tracking_cache,
    search_arxiv,
    search_arxiv_raw,
    select_terms,
    similarity_scores,
    tokenize,
)
from app.tools.future import (  # noqa: E402
    DEFAULT_FUTURE_CACHE,
    abstract_text,
    load_future_work,
    selected_paper_names,
)

PAPER_DIR = ROOT / "data" / "papers"

# 这些词能说明「研究方向大致相关」，但不足以单独证明与某个 Future Work 对得上。
# 过滤最新进展时若只剩这些词，就退回不过滤，避免把候选全部删光。
_ALLOWED_PRIMARY_CATEGORIES = {
    "cs.CL", "cs.LG", "cs.AI", "cs.IR", "cs.AR", "cs.DC", "cs.NE", "stat.ML",
}

_GENERIC_FUTURE_TERMS = {
    "objective", "pre-trained", "pre-training", "pretrained", "trained", "denoising",
    "attention", "implementation", "implementations", "compute", "counts", "scaling",
    "enhancements", "generation", "retrieval", "knowledge", "intensive", "augmented",
    "survey", "method", "methods", "approach", "approaches", "future", "work",
    "research", "direction", "directions", "components", "component", "data",
    "model", "models", "task", "tasks", "system", "systems", "large", "new",
    "current", "important", "promising", "potential", "possible", "open",
    "generalization", "generalizations", "setting", "settings", "paper", "papers",
    "study", "learning", "language",
}


def _year_from(meta: dict, default: int) -> int:
    return max(int(default), int(meta.get("year") or 0) + 1)


def _source_phrase(title: str) -> str:
    """从论文标题提取短主题短语（≤3 个词），用于把检索限定在源论文方向。"""
    text = " ".join(str(title or "").split())
    if ":" in text:
        text = text.split(":", 1)[0].strip()
    lower = text.lower()
    for separator in (" for ", " with ", " using ", " via "):
        if separator in lower:
            text = text[: lower.index(separator)].strip()
            break
    words = [word for word in text.split() if word]
    return text if 0 < len(words) <= 3 else ""


def _work_texts(index: CorpusIndex) -> dict:
    rows = {}
    for name in selected_paper_names(index, dedupe_versions=True):
        meta = index.by_name.get(name, {})
        try:
            paper = index.store.load(name)
            abstract = abstract_text(paper)
        except Exception:
            abstract = ""
        rows[name] = {
            "title": str(meta.get("title") or name),
            "base": str(meta.get("base_arxiv") or meta.get("arxiv") or name),
            "text": f"{meta.get('title') or name} {abstract}",
        }
    return rows


def _filter_candidates(rows, known_ids: set, limit: int, min_similarity: float) -> list:
    filtered = [
        row
        for row in rows
        if row.get("arxiv_id")
        and re.sub(r"v\d+$", "", str(row["arxiv_id"]), flags=re.I) not in known_ids
        and float(row.get("similarity") or 0.0) >= min_similarity
    ]
    filtered.sort(
        key=lambda row: (
            -float(row.get("similarity") or 0.0),
            -int(row.get("year") or 0),
            str(row.get("arxiv_id") or ""),
        )
    )
    return filtered[:limit]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_TRACKING_CACHE))
    parser.add_argument("--year-from", type=int, default=settings.arxiv_year_from)
    parser.add_argument("--per-work", type=int, default=3)
    parser.add_argument("--per-future", type=int, default=3)
    parser.add_argument("--max-results", type=int, default=20)
    parser.add_argument("--min-similarity", type=float, default=0.25)
    parser.add_argument("--papers-only", action="store_true")
    parser.add_argument("--future-only", action="store_true")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--only-paper", default="", help="只处理包含该子串的 base/name")
    parser.add_argument("--only-future", default="", help="只处理逗号分隔的 cluster id，如 F12,F18")
    args = parser.parse_args()

    store = PaperStore(PAPER_DIR)
    index = CorpusIndex(store)
    future_cache = load_future_work(DEFAULT_FUTURE_CACHE)
    clusters = list((future_cache or {}).get("clusters") or [])
    cache = {} if args.refresh or not Path(args.out).exists() else (load_tracking_cache(args.out) or {})
    cache.setdefault("description", "arXiv 自动跟踪与推荐缓存；由 scripts/build_arxiv_tracking.py 生成。")
    cache.setdefault("version", 1)
    cache["generated_at"] = datetime.now(timezone.utc).isoformat()
    cache["year_from"] = args.year_from
    cache["source"] = "arXiv Atom API"
    cache.setdefault("paper_recommendations", {})
    cache.setdefault("future_latest", {})

    def save() -> None:
        cache["generated_at"] = datetime.now(timezone.utc).isoformat()
        save_tracking_cache(cache, args.out)

    work_texts = _work_texts(index)
    work_idf = build_idf([row["text"] for row in work_texts.values()])
    known_ids = corpus_arxiv_ids(index)

    print(f"语料 {len(work_texts)} 篇独立工作；Future Work 聚类 {len(clusters)} 组")
    print(f"年份 ≥ {args.year_from}；每篇推荐 {args.per_work} 条；每个方向 {args.per_future} 条")

    if not args.future_only:
        names = list(work_texts.keys())
        if args.only_paper:
            names = [name for name in names if args.only_paper.lower() in name.lower() or args.only_paper.lower() in work_texts[name]["base"].lower()]
        for index_no, name in enumerate(names, start=1):
            row = work_texts[name]
            base = row["base"]
            if base in cache["paper_recommendations"] and not args.refresh:
                print(f"[{index_no}/{len(names)}] 跳过已有推荐：{name}")
                continue
            try:
                result = recommend_papers(
                    index,
                    name,
                    limit=args.per_work,
                    year_from=_year_from(index.by_name.get(name, {}), args.year_from),
                    max_results=args.max_results,
                )
                result["base_arxiv"] = base
                result["updated_at"] = datetime.now(timezone.utc).isoformat()
                cache["paper_recommendations"][base] = result
                print(
                    f"[{index_no}/{len(names)}] {name} -> {len(result.get('results') or [])} 条"
                    f"（词：{', '.join(result.get('query_terms') or [])}）"
                )
            except Exception as exc:
                print(f"[{index_no}/{len(names)}] {name} 失败：{exc}")
                cache["paper_recommendations"][base] = {
                    "paper": name,
                    "title": row["title"],
                    "base_arxiv": base,
                    "error": str(exc),
                    "results": [],
                    "query_terms": [],
                }
            save()

    if not args.papers_only and clusters:
        future_idf = build_idf([str(cluster.get("text") or "") for cluster in clusters])
        cluster_ids = set(args.only_future.split(",")) if args.only_future else None
        for index_no, cluster in enumerate(clusters, start=1):
            cluster_id = str(cluster.get("cluster_id") or "")
            if cluster_ids is not None and cluster_id not in cluster_ids:
                continue
            if cluster_id in cache["future_latest"] and not args.refresh:
                print(f"[F {index_no}/{len(clusters)}] 跳过已有：{cluster_id}")
                continue
            source_paper = str(cluster.get("paper") or "")
            source_title = source_paper
            for variant in cluster.get("variants") or []:
                if variant.get("paper") == source_paper:
                    source_title = str(variant.get("title") or source_paper)
                    break
            future_text = str(cluster.get("text") or "")
            future_terms = select_terms(future_text, max_terms=5, idf=future_idf)
            source_terms = select_terms(source_title, max_terms=3, idf=work_idf)
            source_phrase = _source_phrase(source_title)
            future_expr = keyword_expression(expand_terms(future_terms[:4]), "or")
            start_year = max(args.year_from, int(cluster.get("year_max") or 0) + 1)
            candidates: list = []
            queries = []
            try:
                if source_phrase and future_terms:
                    # 有短主题短语（如 Retrieval-Augmented Generation / LoRA / FlashAttention）
                    # 时优先要求源论文方向，避免 Future Work 里的通用词把结果带偏。
                    expr = f'(all:"{source_phrase}" AND {future_expr})'
                    queries.append(expr)
                    first = search_arxiv_raw(
                        expr,
                        max_results=args.max_results,
                        year_from=start_year,
                        sort_by="relevance",
                    )
                    candidates.extend(first.get("results") or [])
                    if len(first.get("results") or []) < 3 and future_terms:
                        expr_b = keyword_expression(expand_terms(future_terms), "or")
                        queries.append(expr_b)
                        second = search_arxiv(
                            expand_terms(future_terms),
                            max_results=args.max_results,
                            mode="or",
                            year_from=start_year,
                            sort_by="relevance",
                        )
                        candidates.extend(second.get("results") or [])
                elif future_terms:
                    # 没有可靠短主题短语时（如 Lost in the Middle / 长标题论文），
                    # 用 Future Work 方向词检索，避免源论文标题把方向带偏。
                    expr_b = keyword_expression(expand_terms(future_terms), "or")
                    queries.append(expr_b)
                    second = search_arxiv(
                        expand_terms(future_terms),
                        max_results=args.max_results,
                        mode="or",
                        year_from=start_year,
                        sort_by="relevance",
                    )
                    candidates.extend(second.get("results") or [])
                deduped = {}
                for row in candidates:
                    arxiv_id = str(row.get("arxiv_id") or "")
                    if arxiv_id and arxiv_id not in deduped:
                        deduped[arxiv_id] = row
                rows = [
                    row
                    for row in deduped.values()
                    if re.sub(r"v\d+$", "", str(row.get("arxiv_id") or ""), flags=re.I)
                    not in known_ids
                    and (
                        not row.get("primary_category")
                        or row.get("primary_category") in _ALLOWED_PRIMARY_CATEGORIES
                    )
                ]
                specific_terms = [t for t in future_terms if t not in _GENERIC_FUTURE_TERMS] or future_terms
                specific_expanded = set(expand_terms(specific_terms))
                required_matches = 1 if source_phrase else 2
                if specific_expanded:
                    rows = [
                        row
                        for row in rows
                        if len(
                            specific_expanded
                            & set(tokenize(f"{row.get('title', '')} {row.get('summary', '')}"))
                        )
                        >= required_matches
                    ]
                scores = similarity_scores(
                    future_text,
                    [f"{row.get('title', '')}. {row.get('summary', '')}" for row in rows],
                )
                for row, score in zip(rows, scores):
                    row["similarity"] = round(float(score), 4)
                records = _filter_candidates(
                    rows,
                    known_ids,
                    args.per_future,
                    args.min_similarity,
                )
                cache["future_latest"][cluster_id] = {
                    "cluster_id": cluster_id,
                    "paper": source_paper,
                    "title": source_title,
                    "text": future_text,
                    "year_min": cluster.get("year_min"),
                    "year_max": cluster.get("year_max"),
                    "query_terms": future_terms,
                    "specific_terms": specific_terms,
                    "required_matches": required_matches,
                    "source_terms": source_terms,
                    "source_phrase": source_phrase,
                    "queries": queries,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "results": records,
                }
                print(
                    f"[F {index_no}/{len(clusters)}] {cluster_id} -> {len(records)} 条"
                    f"（源词：{', '.join(source_terms)}；方向词：{', '.join(future_terms)}）"
                )
            except Exception as exc:
                print(f"[F {index_no}/{len(clusters)}] {cluster_id} 失败：{exc}")
                cache["future_latest"][cluster_id] = {
                    "cluster_id": cluster_id,
                    "paper": source_paper,
                    "title": source_title,
                    "text": future_text,
                    "error": str(exc),
                    "query_terms": future_terms,
                    "source_terms": source_terms,
                    "results": [],
                }
            save()

    save()
    print(f"写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
