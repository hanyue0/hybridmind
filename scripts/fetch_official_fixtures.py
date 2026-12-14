"""准备官方测试集的「可复现替代件」（不是组委会原文件）。

2026-12-14 与报名群/官网核对后，官方 `pdf/` 目录仍不可得：
- `1706.03762v1.pdf` / `v7.pdf` 已由 `fetch_papers.py` 从 arXiv 下载；
- `1706.03762v1_img.pdf` 未找到公开原文件 → 用 v1 逐页栅格化成图像型 PDF；
- `UnderstandingDeepLearning_02_09_26_C.pdf` 未找到原文件 → 下载作者开源仓库的
  2024-02-15 版（同一本书的早期可公开版本）作为 500+ 页长文档替代。

所有文件只落本地 `data/official_fixtures/`，不进 git；不上传公开仓库。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx
import pymupdf

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "official_fixtures"
SOURCE_V1 = ROOT / "data" / "papers" / "attention_1706.03762v1.pdf"
BOOK_URL = (
    "https://raw.githubusercontent.com/Thanmay47/Deep-Learning-textbook/main/"
    "UnderstandingDeepLearning_02_15_24_C.pdf"
)
BOOK_NAME = "UnderstandingDeepLearning_02_15_24_C.pdf"
SCAN_NAME = "1706.03762v1_img_surrogate.pdf"
MIN_PDF_BYTES = 100_000


def _valid_pdf(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < MIN_PDF_BYTES:
        return False
    try:
        with path.open("rb") as handle:
            return handle.read(5) == b"%PDF-"
    except OSError:
        return False


def make_scanned(src: Path, dest: Path, dpi: int = 150) -> int:
    """把矢量 PDF 的每一页渲染成 JPEG 再嵌回 PDF，去掉文本层。"""
    if not src.exists():
        raise FileNotFoundError(f"缺少源文件：{src}（先运行 fetch_papers.py）")
    source = pymupdf.open(str(src))
    out = pymupdf.open()
    try:
        for page in source:
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
            image = pix.tobytes("jpeg", jpg_quality=85)
            new_page = out.new_page(width=page.rect.width, height=page.rect.height)
            new_page.insert_image(new_page.rect, stream=image)
        toc = source.get_toc(simple=True)
        if toc:
            out.set_toc(toc)
        out.save(str(dest), garbage=4, deflate=True)
        return len(source)
    finally:
        source.close()
        out.close()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--skip-book", action="store_true")
    parser.add_argument("--skip-scan", action="store_true")
    parser.add_argument("--dpi", type=int, default=150)
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    ok = True
    if not args.skip_book:
        target = OUT / BOOK_NAME
        if _valid_pdf(target) and not args.force:
            print(f"[skip] {BOOK_NAME} 已存在")
        else:
            try:
                print(f"[get ] {BOOK_URL}")
                resp = httpx.get(BOOK_URL, follow_redirects=True, timeout=180)
                resp.raise_for_status()
                if not resp.content.startswith(b"%PDF-"):
                    raise ValueError("返回内容不是 PDF")
                target.write_bytes(resp.content)
                print(f"[ok  ] {BOOK_NAME}（{len(resp.content) // 1024 // 1024} MB）")
            except Exception as exc:
                print(f"[fail] 长书替代件下载失败：{exc}", file=sys.stderr)
                ok = False

    if not args.skip_scan:
        target = OUT / SCAN_NAME
        if _valid_pdf(target) and not args.force:
            print(f"[skip] {SCAN_NAME} 已存在")
        else:
            try:
                pages = make_scanned(SOURCE_V1, target, dpi=args.dpi)
                print(f"[ok  ] {SCAN_NAME}（{pages} 页，图像型 PDF）")
            except Exception as exc:
                print(f"[fail] 扫描件替代生成失败：{exc}", file=sys.stderr)
                ok = False

    print(f"\n替代件目录：{OUT}")
    print("注意：这是可复现的近似测试件，不是组委会原文件；官方文件到手后直接放入本目录即可。")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
