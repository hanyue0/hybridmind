"""D10 学术写作工具：无幻觉论文框架 + 整段学术翻译。

框架生成不调用生成模型写内容，而是：
1. 从 20 篇本地语料检索与主题最相关的 chunk；
2. 按 chunk 所在章节映射到论文的标准结构；
3. 每个章节给出写作要点、可引用的原文证据与明确标注的待补充项；
4. 参考文献候选只列本地语料中真实出现的论文，不补造条目。

学术翻译与 D9 划词翻译共用方向约定，但保留段落、Markdown、公式与引用标记，
并要求只输出译文；模型不可用时由调用方决定是否回退。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Sequence

from ..rag.translate import (
    ACADEMIC_MAX_CHARS,
    clean_academic_text,
    translate_academic_text,
)
from .base import ToolError, ToolRegistry, ToolSpec, object_schema

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "into",
    "is", "of", "on", "or", "the", "to", "with", "via", "using", "based", "toward",
    "towards", "about", "how", "what", "why", "review", "survey",
}

# (内部 id, 中文标题, 英文标题, 章节关键词, 写作要点)
_SECTION_DEFS = [
    (
        "intro",
        "1 引言",
        "1 Introduction",
        ("introduction", "background", "motivation", "abstract"),
        [
            "背景：说明主题的动机、应用场景与问题边界，只使用有来源支撑的事实。",
            "研究空白：明确已有工作尚未解决的问题；证据不足时保留“待补充”标记。",
            "本文问题与贡献：用 1–3 条列出拟解决的问题与计划贡献，不提前写结果。",
        ],
    ),
    (
        "related",
        "2 相关工作",
        "2 Related Work",
        ("related", "prior work", "literature", "previous", "survey", "overview"),
        [
            "按主题聚类已有工作，而不是逐篇罗列；每类写清代表方法与差异。",
            "指出本文与最接近工作的区别；区别必须有证据或明确标为待验证假设。",
        ],
    ),
    (
        "method",
        "3 方法",
        "3 Method",
        ("method", "approach", "architecture", "algorithm", "framework", "proposed"),
        [
            "给出问题形式化与关键假设；符号、变量和输入输出保持一致。",
            "按组件描述方法，并说明每个组件解决哪一部分问题。",
            "写清实现细节、复杂度或资源约束；没有依据的数字不要补写。",
        ],
    ),
    (
        "experiment",
        "4 实验与结果",
        "4 Experiments and Results",
        ("experiment", "experimental", "evaluation", "result", "ablation", "benchmark", "analysis"),
        [
            "先列实验问题（RQ），再对应数据集、基线、指标和统计口径。",
            "结果只写可从数据或原文复算的数值，区分主结果、消融与误差分析。",
            "解释结果时避免由相关性直接推断因果；提出需要进一步验证的解释。",
        ],
    ),
    (
        "discussion",
        "5 讨论与局限",
        "5 Discussion and Limitations",
        ("discussion", "limitation", "conclusion", "future work", "ethics"),
        [
            "总结发现及其适用边界，区分证据支持与作者推测。",
            "写出方法、数据与评测局限，以及可能的偏差来源。",
            "给出与证据一致的后续工作，不把未验证方向写成结论。",
        ],
    ),
    (
        "conclusion",
        "6 结论",
        "6 Conclusion",
        ("conclusion", "closing"),
        [
            "用 1 段回答研究问题，重申贡献与边界，不引入新结果。",
        ],
    ),
]

_SECTION_BY_ID = {
    item[0]: {
        "zh": item[1],
        "en": item[2],
        "keywords": item[3],
        "points": list(item[4]),
    }
    for item in _SECTION_DEFS
}

_WRITING_LABELS = {
    "zh": {
        "draft": "论文框架（草稿）",
        "topic": "主题",
        "titles": "题目候选（需人工确认）",
        "points": "写作要点",
        "evidence": "可用证据",
        "gaps": "待补充",
        "sources": "检索到的原文证据",
        "references": "参考文献候选（仅本地语料）",
        "note": (
            "本框架由 HybridMind 基于本地 20 篇论文的检索结果自动整理；"
            "证据不足处保留“待补充”，不生成虚假文献或结果。"
        ),
        "gap_reason": "当前检索未命中可归入本章节的原文证据，请补充检索或人工补充。",
        "no_sources": "当前语料没有检索到与该主题足够相关的来源。",
        "unknown": "补充证据（未匹配到标准章节）",
    },
    "en": {
        "draft": "Paper Framework (Draft)",
        "topic": "Topic",
        "titles": "Title Candidates (verify manually)",
        "points": "Writing Checklist",
        "evidence": "Available Evidence",
        "gaps": "To Be Filled",
        "sources": "Retrieved Source Evidence",
        "references": "Reference Candidates (local corpus only)",
        "note": (
            "This framework is assembled deterministically from retrieval over the local "
            "20-paper corpus; gaps are marked and no references or results are fabricated."
        ),
        "gap_reason": "No retrieved passage maps to this section; retrieve or write more evidence.",
        "no_sources": "No sufficiently relevant source was found in the local corpus.",
        "unknown": "Supplemental Evidence (unclassified sections)",
    },
}

_ASCII_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_.\-]{2,}")
_CJK_RUN = re.compile(r"[\u4e00-\u9fff]{2,}")


def _language(value: object) -> str:
    return "en" if str(value or "").lower().startswith("en") else "zh"


def _clean_fragment(text: object, max_chars: int = 360) -> str:
    value = " ".join(str(text or "").split())
    if len(value) <= max_chars:
        return value
    cut = value[:max_chars]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;") + "…"


def _query_terms(topic: str) -> tuple[List[str], List[str]]:
    ascii_terms = []
    for token in _ASCII_TOKEN.findall(topic or ""):
        lower = token.lower().strip("._-")
        if len(lower) >= 3 and lower not in _STOPWORDS:
            ascii_terms.append(lower)
    cjk_terms: List[str] = []
    for run in _CJK_RUN.findall(topic or ""):
        cjk_terms += [run[i : i + 2] for i in range(len(run) - 1)]
    return list(dict.fromkeys(ascii_terms)), list(dict.fromkeys(cjk_terms))


def _is_relevant(
    hit: Any,
    ascii_terms: Sequence[str],
    cjk_terms: Sequence[str],
    zh_text: str = "",
) -> bool:
    """用查询词做保守的二次过滤，避免主题完全无关时仍堆砌检索结果。

    主题没有可用查询词时不过滤；过滤只用于降低“无关片段被当作证据”的风险，
    不参与检索排序，也不改变 115 题评测。
    """
    if not ascii_terms and not cjk_terms:
        return True
    haystack = f"{getattr(hit, 'title', '')}\n{getattr(hit, 'section', '')}\n{getattr(hit, 'text', '')}".lower()
    if ascii_terms and any(term in haystack for term in ascii_terms):
        return True
    if cjk_terms:
        zh_lower = zh_text.lower()
        if zh_lower:
            matched = sum(1 for term in set(cjk_terms) if term in zh_lower)
            # 单个双字词太宽泛（如“计算”），主题较长时至少要有 2 个中文二元词命中。
            needed = 1 if len(set(cjk_terms)) <= 1 else 2
            if matched >= needed:
                return True
    return False


def _classify_section(section: str) -> str:
    value = str(section or "").lower()
    if "conclusion" in value or "结论" in value:
        return "conclusion"
    for sid, meta in _SECTION_BY_ID.items():
        if any(keyword in value for keyword in meta["keywords"]):
            return sid
    return ""


def _paper_meta(index: Any, name: str) -> dict:
    by_name = getattr(index, "by_name", {}) or {}
    meta = dict(by_name.get(name, {}) or {})
    return {
        "name": name,
        "title": str(meta.get("title") or name),
        "year": meta.get("year") or "",
        "arxiv_id": meta.get("arxiv") or meta.get("arxiv_id") or "",
        "base_arxiv": meta.get("base_arxiv") or "",
        "group": meta.get("group") or "",
    }


def _looks_like_reference_list(section: str, text: str) -> bool:
    """排除参考文献条目本身，避免把 References 当方法/结果证据。"""
    section_lower = str(section or "").lower()
    if any(word in section_lower for word in ("reference", "bibliography")):
        return True
    value = str(text or "")
    citations = len(re.findall(r"\[\d+\]", value))
    if citations >= 8:
        return True
    if "arXiv preprint" in value and citations >= 1:
        return True
    if "et al." in value and citations >= 2 and value.count("20") >= 3:
        return True
    if ("In Proceedings" in value or "pp." in value) and citations >= 2:
        return True
    return False


def _source_rows(
    index: Any,
    topic: str,
    max_sources: int,
    paper: str = "",
) -> tuple[List[dict], int]:
    if paper:
        available = getattr(index, "available_names", lambda: [])()
        if paper not in available:
            raise ToolError(f"论文不存在或未下载：{paper}")
    # 先多取候选，再做相关性/参考文献过滤，最后截到 max_sources；
    # 这样不会因为过滤掉若干条而只剩很少证据。
    candidate_limit = max(1, min(int(max_sources) * 2, 24))
    try:
        hits = index.search(topic, k=candidate_limit, paper=paper or None)
    except Exception as exc:
        raise ToolError(f"检索失败：{exc}") from exc
    if not hits:
        return [], 0

    ascii_terms, cjk_terms = _query_terms(topic)
    kept: List[dict] = []
    filtered = 0
    for hit in hits:
        zh_text = ""
        if cjk_terms:
            try:
                zh_map = index.store.zh_map(hit.paper) if hasattr(index, "store") else {}
                zh_text = str(zh_map.get(hit.chunk_id, ""))
            except Exception:
                zh_text = ""
        if _looks_like_reference_list(
            str(getattr(hit, "section", "") or ""),
            str(getattr(hit, "text", "") or ""),
        ):
            filtered += 1
            continue
        if not _is_relevant(hit, ascii_terms, cjk_terms, zh_text=zh_text):
            filtered += 1
            continue
        row = hit.to_dict() if hasattr(hit, "to_dict") else {
            "paper": getattr(hit, "paper", ""),
            "chunk_id": getattr(hit, "chunk_id", ""),
            "page": getattr(hit, "page", 0),
            "section": getattr(hit, "section", ""),
            "score": getattr(hit, "score", 0.0),
            "text": getattr(hit, "text", ""),
            "title": getattr(hit, "title", ""),
        }
        row["title"] = str(row.get("title") or _paper_meta(index, row.get("paper", "")).get("title") or row.get("paper") or "")
        row["text"] = _clean_fragment(row.get("text"))
        row["section"] = str(row.get("section") or "").strip()
        row["score"] = round(float(row.get("score") or 0.0), 4)
        kept.append(row)
    return kept[:max_sources], filtered


def build_paper_framework(
    index: Any,
    topic: str,
    language: str = "zh",
    paper: str = "",
    max_sources: int = 8,
) -> dict:
    """从本地语料构建可追溯的论文框架草稿。

    返回的每个 ``sources`` 条目都来自真实 chunk；每个章节只引用这些来源。
    """
    topic = " ".join(str(topic or "").split()).strip()
    if not topic:
        raise ToolError("topic 不能为空")
    if len(topic) > 300:
        raise ToolError("topic 过长（最多 300 字符）")
    lang = _language(language)
    labels = _WRITING_LABELS[lang]
    max_sources = max(3, min(int(max_sources), 12))
    rows, filtered = _source_rows(index, topic, max_sources, paper=paper)

    # 所有检索到的片段都编号为 S#，章节只引用这些编号。
    for number, row in enumerate(rows, start=1):
        row["id"] = f"S{number}"

    grouped: Dict[str, List[dict]] = {item[0]: [] for item in _SECTION_DEFS}
    unknown: List[dict] = []
    for row in rows:
        sid = _classify_section(row.get("section", ""))
        if sid:
            grouped[sid].append(row)
        else:
            unknown.append(row)

    sections: List[dict] = []
    for sid, zh_title, en_title, _keywords, zh_points in _SECTION_DEFS:
        evidence = grouped[sid]
        if lang == "en":
            title = en_title
            points = [point for point in _SECTION_POINTS_EN.get(sid, [])]
        else:
            title = zh_title
            points = list(zh_points)
        gaps = [] if evidence else [labels["gap_reason"]]
        sections.append(
            {
                "id": sid,
                "title": title,
                "points": points,
                "source_ids": [row["id"] for row in evidence],
                "evidence": [
                    {
                        "id": row["id"],
                        "paper": row["paper"],
                        "title": row["title"],
                        "chunk_id": row["chunk_id"],
                        "page": row["page"],
                        "section": row["section"],
                        "text": row["text"],
                    }
                    for row in evidence
                ],
                "gaps": gaps,
            }
        )

    if unknown:
        sections.append(
            {
                "id": "supplemental",
                "title": labels["unknown"],
                "points": [
                    "以下片段未能按章节标题自动归类；请人工确认它们支撑的是哪一部分论述。"
                    if lang == "zh"
                    else "These passages could not be mapped by section title; assign them manually."
                ],
                "source_ids": [row["id"] for row in unknown],
                "evidence": [
                    {
                        "id": row["id"],
                        "paper": row["paper"],
                        "title": row["title"],
                        "chunk_id": row["chunk_id"],
                        "page": row["page"],
                        "section": row["section"],
                        "text": row["text"],
                    }
                    for row in unknown
                ],
                "gaps": [],
            }
        )

    paper_meta = _paper_meta(index, paper) if paper else None
    references: List[dict] = []
    seen_papers = set()
    for row in rows:
        name = row.get("paper") or ""
        if not name or name in seen_papers:
            continue
        seen_papers.add(name)
        meta = _paper_meta(index, name)
        meta["title"] = row.get("title") or meta["title"]
        references.append(meta)

    if lang == "en":
        title_suggestions = [
            f"{topic}: Methods, Evidence, and Open Problems",
            f"A Framework for Research on {topic}",
            f"Toward a Verifiable Research Agenda for {topic}",
        ] if topic.isascii() else [f"Research Framework for “{topic}”"]
        base_title = f"Paper Framework: {topic}"
        note = labels["note"]
    else:
        title_suggestions = [
            f"{topic}：方法、证据与开放问题",
            f"面向{topic}的研究框架",
            f"{topic}研究：从原文证据到开放问题",
        ]
        base_title = f"关于“{topic}”的论文框架"
        note = labels["note"]

    gaps = [
        {"section": section["title"], "reason": reason}
        for section in sections
        for reason in section["gaps"]
    ]
    result = {
        "format": "paper_framework",
        "title": base_title,
        "topic": topic,
        "language": lang,
        "paper": paper_meta,
        "title_suggestions": title_suggestions,
        "sections": sections,
        "sources": rows,
        "source_count": len(rows),
        "filtered_sources": filtered,
        "reference_candidates": references,
        "gaps": gaps,
        "notes": [note, labels["no_sources"]] if not rows else [note],
        "retrieval_query": topic,
        "max_sources": max_sources,
    }
    result["markdown"] = framework_to_markdown(result)
    return result


_SECTION_POINTS_EN = {
    "intro": [
        "Background: motivate the topic and bound the problem using only supported facts.",
        "Gap: state what prior work has not solved; keep a placeholder when evidence is missing.",
        "Question and contributions: list the research question and planned contributions.",
    ],
    "related": [
        "Cluster prior work by theme; explain representative methods and differences.",
        "Separate the proposed work from the closest prior work, with evidence for each claim.",
    ],
    "method": [
        "Formalize the problem and key assumptions; keep notation and inputs/outputs consistent.",
        "Describe components and which part of the problem each component addresses.",
        "State implementation, complexity, or resource constraints without inventing numbers.",
    ],
    "experiment": [
        "List research questions, then datasets, baselines, metrics, and evaluation protocol.",
        "Report only reproducible results; separate main results, ablations, and error analysis.",
        "Do not infer causation from correlation; mark explanations that need validation.",
    ],
    "discussion": [
        "Summarize findings and their scope; separate evidence from speculation.",
        "State method, data, and evaluation limitations and possible sources of bias.",
        "Give future work consistent with the evidence.",
    ],
    "conclusion": [
        "Answer the research question in one paragraph, restating contribution and boundaries.",
    ],
}


def _markdown_escape(text: object) -> str:
    value = " ".join(str(text or "").split())
    return value.replace("|", "\\|")


def framework_to_markdown(data: dict) -> str:
    """把框架草稿渲染为可复制到论文提纲/笔记中的 Markdown。"""
    lang = _language(data.get("language"))
    labels = _WRITING_LABELS[lang]
    lines = [
        f"# {data.get('title') or labels['draft']}",
        "",
        f"> {labels['note']}",
        "",
        f"**{labels['topic']}**：{data.get('topic') or ''}",
        "",
    ]
    paper = data.get("paper") or {}
    if paper.get("name"):
        lines += [f"**Focus paper**：{paper.get('title')}（{paper.get('name')}）", ""]
    lines += [f"## {labels['titles']}", ""]
    for suggestion in data.get("title_suggestions") or []:
        lines.append(f"- {suggestion}")
    lines.append("")

    for section in data.get("sections") or []:
        lines += [f"## {section.get('title')}", "", f"### {labels['points']}", ""]
        for point in section.get("points") or []:
            lines.append(f"- {point}")
        lines.append("")
        evidence = section.get("evidence") or []
        if evidence:
            lines += [f"### {labels['evidence']}", ""]
            for row in evidence:
                lines.append(
                    f"- [{row.get('id')}] 《{_markdown_escape(row.get('title'))}》"
                    f"（{row.get('paper')}，p.{row.get('page')}，{_markdown_escape(row.get('section'))}）："
                    f"{_markdown_escape(row.get('text'))}"
                )
            lines.append("")
        for gap in section.get("gaps") or []:
            lines += [f"### {labels['gaps']}", "", f"- {gap}", ""]

    if data.get("sources"):
        lines += [f"## {labels['sources']}", ""]
        for row in data.get("sources") or []:
            lines.append(
                f"- [{row.get('id')}] {_markdown_escape(row.get('title'))} "
                f"chunk={row.get('chunk_id')} p.{row.get('page')} "
                f"（{_markdown_escape(row.get('section'))}）"
            )
        lines.append("")
    else:
        lines += [f"## {labels['sources']}", "", f"- {labels['no_sources']}", ""]

    refs = data.get("reference_candidates") or []
    if refs:
        lines += [f"## {labels['references']}", ""]
        for ref in refs:
            suffix = f"，{ref.get('year')}" if ref.get("year") else ""
            arxiv = f"，arXiv:{ref.get('arxiv_id')}" if ref.get("arxiv_id") else ""
            lines.append(f"- 《{_markdown_escape(ref.get('title'))}》（{ref.get('name')}{suffix}{arxiv}）")
        lines.append("")
    if data.get("gaps"):
        suffix = " / Notes" if lang == "en" else " / 说明"
        lines += [f"## {labels['gaps']}{suffix}", ""]
        for gap in data.get("gaps") or []:
            lines.append(f"- {gap.get('section')}：{gap.get('reason')}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def make_framework_tool(registry: ToolRegistry, index: Any) -> None:
    def handler(args: dict) -> dict:
        return build_paper_framework(
            index,
            topic=str(args.get("topic") or ""),
            language=str(args.get("language") or "zh"),
            paper=str(args.get("paper") or ""),
            max_sources=int(args.get("max_sources") or 8),
        )

    registry.register(
        ToolSpec(
            name="paper_framework",
            description=(
                "根据本地 20 篇语料检索结果生成无幻觉论文框架草稿："
                "题目候选、章节写作要点、原文证据、待补充项与本地参考文献候选。"
                "不调用生成模型编造文献或结果。"
            ),
            parameters=object_schema(
                {
                    "topic": {"type": "string", "description": "论文主题/研究问题，最多 300 字符"},
                    "language": {"type": "string", "enum": ["zh", "en"]},
                    "paper": {"type": "string", "description": "可选：聚焦某一篇本地论文"},
                    "max_sources": {"type": "integer", "minimum": 3, "maximum": 12},
                },
                required=["topic"],
            ),
            handler=handler,
            read_only=True,
        )
    )


def make_translation_tool(registry: ToolRegistry, provider: Any = None) -> None:
    def handler(args: dict) -> dict:
        if provider is None:
            raise ToolError("未配置可用的翻译模型")
        direction = str(args.get("direction") or "en-zh")
        if direction not in ("en-zh", "zh-en"):
            raise ToolError("direction 只能是 en-zh 或 zh-en")
        try:
            source = clean_academic_text(str(args.get("text") or ""))
            result = translate_academic_text(
                provider,
                source,
                direction=direction,
                paper_title=str(args.get("paper_title") or ""),
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        except Exception as exc:
            raise ToolError(f"学术翻译失败：{exc}") from exc
        return result

    registry.register(
        ToolSpec(
            name="academic_translate",
            description=(
                "翻译整段/多段学术文本（en-zh 或 zh-en），保留段落、Markdown、公式、"
                "数字和引用标记；只输出译文。"
            ),
            parameters=object_schema(
                {
                    "text": {"type": "string", "description": f"待翻译文本，最多 {ACADEMIC_MAX_CHARS} 字符"},
                    "direction": {"type": "string", "enum": ["en-zh", "zh-en"]},
                    "paper_title": {"type": "string", "description": "可选：论文标题，用于术语上下文"},
                },
                required=["text"],
            ),
            handler=handler,
            read_only=True,
        )
    )


def register_writing_tools(registry: ToolRegistry, index: Any, provider: Any = None) -> None:
    """注册写作工具；provider 用于 academic_translate。"""
    make_framework_tool(registry, index)
    make_translation_tool(registry, provider)
