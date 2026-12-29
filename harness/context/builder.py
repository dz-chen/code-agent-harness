"""neutral 消息到 OpenAI chat 格式的唯一转换实现."""

from __future__ import annotations

import json
from typing import Any

from harness.protocol import MalformedResponseError, Message, ProviderMessage


def _require_str(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise MalformedResponseError(f"{label} must be str")
    return value


def _assistant(message: Message) -> ProviderMessage:
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise MalformedResponseError("assistant content must be str | None")
    calls = message.get("tool_calls", [])
    if not isinstance(calls, list):
        raise MalformedResponseError("assistant tool_calls must be list")
    converted: list[Any] = []
    for call in calls:
        if not isinstance(call, dict):
            raise MalformedResponseError("tool call must be object")
        arguments = call.get("arguments")
        if not isinstance(arguments, dict):
            raise MalformedResponseError("tool call arguments must be object")
        try:
            arguments_text = json.dumps(
                arguments, ensure_ascii=False, allow_nan=False, sort_keys=True
            )
        except (TypeError, ValueError) as exc:
            raise MalformedResponseError(f"invalid tool arguments: {exc}") from exc
        converted.append(
            {
                "id": _require_str(call.get("call_id"), "call_id"),
                "type": "function",
                "function": {
                    "name": _require_str(call.get("name"), "name"),
                    "arguments": arguments_text,
                },
            }
        )
    result: ProviderMessage = {"role": "assistant", "content": content}
    if converted:
        result["tool_calls"] = converted
    return result


def _tool(message: Message) -> ProviderMessage:
    return {
        "role": "tool",
        "tool_call_id": _require_str(message.get("call_id"), "call_id"),
        "content": _require_str(message.get("content"), "content"),
    }


def build_openai_messages(messages: list[Message]) -> list[ProviderMessage]:
    """把 State.messages 转为 OpenAI chat 消息列表."""
    if not isinstance(messages, list):
        raise MalformedResponseError("messages must be list")
    converted: list[ProviderMessage] = []
    for message in messages:
        if not isinstance(message, dict):
            raise MalformedResponseError("message must be object")
        role = message.get("role")
        if role in ("system", "user"):
            converted.append(
                {"role": role, "content": _require_str(message.get("content"), "content")}
            )
        elif role == "assistant":
            converted.append(_assistant(message))
        elif role == "tool":
            converted.append(_tool(message))
        else:
            raise MalformedResponseError(f"unknown message role: {role}")
    return converted


class OpenAIContextBuilder:
    """ContextBuilder 的 OpenAI 实现."""

    def __init__(self) -> None:
        pass

    def build(self, messages: list[Message]) -> list[ProviderMessage]:
        """转换消息, 结构非法抛 MalformedResponseError."""
        return build_openai_messages(messages)
