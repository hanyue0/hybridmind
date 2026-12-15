"""Function Calling Agent：模型在多轮工具结果之间自主决定下一步。

相比 ``AgentRuntime`` 的规则计划：
- 规则版先定死 1–2 个步骤，模型不参与选工具；
- 本模块把工具 JSON Schema 交给 DeepSeek/OpenAI 兼容模型，模型看完
  ``search_corpus`` 返回的 paper name 后，可以继续调用 ``read_section``、
  ``graph_neighbors`` 或 ``future_work``；
- 规划阶段不直接让模型答正文，工具证据收集完后仍由 ``EvidenceSynthesizer``
  做受限生成、逐句 [E#] 引用与确定性引用校验。

云端不可用 / 模型不支持 tools / 第一轮没有成功工具结果时，自动回退到
D1 的规则执行器（事件协议不变）。
"""

from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from ..providers.base import ToolCall
from ..tools.base import ToolRegistry, ToolResult
from .guardrails import inspect_question, refusal_events
from .models import AgentPlan, PlanStep
from .planner import RuleBasedPlanner, classify_intent
from .synthesizer import EvidenceSynthesizer

PLANNER_SYSTEM_PROMPT = (
    "你是 HybridMind 科研文献 Agent 的规划器。你必须使用提供的工具获取证据，"
    "不能直接凭记忆回答用户。\n"
    "工作方式：读完用户问题后选择工具；工具结果会以 tool 消息返回；"
    "如果检索结果给出了 paper name，可以继续用 read_section / graph_neighbors / "
    "future_work 深入读取。需要领域综述或研究现状总结时优先调用 survey。"
    "每轮最多选择 4 个工具调用。\n"
    "当证据已足够，停止调用工具并输出 READY。不要输出最终答案，"
    "执行器会在工具阶段结束后统一综合答案。"
)


