"""从 20 篇 PDF 的 References 段生成语料内引用边与 PageRank。

用法：
    python scripts/build_citation_graph.py
    python scripts/build_citation_graph.py --out data/papers/citation_edges.json

只解析本地 PDF 的参考文献，不调用云端模型。正式提交时生成的 JSON 很小，
可随仓库提交；PDF 本身仍然不入库。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.corpus import load_manifest  # noqa: E402
from app.graph import CitationGraph, DEFAULT_EDGES  # noqa: E402
from app.graph.citation_context import annotate_edges  # noqa: E402
from app.graph.references import extract_edges_from_pdfs, save_edges  # noqa: E402
from app.rag.qa import PaperStore  # noqa: E402

PAPER_DIR = ROOT / "data" / "papers"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_EDGES))
    args = parser.parse_args()

    papers = load_manifest()
    edges = extract_edges_from_pdfs(papers, PAPER_DIR)

    # 含金量需要目标节点的 PageRank；先用未加权的原拓扑算一遍，权重口径不变。
    topology = CitationGraph()
    for meta in papers:
        topology.add_work(meta)
    for row in edges:
        topology.add_citation(row["source"], row["target"], weight=float(row.get("weight") or 1.0))
    pagerank = {row["id"]: float(row["score"]) for row in topology.rank("pagerank")}

    store = PaperStore(PAPER_DIR)
    bounded = annotate_edges(
        edges,
        {meta["name"]: meta for meta in papers},
        store.load,
        pagerank=pagerank,
    )
    save_edges(bounded, args.out)

    graph = CitationGraph.from_files()
    with_context = sum(1 for row in bounded if row.get("intext_mentions"))
    perfunctory = sum(1 for row in bounded if row.get("perfunctory"))
    print(f"语料 {len(papers)} 份（{len({p['base_arxiv'] for p in papers})} 篇独立工作），"
          f"引用边 {len(bounded)} 条；带正文被引上下文 {with_context} 条；"
          f"应付式引用 {perfunctory} 条")
    for row in graph.rank("pagerank", top_k=10):
        print(f"  {row['score']:.4f}  {row['title']}  [{row['id']}]")
    print(f"写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
