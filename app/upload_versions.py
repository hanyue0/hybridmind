"""上传入口的同源版本识别与差异摘要（P1-1）。

设计约束：
- **不静默覆盖**。发现同一工作已在库时先返回冲突信息与选择，不写任何最终文件；
- 优先用 PDF 文本里的 arXiv id / 版本号（兼容文件名）；没有 id 时用标题回退；
- 差异仅用确定性文本方法：摘要相似度 + 句子增删 + 章节差异，可复算；
- 内置语料是受保护的原件，不通过上传入口覆盖；"用新版替换"只作用于上传版本；
- 这里的版本号仅来自文件名/正文中的 arXiv 后缀，不臆造未知版本。
"""

from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

from .tools.versions import (
    _normalize,
    _sentence_changes,
    _sections,
    extract_abstract,
)

_ARXIV_RE = re.compile(r"(?i)(?<!\d)(\d{4}\.\d{4,5})(?:v(\d+))?")
_NAME_VERSION_RE = re.compile(r"(?i)(?:[_\-\s.]|^)v(\d+)(?:[_\-\s.]|$)")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _normalize_alnum(text: str) -> str:
    return _NON_ALNUM.sub("", (text or "").lower())


def paper_front_text(paper: Any, pages: int = 2) -> str:
    """取解析结果的前两页文本（用于识别摘要；不重复打开 PDF）。"""
    chunks = getattr(paper, "chunks", []) or []
    return "\n".join(c.text for c in chunks if int(getattr(c, "page", 0) or 0) <= pages)


def _first_arxiv_match(text: str) -> Optional[dict]:
    match = _ARXIV_RE.search(text or "")
    if not match:
        return None
    return {
        "base_arxiv": match.group(1),
        "version": int(match.group(2)) if match.group(2) else None,
    }


def extract_upload_identity(filename: str, front_text: str) -> dict:
    """从正文和文件名识别同一工作的 arXiv 基础号与版本。"""
    from_text = _first_arxiv_match(front_text or "")
    from_name = _first_arxiv_match(filename or "")
    info = from_text or from_name or {"base_arxiv": "", "version": None}
    base = info.get("base_arxiv", "")
    version = info.get("version")
    # 文件名给出的版本号仅在与正文 base 相同（或正文无 id）时采用
    if version is None and from_name and from_name.get("version") is not None:
        if not base or from_name.get("base_arxiv") == base:
            version = from_name["version"]
    if version is None:
        match = _NAME_VERSION_RE.search(filename or "")
        if match:
            version = int(match.group(1))
    return {
        "base_arxiv": base,
        "version_number": version,
        "version_label": f"v{version}" if version is not None else "未标注",
        "filename": filename,
    }


def _meta_version_number(meta: dict) -> Optional[int]:
    if isinstance(meta.get("version_number"), int):
        return meta["version_number"]
    raw = str(meta.get("version") or "").strip()
    match = re.search(r"v(?:er(?:sion)?)?\.?\s*(\d+)", raw, re.IGNORECASE) or re.search(r"(\d+)$", raw)
    if match:
        return int(match.group(1))
    arxiv = str(meta.get("arxiv") or "")
    match = re.search(r"v(\d+)$", arxiv, re.IGNORECASE)
    return int(match.group(1)) if match else None


def _candidate_row(meta: dict, source: str) -> dict:
    number = _meta_version_number(meta)
    label = str(meta.get("version") or "")
    if label in ("", "latest"):
        label = f"v{number}" if number is not None else (label or "未标注")
    return {
        "name": str(meta.get("name") or ""),
        "title": str(meta.get("title") or meta.get("name") or ""),
        "version": label,
        "version_number": number,
        "arxiv": str(meta.get("arxiv") or ""),
        "base_arxiv": str(meta.get("base_arxiv") or meta.get("arxiv") or ""),
        "source": source,
        "replaceable": source == "uploaded",
    }


def read_upload_metadata(upload_dir: Path) -> List[dict]:
    """读取上传件旁车元数据（仅读 *.meta.json）。"""
    rows: List[dict] = []
    root = Path(upload_dir)
    if not root.exists():
        return rows
    for path in sorted(root.glob("*.meta.json")):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not meta.get("name"):
            meta["name"] = path.name[: -len(".meta.json")]
        if not (root / f"{meta['name']}.pdf").exists():
            continue
        rows.append(meta)
    return rows


