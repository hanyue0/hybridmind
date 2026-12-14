"""核对 20 篇语料的下载、解析与中文索引状态。

用法：
    python scripts/audit_corpus.py                # 缺 PDF/解析缓存则返回 1
    python scripts/audit_corpus.py --require-zh   # 中文索引必须 100% 覆盖
    python scripts/audit_corpus.py --json         # 给 CI/文档生成 JSON

注意：这个脚本只读本地缓存，不调用云端，不会产生费用。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.corpus import load_manifest  # noqa: E402

PAPER_DIR = ROOT / "data" / "papers"


def collect() -> dict:
    papers = []
    missing_pdf: list[str] = []
    missing_chunks: list[str] = []
    for meta in load_manifest():
        name = meta["name"]
        pdf = PAPER_DIR / f"{name}.pdf"
        chunks_path = PAPER_DIR / f"{name}.chunks.json"
        zh_path = PAPER_DIR / f"{name}.zh.json"
        row = {
            "name": name,
            "title": meta["title"],
            "arxiv": meta.get("arxiv"),
            "version": meta.get("version"),
            "group": meta.get("group"),
            "pdf": pdf.exists(),
            "pdf_kb": round(pdf.stat().st_size / 1024) if pdf.exists() else 0,
            "chunks_cached": chunks_path.exists(),
            "pages": None,
            "chunks": None,
            "zh_chunks": 0,
            "zh_coverage": 0.0,
        }
        if not pdf.exists():
            missing_pdf.append(name)
        if chunks_path.exists():
            parsed = json.loads(chunks_path.read_text(encoding="utf-8"))
            row["pages"] = parsed.get("n_pages")
            row["chunks"] = len(parsed.get("chunks") or [])
            if zh_path.exists():
                zh = json.loads(zh_path.read_text(encoding="utf-8"))
                row["zh_chunks"] = len([v for v in zh.values() if v])
                row["zh_coverage"] = round(row["zh_chunks"] / max(1, row["chunks"]), 3)
        else:
            missing_chunks.append(name)
        papers.append(row)

    known = {meta["name"] for meta in load_manifest()}
    extras = sorted(p.stem for p in PAPER_DIR.glob("*.pdf") if p.stem not in known)
    return {
        "expected": len(papers),
        "present_pdfs": sum(1 for row in papers if row["pdf"]),
        "parsed": sum(1 for row in papers if row["chunks_cached"]),
        "zh_complete": sum(1 for row in papers if row["chunks"] and row["zh_coverage"] >= 1.0),
        "total_pages": sum(row["pages"] or 0 for row in papers),
        "total_chunks": sum(row["chunks"] or 0 for row in papers),
        "total_zh_chunks": sum(row["zh_chunks"] for row in papers),
        "missing_pdf": missing_pdf,
        "missing_chunks": missing_chunks,
        "extra_pdfs": extras,
        "papers": papers,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--require-zh", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    data = collect()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"{'name':<32} {'pdf':>4} {'pages':>6} {'chunks':>7} {'zh':>7} {'coverage':>8}")
        for row in data["papers"]:
            print(
                f"{row['name']:<32} {'yes' if row['pdf'] else 'NO':>4} "
                f"{str(row['pages'] or '-'):>6} {str(row['chunks'] or '-'):>7} "
                f"{row['zh_chunks']:>7} {row['zh_coverage']*100:>7.1f}%"
            )
        print(
            f"\nPDF {data['present_pdfs']}/{data['expected']} · 解析 {data['parsed']}/{data['expected']} · "
            f"{data['total_pages']} 页 · {data['total_chunks']} 块 · 中文索引 {data['total_zh_chunks']} 块"
        )
        if data["missing_pdf"]:
            print("缺 PDF：" + ", ".join(data["missing_pdf"]), file=sys.stderr)
        if data["missing_chunks"]:
            print("缺解析缓存：" + ", ".join(data["missing_chunks"]), file=sys.stderr)
        if data["extra_pdfs"]:
            print("清单外语料：" + ", ".join(data["extra_pdfs"]))

    failed = bool(data["missing_pdf"] or data["missing_chunks"])
    if args.require_zh:
        failed = failed or data["zh_complete"] != data["expected"]
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
