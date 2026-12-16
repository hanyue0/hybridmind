"""准备官方测试集的测试件（扫面件为可复现替代件，非组委会原文件）。

2026-12-14 与报名群/官网核对后，组委会 `pdf/` 目录仍不可得。D12 (2026-12-16)
从作者 udlbook 官方 release v5.0.3 取得与官方命名一致的 541 页
`UnderstandingDeepLearning_02_09_26_C.pdf`（2026-02-09 版，24 MB）：
- `1706.03762v1.pdf` / `v7.pdf` 已由 `fetch_papers.py` 从 arXiv 下载（原版）；
- `1706.03762v1_img.pdf` 未找到公开原文件 → 用 v1 逐页栅格化成图像型 PDF
  `1706.03762v1_img_surrogate.pdf`（15 页，无文本层）；
- `UnderstandingDeepLearning_02_09_26_C.pdf` 从 udlbook release 直接下载，541 页；
  本地解析验证 2410 块 / 181 个大纲项 / 22 秒。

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
    "https://github.com/udlbook/udlbook/releases/download/v5.0.3/"
    "UnderstandingDeepLearning_02_09_26_C.pdf"
)
BOOK_NAME = "UnderstandingDeepLearning_02_09_26_C.pdf"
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

    print(f"\n测试件目录：{OUT}")
    print("注意：v1/v7 来自 arXiv 原版，541 页长书来自 udlbook 官方 release v5.0.3；")
    print("1706.03762v1_img_surrogate.pdf 仍是由 v1 栅格化的替代件（无官方 img 原文件）。")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
