"""U-004/U-005: ToolRegistry 分发, submit 契约与 bash 执行边界."""

from __future__ import annotations

import signal
from pathlib import Path
from typing import Any

import pytest

from harness.protocol import JSONDict, ToolResult, ToolSchema
from harness.tools.bash import BashTool
from harness.tools.registry import DefaultToolRegistry
from harness.tools.submit import SubmitTool


class _EchoTool:
    """回显 text 参数的测试工具."""

    name = "echo"
    """工具名."""
    schema: ToolSchema = {
        "type": "object",
        "required": ["text"],
        "properties": {"text": {"type": "string"}},
        "additionalProperties": False,
    }
    """参数 JSON Schema."""

    def execute(self, arguments: JSONDict) -> ToolResult:
        return _result(output=str(arguments["text"]))


class _BrokenTool:
    """执行时主动抛异常的测试工具."""

    name = "broken"
    """工具名."""
    schema: ToolSchema = {"type": "object", "properties": {}}
    """参数 JSON Schema."""

    def execute(self, arguments: JSONDict) -> ToolResult:
        raise RuntimeError("boom")


def _result(**changes: Any) -> ToolResult:
    fields: dict[str, Any] = {
        "ok": True,
        "output": "",
        "error": None,
        "error_code": None,
        "stderr": "",
        "exit_code": None,
        "timed_out": False,
        "signal": None,
        "truncated": False,
        "duration": 0.0,
        "bytes_count": 0,
    }
    fields.update(changes)
    return ToolResult(**fields)


def _registry(tmp_path: Path) -> DefaultToolRegistry:
    registry = DefaultToolRegistry(
        tmp_path, tool_timeout=1.0, stdout_limit_bytes=1024, stderr_limit_bytes=1024
    )
    registry.register(_EchoTool())
    registry.register(_BrokenTool())
    return registry


def test_registry_dispatches_and_lists_schemas(tmp_path: Path) -> None:
    """U-004: 注册, schema 列表与正常分发."""
    registry = _registry(tmp_path)
    schemas = registry.schemas()
    assert len(schemas) == 2
    assert {schema["name"] for schema in schemas} == {"echo", "broken"}
    result = registry.dispatch("echo", {"text": "hi"})
    assert result.ok and result.output == "hi"


def test_registry_unknown_tool(tmp_path: Path) -> None:
    """U-004: 未注册工具返回 unknown_tool."""
    result = _registry(tmp_path).dispatch("missing", {})
    assert result.ok is False
    assert result.error_code == "unknown_tool"


@pytest.mark.parametrize(
    "arguments",
    [{}, {"text": 1}, {"text": "x", "extra": 1}],
)
def test_registry_invalid_arguments(tmp_path: Path, arguments: JSONDict) -> None:
    """U-004: 缺参, 类型错误与额外参数返回 invalid_arguments."""
    result = _registry(tmp_path).dispatch("echo", arguments)
    assert result.error_code == "invalid_arguments"


def test_registry_catches_tool_exception(tmp_path: Path) -> None:
    """U-004: 已注册工具抛异常被隔离为 tool_exception."""
    result = _registry(tmp_path).dispatch("broken", {})
    assert result.ok is False
    assert result.error_code == "tool_exception"
    assert "RuntimeError" in (result.error or "")


def test_submit_accepts_empty_and_rejects_bad_answer() -> None:
    """U-005: submit 允许空字符串, 缺少或非 string 返回 invalid_arguments."""
    tool = SubmitTool()
    empty = tool.execute({"answer": ""})
    assert empty.ok and empty.output == "" and empty.bytes_count == 0
    assert tool.execute({}).error_code == "invalid_arguments"
    assert tool.execute({"answer": 1}).error_code == "invalid_arguments"
    registry = DefaultToolRegistry(
        Path("."), tool_timeout=1, stdout_limit_bytes=1, stderr_limit_bytes=1
    )
    registry.register(tool)
    assert registry.dispatch("submit", {"answer": "done"}).output == "done"


def test_bash_success_cwd_and_counts(tmp_path: Path) -> None:
    """U-005: bash 在 workspace 执行, 成功返回输出与字节统计."""
    tool = BashTool(tmp_path, timeout=5, stdout_limit_bytes=100, stderr_limit_bytes=100)
    result = tool.execute({"command": "pwd && printf 'abc'"})
    assert result.ok
    assert result.exit_code == 0
    assert result.output.splitlines()[0] == str(tmp_path.resolve())
    assert result.output.endswith("abc")
    assert result.bytes_count >= 3
    assert result.truncated is False
    assert result.error is None and result.error_code is None


def test_bash_nonzero_exit(tmp_path: Path) -> None:
    """U-005: 非零退出返回 nonzero_exit 并保留 stdout/stderr."""
    tool = BashTool(tmp_path, timeout=5, stdout_limit_bytes=100, stderr_limit_bytes=100)
    result = tool.execute({"command": "printf out; printf err >&2; exit 3"})
    assert result.ok is False
    assert result.error_code == "nonzero_exit"
    assert result.exit_code == 3
    assert result.output == "out"
    assert result.stderr == "err"
    assert result.error is not None and "3" in result.error


def test_bash_truncates_by_bytes_and_marks_flags(tmp_path: Path) -> None:
    """U-005: stdout/stderr 按字节独立截断, bytes_count 为截断前总量."""
    tool = BashTool(tmp_path, timeout=5, stdout_limit_bytes=4, stderr_limit_bytes=2)
    result = tool.execute({"command": "printf 'abcdefghij'; printf 'xyz' >&2"})
    assert result.ok
    assert result.output == "abcd"
    assert result.stderr == "xy"
    assert result.truncated is True
    assert result.bytes_count == 13


def test_bash_truncation_splits_utf8_multibyte(tmp_path: Path) -> None:
    """U-005: 截断边界落在多字节字符时使用替换字符."""
    tool = BashTool(tmp_path, timeout=5, stdout_limit_bytes=1, stderr_limit_bytes=10)
    result = tool.execute({"command": "printf '\\303\\251x'"})
    assert result.output == "\ufffd"
    assert result.truncated is True


def test_bash_timeout_kills_process_group(tmp_path: Path) -> None:
    """U-005: 超时终止进程组, 返回 tool_timeout 并保留已读输出."""
    tool = BashTool(tmp_path, timeout=0.3, stdout_limit_bytes=100, stderr_limit_bytes=100)
    result = tool.execute({"command": "printf partial; sleep 10"})
    assert result.ok is False
    assert result.timed_out is True
    assert result.error_code == "tool_timeout"
    assert result.exit_code is None
    assert result.signal in (signal.SIGTERM.value, signal.SIGKILL.value)
    assert result.output == "partial"
    assert result.duration < 5


def test_bash_invalid_arguments(tmp_path: Path) -> None:
    """U-005: 直接调用时非法 command 返回 invalid_arguments."""
    tool = BashTool(tmp_path, timeout=1, stdout_limit_bytes=10, stderr_limit_bytes=10)
    assert tool.execute({}).error_code == "invalid_arguments"
