"""U-002: reducer.fold 与 validate_event 的事件语义与非法分支."""

from __future__ import annotations

import json

import pytest

from harness.eventlog.errors import InvalidEventError
from harness.eventlog.reducer import candidate_event, fold, initial_state, validate_event
from harness.protocol import BranchRef, EventDraft, State


def _state() -> State:
    return initial_state(BranchRef("run", "main", None))


def _apply(state: State, event_type: str, payload: dict[str, object], step: int = 0) -> State:
    draft = EventDraft(step, event_type, payload)  # type: ignore[arg-type]
    event = candidate_event(state, draft)
    validate_event(state, event)
    return fold(state, event)


def _result(call_id: str, ok: bool = True, output: str = "ok") -> dict[str, object]:
    return {
        "call_id": call_id,
        "ok": ok,
        "output": output,
        "error": None if ok else "boom",
        "error_code": None if ok else "tool_exception",
        "stderr": "",
        "exit_code": None,
        "timed_out": False,
        "signal": None,
        "truncated": False,
        "duration": 0.1,
        "bytes_count": 2,
    }


def test_full_turn_step_and_messages() -> None:
    """U-002: 一轮 assistant/tool_call/tool_result 共用 step_id, state.step_id 递增一次."""
    state = _state()
    state = _apply(state, "message", {"role": "system", "content": "sys"}, 0)
    state = _apply(state, "message", {"role": "user", "content": "do"}, 0)
    assert state.step_id == 0
    state = _apply(state, "message", {"role": "assistant", "content": "thinking"}, 0)
    assert state.step_id == 1
    state = _apply(
        state, "tool_call", {"tool": "bash", "arguments": {"command": "ls"}, "call_id": "c1"}, 0
    )
    state = _apply(state, "tool_result", _result("c1", output="out"), 0)
    assert state.step_id == 1
    assert state.pending_tool_calls == {}
    assert state.completed_tool_calls == {"c1"}
    assert state.messages[2] == {
        "role": "assistant",
        "content": "thinking",
        "tool_calls": [{"call_id": "c1", "name": "bash", "arguments": {"command": "ls"}}],
    }
    tool_message = state.messages[3]
    assert tool_message["role"] == "tool"
    assert tool_message["call_id"] == "c1"
    assert tool_message["ok"] is True
    content = json.loads(str(tool_message["content"]))
    assert content["output"] == "out"
    assert "duration" not in content and "bytes_count" not in content


def test_tool_only_turn_creates_canonical_assistant() -> None:
    """U-002: content=None 时由 tool_call 补建 canonical assistant."""
    state = _apply(_state(), "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c1"}, 0)
    assert state.messages == [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"call_id": "c1", "name": "bash", "arguments": {}}],
        }
    ]
    assert state.step_id == 1


def test_multiple_tool_calls_merge_into_canonical_message() -> None:
    """U-002: 同轮多个 tool_call 合并到同一条 assistant 消息."""
    state = _apply(_state(), "message", {"role": "assistant", "content": "x"}, 0)
    state = _apply(state, "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c1"}, 0)
    state = _apply(state, "tool_result", _result("c1"), 0)
    state = _apply(state, "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c2"}, 0)
    state = _apply(state, "tool_result", _result("c2"), 0)
    calls = state.messages[0]["tool_calls"]
    assert isinstance(calls, list)
    assert [call["call_id"] for call in calls] == ["c1", "c2"]


def test_submit_success_terminates_and_failed_submit_continues() -> None:
    """U-002: submit 仅在 ok=True 时成功; 失败 submit 后可继续."""
    state = _state()
    state = _apply(
        state, "tool_call", {"tool": "submit", "arguments": {"answer": "a"}, "call_id": "s1"}, 0
    )
    state = _apply(state, "tool_result", _result("s1", ok=False), 0)
    assert state.status == "running"
    state = _apply(
        state, "tool_call", {"tool": "submit", "arguments": {"answer": "a"}, "call_id": "s2"}, 1
    )
    state = _apply(state, "tool_result", _result("s2", ok=True, output="done"), 1)
    assert state.status == "succeeded"
    assert state.final_answer == "done"
    assert state.step_id == 2
    with pytest.raises(InvalidEventError):
        _apply(state, "message", {"role": "user", "content": "more"}, 2)


@pytest.mark.parametrize(
    ("code", "step_after"),
    [("max_steps", 2), ("provider_error", 2), ("invalid_tool_order", 2)],
)
def test_terminal_error_without_assistant_keeps_step(code: str, step_after: int) -> None:
    """U-002: assistant 之前终止的 error 不推进 step_id."""
    state = _state()
    state = _apply(state, "message", {"role": "user", "content": "u"}, 0)
    state.step_id = 2
    state = _apply(state, "error", {"code": code, "message": "m", "recoverable": False}, 2)
    assert state.status == "failed"
    assert state.step_id == step_after
    assert state.termination_code == code
    assert state.last_error is not None and state.last_error.code == code


