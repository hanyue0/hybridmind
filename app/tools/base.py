"""工具注册表：Agent 与真实函数之间唯一的边界。

设计对齐 OpenAI / DeepSeek 的 Function Calling 协议：
- ``ToolSpec.parameters`` 是 JSON Schema，可以直接塞进 ``tools`` 参数；
- 每个工具只接收一个 dict、返回一个 dict，方便序列化、审计与单测；
- 任何工具异常都在注册表内转成 ``ToolResult(ok=False)``，不会把整次请求打挂。

D1 先把协议和错误边界搭好；外部 API、CSV、GitHub 等工具在 D2/D3 注册即可，
编排层不需要认识具体工具名。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional

ToolHandler = Callable[[Dict[str, Any]], Dict[str, Any]]
_JSON_TYPES = {
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "array": list,
    "object": dict,
}


class ToolError(RuntimeError):
    """工具的业务性错误（参数不合法、论文不存在等）。"""


@dataclass
class ToolResult:
    ok: bool
    data: Dict[str, Any]
    error: str = ""
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "data": self.data,
            "error": self.error,
            "elapsed_ms": self.elapsed_ms,
        }


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: Dict[str, Any]
    handler: ToolHandler
    read_only: bool = True

    def to_openai_tool(self) -> dict:
        """转换成 chat.completions 的 ``tools`` 条目。"""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def describe(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
            "read_only": self.read_only,
        }


def _check_value(value: Any, schema: Dict[str, Any]) -> Optional[str]:
    expected = schema.get("type")
    if expected in _JSON_TYPES and not isinstance(value, _JSON_TYPES[expected]):
        return f"类型应为 {expected}"
    if expected == "integer" and isinstance(value, bool):
        return "类型应为 integer"
    if expected == "number" and isinstance(value, bool):
        return "类型应为 number"
    if "minimum" in schema and isinstance(value, (int, float)) and value < schema["minimum"]:
        return f"不能小于 {schema['minimum']}"
    if "maximum" in schema and isinstance(value, (int, float)) and value > schema["maximum"]:
        return f"不能大于 {schema['maximum']}"
    if "enum" in schema and value not in schema["enum"]:
        return f"必须是 {schema['enum']} 之一"
    if expected == "array" and "items" in schema:
        for item in value:
            error = _check_value(item, schema["items"])
            if error:
                return error
    return None


def validate_arguments(schema: Dict[str, Any], arguments: Dict[str, Any]) -> None:
    """只做顶层参数校验，足够挡住模型最常见的「缺参 / 类型错」。"""
    if not isinstance(arguments, dict):
        raise ToolError("工具参数必须是 JSON 对象")
    required = schema.get("required") or []
    missing = [key for key in required if key not in arguments or arguments[key] in (None, "")]
    if missing:
        raise ToolError(f"缺少必需参数：{', '.join(missing)}")
    properties = schema.get("properties") or {}
    if schema.get("additionalProperties") is False:
        unknown = [key for key in arguments if key not in properties]
        if unknown:
            raise ToolError(f"不支持的参数：{', '.join(unknown)}")
    for key, value in arguments.items():
        if key not in properties:
            continue
        error = _check_value(value, properties[key])
        if error:
            raise ToolError(f"参数 {key} {error}")


class ToolRegistry:
    def __init__(self, specs: Optional[Iterable[ToolSpec]] = None) -> None:
        self._tools: Dict[str, ToolSpec] = {}
        for spec in specs or []:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"工具已注册：{spec.name}")
        self._tools[spec.name] = spec

    def names(self) -> List[str]:
        return sorted(self._tools)

    def specs(self) -> List[ToolSpec]:
        return [self._tools[name] for name in self.names()]

    def openai_tools(self) -> List[dict]:
        return [spec.to_openai_tool() for spec in self.specs()]

    def describe(self) -> List[dict]:
        return [spec.describe() for spec in self.specs()]

    def execute(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> ToolResult:
        started = time.perf_counter()
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(False, {}, f"未知工具：{name}", 0.0)
        args = arguments or {}
        try:
            validate_arguments(spec.parameters, args)
            data = spec.handler(args)
            if not isinstance(data, dict):
                raise ToolError("工具返回值必须是 dict")
            return ToolResult(True, data, "", round((time.perf_counter() - started) * 1000, 1))
        except ToolError as exc:
            return ToolResult(False, {}, str(exc), round((time.perf_counter() - started) * 1000, 1))
        except Exception as exc:  # 工具内部错误不能击穿 Agent
            return ToolResult(False, {}, f"{type(exc).__name__}: {exc}", round((time.perf_counter() - started) * 1000, 1))


def object_schema(properties: Dict[str, Any], required: Optional[List[str]] = None) -> Dict[str, Any]:
    """构造顶层 JSON Schema 的小工具，避免每个工具手写重复结构。"""
    return {
        "type": "object",
        "properties": properties,
        "required": required or [],
        "additionalProperties": False,
    }
