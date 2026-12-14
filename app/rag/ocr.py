"""扫描件 OCR：RapidOCR（ONNX Runtime，CPU）逐页识别。

只返回文字的轴对齐 bbox；字体/粗体信息不可得，所以 parser 对 OCR 行
统一给 10pt 正文样式，标题只靠编号规则识别。模型懒加载，未装 OCR 依赖
时不会影响普通矢量 PDF 的解析。
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import List

import pymupdf

_MODEL = None


def ocr_available() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401
        return True
    except Exception:
        return False


def _engine():
    global _MODEL
    if _MODEL is None:
        from rapidocr_onnxruntime import RapidOCR
        _MODEL = RapidOCR()
    return _MODEL


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def ocr_page_lines(page: "pymupdf.Page", dpi: int = 150, min_score: float = 0.5) -> List[dict]:
    """返回 [{"text","bbox","score"}]，bbox 已换算到 PDF point 坐标。"""
    if not ocr_available():
        return []
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csRGB)
    image = pix.tobytes("png")
    try:
        result, _elapse = _engine()(image)
    except Exception:
        return []
    scale = 72.0 / float(dpi)
    lines: List[dict] = []
    for item in result or []:
        if not item or len(item) < 3:
            continue
        box, text, score = item[0], _clean(item[1]), float(item[2])
        if not text or score < min_score:
            continue
        xs = [float(point[0]) for point in box]
        ys = [float(point[1]) for point in box]
        lines.append(
            {
                "text": text,
                "bbox": [
                    round(min(xs) * scale, 2),
                    round(min(ys) * scale, 2),
                    round(max(xs) * scale, 2),
                    round(max(ys) * scale, 2),
                ],
                "score": round(score, 4),
            }
        )
    lines.sort(key=lambda row: (row["bbox"][1], row["bbox"][0]))
    return lines
