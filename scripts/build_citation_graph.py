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
from app.graph.references import extract_edges_from_pdfs, save_edges  # noqa: E402

PAPER_DIR = ROOT / "data" / "papers"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_EDGES))
    args = parser.parse_args()

    papers = load_manifest()
    edges = extract_edges_from_pdfs(papers, PAPER_DIR)
    save_edges(edges, args.out)

    graph = CitationGraph.from_files()
    print(f"语料 {len(papers)} 份（{len({p['base_arxiv'] for p in papers})} 篇独立工作），"
          f"引用边 {len(edges)} 条")
    for row in graph.rank("pagerank", top_k=10):
        print(f"  {row['score']:.4f}  {row['title']}  [{row['id']}]")
    print(f"写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
