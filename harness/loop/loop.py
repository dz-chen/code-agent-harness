"""L0 原生 tool use 主循环."""

from __future__ import annotations

import math
from dataclasses import asdict
from typing import Any

from harness.protocol import (
    BranchRef,
    ContextBuilder,
    Event,
    EventDraft,
    EventLog,
    InfrastructureError,
    LLMClient,
    LLMError,
    LLMResponse,
    State,
    StateReducer,
    ToolCall,
    ToolRegistry,
    ToolResult,
)

_TERMINATION_CODES = frozenset(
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


def _json_valid(value: Any) -> bool:
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_json_valid(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(key, str) and _json_valid(item) for key, item in value.items())
    return False


def _validate_response(response: Any, state: State) -> LLMResponse:
    """整轮预校验, 非法时在写任何本轮事件前失败."""
    if not isinstance(response, LLMResponse):
        raise LLMError("response must be LLMResponse", code="malformed_response")
    if response.content is not None and not isinstance(response.content, str):
        raise LLMError("content must be str | None", code="malformed_response")
    if not isinstance(response.tool_calls, list):
        raise LLMError("tool_calls must be list", code="malformed_response")
    seen: set[str] = set()
    tools: list[str] = []
    for call in response.tool_calls:
        if not isinstance(call, ToolCall):
            raise LLMError("tool call must be ToolCall", code="malformed_response")
        if not isinstance(call.call_id, str) or not call.call_id:
            raise LLMError("call_id must be non-empty str", code="malformed_response")
        if not isinstance(call.name, str) or not call.name:
            raise LLMError("tool name must be non-empty str", code="malformed_response")
        if not isinstance(call.arguments, dict) or not _json_valid(call.arguments):
            raise LLMError("arguments must be JSONDict", code="malformed_response")
        if call.call_id in seen or call.call_id in state.call_tool_map:
            raise LLMError(f"duplicate call_id: {call.call_id}", code="duplicate_call_id")
        seen.add(call.call_id)
        tools.append(call.name)
    if tools.count("submit") > 1:
        raise LLMError("multiple submit calls", code="invalid_tool_order")
    if "submit" in tools and tools[-1] != "submit":
        raise LLMError("submit must be the last tool call", code="invalid_tool_order")
    return response


class Loop:
    """L0 原生 tool use 主循环."""

    log: EventLog
    """事件存储与状态重放依赖."""
    llm: LLMClient
    """模型调用依赖."""
    tools: ToolRegistry
    """工具分发依赖."""
    context: ContextBuilder
    """消息格式转换依赖."""
    reducer: StateReducer
    """状态派生与校验依赖."""

    def __init__(
        self,
        log: EventLog,
        llm: LLMClient,
        tools: ToolRegistry,
        context: ContextBuilder,
        reducer: StateReducer,
    ) -> None:
        self.log = log
        self.llm = llm
        self.tools = tools
        self.context = context
        self.reducer = reducer

    def _append(self, branch: BranchRef, draft: EventDraft) -> tuple[Event, BranchRef]:
        try:
            return self.log.append(branch, draft)
        except InfrastructureError:
            raise
        except Exception as exc:  # append 不变量失败同样按基础设施错误上报
            raise InfrastructureError(f"event append failed: {exc}") from exc

    def _fail(
        self, state: State, branch: BranchRef, step_id: int, code: str, message: str
    ) -> tuple[State, BranchRef]:
        draft = EventDraft(
            step_id=step_id,
            type="error",
            payload={"code": code, "message": message, "recoverable": False},
        )
        event, branch = self._append(branch, draft)
        return self.reducer.fold(state, event), branch

    def _tool_result(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        try:
            return self.tools.dispatch(name, arguments)  # type: ignore[arg-type]
        except Exception as exc:  # registry 契约保证不抛, 此处仅防御性隔离
            return ToolResult(
                ok=False,
                output="",
                error=f"{type(exc).__name__}: {exc}",
                error_code="tool_exception",
                stderr="",
                exit_code=None,
                timed_out=False,
                signal=None,
                truncated=False,
                duration=0.0,
                bytes_count=0,
            )

    def _run_turn(
        self, state: State, branch: BranchRef, turn: int, response: LLMResponse
    ) -> tuple[State, BranchRef, bool]:
        """写入一轮响应并执行工具; 返回是否终止."""
        if response.content is not None:
            event, branch = self._append(
                branch,
                EventDraft(
                    turn,
                    "message",
                    {"role": "assistant", "content": response.content},
                ),
            )
            state = self.reducer.fold(state, event)
        if not response.tool_calls:
            state, branch = self._fail(state, branch, turn, "no_tool_call", "no tool call")
            return state, branch, True
        for call in response.tool_calls:
            event, branch = self._append(
                branch,
                EventDraft(
                    turn,
                    "tool_call",
                    {
                        "call_id": call.call_id,
                        "tool": call.name,
                        "arguments": call.arguments,
                    },
                ),
            )
            state = self.reducer.fold(state, event)
            result = self._tool_result(call.name, call.arguments)
            event, branch = self._append(
                branch,
                EventDraft(turn, "tool_result", {"call_id": call.call_id, **asdict(result)}),
            )
            state = self.reducer.fold(state, event)
            if call.name == "submit" and result.ok:
                return state, branch, True
        return state, branch, False

    def run(self, branch: BranchRef, *, max_steps: int) -> State:
        """运行直到成功或终止条件满足."""
        state = self.log.replay(branch)
        while state.status == "running":
            if state.step_id >= max_steps:
                state, branch = self._fail(state, branch, state.step_id, "max_steps", "step limit")
                break
            turn = state.step_id
            try:
                messages = self.context.build(state.messages)
                schemas = self.tools.schemas()
                response = _validate_response(self.llm.complete(messages, schemas), state)
            except Exception as exc:  # 可记录运行错误统一落 error event
                code = exc.code if isinstance(exc, LLMError) else "llm_exception"
                if code not in _TERMINATION_CODES:
                    code = "llm_exception"
                state, branch = self._fail(state, branch, turn, code, str(exc))
                break
            state, branch, terminal = self._run_turn(state, branch, turn, response)
            if terminal:
                break
        return state
