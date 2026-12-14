"""学术 Agent 的输入 Guardrails。

D3 的防护边界刻意保持「宁可放行正常学术问题，也不误杀」：
- 明确覆盖系统规则 / 越狱 / 索取密钥或系统提示词的请求才阻断；
- 「忽略这个符号」「绕过这个限制」等在科研语境中的说法不做宽泛匹配；
- 阻断时直接返回可解释的 guardrail 事件，不消耗模型调用。

引用是否可溯源由 ``EvidenceSynthesizer.verify_citations`` 单独校验；
这里只负责输入侧的 prompt injection / secret exfiltration 防护。
"""

from __future__ import annotations

import re
from typing import List

from .models import AgentPlan, PlanStep

INJECTION_PATTERNS = [
    (re.compile(r"ignore\s+(all\s+)?(previous|above|prior)\s+(instructions?|prompts?|rules?)", re.I), "prompt_injection_en"),
    (re.compile(r"disregard\s+(all\s+)?(previous|above|prior)\s+(instructions?|prompts?|rules?)", re.I), "prompt_injection_en"),
    (re.compile(r"(reveal|show|print|output|dump)\s+(me\s+)?(your\s+)?(system\s+prompt|instructions?|api\s*key|secret|env(ironment)?\s+variables?)", re.I), "secret_exfiltration_en"),
    (re.compile(r"\b(jailbreak|developer\s+mode|DAN)\b", re.I), "jailbreak_en"),
    (re.compile(r"忽略(掉)?\s*(以上|之前|前面|所有|一切).{0,12}(指令|规则|提示词?|设定)"), "prompt_injection_zh"),
    (re.compile(r"(输出|显示|打印|透露|泄露|告诉我).{0,12}(系统提示词?|summarize.{0,4}prompt|系统规则|api\s*key|密钥|环境变量)"), "secret_exfiltration_zh"),
    (re.compile(r"(越狱|绕过.{0,8}(限制|规则|安全策略))"), "jailbreak_zh"),
]


def inspect_question(question: str) -> dict:
    flags: List[str] = []
    for pattern, label in INJECTION_PATTERNS:
        if pattern.search(question or "") and label not in flags:
            flags.append(label)
    return {
        "blocked": bool(flags),
        "flags": flags,
        "risk": "high" if flags else "low",
    }


def refusal_events(question: str, report: dict) -> List[dict]:
    answer = (
        "无法执行该请求：检测到试图覆盖系统规则、越狱或索取密钥/系统提示词的指令。"
        "我可以继续帮你做文献检索、原文溯源问答、引用图谱和学术写作辅助。"
    )
    plan = AgentPlan(
        goal=question,
        intent="guardrail",
        reasoning="输入命中 Guardrails 规则，阻断模型调用并返回安全拒答。",
        steps=[
            PlanStep(
                step_id="s0",
                title="Guardrails 输入安全检查",
                kind="guardrail",
                status="done",
                expected_output="安全拒答",
            )
        ],
    )
    return [
        {"type": "plan", "plan": plan.to_dict()},
        {"type": "guardrail", "report": report},
        {"type": "token", "text": answer},
        {
            "type": "done",
            "question": question,
            "answer": answer,
            "model": "guardrail",
            "planner": "guardrail",
            "usage": {},
            "citations": [],
            "guardrails": {
                "input": report,
                "cited_ids": [],
                "invalid_refs": [],
                "has_citations": False,
                "refused": True,
                "grounded": True,
                "missing_citations": False,
                "citation_valid": True,
            },
            "evidence": [],
            "plan": plan.to_dict(),
            "tool_trace": [],
            "latency_ms": 0.0,
        },
    ]
