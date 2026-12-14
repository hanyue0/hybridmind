"""Agent 的数据结构：计划、步骤与事件都保持纯 JSON 可序列化。

前端「思考过程」面板、SSE 审计日志和离线评测读的是同一份结构，
避免出现「界面显示的规划」与「实际调用的工具」不一致。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class PlanStep:
    step_id: str
    title: str
    kind: str = "tool"                 # tool | synthesis
    tool: Optional[str] = None
    arguments: Dict[str, Any] = field(default_factory=dict)
    status: str = "pending"            # pending | running | done | error
    expected_output: str = ""

    def to_dict(self) -> dict:
        return {
            "step_id": self.step_id,
            "title": self.title,
            "kind": self.kind,
            "tool": self.tool,
            "arguments": self.arguments,
            "status": self.status,
            "expected_output": self.expected_output,
        }


@dataclass
class AgentPlan:
    goal: str
    intent: str
    reasoning: str
    steps: List[PlanStep] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "goal": self.goal,
            "intent": self.intent,
            "reasoning": self.reasoning,
            "steps": [step.to_dict() for step in self.steps],
        }


@dataclass
class Evidence:
    eid: str
    paper: str
    title: str
    chunk_id: str
    page: int
    section: str
    text: str
    score: float = 0.0

    def to_dict(self) -> dict:
        return {
            "id": self.eid,
            "paper": self.paper,
            "title": self.title,
            "chunk_id": self.chunk_id,
            "page": self.page,
            "section": self.section,
            "score": round(float(self.score), 4),
        }