def write_upload_metadata(upload_dir: Path, name: str, meta: dict) -> None:
    path = Path(upload_dir) / f"{name}.meta.json"
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def find_version_candidates(
    identity: dict,
    front_text: str,
    manifest_metas: Iterable[dict],
    upload_metas: Iterable[dict] = (),
) -> List[dict]:
    """按 arXiv 基础号（优先）或完整标题回退，找到同工作的已入库版本。"""
    manifest_rows = list(manifest_metas)
    upload_rows = list(upload_metas)
    rows: List[dict] = []
    seen = set()

    def add(meta: dict, source: str) -> None:
        name = str(meta.get("name") or "")
        if not name or name in seen:
            return
        seen.add(name)
        rows.append(_candidate_row(meta, source))

    base = str(identity.get("base_arxiv") or "")
    if base:
        for meta in manifest_rows:
            if str(meta.get("base_arxiv") or meta.get("arxiv") or "") == base:
                add(meta, "corpus")
        for meta in upload_rows:
            if str(meta.get("base_arxiv") or "") == base:
                add(meta, "uploaded")
    else:
        haystack = _normalize_alnum(front_text)
        if haystack:
            for meta in manifest_rows + [row for row in upload_rows if row.get("base_arxiv")]:
                title = _normalize_alnum(str(meta.get("title") or ""))
                if len(title) >= 16 and title in haystack:
                    add(meta, "uploaded" if meta in upload_rows else "corpus")
    rows.sort(key=lambda row: (row["version_number"] is None, -(row["version_number"] or 0), row["name"]))
    return rows


def classify_version_relation(uploaded_version: Optional[int], candidates: Sequence[dict]) -> dict:
    """返回关系、建议动作、是否允许替换（只替换上传件，不覆盖内置原件）。"""
    nums = [c["version_number"] for c in candidates if c.get("version_number") is not None]
    same_version = uploaded_version is not None and uploaded_version in nums
    max_existing = max(nums) if nums else None

    if same_version:
        relation = "same_version"
    elif uploaded_version is not None and max_existing is not None and uploaded_version > max_existing:
        relation = "incoming_newer"
    elif uploaded_version is not None and max_existing is not None and uploaded_version < max_existing:
        relation = "incoming_older"
    else:
        relation = "unknown"

    uploaded_candidates = [c for c in candidates if c.get("source") == "uploaded"]
    if relation == "incoming_newer":
        replace_targets = [
            c["name"] for c in uploaded_candidates
            if c.get("version_number") is None or c["version_number"] < uploaded_version
        ]
        recommended = "replace" if replace_targets else "keep_both"
        can_replace = bool(replace_targets)
    elif relation == "same_version":
        replace_targets = [
            c["name"] for c in uploaded_candidates if c.get("version_number") == uploaded_version
        ]
        recommended = "replace" if replace_targets else "cancel"
        can_replace = bool(replace_targets)
    else:
        replace_targets = []
        can_replace = False
        recommended = "keep_both" if relation == "unknown" else "cancel"

    return {
        "relation": relation,
        "max_existing_version": max_existing,
        "recommended_action": recommended,
        "can_replace": can_replace,
        "replace_targets": replace_targets,
        "same_version_exists": same_version,
    }


def _comparable_version_label(candidate: dict) -> str:
    if candidate.get("version_number") is not None:
        return f"v{candidate['version_number']}"
    return str(candidate.get("version") or "未标注")


def choose_compare_target(candidates: Sequence[dict]) -> Optional[dict]:
    if not candidates:
        return None
    return sorted(
        candidates,
        key=lambda c: (c.get("version_number") is not None, c.get("version_number") or 0, c.get("name") or ""),
        reverse=True,
    )[0]


def _abstract_for(paper: Any) -> str:
    text = paper_front_text(paper)
    value = extract_abstract(text)
    if value:
        return value
    for c in getattr(paper, "chunks", []) or []:
        section = (getattr(c, "section", "") or "").lower()
        if section in ("abstract", "摘要"):
            return c.text
    return ""