class FunctionCallingRuntime:
    planner_mode = "function_calling"

    def __init__(
        self,
        registry: ToolRegistry,
        provider,
        synthesizer: Optional[EvidenceSynthesizer] = None,
        max_rounds: int = 3,
        max_calls_per_round: int = 4,
    ) -> None:
        self.registry = registry
        self.provider = provider
        self.synthesizer = synthesizer or EvidenceSynthesizer(provider)
        self.max_rounds = max_rounds
        self.max_calls_per_round = max_calls_per_round

    # ---------- 单步执行 ----------
    def _run_step(
        self,
        step: PlanStep,
        observations: List[dict],
        trace: List[dict],
        forced_error: str = "",
    ) -> tuple[List[dict], ToolResult]:
        events: List[dict] = [
            {
                "type": "tool_call",
                "step_id": step.step_id,
                "title": step.title,
                "tool": step.tool,
                "arguments": step.arguments,
            }
        ]
        step.status = "running"
        if forced_error:
            result = ToolResult(False, {}, forced_error, 0.0)
        else:
            result = self.registry.execute(step.tool or "", step.arguments)
        step.status = "done" if result.ok else "error"
        observations.append(
            {
                "step_id": step.step_id,
                "tool": step.tool,
                "ok": result.ok,
                "data": result.data,
                "error": result.error,
            }
        )
        trace.append(
            {
                "step_id": step.step_id,
                "tool": step.tool,
                "ok": result.ok,
                "elapsed_ms": result.elapsed_ms,
                "error": result.error,
            }
        )
        events.append(
            {
                "type": "tool_result",
                "step_id": step.step_id,
                "tool": step.tool,
                "ok": result.ok,
                "elapsed_ms": result.elapsed_ms,
                "data": result.data,
                "error": result.error,
            }
        )
        return events, result

    @staticmethod
    def _tool_message(call: ToolCall, result: ToolResult) -> dict:
        content = json.dumps(
            {"ok": result.ok, "data": result.data, "error": result.error},
            ensure_ascii=False,
        )
        if len(content) > 12000:
            content = content[:12000] + "…[truncated]"
        return {"role": "tool", "tool_call_id": call.id, "content": content}

    # ---------- 规则回退 ----------
    def _fallback_steps(self, question: str, plan: AgentPlan, start_index: int) -> List[PlanStep]:
        fallback = RuleBasedPlanner(self.registry.names()).plan(question)
        new_steps: List[PlanStep] = []
        for raw in fallback.steps:
            if raw.kind != "tool":
                continue
            raw.step_id = f"s{start_index + len(new_steps)}"
            plan.steps.append(raw)
            new_steps.append(raw)
        plan.reasoning = "模型未给出可用工具计划，已回退到可解释规则规划。"
        return new_steps

    # ---------- 流式 ----------
    def stream(self, question: str, max_tokens: int = 512):
        started = time.perf_counter()
        question = (question or "").strip()
        input_guard = inspect_question(question)
        if input_guard["blocked"]:
            for event in refusal_events(question, input_guard):
                yield event
            return
        plan = AgentPlan(
            goal=question,
            intent=classify_intent(question),
            reasoning="Function Calling 动态规划：模型根据工具结果决定下一步。",
            steps=[
                PlanStep(
                    step_id="s0",
                    title="模型自主规划工具调用",
                    kind="planning",
                    status="running",
                    expected_output="由模型选择工具并多轮补齐证据",
                )
            ],
        )
        yield {"type": "plan", "plan": plan.to_dict()}

        messages: List[dict] = [
            {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
            {"role": "user", "content": question},
        ]
        observations: List[dict] = []
        trace: List[dict] = []
        planner_usage: Dict[str, Any] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "cost_cny": 0.0,
            "latency_ms": 0.0,
        }
        counter = 1

        for round_index in range(self.max_rounds):
            try:
                generation = self.provider.generate(
                    messages,
                    max_tokens=512,
                    temperature=0.0,
                    tools=self.registry.openai_tools(),
                    tool_choice="auto",
                )
            except Exception as exc:
                yield {
                    "type": "error",
                    "stage": "planning",
                    "detail": f"{type(exc).__name__}: {exc}",
                }
                break
            planner_usage["prompt_tokens"] += generation.prompt_tokens
            planner_usage["completion_tokens"] += generation.completion_tokens
            planner_usage["cost_cny"] += generation.cost_cny
            planner_usage["latency_ms"] += generation.latency_ms

            calls = list(generation.tool_calls or [])[: self.max_calls_per_round]
            if not calls:
                if round_index == 0:
                    yield {
                        "type": "error",
                        "stage": "planning",
                        "detail": "模型第一轮没有调用任何工具，回退规则规划。",
                    }
                break

            executed: List[ToolCall] = []
            for call in calls:
                step_id = f"s{counter}"
                counter += 1
                title = f"模型选择工具：{call.name}"
                parsed: Dict[str, Any] = {}
                forced_error = ""
                try:
                    raw_args = json.loads(call.arguments or "{}")
                    if not isinstance(raw_args, dict):
                        raise ValueError("参数不是 JSON 对象")
                    parsed = raw_args
                except Exception as exc:
                    forced_error = f"工具参数不是合法 JSON 对象：{exc}"
                step = PlanStep(
                    step_id=step_id,
                    title=title,
                    kind="tool",
                    tool=call.name,
                    arguments=parsed,
                    expected_output="模型自主选择的工具结果",
                )
                plan.steps.append(step)
                events, result = self._run_step(step, observations, trace, forced_error=forced_error)
                for event in events:
                    yield event
                messages.append({"role": "tool", "tool_call_id": call.id, "content": ""})
                messages[-1] = self._tool_message(call, result)
                executed.append(call)

            # 只把实际执行的 tool_calls 回填给模型，避免悬空 tool_call_id
            assistant_message = {
                "role": "assistant",
                "content": generation.text or "",
                "tool_calls": [call.to_message() for call in executed],
            }
            # 插到本轮 tool 消息之前（messages 末尾是本轮 k 条 tool 消息）
            insert_at = len(messages) - len(executed)
            messages.insert(max(0, insert_at), assistant_message)
            yield {"type": "plan_update", "plan": plan.to_dict()}

        plan.steps[0].status = "done"

        # 若模型没产出任何成功证据，用规则规划补齐，保证服务可用
        if not any(obs.get("ok") for obs in observations):
            fallback_steps = self._fallback_steps(question, plan, counter)
            for raw in fallback_steps:
                events, _ = self._run_step(raw, observations, trace)
                for event in events:
                    yield event
            if fallback_steps:
                counter += len(fallback_steps)
                yield {"type": "plan_update", "plan": plan.to_dict()}

        synth_step = PlanStep(
            step_id=f"s{counter}",
            title="基于证据合成答案",
            kind="synthesis",
            arguments={"question": question},
            expected_output="只用证据作答，并逐句标注 [E#] 编号",
        )
        plan.steps.append(synth_step)
        synth_step.status = "running"
        yield {"type": "plan_update", "plan": plan.to_dict()}
        yield {
            "type": "synthesis_start",
            "step_id": synth_step.step_id,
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
        except Exception as exc:
            yield {"type": "error", "stage": "synthesis", "detail": f"{type(exc).__name__}: {exc}"}
            final = {"answer": "", "model": "error", "usage": {}, "citations": [],
                     "guardrails": {}, "evidence": []}

        if final is None:
            final = {"answer": "", "model": "none", "usage": {}, "citations": [],
                     "guardrails": {}, "evidence": []}
        synth_step.status = "done" if final.get("answer") else "error"

        synth_usage = dict(final.get("usage") or {})
        usage = {
            "prompt_tokens": int(planner_usage["prompt_tokens"]) + int(synth_usage.get("prompt_tokens") or 0),
            "completion_tokens": int(planner_usage["completion_tokens"]) + int(synth_usage.get("completion_tokens") or 0),
            "cost_cny": round(float(planner_usage["cost_cny"]) + float(synth_usage.get("cost_cny") or 0.0), 6),
        }
        done = {
            "type": "done",
            "question": question,
            "answer": final.get("answer", ""),
            "model": final.get("model", ""),
            "planner": "function_calling",
            "usage": usage,
            "planner_usage": planner_usage,
            "citations": final.get("citations", []),
            "guardrails": {**(final.get("guardrails") or {}), "input": input_guard},
            "evidence": final.get("evidence", []),
            "plan": plan.to_dict(),
            "tool_trace": trace,
            "latency_ms": round((time.perf_counter() - started) * 1000.0, 1),
        }
        yield done

    # ---------- 一次性结果 ----------
    def run(self, question: str, max_tokens: int = 512) -> dict:
        tokens: List[str] = []
        done: Optional[dict] = None
        errors: List[dict] = []
        event_types: List[str] = []
        for event in self.stream(question, max_tokens=max_tokens):
            event_types.append(str(event.get("type")))
            if event.get("type") == "token":
                tokens.append(str(event.get("text", "")))
            elif event.get("type") == "done":
                done = event
            elif event.get("type") == "error":
                errors.append(event)
        result = dict(done or {})
        result.setdefault("answer", "".join(tokens))
        result["errors"] = errors
        result["events"] = event_types
        return result
