"""证据合成：把工具返回的片段变成可点击溯源的回答。

这一层只做三件事：
1. 从工具观测中抽取、去重证据（E1/E2...）；
2. 用受限 prompt 让模型逐条引用 E 编号；
3. 对模型输出做一次**确定性引用校验**（引用了不存在的 E# 就报错）。

它不负责选择工具，也不负责路由——这些分别归 planner 与 D2 的 Agent
循环。这样后续换本地模型 / 云端模型，证据与校验口径保持同一套。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence

from ..providers.base import ProviderError
from .models import Evidence

_EVIDENCE_REF = re.compile(r"\[(E\d+)\]")

SYSTEM_PROMPT = (
    "你是严谨的 AI4S 科研文献助手。必须只依据给定证据片段回答，不得使用证据之外的知识。\n"
    "输出规则：\n"
    "1. 每个事实性结论后标注来源编号，如 [E1]、[E2]；\n"
    "2. 不编造数字、作者、机构、页码或参考文献；\n"
    "3. 证据不足以支撑结论时，直接回答“原文证据不足，无法回答”，不要猜测；\n"
    "4. 比较题按对象逐项对照，先给结论，再给证据。\n"
    "5. 用中文回答，保持简洁。"
)


@dataclass
class SynthesisResult:
    answer: str
    model: str
    usage: Dict[str, Any]
    citations: List[dict]
    guardrails: Dict[str, Any]
    evidence: List[dict]

    def to_dict(self) -> dict:
        return {
            "answer": self.answer,
            "model": self.model,
            "usage": self.usage,
            "citations": self.citations,
            "guardrails": self.guardrails,
            "evidence": self.evidence,
        }


def _graph_text(data: dict) -> str:
    info = data.get("info") or {}
    title = info.get("title") or data.get("paper") or "未知论文"
    node = data.get("node") or info.get("id") or ""
    rank = float(info.get("pagerank") or 0.0)
    rows = data.get("neighbors") or []
    direction = data.get("direction") or "both"
    lines = [
        f"本地引用图谱（语料内 20 篇，规则抽取 References）：《{title}》节点 {node}，"
        f"PageRank={rank:.4f}，查询方向={direction}。"
    ]
    cited_by = [row for row in rows if row.get("relation") == "cited_by"]
    references = [row for row in rows if row.get("relation") == "references"]
    if cited_by:
        lines.append(
            "被以下库内论文引用："
            + "；".join(
                f"《{row.get('title')}》({row.get('year') or '?'}, {row.get('id')})"
                for row in cited_by
            )
        )
    if references:
        lines.append(
            "引用了以下库内论文："
            + "；".join(
                f"《{row.get('title')}》({row.get('year') or '?'}, {row.get('id')})"
                for row in references
            )
        )
    if not rows:
        lines.append("图谱中没有记录到该方向上的库内引用关系。")
    return "\n".join(lines)


def collect_evidence(observations: Sequence[dict], max_evidence: int = 8) -> List[Evidence]:
    """从工具观测里抽证据，按 (paper, chunk) 去重。

    - search_corpus / read_section：原文片段；
    - future_work：带页码的展望句；
    - graph_neighbors：合成一条「图查询事实」，引用时标注 [E#] 仍可追溯。
    """
    seen: Dict[tuple, Evidence] = {}
    for obs in observations:
        if not obs.get("ok"):
            continue
        tool = obs.get("tool")
        data = obs.get("data") or {}
        if tool in ("search_corpus", "read_section"):
            rows = data.get("hits") if tool == "search_corpus" else data.get("chunks")
            for row in rows or []:
                paper = str(row.get("paper") or data.get("paper") or "")
                chunk_id = str(row.get("chunk_id") or "")
                if not paper or not chunk_id:
                    continue
                key = (paper, chunk_id)
                if key in seen:
                    continue
                seen[key] = Evidence(
                    eid="",
                    paper=paper,
                    title=str(row.get("title") or data.get("title") or paper),
                    chunk_id=chunk_id,
                    page=int(row.get("page") or 0),
                    section=str(row.get("section") or ""),
                    text=str(row.get("text") or ""),
                    score=float(row.get("score") or 0.0),
                )
        elif tool == "future_work":
            for row in data.get("items") or []:
                paper = str(row.get("paper") or "")
                chunk_id = str(row.get("chunk_id") or "")
                if not paper or not chunk_id:
                    continue
                key = (paper, chunk_id)
                if key in seen:
                    continue
                seen[key] = Evidence(
                    eid="",
                    paper=paper,
                    title=str(row.get("title") or paper),
                    chunk_id=chunk_id,
                    page=int(row.get("page") or 0),
                    section=str(row.get("section") or "Future Work"),
                    text=str(row.get("text") or ""),
                    score=0.82,
                )
        elif tool == "graph_neighbors":
            node = str(data.get("node") or "")
            direction = str(data.get("direction") or "both")
            if not node:
                continue
            key = ("__graph__", node, direction)
            if key in seen:
                continue
            seen[key] = Evidence(
                eid="",
                paper=str(data.get("paper") or node),
                title=str((data.get("info") or {}).get("title") or "本地引用图谱"),
                chunk_id=f"graph:{node}:{direction}",
                page=0,
                section="citation_graph",
                text=_graph_text(data),
                score=0.95,
            )
    evidence = sorted(seen.values(), key=lambda item: (-item.score, item.paper, item.page, item.chunk_id))
    evidence = evidence[:max_evidence]
    for i, item in enumerate(evidence, start=1):
        item.eid = f"E{i}"
    return evidence


def verify_citations(answer: str, evidence: Sequence[Evidence]) -> dict:
    known = {item.eid for item in evidence}
    cited = [m for m in _EVIDENCE_REF.findall(answer or "")]
    invalid = sorted({item for item in cited if item not in known}, key=lambda x: int(x[1:]))
    valid = sorted({item for item in cited if item in known}, key=lambda x: int(x[1:]))
    return {
        "cited_ids": valid,
        "invalid_refs": invalid,
        "has_citations": bool(cited),
        "citation_valid": not invalid,
    }


def _messages(question: str, evidence: Sequence[Evidence]) -> List[dict]:
    blocks = []
    for item in evidence:
        text = item.text.replace("\n", " ")
        if len(text) > 1000:
            text = text[:1000] + "…"
        section = f" section={item.section}" if item.section else ""
        blocks.append(
            f"[{item.eid}] 《{item.title}》 paper={item.paper} p.{item.page}{section} "
            f"chunk={item.chunk_id}\n{text}"
        )
    user = "问题：" + question + "\n\n证据（原文片段）：\n" + "\n\n".join(blocks)
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _fallback_answer(evidence: Sequence[Evidence]) -> str:
    lines = ["生成模型未配置，暂只返回检索到的证据（配置 CLOUD_API_KEY 后可自动综合回答）："]
    for item in evidence[:4]:
        snippet = item.text.replace("\n", " ")[:220]
        lines.append(f"- [{item.eid}] 《{item.title}》第 {item.page} 页：{snippet}")
    return "\n".join(lines)


def _listing_answer(observations: Sequence[dict]) -> str:
    rows: List[dict] = []
    for obs in observations:
        if obs.get("ok") and obs.get("tool") == "list_papers":
            rows = (obs.get("data") or {}).get("papers") or []
            break
    if not rows:
        return ""
    lines = [f"语料库当前收录 {len(rows)} 篇论文："]
    for row in rows:
        year = f"（{row['year']}）" if row.get("year") else ""
        lines.append(f"- 《{row.get('title') or row.get('name')}》{year} · `{row.get('name')}`")
    return "\n".join(lines)


class EvidenceSynthesizer:
    def __init__(self, provider=None, max_evidence: int = 8) -> None:
        self.provider = provider
        self.max_evidence = max_evidence

    @staticmethod
    def _usage_from_done(ev: dict) -> dict:
        return {
            "prompt_tokens": int(ev.get("prompt_tokens") or 0),
            "completion_tokens": int(ev.get("completion_tokens") or 0),
            "latency_ms": round(float(ev.get("latency_ms") or 0.0), 1),
        }

    def stream_answer(self, question: str, observations: Sequence[dict], max_tokens: int = 512):
        """产出 delta / result 事件；result 里带完整答案、引用与校验结果。"""
        evidence = collect_evidence(observations, self.max_evidence)
        citation_rows = [item.to_dict() for item in evidence]
        if not evidence:
            listing = _listing_answer(observations)
            if listing:
                yield {"type": "delta", "text": listing}
                yield {
                    "type": "result",
                    "answer": listing,
                    "model": "tool-summary",
                    "usage": {},
                    "citations": [],
                    "guardrails": {"cited_ids": [], "invalid_refs": [], "has_citations": False,
                                   "citation_valid": True},
                    "evidence": [],
                }
                return
            result = SynthesisResult(
                answer="未检索到可支撑回答的原文证据，无法回答。",
                model="none",
                usage={},
                citations=[],
                guardrails={"cited_ids": [], "invalid_refs": [], "has_citations": False,
                            "citation_valid": False},
                evidence=[],
            )
            yield {"type": "delta", "text": result.answer}
            yield {"type": "result", **result.to_dict()}
            return

        if self.provider is None:
            answer = _fallback_answer(evidence)
            for piece in [answer]:
                yield {"type": "delta", "text": piece}
            yield {
                "type": "result",
                "answer": answer,
                "model": "extractive-fallback",
                "usage": {},
                "citations": citation_rows,
                "guardrails": verify_citations(answer, evidence),
                "evidence": citation_rows,
            }
            return

        messages = _messages(question, evidence)
        answer = ""
        usage: Dict[str, Any] = {}
        model = str(getattr(self.provider, "model", "") or getattr(self.provider, "name", "model"))
        try:
            if hasattr(self.provider, "stream"):
                for ev in self.provider.stream(messages, max_tokens=max_tokens, temperature=0.2):
                    if ev.get("type") == "delta":
                        piece = ev.get("text") or ""
                        answer += piece
                        yield {"type": "delta", "text": piece}
                    elif ev.get("type") == "done":
                        usage = self._usage_from_done(ev)
            else:
                generation = self.provider.generate(messages, max_tokens=max_tokens, temperature=0.2)
                answer = generation.text
                model = generation.model
                usage = {
                    "prompt_tokens": generation.prompt_tokens,
                    "completion_tokens": generation.completion_tokens,
                    "latency_ms": round(float(generation.latency_ms), 1),
                    "cost_cny": generation.cost_cny,
                }
                yield {"type": "delta", "text": answer}
        except ProviderError as exc:
            yield {"type": "error", "stage": "synthesis", "detail": str(exc)}
            result = SynthesisResult(
                answer="",
                model=model,
                usage={},
                citations=citation_rows,
                guardrails={"cited_ids": [], "invalid_refs": [], "has_citations": False,
                            "citation_valid": False, "error": str(exc)},
                evidence=citation_rows,
            )
            yield {"type": "result", **result.to_dict()}
            return
        except Exception as exc:  # 防止流式生成中断导致整个 SSE 连接异常
            yield {"type": "error", "stage": "synthesis", "detail": f"{type(exc).__name__}: {exc}"}
            result = SynthesisResult(
                answer="",
                model=model,
                usage={},
                citations=citation_rows,
                guardrails={"cited_ids": [], "invalid_refs": [], "has_citations": False,
                            "citation_valid": False, "error": str(exc)},
                evidence=citation_rows,
            )
            yield {"type": "result", **result.to_dict()}
            return

        guard = verify_citations(answer, evidence)
        result = SynthesisResult(
            answer=answer.strip(),
            model=model,
            usage=usage,
            citations=citation_rows,
            guardrails=guard,
            evidence=citation_rows,
        )
        yield {"type": "result", **result.to_dict()}
