"""检索消融：在 115 题集的 101 道可答题上比较 BM25 / Dense / RRF。

只调用检索器，不调用生成模型，因此几秒内可复跑（首次会加载/构建 embedding）。
以题目自带的 ``source_chunk`` 作为唯一相关片段，报告 hit@1/3/5/10 与 MRR。

用法：
    python scripts/bench_retrieval.py
    python scripts/bench_retrieval.py --modes bm25,hybrid --bm25-weight 2.0
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.rag.qa import PaperStore  # noqa: E402
from app.rag.retriever import build_index  # noqa: E402


def evaluate(retrievers: Dict[str, object], items: List[dict], paper_names: List[str]) -> dict:
    totals = {1: 0, 3: 0, 5: 0, 10: 0}
    mrr = 0.0
    page_hits = {1: 0, 5: 0}
    page_total = 0
    per_paper: Dict[str, dict] = {}
    for name in paper_names:
        retriever = retrievers[name]
        paper_total = {1: 0, 3: 0, 5: 0, 10: 0}
        paper_mrr = 0.0
        paper_page = {1: 0, 5: 0}
        paper_page_total = 0
        n = 0
        for item in items:
            if item.get("paper") != name:
                continue
            chunk_id = item.get("source_chunk")
            gold_pages = item.get("gold_pages") or []
            answerable = bool(item.get("answerable", True))
            if not chunk_id and not (answerable and gold_pages):
                continue
            hits = retriever.search(item["question"], k=10)
            if chunk_id:
                n += 1
                ids = [hit.chunk.id for hit in hits]
                try:
                    rank = ids.index(chunk_id) + 1
                except ValueError:
                    rank = 0
                if rank:
                    paper_mrr += 1.0 / rank
                    for k in totals:
                        if rank <= k:
                            paper_total[k] += 1
            if answerable and gold_pages:
                paper_page_total += 1
                if hits and hits[0].chunk.page in gold_pages:
                    paper_page[1] += 1
                if any(hit.chunk.page in gold_pages for hit in hits[:5]):
                    paper_page[5] += 1
        per_paper[name] = {
            "n": n,
            **{f"hit@{k}": round(paper_total[k] / n, 3) if n else 0.0 for k in totals},
            "mrr": round(paper_mrr / n, 3) if n else 0.0,
            "page_n": paper_page_total,
            "page_hit@1": round(paper_page[1] / paper_page_total, 3) if paper_page_total else 0.0,
            "page_hit@5": round(paper_page[5] / paper_page_total, 3) if paper_page_total else 0.0,
        }
        for k in totals:
            totals[k] += paper_total[k]
        mrr += paper_mrr
        page_total += paper_page_total
        for k in page_hits:
            page_hits[k] += paper_page[k]
    n = sum(row["n"] for row in per_paper.values())
    return {
        "n": n,
        **{f"hit@{k}": round(totals[k] / n, 3) if n else 0.0 for k in totals},
        "mrr": round(mrr / n, 3) if n else 0.0,
        "page_n": page_total,
        "page_hit@1": round(page_hits[1] / page_total, 3) if page_total else 0.0,
        "page_hit@5": round(page_hits[5] / page_total, 3) if page_total else 0.0,
        "by_paper": per_paper,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default=str(ROOT / "data" / "qa_paper.jsonl"))
    parser.add_argument("--papers", default=str(ROOT / "data" / "papers"))
    parser.add_argument("--modes", default="bm25,dense,hybrid")
    parser.add_argument("--bm25-weight", type=float, default=None)
    parser.add_argument("--dense-weight", type=float, default=None)
    parser.add_argument("--rrf-k", type=int, default=None)
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    if args.bm25_weight is not None:
        settings.rrf_bm25_weight = args.bm25_weight
    if args.dense_weight is not None:
        settings.rrf_dense_weight = args.dense_weight
    if args.rrf_k is not None:
        settings.rrf_k = args.rrf_k

    items = [json.loads(line) for line in open(args.dataset, encoding="utf-8") if line.strip()]
    paper_names = sorted({item["paper"] for item in items if item.get("source_chunk")})
    store = PaperStore(Path(args.papers))
    modes = [mode.strip() for mode in args.modes.split(",") if mode.strip()]

    results = {}
    for mode in modes:
        started = time.time()
        retrievers = {}
        for name in paper_names:
            retrievers[name] = build_index(store.load(name), store.zh_map(name), mode=mode)
        effective = sorted({retriever.effective_mode for retriever in retrievers.values()})
        metrics = evaluate(retrievers, items, paper_names)
        metrics["effective_mode"] = effective
        metrics["seconds"] = round(time.time() - started, 1)
        results[mode] = metrics
        print(f"\n[{mode}] effective={effective} seconds={metrics['seconds']}")
        print(
            f"  n={metrics['n']} hit@1={metrics['hit@1']:.3f} hit@3={metrics['hit@3']:.3f} "
            f"hit@5={metrics['hit@5']:.3f} hit@10={metrics['hit@10']:.3f} MRR={metrics['mrr']:.3f}"
        )
        print(
            f"  page_n={metrics['page_n']} page_hit@1={metrics['page_hit@1']:.3f} "
            f"page_hit@5={metrics['page_hit@5']:.3f}"
        )
        for name, row in metrics["by_paper"].items():
            print(
                f"    {name}: n={row['n']} hit@5={row['hit@5']:.3f} MRR={row['mrr']:.3f}"
            )
    if args.out:
        target = Path(args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {
                    "settings": {
                        "rrf_k": settings.rrf_k,
                        "bm25_weight": settings.rrf_bm25_weight,
                        "dense_weight": settings.rrf_dense_weight,
                        "dense_model": settings.dense_model,
                    },
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"\n写入 {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
