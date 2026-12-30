"""L-001..: Loop 集成测试 (FakeLLM + 真实 EventLog + 真实/伪工具)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from harness.context.builder import OpenAIContextBuilder
from harness.eventlog.errors import InvalidEventError
from harness.eventlog.reducer import StateReducerImpl
from harness.eventlog.sqlite import SQLiteEventLog
from harness.llm.fake import FakeLLM
from harness.loop.loop import Loop
from harness.protocol import (
    BranchRef,
    EventDraft,
    InfrastructureError,
    LLMError,
    LLMResponse,
    LLMTimeoutError,
    ProviderError,
    RateLimitedError,
    ToolCall,
)
from harness.tools.bash import BashTool
from harness.tools.registry import DefaultToolRegistry
from harness.tools.submit import SubmitTool


def _tool_response(*calls: ToolCall, content: str | None = None) -> LLMResponse:
    return LLMResponse(
        content=content, tool_calls=list(calls), finish_reason="tool_calls", usage=None
    )


def _call(call_id: str, name: str, arguments: dict[str, Any]) -> ToolCall:
    return ToolCall(call_id=call_id, name=name, arguments=arguments)


def _registry(workspace: Path, *, timeout: float = 5.0) -> DefaultToolRegistry:
    registry = DefaultToolRegistry(
        workspace, tool_timeout=timeout, stdout_limit_bytes=65536, stderr_limit_bytes=16384
    )
    registry.register(
        BashTool(workspace, timeout=timeout, stdout_limit_bytes=65536, stderr_limit_bytes=16384)
    )
    registry.register(SubmitTool())
    return registry


def _start(log: SQLiteEventLog) -> BranchRef:
    run_id = log.create_run()
    branch = log.get_branch(run_id, "main")
    _, branch = log.append(branch, EventDraft(0, "message", {"role": "system", "content": "sys"}))
    _, branch = log.append(branch, EventDraft(0, "message", {"role": "user", "content": "task"}))
    return branch


def _events(log: SQLiteEventLog, branch: BranchRef) -> list[Any]:
    conn = log._connect()
    try:
        return log._load_chain(conn, branch, branch.head_event_id)
    finally:
        conn.close()


def _loop(
    log: SQLiteEventLog, script: list[LLMResponse | LLMError], workspace: Path
) -> tuple[Loop, FakeLLM]:
    llm = FakeLLM(script)
    loop = Loop(
        log,
        llm,
        _registry(workspace),
        OpenAIContextBuilder(),
        StateReducerImpl(),
    )
    return loop, llm


def test_full_trajectory_and_tool_result_enters_next_provider_message(tmp_path: Path) -> None:
    """L-001: 完整 trajectory, 多轮上下文正确传递并成功 submit."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = [
        _tool_response(_call("c1", "bash", {"command": "printf hi > hello.txt && cat hello.txt"})),
        _tool_response(_call("c2", "submit", {"answer": "done"})),
    ]
    loop, llm = _loop(log, script, workspace)
    state = loop.run(branch, max_steps=3)
    assert state.status == "succeeded"
    assert state.final_answer == "done"
    assert state.step_id == 2
    assert (workspace / "hello.txt").read_text() == "hi"
    assert [event.type for event in _events(log, state.branch)] == [
        "message",
        "message",
        "tool_call",
        "tool_result",
        "tool_call",
        "tool_result",
    ]
    assert log.replay(state.branch) == state
    assert len(llm.calls) == 2
    provider_messages = llm.calls[1][0]
    assert provider_messages[2]["role"] == "assistant"
    calls = provider_messages[2]["tool_calls"]
    assert isinstance(calls, list) and calls[0]["function"]["name"] == "bash"
    tool_message = provider_messages[3]
    assert tool_message["role"] == "tool"
    assert tool_message["tool_call_id"] == "c1"
    payload = json.loads(tool_message["content"])
    assert payload["ok"] is True
    assert payload["output"] == "hi"
    assert "duration" not in payload and "bytes_count" not in payload