def compare_uploaded_with_existing(uploaded_paper: Any, existing_paper: Any) -> dict:
    """对已解析的 uploaded / existing 两个 Paper 做确定性差异摘要。"""
    abs_a, abs_b = _abstract_for(uploaded_paper), _abstract_for(existing_paper)
    norm_a, norm_b = _normalize(abs_a), _normalize(abs_b)
    abstract_similarity = (
        round(difflib.SequenceMatcher(None, norm_a, norm_b).ratio(), 4)
        if norm_a and norm_b
        else 0.0
    )
    changes = _sentence_changes(abs_a, abs_b) if abs_a and abs_b else {
        "removed": [], "added": [], "removed_total": 0, "added_total": 0,
    }
    sections_a, sections_b = _sections(uploaded_paper), _sections(existing_paper)
    common = [key for key in sections_a if key in sections_b]
    changed = []
    for key in common:
        if key.lower() in ("abstract", "attention is all you need"):
            continue
        left, right = _normalize(sections_a[key]), _normalize(sections_b[key])
        changed.append(
            {
                "section": key,
                "similarity": round(difflib.SequenceMatcher(None, left, right).ratio(), 4) if left and right else 0.0,
                "chars_incoming": len(sections_a[key]),
                "chars_existing": len(sections_b[key]),
            }
        )
    changed.sort(key=lambda row: row["similarity"])
    return {
        "abstract": {
            "similarity": abstract_similarity,
            "chars_incoming": len(abs_a),
            "chars_existing": len(abs_b),
            "added_total": changes["added_total"],
            "removed_total": changes["removed_total"],
            "added": [s[:260] for s in changes["added"][:3]],
            "removed": [s[:260] for s in changes["removed"][:3]],
        },
        "sections": {
            "only_incoming": [s for s in sections_a if s not in sections_b][:10],
            "only_existing": [s for s in sections_b if s not in sections_a][:10],
            "changed": changed[:8],
        },
        "length": {
            "pages_incoming": int(getattr(uploaded_paper, "n_pages", 0) or 0),
            "pages_existing": int(getattr(existing_paper, "n_pages", 0) or 0),
            "chars_incoming": sum(len(v) for v in sections_a.values()),
            "chars_existing": sum(len(v) for v in sections_b.values()),
        },
    }


def format_diff_headline(diff: dict) -> str:
    abstract = diff["abstract"]
    return (
        f"摘要相似度 {abstract['similarity']*100:.1f}%；"
        f"摘要新增 {abstract['added_total']} 句、删除 {abstract['removed_total']} 句；"
        f"仅本次有 {len(diff['sections']['only_incoming'])} 节、仅库内有 {len(diff['sections']['only_existing'])} 节；"
        f"长度 {diff['length']['chars_incoming']} / {diff['length']['chars_existing']} 字符。"
    )


def recommendation_text(relation: str, uploaded_label: str, candidates: Sequence[dict], can_replace: bool) -> str:
    names = "、".join(
        f"{c.get('title') or c.get('name') or '已有版本'}（{_comparable_version_label(c)}）" for c in candidates[:4]
    )
    if relation == "incoming_older":
        return f"已识别为同一工作：库内已有 {names}。本次上传是 {uploaded_label}（旧版），建议保留库内新版；可选择“保留两版”做对比，或“取消上传”，不会覆盖现有文件。"
    if relation == "same_version":
        return f"已识别为同一工作：库内已有 {names}。本次上传与库内已有版本相同，建议“取消上传”避免重复；如确需另存一份，可选“保留两版”。"
    if relation == "incoming_newer":
        if can_replace:
            return f"已识别为同一工作：库内已有 {names}。本次上传 {uploaded_label} 更新，可用新版替换待替换的上传版本，或保留两版。"
        return f"已识别为同一工作：库内已有 {names}。本次上传 {uploaded_label} 更新；内置语料原件不覆盖，可保留两版并人工核对。"
    if relation == "unknown":
        return f"已识别为相似工作（{names}），但版本号无法确认；建议“保留两版”并人工核对。"
    return ""


def unique_upload_stem(
    preferred: str,
    upload_dir: Path,
    upload_metas: Sequence[dict] = (),
    extra_taken: Iterable[str] = (),
) -> str:
    """生成不覆盖任何已有上传件（pdf/chunks/meta）的安全 stem。"""
    root = Path(upload_dir)
    taken = {str(m.get("name") or "") for m in upload_metas} | set(extra_taken)
    stem = (preferred or "upload")[:52]
    candidate = stem
    n = 2
    while candidate in taken or any((root / f"{candidate}{suffix}").exists() for suffix in (".pdf", ".chunks.json", ".meta.json")):
        candidate = f"{stem}_{n}"
        n += 1
    return candidate


def remove_uploaded_paper(upload_dir: Path, name: str) -> List[str]:
    """删除一个上传件的旁车与缓存（只接受安全 stem）。调用前由分类结果给出名字。"""
    if not name or "/" in name or "\\" in name or ".." in name:
        raise ValueError("非法的上传件 name")
    root = Path(upload_dir)
    removed: List[str] = []
    for suffix in (".pdf", ".chunks.json", ".zh.json", ".meta.json"):
        path = root / f"{name}{suffix}"
        if path.exists():
            path.unlink()
            removed.append(path.name)
    return removed
