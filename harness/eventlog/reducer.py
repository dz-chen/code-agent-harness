"""事件到状态的唯一派生与校验规则."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from typing import Any

from harness.eventlog.errors import InvalidEventError
from harness.protocol import (
    SCHEMA_VERSION,
    BranchRef,
    ErrorInfo,
    Event,
    EventDraft,
    JSONDict,
    State,
)

TERMINATION_CODES = frozenset(
    {
        "max_steps",
        "no_tool_call",
        "duplicate_call_id",
        "invalid_tool_order",
        "malformed_response",
        "provider_error",
        "rate_limited",
        "llm_timeout",
        "llm_exception",
    }
)
TOOL_RESULT_FIELDS = frozenset(
    {
        "call_id",
        "ok",
        "output",
        "error",
        "error_code",
        "stderr",
        "exit_code",
        "timed_out",
        "signal",
        "truncated",
        "duration",
        "bytes_count",
    }
)
SEMANTIC_TOOL_FIELDS = (
    "ok",
    "output",
    "error",
    "error_code",
    "stderr",
    "exit_code",
    "timed_out",
    "signal",
    "truncated",
)
EVENT_TYPES = frozenset({"message", "tool_call", "tool_result", "checkpoint", "error"})


def initial_state(branch: BranchRef) -> State:
    """构造 branch 根事件之前的初始状态."""
    return State(
        branch=branch,
        messages=[],
        assistant_message_index_by_turn={},
        call_tool_map={},
        pending_tool_calls={},
        completed_tool_calls=set(),
        step_id=0,
        status="running",
        termination_code=None,
        last_error=None,
        final_answer=None,
    )


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_float(value: Any) -> bool:
    return isinstance(value, float) and math.isfinite(value)


def _is_optional_int(value: Any) -> bool:
    return value is None or _is_int(value)


def _is_optional_str(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _is_nonnegative_int(value: Any) -> bool:
    return _is_int(value) and value >= 0


def _check_json(value: Any) -> bool:
    """判断值是否严格满足 JSONValue 且不含非有限浮点."""
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_check_json(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _check_json(item) for key, item in value.items())
    return False


def _require_keys(payload: JSONDict, keys: frozenset[str], label: str) -> None:
    if set(payload) != keys:
        raise InvalidEventError(f"{label} payload keys invalid")


def _validate_tool_result(payload: JSONDict) -> None:
    _require_keys(payload, TOOL_RESULT_FIELDS, "tool_result")
    if not isinstance(payload["call_id"], str) or not payload["call_id"]:
        raise InvalidEventError("tool_result.call_id must be non-empty str")
    checks: list[tuple[str, bool, str]] = [
        ("ok", isinstance(payload["ok"], bool), "bool"),
        ("output", isinstance(payload["output"], str), "str"),
        ("error", _is_optional_str(payload["error"]), "str | None"),
        ("error_code", _is_optional_str(payload["error_code"]), "str | None"),
        ("stderr", isinstance(payload["stderr"], str), "str"),
        ("exit_code", _is_optional_int(payload["exit_code"]), "int | None"),
        ("timed_out", isinstance(payload["timed_out"], bool), "bool"),
        ("signal", _is_optional_int(payload["signal"]), "int | None"),
        ("truncated", isinstance(payload["truncated"], bool), "bool"),
        ("duration", _is_float(payload["duration"]), "float"),
        (
            "bytes_count",
            _is_nonnegative_int(payload["bytes_count"]),
            "int >= 0",
        ),
    ]
    for field, valid, expected in checks:
        if not valid:
            raise InvalidEventError(f"tool_result.{field} must be {expected}")
    if not payload["ok"]:
        if not isinstance(payload["error"], str) or not payload["error"]:
            raise InvalidEventError("failed tool_result requires error")
        if not isinstance(payload["error_code"], str) or not payload["error_code"]:
            raise InvalidEventError("failed tool_result requires error_code")
    if payload["timed_out"] and payload["error_code"] != "tool_timeout":
        raise InvalidEventError("timed_out requires error_code tool_timeout")


def validate_payload(event_type: str, payload: Any) -> None:
    """校验五类事件 payload 的必填字段, 精确类型与未知字段."""
    if not isinstance(payload, dict) or not _check_json(payload):
        raise InvalidEventError("payload must be a JSON object")
    if event_type == "message":
        _require_keys(payload, frozenset({"role", "content"}), "message")
        if payload["role"] not in ("system", "user", "assistant"):
            raise InvalidEventError("message.role invalid")
        if not isinstance(payload["content"], str):
            raise InvalidEventError("message.content must be str")
    elif event_type == "tool_call":
        _require_keys(payload, frozenset({"tool", "arguments", "call_id"}), "tool_call")
        if not isinstance(payload["tool"], str) or not payload["tool"]:
            raise InvalidEventError("tool_call.tool must be non-empty str")
        if not isinstance(payload["call_id"], str) or not payload["call_id"]:
            raise InvalidEventError("tool_call.call_id must be non-empty str")
        if not isinstance(payload["arguments"], dict):
            raise InvalidEventError("tool_call.arguments must be JSONDict")
    elif event_type == "tool_result":
        _validate_tool_result(payload)
    elif event_type == "checkpoint":
        _require_keys(payload, frozenset({"state_ref", "note"}), "checkpoint")
        if not isinstance(payload["state_ref"], str) or not isinstance(payload["note"], str):
            raise InvalidEventError("checkpoint fields must be str")
    elif event_type == "error":
        _require_keys(payload, frozenset({"code", "message", "recoverable"}), "error")
        if payload["code"] not in TERMINATION_CODES:
            raise InvalidEventError("error.code invalid")
        if not isinstance(payload["message"], str):
            raise InvalidEventError("error.message must be str")
        if not isinstance(payload["recoverable"], bool):
            raise InvalidEventError("error.recoverable must be bool")
    else:
        raise InvalidEventError("unknown event type")


def _validate_step_for_message(state: State, event: Event) -> None:
    payload = event.payload
    if state.pending_tool_calls:
        raise InvalidEventError("message while tool calls pending")
    if event.step_id != state.step_id:
        raise InvalidEventError("message step_id must be current turn")
    if payload["role"] == "assistant" and event.step_id in state.assistant_message_index_by_turn:
        raise InvalidEventError("duplicate assistant message for turn")


def _validate_tool_call(state: State, event: Event) -> None:
    call_id = event.payload["call_id"]
    assert isinstance(call_id, str)
    if call_id in state.call_tool_map:
        raise InvalidEventError("duplicate call_id")
    current = (
        event.step_id == state.step_id
        and state.step_id not in state.assistant_message_index_by_turn
    )
    same_turn = (
        event.step_id == state.step_id - 1
        and event.step_id in state.assistant_message_index_by_turn
    )
    if not (current or same_turn):
        raise InvalidEventError("tool_call step_id does not belong to current turn")


def _validate_tool_result_order(state: State, event: Event) -> None:
    payload = event.payload
    call_id = payload["call_id"]
    assert isinstance(call_id, str)
    if call_id in state.completed_tool_calls:
        raise InvalidEventError("duplicate tool_result")
    if call_id not in state.pending_tool_calls:
        raise InvalidEventError("orphan tool_result")
    if event.step_id != state.step_id - 1:
        raise InvalidEventError("tool_result step_id must match call turn")


def _validate_event_order(state: State, event: Event) -> None:
    if event.type == "message":
        _validate_step_for_message(state, event)
    elif event.type == "tool_call":
        _validate_tool_call(state, event)
    elif event.type == "tool_result":
        _validate_tool_result_order(state, event)
    elif event.type == "error":
        allowed = {state.step_id}
        if state.step_id - 1 in state.assistant_message_index_by_turn:
            allowed.add(state.step_id - 1)
        if event.step_id not in allowed:
            raise InvalidEventError("error step_id not current")


def validate_event(state: State, event: Event) -> None:
    """校验候选事件是否可接到当前状态之后."""
    if event.schema_version != SCHEMA_VERSION:
        raise InvalidEventError("unsupported event schema_version")
    if event.type not in EVENT_TYPES:
        raise InvalidEventError("unknown event type")
    if state.status != "running":
        raise InvalidEventError("append rejected after terminal state")
    if not _is_int(event.step_id) or event.step_id < 0:
        raise InvalidEventError("step_id must be non-negative int")
    validate_payload(event.type, event.payload)
    _validate_event_order(state, event)


def _tool_message_content(payload: JSONDict) -> str:
    semantic = {field: payload[field] for field in SEMANTIC_TOOL_FIELDS}
    return json.dumps(semantic, ensure_ascii=False, allow_nan=False, sort_keys=True)


def _append_assistant_message(state: State, event: Event) -> None:
    index = len(state.messages)
    state.messages.append(
        {"role": "assistant", "content": event.payload["content"], "tool_calls": []}
    )
    state.assistant_message_index_by_turn[event.step_id] = index


def _append_tool_call(state: State, event: Event) -> None:
    index = state.assistant_message_index_by_turn.get(event.step_id)
    if index is None:
        index = len(state.messages)
        state.messages.append({"role": "assistant", "content": None, "tool_calls": []})
        state.assistant_message_index_by_turn[event.step_id] = index
    call_id = str(event.payload["call_id"])
    tool_name = str(event.payload["tool"])
    message = state.messages[index]
    tool_calls = message.setdefault("tool_calls", [])
    assert isinstance(tool_calls, list)
    tool_calls.append(
        {"call_id": call_id, "name": tool_name, "arguments": event.payload["arguments"]}
    )
    state.call_tool_map[call_id] = tool_name
    state.pending_tool_calls[call_id] = tool_name


def _append_tool_result(state: State, event: Event) -> None:
    payload = event.payload
    call_id = str(payload["call_id"])
    tool_name = state.pending_tool_calls.pop(call_id)
    state.completed_tool_calls.add(call_id)
    state.messages.append(
        {
            "role": "tool",
            "call_id": call_id,
            "content": _tool_message_content(payload),
            "ok": bool(payload["ok"]),
        }
    )
    if tool_name == "submit" and payload["ok"]:
        state.status = "succeeded"
        state.final_answer = str(payload["output"])


def fold(state: State, event: Event) -> State:
    """按事件增量派生 State, 与 replay 共用同一条规则."""
    # 修改 state.branch.head_event_id 为 event.event_id
    state.branch = replace(state.branch, head_event_id=event.event_id)
    advances = event.type in ("tool_call", "tool_result") or (
        event.type == "message" and event.payload.get("role") == "assistant"
    )
    if advances:
        state.step_id = max(state.step_id, event.step_id + 1)
    if event.type == "message":
        if event.payload["role"] == "assistant":
            _append_assistant_message(state, event)
        else:
            state.messages.append(
                {"role": event.payload["role"], "content": event.payload["content"]}
            )
    elif event.type == "tool_call":
        _append_tool_call(state, event)
    elif event.type == "tool_result":
        _append_tool_result(state, event)
    elif event.type == "error" and not event.payload["recoverable"]:
        state.status = "failed"
        state.termination_code = str(event.payload["code"])
        state.last_error = ErrorInfo(
            str(event.payload["code"]), str(event.payload["message"]), False
        )
    return state


def candidate_event(state: State, draft: EventDraft) -> Event:
    """构造仅含校验所需字段的候选事件."""
    return Event(
        event_id="",
        run_id=state.branch.run_id,
        branch_id=state.branch.branch_id,
        seq=0,
        parent_id=state.branch.head_event_id,
        step_id=draft.step_id,
        schema_version=SCHEMA_VERSION,
        type=draft.type,
        created_at="",
        payload=draft.payload,
    )


class StateReducerImpl:
    """StateReducer 的唯一实现. StateReducer见 protocol.py """

    def fold(self, state: State, event: Event) -> State:
        """委托纯函数 fold."""
        return fold(state, event)

    def validate_event(self, state: State, event: Event) -> None:
        """委托纯函数校验."""
        validate_event(state, event)
