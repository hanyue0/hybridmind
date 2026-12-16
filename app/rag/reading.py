"""D9 版式阅读数据：双语段落、标题树与正文引用 ↔ References 映射。

本模块只读解析缓存与离线中文索引，不改 chunk、不改检索与判分：

- ``build_reading_data`` 返回一页/全篇的双语阅读数据；
- ``find_citation_occurrences`` 在正文 chunk 中定位 ``[8]`` / ``[8, 26]`` /
  ``[DCLT18]`` 与作者-年份形式的引用标记，并保留字符偏移，前端可逐标记点击；
- 标题树优先用 PDF 书签；书签过少时回退到 chunk 的章节分段，避免空白侧栏。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from ..graph.citation_context import _compile_markers
from .formulas import extract_formulas, formula_stats

_REF_SECTION = re.compile(r"^(references?|bibliography|参考文献)$", re.IGNORECASE)
_BRACKET = re.compile(r"\[([^\[\]\n]{1,120})\]")
_NUMERIC_GROUP = re.compile(r"^\d+(?:\s*[,，;；–—\-]\s*\d+)*$")
_NUMERIC_PART = re.compile(r"^(\d+)\s*(?:[-–—]\s*(\d+))?$")
_LABEL_GROUP = re.compile(r"^[A-Za-z][A-Za-z0-9+.\-]{0,30}(?:\s*[,，;；]\s*[A-Za-z][A-Za-z0-9+.\-]{0,30})*$")
_LABEL_SPLIT = re.compile(r"[,，;；]")
_MAX_RANGE = 40
_MAX_AUTHOR_PATTERNS = 400


def _utf16_offset(text: str, index: int) -> int:
    """把 Python 码点下标换成浏览器 JS 字符串下标（UTF-16 code units）。"""
    return len((text or "")[:index].encode("utf-16-le")) // 2


def _is_reference_section(section: str) -> bool:
    return bool(_REF_SECTION.match((section or "").strip()))


def _index_maps(entries: Sequence[dict]) -> Tuple[Dict[int, dict], Dict[str, dict]]:
    by_number: Dict[int, dict] = {}
    by_label: Dict[str, dict] = {}
    for entry in entries:
        index = entry.get("index")
        label = str(entry.get("label") or "").strip()
        if isinstance(index, int):
            if label.isdigit():
                by_number[int(label)] = entry
            elif not label:
                by_number[index] = entry
        if label:
            by_label[label.lower()] = entry
    return by_number, by_label


def _expand_numeric(content: str) -> List[int]:
    numbers: List[int] = []
    for part in re.split(r"[,，;；]", content):
        part = part.strip()
        if not part:
            continue
        match = _NUMERIC_PART.match(part)
        if not match:
            return []
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if end < start or end - start > _MAX_RANGE:
            return []
        numbers.extend(range(start, end + 1))
    # 去掉重复数字，保持出现顺序
    seen = set()
    out = []
    for number in numbers:
        if number not in seen:
            seen.add(number)
            out.append(number)
    return out


def _numeric_refs(content: str, by_number: Dict[int, dict]) -> List[dict]:
    rows = []
    for number in _expand_numeric(content):
        entry = by_number.get(number)
        if entry is not None and entry not in rows:
            rows.append(entry)
    return rows


def _label_refs(content: str, by_label: Dict[str, dict]) -> List[dict]:
    rows = []
    for token in _LABEL_SPLIT.split(content):
        entry = by_label.get(token.strip().lower())
        if entry is not None and entry not in rows:
            rows.append(entry)
    return rows


def _bracket_occurrences(
    text: str,
    by_number: Dict[int, dict],
    by_label: Dict[str, dict],
) -> List[dict]:
    rows: List[dict] = []
    for match in _BRACKET.finditer(text or ""):
        content = match.group(1).strip()
        if not content:
            continue
        kind = ""
        refs: List[dict] = []
        if _NUMERIC_GROUP.match(content):
            kind = "numeric"
            refs = _numeric_refs(content, by_number)
        elif _LABEL_GROUP.match(content):
            kind = "label"
            refs = _label_refs(content, by_label)
        if not refs:
            continue
        rows.append(
            {
                "marker": match.group(0),
                "kind": kind,
                "start": match.start(),
                "end": match.end(),
                "refs": refs,
            }
        )
    return rows


def _author_year_occurrences(
    text: str,
    entries: Sequence[dict],
) -> List[dict]:
    """可选的作者-年份引用。只匹配参考文献条目的作者+年份，不拿年份裸匹配。"""
    found: Dict[Tuple[int, int], dict] = {}
    patterns_built = 0
    for entry in entries:
        if patterns_built >= _MAX_AUTHOR_PATTERNS:
            break
        patterns, _ = _compile_markers(entry, None)
        if not patterns:
            continue
        patterns_built += 1
        for kind, _display, regex in patterns:
            if kind != "author_year":
                continue
            for match in regex.finditer(text or ""):
                end = match.end()
                # D6 的作者-年份正则只保证匹配到年份；若原文是 ``(2021)``，
                # 把右括号也纳入可点击标记，避免 UI 里出现半截括号。
                marker = match.group(0)
                if marker.count("(") > marker.count(")") and text[end : end + 1] == ")":
                    end += 1
                    marker = text[match.start() : end]
                key = (match.start(), end)
                row = found.setdefault(
                    key,
                    {
                        "marker": marker,
                        "kind": "author_year",
                        "start": match.start(),
                        "end": end,
                        "refs": [],
                    },
                )
                if entry not in row["refs"]:
                    row["refs"].append(entry)
    return list(found.values())


def _merge_occurrences(text: str, bracket_rows: Sequence[dict], author_rows: Sequence[dict]) -> List[dict]:
    spans = [(row["start"], row["end"]) for row in bracket_rows]
    merged = list(bracket_rows)
    for row in author_rows:
        if any(not (row["end"] <= start or row["start"] >= end) for start, end in spans):
            continue
        merged.append(row)
    merged.sort(key=lambda row: (row["start"], row["end"]))
    for row in merged:
        row["start_utf16"] = _utf16_offset(text, row["start"])
        row["end_utf16"] = _utf16_offset(text, row["end"])
    return merged


def find_citation_occurrences(text: str, entries: Sequence[dict]) -> List[dict]:
    """在单个 chunk 正文中找引用标记；正文没有参考文献时返回空列表。"""
    if not text or not entries:
        return []
    by_number, by_label = _index_maps(entries)
    bracket_rows = _bracket_occurrences(text, by_number, by_label)
    author_rows = _author_year_occurrences(text, entries)
    rows = _merge_occurrences(text, bracket_rows, author_rows)
    out = []
    for row in rows:
        out.append(
            {
                "marker": row["marker"],
                "kind": row["kind"],
                "start": row["start_utf16"],
                "end": row["end_utf16"],
                "reference_indices": [int(entry.get("index")) for entry in row["refs"] if entry.get("index") is not None],
                "reference_labels": [str(entry.get("label") or "") for entry in row["refs"]],
            }
        )
    return out


def _fallback_outline(chunks: Sequence[Any]) -> List[dict]:
    rows = []
    seen = set()
    for chunk in chunks:
        section = str(getattr(chunk, "section", "") or "").strip()
        if not section or section in seen:
            continue
        seen.add(section)
        rows.append(
            {
                "level": 1,
                "title": section,
                "page": int(getattr(chunk, "page", 0) or 0),
                "source": "chunk_sections",
            }
        )
    if not rows:
        rows.append({"level": 1, "title": "全文", "page": 1, "source": "fallback"})
    return rows


def build_reading_data(
    paper: Any,
    zh_map: Optional[Dict[str, str]] = None,
    meta: Optional[dict] = None,
) -> dict:
    """构建 /paper 的双语阅读与引用跳转数据。"""
    zh_map = zh_map or {}
    entries = list(getattr(paper, "references", []) or [])
    chunks = list(getattr(paper, "chunks", []) or [])
    reference_links: Dict[int, List[dict]] = {int(entry.get("index")): [] for entry in entries if entry.get("index") is not None}

    chunk_rows = []
    total_occurrences = 0
    for chunk in chunks:
        text = str(getattr(chunk, "text", "") or "")
        section = str(getattr(chunk, "section", "") or "")
        citations: List[dict] = []
        if entries and not _is_reference_section(section):
            citations = find_citation_occurrences(text, entries)
            total_occurrences += len(citations)
            for occurrence in citations:
                for ref_index in occurrence.get("reference_indices") or []:
                    reference_links.setdefault(ref_index, []).append(
                        {
                            "chunk_id": str(getattr(chunk, "id", "") or ""),
                            "page": int(getattr(chunk, "page", 0) or 0),
                            "marker": occurrence["marker"],
                            "kind": occurrence["kind"],
                            "start": occurrence["start"],
                            "end": occurrence["end"],
                        }
                    )
        chunk_rows.append(
            {
                "id": str(getattr(chunk, "id", "") or ""),
                "page": int(getattr(chunk, "page", 0) or 0),
                "section": section,
                "text": text,
                "zh": str(zh_map.get(str(getattr(chunk, "id", "") or "")) or ""),
                "bbox": list(getattr(chunk, "bbox", ()) or ()),
                "citations": citations,
            }
        )

    reference_rows = []
    for entry in entries:
        index = entry.get("index")
        links = reference_links.get(int(index), []) if index is not None else []
        reference_rows.append(
            {
                "index": index,
                "label": str(entry.get("label") or ""),
                "page": entry.get("page"),
                "year": entry.get("year"),
                "arxiv_id": entry.get("arxiv_id", ""),
                "url": entry.get("url", ""),
                "raw": str(entry.get("raw") or ""),
                "intext_count": len(links),
                "citation_chunks": links[:20],
            }
        )

    outline = list(getattr(paper, "outline", []) or [])
    if len(outline) < 3:
        outline = _fallback_outline(chunks)
        outline_source = "chunk_sections"
    else:
        outline_source = "pdf_outline"
    outline = [
        {
            "level": int(row.get("level") or 1),
            "title": str(row.get("title") or ""),
            "page": int(row.get("page") or 1),
            "source": str(row.get("source") or outline_source),
        }
        for row in outline
        if row.get("title")
    ]

    translated = sum(1 for row in chunk_rows if row["zh"])
    formulas = extract_formulas(chunks)
    formula_summary = formula_stats(formulas, chunks)
    return {
        "name": str(getattr(paper, "name", "") or (meta or {}).get("name", "")),
        "title": str((meta or {}).get("title") or getattr(paper, "name", "")),
        "pages": int(getattr(paper, "n_pages", 0) or 0),
        "outline": outline,
        "outline_source": outline_source,
        "chunks": chunk_rows,
        "references": reference_rows,
        "formulas": formulas,
        "stats": {
            "chunks": len(chunk_rows),
            "translated": translated,
            "references": len(reference_rows),
            "citation_occurrences": total_occurrences,
            "references_with_citations": sum(1 for row in reference_rows if row["intext_count"]),
            "outline_items": len(outline),
            "formulas": formula_summary["formulas"],
            "chunks_with_formulas": formula_summary["chunks_with_formulas"],
        },
        "notes": [
            "引用标记为确定性规则匹配；作者-年份形式只匹配参考文献条目的作者与年份，仍未命中的引用可在 References 中人工核对。",
            "中文译文来自建库期逐块译文；公式、代码和术语保留英文原文。",
            "公式候选由确定性规则从 chunk 文本抽取（Unicode 已做 LaTeX 归一化），不修改原文 chunk；PDF 文本流可能丢失分式/上下标，请结合来源页图核对。",
        ],
    }
