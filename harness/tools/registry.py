"""工具注册表: 参数校验, 异常隔离与统一错误结果."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harness.protocol import JSONDict, Tool, ToolResult, ToolSchema


def _type_matches(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "null":
        return value is None
    return True


def _validate_object(schema: ToolSchema, arguments: JSONDict) -> str | None:
    if schema.get("type") == "object" and not isinstance(arguments, dict):
        return "arguments must be object"
    required = schema.get("required", [])
    if isinstance(required, list):
        for key in required:
            if isinstance(key, str) and key not in arguments:
                return f"missing required argument: {key}"
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        return None
    if schema.get("additionalProperties") is False:
        extra = set(arguments) - set(properties)
        if extra:
            return f"unknown arguments: {sorted(extra)}"
    for key, value in arguments.items():
        spec = properties.get(key)
        if not isinstance(spec, dict):
            continue
        expected = spec.get("type")
        if isinstance(expected, str) and not _type_matches(value, expected):
            return f"argument {key} must be {expected}"
    return None


def _failure(code: str, message: str) -> ToolResult:
    return ToolResult(
        ok=False,
        output="",
        error=message,
        error_code=code,
        stderr="",
        exit_code=None,
        timed_out=False,
        signal=None,
        truncated=False,
        duration=0.0,
        bytes_count=0,
    )


class DefaultToolRegistry:
    """ToolRegistry 实现, 保证 dispatch 不抛异常."""

    workspace_root: Path
    """工具共享的工作目录."""
    tool_timeout: float
    """bash 工具超时秒数."""
    stdout_limit_bytes: int
    """stdout 截断字节上限."""
    stderr_limit_bytes: int
    """stderr 截断字节上限."""
    _tools: dict[str, Tool]
    """已注册工具按名称索引."""

    def __init__(
        self,
        workspace_root: Path,
        *,
        tool_timeout: float,
        stdout_limit_bytes: int,
        stderr_limit_bytes: int,
    ) -> None:
        self.workspace_root = workspace_root
        self.tool_timeout = tool_timeout
        self.stdout_limit_bytes = stdout_limit_bytes
        self.stderr_limit_bytes = stderr_limit_bytes
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        """注册工具, 同名覆盖."""
        self._tools[tool.name] = tool

    def dispatch(self, name: str, arguments: JSONDict) -> ToolResult:
        """分发调用: 未注册, 参数非法和执行异常均转为 ToolResult."""
        tool = self._tools.get(name)
        if tool is None:
            return _failure("unknown_tool", f"unknown tool: {name}")
        issue = _validate_object(tool.schema, arguments)
        if issue is not None:
            return _failure("invalid_arguments", issue)
        try:
            return tool.execute(arguments)
        except Exception as exc:  # 工具实现异常统一隔离, 由模型纠错
            return _failure("tool_exception", f"{type(exc).__name__}: {exc}")

    def schemas(self) -> list[ToolSchema]:
        """返回全部已注册工具的 schema, 确保带工具名."""
        schemas: list[ToolSchema] = []
        for tool in self._tools.values():
            schema = dict(tool.schema)
            schema.setdefault("name", tool.name)
            schemas.append(schema)
        return schemas
