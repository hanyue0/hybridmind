"""References 结构化解析：把论文末尾的参考文献切成逐条记录。

设计目标是「可复算、可解释、不依赖外部模型」：

1. 先定位最后一个 ``References`` / ``Bibliography`` 标题，取到下一个章节标题之前；
2. 有 ``[n]`` 编号时按编号切；没有编号时用 PDF 的悬挂缩进切
   （首行左对齐、续行缩进，这是 arXiv 论文最常见的参考文献排版）；
3. 每条记录至少保留原文、起始页、年份、arXiv id 与 URL。

PDF 文本抽取会把同一行的左右片段拆成多个 line，也会在双栏参考文献中把
左右栏混在同一个 block 列表里。这里先按 block 合并同一视觉行，再判断是否
双栏，最后按栏排序。标题/作者不做激进抽取，避免把「作者姓名里的句点」误判
成标题边界。

该模块只读文本行，不改变 chunk 切分。调用方可以把结果存进 Paper.references，
后续的引用图、章节树接口与 Agent 工具都复用同一份结构化数据。
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import pymupdf

_REF_HEADING = re.compile(r"(?im)^\s*(?:\d+(?:\.\d+)*\s+)?(references|bibliography)\s*$")
_SECTION_NUMBER = re.compile(r"^(\d{1,2}(?:\.\d{1,2}){0,2})\s+[A-Z\u4e00-\u9fff]")
_NUMBERED = re.compile(r"^\s*\[(\d+)\]\s*")
_LABEL = re.compile(r"^\s*\[([A-Za-z0-9][A-Za-z0-9+.\-]{0,30})\]\s+")
_YEAR = re.compile(r"\b(?:19|20)\d{2}[a-z]?\b")
_ARXIV = re.compile(
    r"(?:arxiv(?:\s+preprint)?[:\s]*|abs/|arxiv\.org/abs/)\s*(\d{4}\.\d{4,5})(?:v\d+)?",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://[^\s<>\"']+")
_PAGE_NOISE = re.compile(r"^(?:page\s*)?\d{1,3}$", re.IGNORECASE)
_WS = re.compile(r"\s+")

_LIGATURES = {
    "\ufb00": "ff",
    "\ufb01": "fi",
    "\ufb02": "fl",
    "\ufb03": "ffi",
    "\ufb04": "ffl",
    "\u00ad": "",
    "\u200b": "",
}


def _normalize(text: str) -> str:
    for src, dst in _LIGATURES.items():
        text = text.replace(src, dst)
    return _WS.sub(" ", unicodedata.normalize("NFKC", text or "")).strip()


def _get(line, key: str, default=None):
    if isinstance(line, dict):
        return line.get(key, default)
    return getattr(line, key, default)


def lines_from_pdf(path: str | Path) -> List[dict]:
    """抽出 PDF 文本行（含页码、bbox、字号、block），供 References 解析使用。

    与 ``parser._collect_lines`` 保持同样的字体信息，但这里不依赖解析器内部类型，
    让脚本可以在不重新切 chunk 的情况下刷新参考文献结构。
    """
    doc = pymupdf.open(str(path))
    rows: List[dict] = []
    try:
        for pno in range(doc.page_count):
            page = doc[pno]
            page_width = float(page.rect.width)
            for block_index, block in enumerate(page.get_text("dict").get("blocks", [])):
                if block.get("type") != 0:
                    continue
                for line in block.get("lines", []):
                    spans = line.get("spans", [])
                    if not spans:
                        continue
                    text = _normalize("".join(str(s.get("text", "")) for s in spans))
                    if not text:
                        continue
                    size = max((float(s.get("size", 0.0)) for s in spans), default=0.0)
                    rows.append(
                        {
                            "page": pno + 1,
                            "text": text,
                            "bbox": tuple(round(float(v), 2) for v in line.get("bbox", (0, 0, 0, 0))),
                            "size": size,
                            "block": block_index,
                            "page_width": page_width,
                        }
                    )
    finally:
        doc.close()
    return rows


def _body_size(lines: Sequence[object]) -> float:
    sizes: Counter = Counter()
    for line in lines:
        text = str(_get(line, "text", "") or "")
        size = float(_get(line, "size", 0.0) or 0.0)
        if size:
            sizes[round(size, 1)] += max(1, len(text))
    return sizes.most_common(1)[0][0] if sizes else 10.0


def _repeated_texts(lines: Sequence[object], n_pages: int) -> set:
    counter: Counter = Counter()
    for line in lines:
        text = str(_get(line, "text", "") or "")
        if 0 < len(text) <= 90:
            counter[text] += 1
    threshold = max(3, int(n_pages * 0.5))
    return {text for text, count in counter.items() if count >= threshold}


def _is_noise(text: str) -> bool:
    if not text or len(text) < 2:
        return True
    if _PAGE_NOISE.match(text.strip()):
        return True
    return not any(ch.isalnum() for ch in text)


def _is_heading(text: str, size: float, body: float) -> bool:
    text = (text or "").strip()
    if len(text) > 90 or len(text) < 3:
        return False
    if text.endswith((".", "。", "，", ",", ";", "；")):
        return False
    # 参考文献正文行与正文字号一致；章节标题通常只高出不到 1pt，
    # 所以阈值取 0.8 而不是 parser 用的 1.0（lost_in_middle 的附录标题就是 11.96 vs 11.0）。
    if size >= body + 0.8 and not text[0].islower():
        return True
    if _SECTION_NUMBER.match(text) and size >= body - 0.2:
        return True
    return False


def _is_reference_heading(text: str) -> bool:
    return bool(_REF_HEADING.match((text or "").strip()))


def _bbox(line) -> tuple:
    bbox = _get(line, "bbox", (0, 0, 0, 0))
    return tuple(float(v) for v in bbox)


def _union(bboxes: Sequence[tuple]) -> tuple:
    if not bboxes:
        return (0.0, 0.0, 0.0, 0.0)
    return (
        round(min(b[0] for b in bboxes), 2),
        round(min(b[1] for b in bboxes), 2),
        round(max(b[2] for b in bboxes), 2),
        round(max(b[3] for b in bboxes), 2),
    )


def _merge_visual_rows(lines: Sequence[dict]) -> List[dict]:
    """把同一视觉行的多个 PDF line 片段合并成一个行对象。"""
    rows = sorted(lines, key=lambda item: (round(_bbox(item)[1], 1), _bbox(item)[0], int(_get(item, "block", 0) or 0)))
    merged: List[dict] = []
    group: List[dict] = []
    group_y = 0.0

    def flush() -> None:
        nonlocal group
        if not group:
            return
        ordered = sorted(group, key=lambda item: _bbox(item)[0])
        text = " ".join(str(_get(item, "text", "") or "").strip() for item in ordered if str(_get(item, "text", "") or "").strip())
        if text:
            merged.append(
                {
                    "page": int(_get(ordered[0], "page", 0) or 0),
                    "text": text,
                    "bbox": _union([_bbox(item) for item in ordered]),
                    "size": max(float(_get(item, "size", 0.0) or 0.0) for item in ordered),
                    "block": int(_get(ordered[0], "block", 0) or 0),
                    "page_width": float(_get(ordered[0], "page_width", 0.0) or 0.0),
                }
            )
        group = []

    for line in rows:
        y0 = _bbox(line)[1]
        if not group or abs(y0 - group_y) <= 2.0:
            group.append(line)
            group_y = y0 if not group[:-1] else group_y
        else:
            flush()
            group = [line]
            group_y = y0
    flush()
    return merged


def _reading_order(lines: Sequence[dict]) -> List[Tuple[str, dict]]:
    """按「左栏从上到下，再右栏从上到下」排列参考文献行。

    pymupdf 的 block 顺序在大多数论文里已经是栏序，但不同版本并不总保证；
    这里先按 block 合并同视觉行的片段，再根据 x0 判断双栏并显式排序。
    """
    by_page: Dict[int, List[dict]] = {}
    for line in lines:
        by_page.setdefault(int(_get(line, "page", 0) or 0), []).append(line)
    ordered: List[Tuple[str, dict]] = []
    for page in sorted(by_page):
        page_rows = by_page[page]
        widths = [float(_get(item, "page_width", 0.0) or 0.0) for item in page_rows]
        widths += [_bbox(item)[2] for item in page_rows]
        page_width = max(widths) if widths else 0.0
        split = page_width * 0.45 if page_width else 0.0
        # 先按 block 合并同一视觉行：PDF 常把一行里的词/URL 拆成多个 line。
        by_block: Dict[int, List[dict]] = {}
        for item in page_rows:
            by_block.setdefault(int(_get(item, "block", 0) or 0), []).append(item)
        merged: List[dict] = []
        for block in by_block.values():
            merged.extend(_merge_visual_rows(block))
        merged.sort(key=lambda item: (_bbox(item)[1], _bbox(item)[0]))
        left = [item for item in merged if not split or _bbox(item)[0] <= split]
        right = [item for item in merged if split and _bbox(item)[0] > split]
        two_columns = bool(left and right and len(right) >= max(4, int(0.25 * len(merged))))
        if two_columns:
            left = _merge_visual_rows(left)
            right = _merge_visual_rows(right)
            left.sort(key=lambda item: _bbox(item)[1])
            right.sort(key=lambda item: _bbox(item)[1])
            ordered.extend(("left", item) for item in left)
            ordered.extend(("right", item) for item in right)
        else:
            merged = _merge_visual_rows(merged)
            merged.sort(key=lambda item: _bbox(item)[1])
            ordered.extend(("left", item) for item in merged)
    return ordered


def _locate_reference_region(lines: Sequence[dict], n_pages: int) -> List[dict]:
    """返回最后一个 References 标题之后、下一个章节标题之前的行。"""
    repeated = _repeated_texts(lines, n_pages)
    body = _body_size(lines)
    cleaned = [
        line for line in lines
        if not _is_noise(str(_get(line, "text", "") or ""))
        and str(_get(line, "text", "") or "") not in repeated
    ]
    heading_index = -1
    for index, line in enumerate(cleaned):
        if _is_reference_heading(str(_get(line, "text", "") or "")):
            heading_index = index
    if heading_index < 0:
        return []
    # 用参考文献开头几十行的字号作为局部正文基线：有些论文（如 ReAct）的
    # 主文字号统计会被图表/脚注污染，用全局众数会误把参考文献续行当标题。
    tail = cleaned[heading_index + 1:]
    local_body = _body_size(tail[:40]) if tail else body
    region: List[dict] = []
    for line in tail:
        text = str(_get(line, "text", "") or "").strip()
        if _is_heading(text, float(_get(line, "size", 0.0) or 0.0), local_body):
            # 参考文献条目的首行一般不会比正文字号大；遇到更大的字号视为新章节。
            break
        region.append(line)
    return region


def _join(lines: Sequence[dict]) -> str:
    """把一条文献的若干行拼成正文；处理行尾连字符与 URL 断行。"""
    pieces: List[str] = []
    for line in lines:
        text = str(_get(line, "text", "") or "").strip()
        if not text:
            continue
        if pieces and pieces[-1].endswith("-") and text[:1].islower():
            # 英文行尾连字符：去掉连字符并直接拼接，避免把 language 切成 lan guage。
            pieces[-1] = pieces[-1][:-1] + text
        else:
            pieces.append(text)
    text = " ".join(pieces)
    text = re.sub(r"\b(https?)\s*:\s*//", r"\1://", text, flags=re.IGNORECASE)
    text = re.sub(r"\b(arxiv\.org/abs/)\s+", r"\1", text, flags=re.IGNORECASE)
    return _WS.sub(" ", text).strip()


def _entry_fields(text: str) -> dict:
    # 年份必须在去掉 arXiv 号/URL 之后取：``abs/1910.10683`` 的后四位会被
    # ``\b(19|20)\d{2}\b`` 误当成 1910 年（D5 的实际 bug），导致引用上下文与
    # 时间线全部错位。先掩掉标识符，再取最后一个独立年份。
    year_text = _ARXIV.sub(" ", text or "")
    year_text = _URL.sub(" ", year_text)
    years = [int(m.group(0)[:4]) for m in _YEAR.finditer(year_text)]
    year = years[-1] if years else None
    arxiv = _ARXIV.search(text)
    urls = _URL.findall(text)
    url = ""
    if urls:
        url = urls[0].rstrip(".,;:)]}\u3002")
        url = re.sub(r"(arxiv\.org/abs/)\s+", r"\1", url, flags=re.IGNORECASE)
    return {
        "year": year,
        "arxiv_id": arxiv.group(1) if arxiv else "",
        "url": url,
    }


def _numbered_entries(region: Sequence[dict]) -> List[dict]:
    entries: List[dict] = []
    bucket: List[dict] = []
    bucket_label: Optional[str] = None

    def flush() -> None:
        nonlocal bucket, bucket_label
        if not bucket:
            return
        text = _join(bucket)
        if text:
            entries.append(
                {
                    "index": len(entries) + 1,
                    "label": bucket_label or "",
                    "page": int(_get(bucket[0], "page", 0) or 0),
                    "bbox": list(_union([_bbox(item) for item in bucket])),
                    "raw": text,
                    **_entry_fields(text),
                }
            )
        bucket = []
        bucket_label = None

    for line in region:
        text = str(_get(line, "text", "") or "")
        match = _LABEL.match(text)
        if match:
            flush()
            bucket_label = match.group(1)
        elif bucket_label is None and not bucket:
            # 忽略编号之前的残行（通常是上一节或被页眉污染的内容）
            continue
        bucket.append(line)
    flush()
    return entries


def _unnumbered_entries(region: Sequence[dict]) -> List[dict]:
    """按悬挂缩进切分无编号参考文献。

    先按栏排序，取各栏全局最左 x0 作为该栏的「首行缩进基线」；
    行 x0 落在基线附近即视为新条目，续行通常再缩进约 10pt。
    """
    lines = _reading_order(region)
    margins: Dict[str, float] = {}
    for group, line in lines:
        margins[group] = min(margins.get(group, _bbox(line)[0]), _bbox(line)[0])

    entries: List[dict] = []
    bucket: List[dict] = []
    last_group = ""

    def flush() -> None:
        nonlocal bucket
        if not bucket:
            return
        text = _join(bucket)
        if text:
            entries.append(
                {
                    "index": len(entries) + 1,
                    "label": "",
                    "page": int(_get(bucket[0], "page", 0) or 0),
                    "bbox": list(_union([_bbox(item) for item in bucket])),
                    "raw": text,
                    **_entry_fields(text),
                }
            )
        bucket = []

    for group, line in lines:
        x0 = _bbox(line)[0]
        baseline = margins.get(group, x0)
        is_start = not bucket or group != last_group or x0 <= baseline + 3.0
        if is_start:
            flush()
        bucket.append(line)
        last_group = group
    flush()
    return entries


def parse_reference_entries(
    lines: Sequence[object],
    page_count: Optional[int] = None,
) -> List[dict]:
    """从行序列解析参考文献，返回可 JSON 序列化的字典列表。"""
    rows = [
        {
            "page": int(_get(line, "page", 0) or 0),
            "text": str(_get(line, "text", "") or ""),
            "bbox": _bbox(line),
            "size": float(_get(line, "size", 0.0) or 0.0),
            "block": int(_get(line, "block", 0) or 0),
            "page_width": float(_get(line, "page_width", 0.0) or 0.0),
        }
        for line in lines
    ]
    if not rows:
        return []
    n_pages = page_count or max(int(row["page"]) for row in rows)
    region = _locate_reference_region(rows, n_pages)
    if not region:
        return []
    labels = sum(1 for row in region if _LABEL.match(row["text"]))
    entries: List[dict] = []
    if labels >= 2:
        entries = _numbered_entries(region)
        # 只有零星的 [标签] 而正文很长时，按无编号悬挂缩进仍然更可靠。
        if len(entries) < 3 and len(region) > 30:
            entries = []
    if not entries:
        entries = _unnumbered_entries(region)
    return entries


def extract_references_from_pdf(path: str | Path) -> List[dict]:
    lines = lines_from_pdf(path)
    doc = pymupdf.open(str(path))
    try:
        page_count = doc.page_count
    finally:
        doc.close()
    return parse_reference_entries(lines, page_count=page_count)


def references_to_text(entries: Iterable[dict]) -> str:
    """把条目按编号拼回文本，给引用边抽取与 Agent 证据复用。"""
    return "\n".join(str(entry.get("raw") or "") for entry in entries)
