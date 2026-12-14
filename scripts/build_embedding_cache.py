"""预构建 Dense 检索的 embedding 缓存（一次性，随后可离线/只读运行）。

默认模型是 fastembed 的 ``sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2``
（384 维、约 0.22 GB）。首次运行会下载模型；国内网络可设置
``HF_ENDPOINT=https://hf-mirror.com``。向量按 chunk 文本的 SHA1 缓存到
``data/papers/.cache/embeddings/<model>.npz``，换模型/换文本自动失效。

用法：
    python scripts/build_embedding_cache.py
    python scripts/build_embedding_cache.py --only rag
    python scripts/build_embedding_cache.py --mode bm25   # 只验证 BM25 路径
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.rag.embedding import get_embedder  # noqa: E402
from app.rag.qa import PaperStore  # noqa: E402
from app.rag.retriever import build_index  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--papers", default=str(ROOT / "data" / "papers"))
    parser.add_argument("--only", default="", help="只处理 name 含该子串的论文")
    parser.add_argument("--mode", default=settings.retrieval_mode, choices=["bm25", "dense", "hybrid"])
    args = parser.parse_args()

    root = Path(args.papers)
    store = PaperStore(root)
    names = store.names()
    if args.only:
        names = [name for name in names if args.only.lower() in name.lower()]
    if args.mode != "bm25":
        # 先显式加载模型，失败时给出清晰报错，不静默回退。
        get_embedder().load()
    started = time.time()
    for index, name in enumerate(names, 1):
        t0 = time.time()
        paper = store.load(name)
        retriever = build_index(paper, store.zh_map(name), mode=args.mode)
        print(
            f"[{index}/{len(names)}] {name}: chunks={len(paper.chunks)} "
            f"mode={retriever.effective_mode} {time.time() - t0:.1f}s",
            flush=True,
        )
    print(f"完成 {len(names)} 篇，用时 {time.time() - started:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