def test_multiple_tool_calls_share_turn_and_do_not_consume_extra_steps(tmp_path: Path) -> None:
    """L-002: 一轮多工具调用共享 step_id, 不额外消耗 max_steps."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = [
        _tool_response(
            _call("c1", "bash", {"command": "printf a > a.txt"}),
            _call("c2", "bash", {"command": "printf b > b.txt"}),
        ),
        _tool_response(_call("c3", "submit", {"answer": "ok"})),
    ]
    loop, llm = _loop(log, script, workspace)
    state = loop.run(branch, max_steps=2)
    assert state.status == "succeeded"
    assert state.step_id == 2
    assert (workspace / "a.txt").read_text() == "a"
    assert (workspace / "b.txt").read_text() == "b"
    assert len(llm.calls) == 2
    tool_events = [event for event in _events(log, state.branch) if event.type == "tool_call"]
    assert all(event.step_id == 0 for event in tool_events[:2])


def test_tool_failure_enters_history_and_model_can_correct(tmp_path: Path) -> None:
    """L-003: 工具失败不终止循环, 失败结果以 JSON 进入下一轮."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = [
        _tool_response(_call("c1", "bash", {"command": "printf bad >&2; exit 3"})),
        _tool_response(_call("c2", "submit", {"answer": "recovered"})),
    ]
    loop, llm = _loop(log, script, workspace)
    state = loop.run(branch, max_steps=3)
    assert state.status == "succeeded"
    tool_message = llm.calls[1][0][3]
    payload = json.loads(tool_message["content"])
    assert payload["ok"] is False
    assert payload["error_code"] == "nonzero_exit"
    assert payload["exit_code"] == 3


def test_max_steps_termination(tmp_path: Path) -> None:
    """L-004: max_steps 在下一轮开始前终止, 不多调 LLM."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = [_tool_response(_call("c1", "bash", {"command": "true"}))]
    loop, llm = _loop(log, script, workspace)
    state = loop.run(branch, max_steps=1)
    assert state.status == "failed"
    assert state.termination_code == "max_steps"
    assert state.last_error is not None and state.last_error.recoverable is False
    assert len(llm.calls) == 1
    assert _events(log, state.branch)[-1].type == "error"
    assert state.step_id == 1


def test_no_tool_call_termination_keeps_advanced_step(tmp_path: Path) -> None:
    """L-005: 无工具调用终止, assistant 已推进 step_id."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    loop, _ = _loop(log, [LLMResponse("answer", [], "stop", None)], tmp_path)
    state = loop.run(branch, max_steps=3)
    assert state.status == "failed"
    assert state.termination_code == "no_tool_call"
    assert state.step_id == 1
    assert state.messages[-1] == {"role": "assistant", "content": "answer", "tool_calls": []}


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (ProviderError("p"), "provider_error"),
        (RateLimitedError("r"), "rate_limited"),
        (LLMTimeoutError("t"), "llm_timeout"),
        (LLMError("m", code="malformed_response"), "malformed_response"),
        (LLMError("x"), "llm_exception"),
    ],
)
def test_llm_errors_are_recorded_as_terminal_error(
    tmp_path: Path, error: LLMError, code: str
) -> None:
    """L-006: LLMError 子类映射对应终止码并落 error event."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    loop, _ = _loop(log, [error], tmp_path)
    state = loop.run(branch, max_steps=3)
    assert state.status == "failed"
    assert state.termination_code == code
    assert state.step_id == 0
    assert _events(log, state.branch)[-1].payload["code"] == code


def test_unknown_llm_error_code_is_normalized(tmp_path: Path) -> None:
    """L-006: 非终止码集合内的 LLMError code 归一为 llm_exception, 不伪造基础设施错误."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    loop, _ = _loop(log, [LLMError("x", code="vendor_specific")], tmp_path)
    state = loop.run(branch, max_steps=3)
    assert state.termination_code == "llm_exception"


def test_script_exhaustion_and_malformed_response(tmp_path: Path) -> None:
    """L-007: FakeLLM 耗尽与非法响应对象转为 provider_error / malformed_response."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    first = _start(log)
    loop, _ = _loop(log, [], tmp_path)
    state = loop.run(first, max_steps=2)
    assert state.termination_code == "provider_error"

    second = _start(log)
    loop, _ = _loop(log, [object()], tmp_path)  # type: ignore[list-item]
    state = loop.run(second, max_steps=2)
    assert state.termination_code == "malformed_response"


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (
            _tool_response(
                _call("dup", "bash", {"command": "true"}),
                _call("dup", "bash", {"command": "true"}),
            ),
            "duplicate_call_id",
        ),
        (
            _tool_response(
                _call("s", "submit", {"answer": "a"}),
                _call("b", "bash", {"command": "true"}),
            ),
            "invalid_tool_order",
        ),
        (
            _tool_response(
                _call("s1", "submit", {"answer": "a"}),
                _call("s2", "submit", {"answer": "b"}),
            ),
            "invalid_tool_order",
        ),
        (
            LLMResponse(None, [_call("bad", "bash", {"x": float("nan")})], None, None),
            "malformed_response",
        ),
    ],
)
def test_whole_turn_prevalidation_writes_only_error(
    tmp_path: Path, response: LLMResponse, code: str
) -> None:
    """L-008: 整轮预校验失败只落 error, 不落部分 tool_call."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    loop, _ = _loop(log, [response], tmp_path)
    before = len(_events(log, branch))
    state = loop.run(branch, max_steps=3)
    assert state.status == "failed"
    assert state.termination_code == code
    events = _events(log, state.branch)
    assert len(events) == before + 1
    assert events[-1].type == "error"