def test_no_tool_call_after_assistant_keeps_advanced_step() -> None:
    """U-002: no_tool_call 在 assistant 之后, step_id 保持已推进值."""
    state = _apply(_state(), "message", {"role": "assistant", "content": "hi"}, 0)
    assert state.step_id == 1
    state = _apply(
        state, "error", {"code": "no_tool_call", "message": "none", "recoverable": False}, 0
    )
    assert state.step_id == 1
    assert state.status == "failed"


def test_recoverable_error_does_not_terminate_or_advance() -> None:
    """U-002: recoverable=True 的 error 只记录, 状态保持 running."""
    state = _apply(
        _state(), "error", {"code": "provider_error", "message": "x", "recoverable": True}, 0
    )
    assert state.status == "running"
    assert state.step_id == 0


def test_checkpoint_only_moves_head() -> None:
    """U-002: checkpoint 不产生消息且不推进 step_id."""
    state = _apply(_state(), "message", {"role": "user", "content": "u"}, 0)
    state = _apply(state, "checkpoint", {"state_ref": "r", "note": "n"}, 0)
    assert state.step_id == 0
    assert len(state.messages) == 1


@pytest.mark.parametrize(
    "payload",
    [
        {"role": "tool", "content": "x"},
        {"role": "user", "content": None},
        {"role": "user", "content": "x", "extra": 1},
        {"role": True, "content": "x"},
    ],
)
def test_message_payload_rejects_invalid(payload: dict[str, object]) -> None:
    """U-002: message payload 严格必填, 类型与未知字段."""
    with pytest.raises(InvalidEventError):
        _apply(_state(), "message", payload, 0)


@pytest.mark.parametrize(
    "payload",
    [
        {"tool": "bash", "arguments": {}, "call_id": "c", "extra": 1},
        {"tool": "", "arguments": {}, "call_id": "c"},
        {"tool": "bash", "arguments": [], "call_id": "c"},
        {"tool": "bash", "arguments": {"x": float("nan")}, "call_id": "c"},
    ],
)
def test_tool_call_payload_rejects_invalid(payload: dict[str, object]) -> None:
    """U-002: tool_call payload 严格校验, 拒绝非有限浮点."""
    with pytest.raises(InvalidEventError):
        _apply(_state(), "tool_call", payload, 0)


def test_tool_result_requires_error_fields_when_failed() -> None:
    """U-002: ok=False 必须带 error 与 error_code."""
    payload = _result("c", ok=False)
    payload["error"] = None
    state = _apply(_state(), "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c"}, 0)
    with pytest.raises(InvalidEventError):
        _apply(state, "tool_result", payload, 0)


def test_orphan_and_duplicate_tool_result_rejected() -> None:
    """U-002: 孤立与重复 tool_result 拒绝."""
    state = _state()
    with pytest.raises(InvalidEventError):
        _apply(state, "tool_result", _result("missing"), 0)
    state = _apply(state, "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c"}, 0)
    state = _apply(state, "tool_result", _result("c"), 0)
    with pytest.raises(InvalidEventError):
        _apply(state, "tool_result", _result("c"), 0)


def test_duplicate_call_id_rejected() -> None:
    """U-002: call_id 在祖先闭包内唯一."""
    state = _apply(_state(), "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c"}, 0)
    with pytest.raises(InvalidEventError):
        _apply(state, "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c"}, 0)


def test_duplicate_assistant_message_for_turn_rejected() -> None:
    """U-002: 一个 step_id 最多一条 assistant message event."""
    state = _apply(_state(), "message", {"role": "assistant", "content": "a"}, 0)
    with pytest.raises(InvalidEventError):
        _apply(state, "message", {"role": "assistant", "content": "b"}, 0)


def test_schema_version_and_unknown_fields_rejected() -> None:
    """U-002: schema_version != 1 与未知 payload 字段拒绝."""
    state = _state()
    draft = EventDraft(0, "message", {"role": "user", "content": "x"})
    event = candidate_event(state, draft)
    bad = type(event)(**{**event.__dict__, "schema_version": 2})
    with pytest.raises(InvalidEventError):
        validate_event(state, bad)
    with pytest.raises(InvalidEventError):
        _apply(
            state, "error", {"code": "max_steps", "message": "m", "recoverable": False, "x": 1}, 0
        )


@pytest.mark.parametrize(
    ("event_type", "payload"),
    [
        ("checkpoint", {"state_ref": "r"}),
        ("checkpoint", {"state_ref": "r", "note": "n", "extra": 1}),
        ("tool_result", {**_result("c"), "extra": 1}),
        ("tool_result", {**_result("c"), "duration": 1}),
        ("error", {"code": "not_a_code", "message": "m", "recoverable": False}),
        ("error", {"code": "max_steps", "message": "m", "recoverable": 1}),
        ("error", {"code": "max_steps", "message": "m", "recoverable": False, "extra": 1}),
    ],
)
def test_all_payload_types_reject_bad_schema(event_type: str, payload: dict[str, object]) -> None:
    """U-002: 五类 payload 均拒绝缺字段, 错误类型与未知字段."""
    with pytest.raises(InvalidEventError):
        _apply(_state(), event_type, payload, 0)
