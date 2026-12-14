"""刷新已有的解析缓存：补入结构化 References，不改 chunk 切分。

D4 的 ``*.chunks.json`` 只有 chunks/outline/tables/ocr_pages；D5 新增
``references`` 字段（序号、标签、页码、年份、arXiv id、URL、原文）。
本脚本只从 PDF 重新解析参考文献并写回缓存，不重做 chunk、不重做中文翻译。

用法：
    python scripts/build_paper_structure.py
    python scripts/build_paper_structure.py --only rag --report data/papers/references_stats.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.rag.references import extract_references_from_pdf  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--papers", default=str(ROOT / "data" / "papers"))
    parser.add_argument("--only", default="", help="只处理 name 含该子串的论文")
    parser.add_argument("--report", default="", help="可选：输出统计 JSON")
    args = parser.parse_args()

    root = Path(args.papers)
    pdfs = sorted(root.glob("*.pdf"))
    if args.only:
        pdfs = [p for p in pdfs if args.only.lower() in p.stem.lower()]
    report = []
    total_entries = 0
    for pdf in pdfs:
        name = pdf.stem
        cache = root / f"{name}.chunks.json"
        entries = extract_references_from_pdf(pdf)
        if cache.exists():
            payload = json.loads(cache.read_text(encoding="utf-8"))
            payload["references"] = entries
            cache.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            chunks = len(payload.get("chunks") or [])
            outline = len(payload.get("outline") or [])
        else:
            chunks = None
            outline = None
        total_entries += len(entries)
        report.append(
            {
                "name": name,
                "references": len(entries),
                "with_arxiv": sum(1 for row in entries if row.get("arxiv_id")),
                "chunks": chunks,
                "outline": outline,
            }
        )
        print(
            f"[{name}] references={len(entries)} "
            f"arxiv={sum(1 for row in entries if row.get('arxiv_id'))} "
            f"chunks={chunks} outline={outline}"
        )
    print(f"共 {len(pdfs)} 篇，References 条目 {total_entries} 条")
    if args.report:
        target = Path(args.report)
        target.write_text(
            json.dumps(
                {"total_papers": len(pdfs), "total_references": total_entries, "papers": report},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"统计写入 {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
