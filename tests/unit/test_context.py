"""U-003: OpenAIContextBuilder 消息格式转换."""

from __future__ import annotations

import json

import pytest

from harness.context.builder import OpenAIContextBuilder
from harness.protocol import MalformedResponseError


def test_system_user_and_assistant_text() -> None:
    """U-003: system/user/assistant 纯文本消息转换."""
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": None},
        {"role": "assistant", "content": ""},
    ]
    result = OpenAIContextBuilder().build(messages)
    assert result[0] == {"role": "system", "content": "s"}
    assert result[1] == {"role": "user", "content": "u"}
    assert result[2] == {"role": "assistant", "content": None}
    assert result[3] == {"role": "assistant", "content": ""}
    assert "tool_calls" not in result[2]


def test_assistant_tool_calls_arguments_are_json_strings() -> None:
    """U-003: canonical assistant tool_calls 映射为 OpenAI 函数调用格式."""
    messages = [
        {
            "role": "assistant",
            "content": "thinking",
            "tool_calls": [
                {
                    "call_id": "c1",
                    "name": "bash",
                    "arguments": {"command": "echo hi", "nested": {"a": 1}},
                }
            ],
        }
    ]
    result = OpenAIContextBuilder().build(messages)
    calls = result[0]["tool_calls"]
    assert isinstance(calls, list)
    call = calls[0]
    assert call["id"] == "c1"
    assert call["type"] == "function"
    assert call["function"]["name"] == "bash"
    arguments = json.loads(call["function"]["arguments"])
    assert arguments == {"command": "echo hi", "nested": {"a": 1}}


def test_tool_message_maps_call_id_without_name() -> None:
    """U-003: tool 消息映射为 tool_call_id, 不带 name."""
    result = OpenAIContextBuilder().build(
        [{"role": "tool", "call_id": "c1", "content": '{"ok": true}', "ok": True}]
    )
    assert result == [{"role": "tool", "tool_call_id": "c1", "content": '{"ok": true}'}]


@pytest.mark.parametrize(
    "messages",
    [
        [{"role": "unknown", "content": "x"}],
        [{"role": "user", "content": 1}],
        [{"role": "assistant", "content": "x", "tool_calls": "bad"}],
        [{"role": "assistant", "tool_calls": [{"call_id": "c", "name": "bash", "arguments": []}]}],
        [{"role": "tool", "content": "x"}],
    ],
)
def test_invalid_structure_raises_malformed(messages: list[dict[str, object]]) -> None:
    """U-003: 结构非法抛 MalformedResponseError."""
    with pytest.raises(MalformedResponseError):
        OpenAIContextBuilder().build(messages)  # type: ignore[arg-type]
