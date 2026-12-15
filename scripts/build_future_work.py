"""生成 Future Work 语义聚类与时间线缓存。

用法：
    python scripts/build_future_work.py
    python scripts/build_future_work.py --per-paper 6 --similarity-threshold 0.78

只读本地解析缓存与 Python 依赖里的 ONNX embedding；不调用大模型 API。
输出的 JSON 很小（方向句 + 论文元数据），可随仓库提交；PDF 仍不入库。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.rag.qa import PaperStore  # noqa: E402
from app.tools import CorpusIndex  # noqa: E402
from app.tools.future import (  # noqa: E402
    DEFAULT_FUTURE_CACHE,
    build_future_work_data,
    save_future_work,
)

PAPER_DIR = ROOT / "data" / "papers"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(DEFAULT_FUTURE_CACHE))
    parser.add_argument("--per-paper", type=int, default=6)
    parser.add_argument("--similarity-threshold", type=float, default=None)
    parser.add_argument("--resolved-threshold", type=float, default=None)
    args = parser.parse_args()

    store = PaperStore(PAPER_DIR)
    index = CorpusIndex(store)
    data = build_future_work_data(
        index,
        per_paper=args.per_paper,
        similarity_threshold=args.similarity_threshold,
        resolved_threshold=args.resolved_threshold,
    )
    save_future_work(data, args.out)

    print(
        f"Future Work 候选 {data['item_count']} 条 → 语义聚类 {data['cluster_count']} 组"
        f"（mode={data['mode']}, threshold={data['similarity_threshold']}）；"
        f"疑似已被更晚论文解决 {data['resolved_count']} 组"
        f"（mode={data['resolved_mode']}, threshold={data['resolved_threshold']}）"
    )
    for cluster in data["clusters"][:10]:
        resolved = cluster.get("resolved_by") or []
        flag = ""
        if resolved:
            flag = " → 可能已被 " + "、".join(
                f"《{row.get('title')}》({row.get('year')}, sim={row.get('similarity')})"
                for row in resolved[:2]
            ) + " 解决"
        print(
            f"  {cluster['cluster_id']} [{cluster['year_min']}-{cluster['year_max']}] "
            f"{cluster['paper']}: {cluster['text'][:110]}{flag}"
        )
    print(f"写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