def test_duplicate_call_against_ancestor_rejected(tmp_path: Path) -> None:
    """L-008: call_id 与祖先闭包冲突同样在整轮预校验拒绝."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = [
        _tool_response(_call("c1", "bash", {"command": "true"})),
        _tool_response(_call("c1", "bash", {"command": "true"})),
    ]
    loop, _ = _loop(log, script, workspace)
    state = loop.run(branch, max_steps=3)
    assert state.termination_code == "duplicate_call_id"
    types = [event.type for event in _events(log, state.branch)]
    assert types.count("tool_call") == 1


def test_tool_only_response_has_no_assistant_message_event(tmp_path: Path) -> None:
    """L-009: content=None 不产生 message event, 但消息列表含 canonical assistant."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = [
        _tool_response(_call("c1", "bash", {"command": "printf x"})),
        _tool_response(_call("c2", "submit", {"answer": "x"})),
    ]
    loop, _ = _loop(log, script, workspace)
    state = loop.run(branch, max_steps=3)
    assert state.status == "succeeded"
    event_types = [event.type for event in _events(log, state.branch)]
    assert "message" not in event_types[2:]
    canonical = [message for message in state.messages if message["role"] == "assistant"]
    assert len(canonical) == 2
    assert canonical[0]["content"] is None


class _FailingLog:
    """在指定事件类型 append 时抛错的 EventLog 包装, 用于故障注入."""

    inner: SQLiteEventLog
    """被包装的真实 EventLog."""
    fail_type: str
    """触发失败的 draft 事件类型."""
    error: Exception
    """失败时抛出的异常."""

    def __init__(self, inner: SQLiteEventLog, fail_type: str, error: Exception) -> None:
        self.inner = inner
        self.fail_type = fail_type
        self.error = error

    def replay(self, branch: BranchRef) -> Any:
        return self.inner.replay(branch)

    def append(self, branch: BranchRef, draft: EventDraft) -> Any:
        if draft.type == self.fail_type:
            raise self.error
        return self.inner.append(branch, draft)


def test_append_infrastructure_failure_propagates_without_fake_error(tmp_path: Path) -> None:
    """L-010: 工具阶段 append 持久化失败抛 InfrastructureError, 不伪造 error event."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    script = [_tool_response(_call("c1", "bash", {"command": "true"}))]
    failing = _FailingLog(log, "tool_call", InfrastructureError("disk full"))
    loop = Loop(
        failing,  # type: ignore[arg-type]
        FakeLLM(script),
        _registry(workspace),
        OpenAIContextBuilder(),
        StateReducerImpl(),
    )
    with pytest.raises(InfrastructureError):
        loop.run(branch, max_steps=3)
    types = [event.type for event in _events(log, log.get_branch(branch.run_id, "main"))]
    assert "error" not in types
    assert "tool_call" not in types


def test_error_event_append_failure_propagates(tmp_path: Path) -> None:
    """L-010: 为可记录错误落 error event 再次失败时抛 InfrastructureError."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    failing = _FailingLog(log, "error", InfrastructureError("db gone"))
    loop = Loop(
        failing,  # type: ignore[arg-type]
        FakeLLM([ProviderError("p")]),
        _registry(tmp_path),
        OpenAIContextBuilder(),
        StateReducerImpl(),
    )
    with pytest.raises(InfrastructureError):
        loop.run(branch, max_steps=3)


def test_append_invalid_event_is_wrapped_as_infrastructure(tmp_path: Path) -> None:
    """L-011: 预校验通过后 append 仍抛 InvalidEventError 时按 InfrastructureError 上报."""
    log = SQLiteEventLog(tmp_path / "db.sqlite")
    branch = _start(log)
    failing = _FailingLog(log, "tool_call", InvalidEventError("bug"))
    loop = Loop(
        failing,  # type: ignore[arg-type]
        FakeLLM([_tool_response(_call("c1", "bash", {"command": "true"}))]),
        _registry(tmp_path),
        OpenAIContextBuilder(),
        StateReducerImpl(),
    )
    with pytest.raises(InfrastructureError):
        loop.run(branch, max_steps=3)
