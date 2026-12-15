"""引用含金量与被引上下文（D6）。

D5 的结构化引用边只回答「A 引用了 B」。本模块在不调用大模型、不改 chunk
切分的前提下，把每条边补成可解释的引用证据：

1. **被引上下文**：在施引论文正文里按参考文献编号/字符标签/作者-年份定位
   引用标记，取出标记所在的完整句子，记录论文、chunk、页码与章节；
2. **引用含金量**：根据被引位置（方法/实验 > 讨论 > 引言/相关工作）、正文
   提及次数、上下文信息量与目标论文 PageRank 给出 0–100 分及分项；
3. **应付式引用**：只出现在参考文献列表、正文没有对应上下文，或只有一处
   引言级短提及的边标记为 ``perfunctory``，供图谱查询与前端默认过滤。

所有规则都是确定性的；arXiv 号里的年份、PDF 断词（``Raf- fel``）、
双作者（``Izacard and Grave, 2020``）与 ``2019a/2019b`` 等版式都已处理。
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from ..corpus import base_arxiv

_WS = re.compile(r"\s+")
_HYPHEN_BREAK = re.compile(r"(?<=[A-Za-z])-\s+(?=[A-Za-z])")
_SENTENCE_SPLIT = re.compile(
    r"(?<!al\.)(?<!Fig\.)(?<!Eq\.)(?<!vs\.)(?<!Dr\.)(?<=[.!?])\s+(?=[A-Z0-9(\[])"
    r"|(?<=[。！？])\s*"
)
_YEAR = re.compile(r"\b(?:19|20)\d{2}[a-z]?\b")
_ARXIV = re.compile(
    r"(?:arxiv(?:\s+preprint)?[:\s]*|abs/|arxiv\.org/abs/)\s*(\d{4}\.\d{4,5})(?:v\d+)?",
    re.IGNORECASE,
)
_URL = re.compile(r"https?://[^\s<>\"']+")
_REF_SECTION = re.compile(r"^(references?|bibliography|参考文献)$", re.IGNORECASE)
_LABEL_PREFIX = re.compile(r"^\s*\[[^\]]+\]\s*")
_YEAR_DOT = re.compile(r"\.\s+(?:19|20)\d{2}[a-z]?\.")

_METHOD = re.compile(
    r"method|approach|model|architecture|algorithm|experiment|result|analysis|"
    r"implementation|training|evaluation|setup|ablation|fine-?tun|application|"
    r"benchmark|case study|系统|方法|实验|模型|评估",
    re.IGNORECASE,
)
_DISCUSSION = re.compile(
    r"discussion|conclusion|limitation|future|outlook|reflection|discussion and related|"
    r"讨论|结论|局限|展望",
    re.IGNORECASE,
)
_BACKGROUND = re.compile(
    r"introduction|related work|background|motivation|overview|abstract|preliminar|"
    r"引言|相关工作|背景|摘要",
    re.IGNORECASE,
)

SECTION_METHOD = 1.0
SECTION_DISCUSSION = 0.75
SECTION_OTHER = 0.5
SECTION_BACKGROUND = 0.35

QUALITY_HIGH = 65.0
QUALITY_MEDIUM = 35.0


def clean_pdf_text(text: str) -> str:
    """修复 PDF 断词并压平空白，供匹配与展示使用。"""
    value = unicodedata.normalize("NFKC", text or "")
    value = _HYPHEN_BREAK.sub("", value)
    return _WS.sub(" ", value).strip()


def section_weight(section: str) -> float:
    value = section or ""
    if _DISCUSSION.search(value):
        return SECTION_DISCUSSION
    if _METHOD.search(value):
        return SECTION_METHOD
    if _BACKGROUND.search(value):
        return SECTION_BACKGROUND
    return SECTION_OTHER


def _normalize_author_list(value: str) -> str:
    return value.replace(" and ", ", ")


def _surnames(authors: str) -> List[str]:
    """从 ``J. Devlin, M.-W. Chang, ...`` 取前两位作者的姓。"""
    out: List[str] = []
    for part in re.split(r",", _normalize_author_list(authors or "")):
        tokens = [token for token in re.split(r"\s+", part.strip()) if token]
        if tokens:
            out.append(tokens[-1])
    return out


def _raw_author_surnames(raw: str) -> List[str]:
    """从参考文献条目原文取前两位作者姓氏（仅作 manifest 缺失时兜底）。"""
    head = _LABEL_PREFIX.sub("", raw or "")
    segment = _YEAR_DOT.split(head)[0]
    parts = [part.strip() for part in re.split(r",|\band\b", segment) if part.strip()]
    out: List[str] = []
    for part in parts:
        tokens = part.split()
        if tokens:
            out.append(tokens[-1])
    return out


def _reference_year(raw: str) -> Optional[int]:
    text = _ARXIV.sub(" ", raw or "")
    text = _URL.sub(" ", text)
    years = _YEAR.findall(text)
    return int(years[-1][:4]) if years else None


def _boundary(value: str) -> str:
    return r"(?<![A-Za-z])" + value + r"(?![A-Za-z])"


def _compile_markers(
    entry: Optional[dict],
    target_meta: Optional[dict],
) -> Tuple[List[Tuple[str, str, re.Pattern]], List[dict]]:
    """为一条参考文献构造正文引用标记的正则，返回 (patterns, patterns_desc)。

    patterns 元素为 (kind, display, compiled)。同一目标既支持数字编号
    ``[8]`` / ``[8, 26]``、字符标签 ``[DCLT18]``，也支持作者-年份
    ``Devlin et al., 2019`` / ``Devlin et al. (2018)`` / 双作者形式。
    """
    target_meta = target_meta or {}
    entry = entry or {}
    patterns: List[Tuple[str, str, re.Pattern]] = []
    seen: set = set()

    def add(kind: str, display: str, pattern: str) -> None:
        key = (kind, display, pattern)
        if key in seen:
            return
        seen.add(key)
        try:
            patterns.append((kind, display, re.compile(pattern, re.IGNORECASE)))
        except re.error:
            return

    label = str(entry.get("label") or "").strip()
    if label:
        if label.isdigit():
            # 数字编号只接受方括号里的独立数字：``[8]``、``[8, 26]``、``[8–10]``。
            add(
                "numeric",
                f"[{label}]",
                r"\[[^\]]*(?<!\d)" + re.escape(label) + r"(?!\d)[^\]]*\]",
            )
        else:
            add(
                "label",
                f"[{label}]",
                r"\[[^\]]*" + re.escape(label) + r"[^\]]*\]",
            )

    authors = _surnames(str(target_meta.get("authors") or ""))
    if not authors:
        authors = _raw_author_surnames(str(entry.get("raw") or ""))
    years = {
        int(value)
        for value in (
            _reference_year(str(entry.get("raw") or "")),
            entry.get("year"),
            target_meta.get("year"),
        )
        if value
    }
    if authors:
        first = re.escape(authors[0])
        second = re.escape(authors[1]) if len(authors) > 1 else None
        author_forms = [first + r"(?:\s+et\s+al\.?)?"]
        if second:
            author_forms += [
                first + r"\s+(?:and|&)\s+" + second,
            ]
        for year in sorted(years):
            for form in author_forms:
                # 允许 ``, 2019`` / ``(2019)`` / ``2019a`` 等三种常见写法。
                add(
                    "author_year",
                    f"{authors[0]} et al., {year}",
                    _boundary(form) + r"[,\s]*\(?" + str(year) + r"[a-z]?(?!\d)",
                )
    return patterns, [{"kind": kind, "display": display} for kind, display, _ in patterns]


def _sentences(text: str) -> List[str]:
    return [
        sentence.strip()
        for sentence in _SENTENCE_SPLIT.split(text or "")
        if sentence.strip()
    ]


def _is_reference_section(section: str) -> bool:
    return bool(_REF_SECTION.match((section or "").strip()))


def extract_contexts_for_entries(
    chunks: Sequence[Any],
    entries: Sequence[dict],
    target_meta: Optional[dict],
    limit: int = 4,
) -> List[dict]:
    """在正文 chunks 中找目标参考文献的引用句。

    ``chunks`` 可以是 ``Chunk`` 对象或含 text/page/id/section 的字典；内部统一
    按 chunk 做去断词、压缩空白、分句，再逐句匹配标记。结果按章节权重、页码、
    chunk 去重后截断。
    """
    marker_groups: List[List[Tuple[str, str, re.Pattern]]] = []
    for entry in entries:
        patterns, _ = _compile_markers(entry, target_meta)
        if patterns:
            marker_groups.append(patterns)
    if not marker_groups:
        return []

    contexts: List[dict] = []
    seen: set = set()
    for chunk in chunks:
        section = str(getattr(chunk, "section", "") or "")
        if _is_reference_section(section):
            continue
        text = clean_pdf_text(str(getattr(chunk, "text", "") or ""))
        if not text:
            continue
        page = int(getattr(chunk, "page", 0) or 0)
        chunk_id = str(getattr(chunk, "id", "") or "")
        for sentence in _sentences(text):
            if len(sentence) < 20:
                continue
            hit = None
            for patterns in marker_groups:
                for kind, display, regex in patterns:
                    match = regex.search(sentence)
                    if match:
                        hit = {
                            "kind": kind,
                            "label": display,
                            "marker": match.group(0)[:80],
                        }
                        break
                if hit:
                    break
            if not hit:
                continue
            key = (chunk_id, sentence)
            if key in seen:
                continue
            seen.add(key)
            contexts.append(
                {
                    "chunk_id": chunk_id,
                    "page": page,
                    "section": section,
                    "sentence": sentence,
                    "marker": hit["marker"],
                    "match_kind": hit["kind"],
                    "match_label": hit["label"],
                    "section_weight": section_weight(section),
                }
            )

    contexts.sort(
        key=lambda row: (
            -float(row["section_weight"]),
            int(row["page"]),
            str(row["chunk_id"]),
            str(row["sentence"]),
        )
    )
    return contexts[: max(1, int(limit))]


def edge_contexts(
    source_paper: Any,
    edge: dict,
    target_meta: Optional[dict],
    limit: int = 4,
) -> List[dict]:
    """抽取一条引用边的全部正文上下文（一个边可能命中多条参考文献）。"""
    references = {int(row.get("index") or 0): row for row in getattr(source_paper, "references", [])}
    entries = [
        references[index]
        for index in edge.get("reference_indices") or []
        if index in references
    ]
    if not entries:
        # 兼容旧边：没有 structured References 时，用目标元数据构造作者-年份规则。
        entries = [{}]
    contexts = extract_contexts_for_entries(
        getattr(source_paper, "chunks", []),
        entries,
        target_meta,
        limit=limit,
    )
    return contexts


def quality_for_edge(
    contexts: Sequence[dict],
    target_pagerank: float = 0.0,
    max_pagerank: float = 1.0,
) -> dict:
    """把上下文与目标权威度折算成可解释的引用含金量。"""
    contexts = list(contexts or [])
    authority = 0.0
    if max_pagerank > 0:
        authority = max(0.0, min(1.0, float(target_pagerank or 0.0) / float(max_pagerank)))
    if contexts:
        max_section = max(float(row.get("section_weight") or 0.0) for row in contexts)
        mention_score = min(1.0, len(contexts) / 3.0)
        avg_len = sum(len(str(row.get("sentence") or "")) for row in contexts) / len(contexts)
        richness = min(1.0, avg_len / 160.0)
        if max_section >= SECTION_DISCUSSION:
            label = "substantive"
        elif max_section >= SECTION_BACKGROUND:
            label = "background"
        else:
            label = "passing"
        # 只在引言/相关工作里被顺带提一句，是典型的「应付式引用」；
        # 方法/实验章或讨论章的单次引用仍然算实质使用。
        perfunctory = bool(max_section <= SECTION_BACKGROUND and len(contexts) <= 1)
    else:
        max_section = 0.0
        mention_score = 0.0
        richness = 0.0
        label = "reference_only"
        perfunctory = True

    score = 100.0 * (
        0.55 * max_section
        + 0.20 * mention_score
        + 0.10 * richness
        + 0.15 * authority
    )
    score = round(score, 2)
    if score >= QUALITY_HIGH:
        tier = "high"
    elif score >= QUALITY_MEDIUM:
        tier = "medium"
    else:
        tier = "low"
    return {
        "score": score,
        "tier": tier,
        "label": label,
        "perfunctory": perfunctory,
        "intext_mentions": len(contexts),
        "sections": sorted(
            {str(row.get("section") or "") for row in contexts if row.get("section")}
        ),
        "factors": {
            "section_weight": round(max_section, 3),
            "mention_score": round(mention_score, 3),
            "context_richness": round(richness, 3),
            "authority": round(authority, 3),
            "authority_kind": "pagerank",
        },
    }


def annotate_edges(
    edges: Iterable[dict],
    papers_by_name: Dict[str, dict],
    paper_loader,
    pagerank: Optional[Dict[str, float]] = None,
    max_contexts: int = 4,
) -> List[dict]:
    """为每条边写入被引上下文与含金量。

    ``paper_loader(name) -> Paper``；``papers_by_name`` 是语料清单字典。
    ``pagerank`` 缺省时按当前边拓扑计算（权重保持 1.0，与 D5 口径一致）。
    """
    rows = [dict(row) for row in edges]
    scores = dict(pagerank or {})
    if not scores and rows:
        try:
            from .citation import CitationGraph

            graph = CitationGraph()
            for meta in papers_by_name.values():
                graph.add_work(meta)
            for row in rows:
                source, target = str(row.get("source") or ""), str(row.get("target") or "")
                if source and target and source in graph.graph and target in graph.graph:
                    graph.add_citation(source, target, weight=float(row.get("weight") or 1.0))
            scores = {item["id"]: float(item["score"]) for item in graph.rank("pagerank")}
        except Exception:
            scores = {}
    max_score = max(scores.values()) if scores else 1.0

    cache: Dict[str, Any] = {}
    for row in rows:
        source_names = list(row.get("source_papers") or [])
        target_names = list(row.get("target_papers") or [])
        target_meta = papers_by_name.get(target_names[0], {}) if target_names else {}
        target_base = str(row.get("target") or "")
        contexts: List[dict] = []
        for source_name in source_names or [""]:
            if source_name not in cache:
                try:
                    cache[source_name] = paper_loader(source_name)
                except Exception:
                    cache[source_name] = None
            source_paper = cache.get(source_name)
            if source_paper is None:
                continue
            local = edge_contexts(source_paper, row, target_meta, limit=max_contexts)
            for item in local:
                item["paper"] = source_name
            contexts.extend(local)
        # 不同版本可能重复同一句；按 (chunk_id, sentence) 去重并保留章节权重较高者。
        deduped: Dict[tuple, dict] = {}
        for item in contexts:
            key = (item.get("chunk_id"), item.get("sentence"))
            if key not in deduped or float(item.get("section_weight") or 0) > float(
                deduped[key].get("section_weight") or 0
            ):
                deduped[key] = item
        contexts = sorted(
            deduped.values(),
            key=lambda item: (
                -float(item.get("section_weight") or 0),
                int(item.get("page") or 0),
                str(item.get("chunk_id") or ""),
            ),
        )[:max_contexts]
        quality = quality_for_edge(
            contexts,
            target_pagerank=scores.get(target_base, 0.0),
            max_pagerank=max_score,
        )
        row["contexts"] = contexts
        row["intext_mentions"] = quality["intext_mentions"]
        row["quality"] = quality
        row["quality_score"] = quality["score"]
        row["quality_label"] = quality["label"]
        row["sections"] = quality["sections"]
        row["perfunctory"] = quality["perfunctory"]
    return rows
