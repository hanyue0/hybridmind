"""Agent 执行器：plan → tool_call → tool_result → synthesis → done。

SSE 事件协议（D2 前端直接消费）：
- ``plan``：本次任务的意图与步骤；
- ``tool_call`` / ``tool_result``：每一步的工具名、参数、耗时与结果；
- ``synthesis_start``：进入答案合成；
- ``token``：逐 token 流式答案；
- ``error``：某一阶段失败（不会静默断流）；
- ``done``：最终答案、引用、Guardrails 校验与完整 plan。

D1 的执行器是同步生成器；D2 可把工具循环升级成「模型决定下一步」，
但事件协议不变，前端与审计日志不需要重写。
"""

from __future__ import annotations

import time
from typing import List, Optional

from ..tools.base import ToolRegistry, ToolResult
from .guardrails import inspect_question, refusal_events
from .models import AgentPlan
from .planner import RuleBasedPlanner
from .synthesizer import EvidenceSynthesizer


class AgentRuntime:
    planner_mode = "rule"

    def __init__(
        self,
        registry: ToolRegistry,
        planner: Optional[RuleBasedPlanner] = None,
        synthesizer: Optional[EvidenceSynthesizer] = None,
        max_tool_steps: int = 6,
    ) -> None:
        self.registry = registry
        self.planner = planner or RuleBasedPlanner(registry.names())
        self.synthesizer = synthesizer or EvidenceSynthesizer()
        self.max_tool_steps = max_tool_steps

    # ---------- 流式 ----------
    def stream(self, question: str, max_tokens: int = 512):
        started = time.perf_counter()
        question = (question or "").strip()
        input_guard = inspect_question(question)
        if input_guard["blocked"]:
            for event in refusal_events(question, input_guard):
                yield event
            return
        try:
            plan: AgentPlan = self.planner.plan(question)
        except Exception as exc:  # 规划器异常也要给出可解释的 done
            yield {"type": "error", "stage": "plan", "detail": f"{type(exc).__name__}: {exc}"}
            plan = AgentPlan(goal=question, intent="qa", reasoning="规划失败，降级为直接回答", steps=[])
        yield {"type": "plan", "plan": plan.to_dict()}

        observations: List[dict] = []
        trace: List[dict] = []
        tool_steps = [step for step in plan.steps if step.kind == "tool"]
        for step in tool_steps[: self.max_tool_steps]:
            step.status = "running"
            yield {
                "type": "tool_call",
                "step_id": step.step_id,
                "title": step.title,
                "tool": step.tool,
                "arguments": step.arguments,
            }
            result: ToolResult = self.registry.execute(step.tool or "", step.arguments)
            step.status = "done" if result.ok else "error"
            observations.append(
                {"step_id": step.step_id, "tool": step.tool, "ok": result.ok,
                 "data": result.data, "error": result.error}
            )
            trace.append(
                {"step_id": step.step_id, "tool": step.tool, "ok": result.ok,
                 "elapsed_ms": result.elapsed_ms, "error": result.error}
            )
            yield {
                "type": "tool_result",
                "step_id": step.step_id,
                "tool": step.tool,
                "ok": result.ok,
                "elapsed_ms": result.elapsed_ms,
                "data": result.data,
                "error": result.error,
            }

        synthesis_steps = [step for step in plan.steps if step.kind == "synthesis"]
        synth_step = synthesis_steps[0] if synthesis_steps else None
        if synth_step:
            synth_step.status = "running"
        yield {
            "type": "synthesis_start",
            "step_id": synth_step.step_id if synth_step else "",
            "observation_count": len(observations),
        }

        final: Optional[dict] = None
        try:
            for event in self.synthesizer.stream_answer(question, observations, max_tokens=max_tokens):
                if event.get("type") == "delta":
                    yield {"type": "token", "text": event.get("text", "")}
                elif event.get("type") == "result":
                    final = event
                elif event.get("type") == "error":
                    yield event
        except Exception as exc:  # 合成器兜底，确保连接仍以 done 收尾
            yield {"type": "error", "stage": "synthesis", "detail": f"{type(exc).__name__}: {exc}"}
            final = {"answer": "", "model": "error", "usage": {}, "citations": [],
                     "guardrails": {}, "evidence": []}

        if final is None:
            final = {"answer": "", "model": "none", "usage": {}, "citations": [],
                     "guardrails": {}, "evidence": []}
        if synth_step:
            synth_step.status = "done" if final.get("answer") else "error"

        done = {
            "type": "done",
            "question": question,
            "answer": final.get("answer", ""),
            "model": final.get("model", ""),
            "planner": self.planner_mode,
            "usage": final.get("usage", {}),
            "citations": final.get("citations", []),
            "guardrails": {**(final.get("guardrails") or {}), "input": input_guard},
            "evidence": final.get("evidence", []),
            "plan": plan.to_dict(),
            "tool_trace": trace,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
        }
        yield done

    # ---------- 一次性结果（测试/命令行） ----------
    def run(self, question: str, max_tokens: int = 512) -> dict:
        tokens: List[str] = []
        done: Optional[dict] = None
        errors: List[dict] = []
        events: List[dict] = []
        for event in self.stream(question, max_tokens=max_tokens):
            events.append(event)
            if event.get("type") == "token":
                tokens.append(event.get("text", ""))
            elif event.get("type") == "done":
                done = event
            elif event.get("type") == "error":
                errors.append(event)
        result = dict(done or {})
        result.setdefault("answer", "".join(tokens))
        result["errors"] = errors
        result["events"] = [event.get("type") for event in events]
        return result
