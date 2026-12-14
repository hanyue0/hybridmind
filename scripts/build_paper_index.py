"""建库脚本：解析 PDF + 生成逐块中文译文（离线双语索引）。

为什么译文要落盘而不是运行时翻译：
- 中文问句和英文段落做 BM25 的必要前提是「两侧有共同词」；
- 若每个问题都先调一次云端翻译，等于所有请求都上云，路由就失去意义；
- 建库期一次性翻译，运行期零额外调用，成本只在建库时发生一次。

国赛语料扩到 20 篇后，串行翻译会拖到一小时以上；脚本默认并发 4 个批次
（同一篇内按固定 BATCH 切分，结果按顺序落盘），断点续跑与串行版本一致。

用法：
    python scripts/build_paper_index.py                # 增量：已译过的块不重复翻
    python scripts/build_paper_index.py --force        # 全部重译
    python scripts/build_paper_index.py --limit 12     # 只翻前 12 块（试跑）
    python scripts/build_paper_index.py --workers 4    # 并发批次数
    python scripts/build_paper_index.py --only bert    # 只处理 name 含 bert 的论文
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import settings  # noqa: E402
from app.providers import OpenAICompatProvider  # noqa: E402
from app.rag.parser import parse_pdf  # noqa: E402
from app.rag.references import extract_references_from_pdf  # noqa: E402

BATCH = 5
_LINE = re.compile(r"^\s*(S\d+)\s*\|{3}\s*(.+?)\s*$")

PROMPT = (
    "把下面这些英文学术片段逐条翻译成简洁中文，用于中文检索匹配。要求：\n"
    "1. 数字、百分比、模型名、指标名（如 F1、EM、BM25、RAG）原样保留；\n"
    "2. 公式与符号不要改写；\n"
    "3. 严格逐条输出，格式为 `S编号|||译文`，每条一行，不要输出其它任何内容。"
)


def translate_batch(provider: OpenAICompatProvider, chunks: list[dict]):
    """返回 (id→译文, Generation)。"""
    body = "\n".join(f"[{c['id']}] {c['text']}" for c in chunks)
    messages = [
        {"role": "system", "content": PROMPT},
        {"role": "user", "content": body},
    ]
    gen = provider.generate(messages, max_tokens=len(chunks) * 260 + 80, temperature=0.0)
    out: dict = {}
    for line in gen.text.splitlines():
        m = _LINE.match(line)
        if m:
            out[m.group(1)] = m.group(2).strip()
    return out, gen


def translate_with_retry(provider: OpenAICompatProvider, chunks: list[dict]):
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            return translate_batch(provider, chunks)
        except Exception as exc:  # 网络抖动重试；并发线程之间互不影响
            last_error = exc
            time.sleep(2 * (attempt + 1))
    raise last_error or RuntimeError("翻译失败")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--papers", default=str(ROOT / "data" / "papers"))
    parser.add_argument("--force", action="store_true", help="重解析 PDF 并全部重译")
    parser.add_argument("--limit", type=int, default=0, help="只处理前 N 块（调试用）")
    parser.add_argument("--skip-zh", action="store_true", help="只建分块，不翻译")
    parser.add_argument("--workers", type=int, default=4, help="并发批次数（默认 4）")
    parser.add_argument("--only", default="", help="只处理 name 含该子串的论文")
    parser.add_argument("--tables", action="store_true", help="解析时同时抽取表格（较慢）")
    parser.add_argument("--no-ocr", action="store_true", help="关闭扫描页 OCR")
    args = parser.parse_args()

    root = Path(args.papers)
    provider = OpenAICompatProvider(
        settings.cloud_base_url,
        settings.cloud_api_key,
        settings.cloud_model,
        settings.price_of(settings.cloud_model),
        timeout_s=120,
    )

    total_cost = 0.0
    pdfs = sorted(root.glob("*.pdf"))
    if args.only:
        pdfs = [p for p in pdfs if args.only.lower() in p.stem.lower()]
    for pdf in pdfs:
        name = pdf.stem
        cache = root / f"{name}.chunks.json"
        if cache.exists() and not args.force:
            paper = json.loads(cache.read_text(encoding="utf-8"))
            if "references" not in paper:
                paper["references"] = extract_references_from_pdf(pdf)
                cache.write_text(json.dumps(paper, ensure_ascii=False), encoding="utf-8")
            print(f"[{name}] 复用解析缓存：{len(paper['chunks'])} 块 / {paper['n_pages']} 页")
        else:
            p = parse_pdf(pdf, name=name, with_ocr=not args.no_ocr, with_tables=args.tables)
            paper = p.to_dict()
            cache.write_text(json.dumps(paper, ensure_ascii=False), encoding="utf-8")
            print(f"[{name}] 解析完成：{len(paper['chunks'])} 块 / {paper['n_pages']} 页")

        if args.skip_zh:
            continue

        zh_path = root / f"{name}.zh.json"
        zh = {} if args.force else (
            json.loads(zh_path.read_text(encoding="utf-8")) if zh_path.exists() else {}
        )
        todo = [c for c in paper["chunks"] if not zh.get(c["id"])]
        if args.limit:
            todo = todo[: args.limit]
        if not todo:
            print(f"[{name}] 译文已齐全（{len(zh)} 块）")
            continue

        print(f"[{name}] 待翻译 {len(todo)} 块 …")
        batches = [todo[i : i + BATCH] for i in range(0, len(todo), BATCH)]
        workers = max(1, min(args.workers, len(batches)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(translate_with_retry, provider, batch) for batch in batches]
            done_chunks = 0
            for batch, future in zip(batches, futures):
                try:
                    got, gen = future.result()
                    total_cost += gen.cost_cny
                except Exception as exc:  # 单个批次失败不中断整篇
                    got = {}
                    print(f"    批次失败（{exc}），该批 {len(batch)} 块留待下次重试")
                for c in batch:
                    if got.get(c["id"]):
                        zh[c["id"]] = got[c["id"]]
                    else:
                        zh.pop(c["id"], None)
                missing = [c["id"] for c in batch if not zh.get(c["id"])]
                if missing:
                    print(f"    警告：{missing} 未取到译文")
                zh_path.write_text(json.dumps(zh, ensure_ascii=False, indent=1), encoding="utf-8")
                done_chunks += len(batch)
                print(f"    {done_chunks}/{len(todo)} 块，累计 ¥{total_cost:.3f}")

        empty = sum(1 for k, v in zh.items() if not v)
        print(f"[{name}] 译文完成：{len(zh)} 块，空译文 {empty} 块")

    print(f"\n总花费 ≈ ¥{total_cost:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
