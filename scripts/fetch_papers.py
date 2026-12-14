"""下载国赛演示语料（20 份 arXiv PDF，清单见 data/papers/corpus.json）。

为什么不把 PDF 直接放进仓库：
论文按 arXiv 的 **non-exclusive license** 分发（作者只授权 arXiv 分发，
并未授权第三方再分发）。仓库是公开的，直接提交 PDF 会越过许可边界。
所以这里只提交「论文清单 + 下载脚本」，任何人一条命令就能把语料还原，
构建镜像时也在构建期下载，不进入 git 历史。

清单里同时保留 1706.03762 的 v1 与 v7：
- 官方测试集用它验证「基于内容的语义去重」和版本差异对比；
- 两版同题，后续引用图构建时需要按 base_arxiv 合并为同一篇工作。

用法：
    python scripts/fetch_papers.py                 # 增量下载 20 份
    python scripts/fetch_papers.py --force         # 重新下载
    python scripts/fetch_papers.py --only bert     # 只下载名字含 bert 的
    python scripts/fetch_papers.py --list          # 只打印清单
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "papers"
MANIFEST = OUT / "corpus.json"
USER_AGENT = "HybridMind/0.2 (academic demo; contact: hanyue0@github)"


def load_manifest(path: Path = MANIFEST) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    papers = data.get("papers", data if isinstance(data, list) else [])
    if not isinstance(papers, list) or not papers:
        raise ValueError(f"{path} 中没有 papers 列表")
    seen: set[str] = set()
    for meta in papers:
        for key in ("name", "arxiv", "title"):
            if not meta.get(key):
                raise ValueError(f"清单条目缺少 {key}: {meta}")
        if meta["name"] in seen:
            raise ValueError(f"清单中 name 重复：{meta['name']}")
        if "/" in meta["name"] or "\\" in meta["name"] or ".." in meta["name"]:
            raise ValueError(f"非法 name：{meta['name']}")
        seen.add(meta["name"])
    return papers


def _looks_like_pdf(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 100_000:
        return False
    try:
        with path.open("rb") as handle:
            return handle.read(5) == b"%PDF-"
    except OSError:
        return False


def download(meta: dict, out_dir: Path, client: httpx.Client, force: bool = False) -> bool:
    target = out_dir / f"{meta['name']}.pdf"
    if not force and _looks_like_pdf(target):
        print(f"[skip] {meta['name']} 已存在（{target.stat().st_size // 1024} KB）")
        return True

    url = f"https://arxiv.org/pdf/{meta['arxiv']}"
    errors: list[str] = []
    for attempt in range(3):
        try:
            resp = client.get(url)
            resp.raise_for_status()
            if not resp.content.startswith(b"%PDF-"):
                raise ValueError("返回内容不是 PDF（可能是 arXiv 限流页）")
            target.write_bytes(resp.content)
            print(f"[ok]   {meta['name']} ← {url}（{len(resp.content) // 1024} KB）")
            return True
        except Exception as exc:  # 网络抖动时退避重试，不中断整个批量任务
            errors.append(f"{type(exc).__name__}: {exc}")
            time.sleep(2 * (attempt + 1))
    print(f"[fail] {meta['name']}：{errors[-1] if errors else '未知错误'}", file=sys.stderr)
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="重新下载已存在的 PDF")
    parser.add_argument("--only", default="", help="只处理 name 含该子串的条目")
    parser.add_argument("--list", action="store_true", help="只打印清单，不下载")
    parser.add_argument("--delay", type=float, default=1.0, help="每次请求之间的间隔秒数")
    args = parser.parse_args()

    try:
        papers = load_manifest()
    except Exception as exc:
        print(f"[fatal] 读取清单失败：{exc}", file=sys.stderr)
        return 1
    if args.only:
        papers = [p for p in papers if args.only.lower() in p["name"].lower()]
    if args.list:
        for p in papers:
            print(f"{p['name']:<32} {p['arxiv']:<14} {p['title']}")
        print(f"\n共 {len(papers)} 条")
        return 0
    if not papers:
        print("[fatal] 没有匹配的论文", file=sys.stderr)
        return 1

    OUT.mkdir(parents=True, exist_ok=True)
    ok = 0
    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(follow_redirects=True, timeout=120, headers=headers) as client:
        for i, meta in enumerate(papers):
            if download(meta, OUT, client, force=args.force):
                ok += 1
            if i + 1 < len(papers) and args.delay > 0:
                time.sleep(args.delay)
    print(f"\n{ok}/{len(papers)} 份就绪，目录 {OUT}")
    if ok != len(papers):
        print("提示：arXiv 可能限流，稍后重跑同一命令即可跳过已有文件。", file=sys.stderr)
    return 0 if ok == len(papers) else 1


if __name__ == "__main__":
    raise SystemExit(main())
