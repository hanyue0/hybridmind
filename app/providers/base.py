"""推理后端抽象：本地与云端对上层完全同构，路由层才可能无感切换。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Protocol, Sequence


@dataclass
class ToolCall:
    """OpenAI/DeepSeek Function Calling 的一次工具调用。"""

    id: str
    name: str
    arguments: str = "{}"

    def to_message(self) -> dict:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass
class Generation:
    text: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    cost_cny: float = 0.0
    tool_calls: List[ToolCall] = field(default_factory=list)


class Provider(Protocol):
    name: str

    def generate(
        self,
        messages: Sequence[dict],
        max_tokens: int = 512,
        temperature: float = 0.2,
    ) -> Generation: ...


class ProviderError(RuntimeError):
    """统一的推理异常，便于路由层做降级与兜底。"""
