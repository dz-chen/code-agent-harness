"""基于 httpx 的 OpenAI 兼容 chat completions adapter."""

from __future__ import annotations

import json
from typing import Any

import httpx

from harness.protocol import (
    LLMResponse,
    LLMTimeoutError,
    MalformedResponseError,
    ProviderError,
    ProviderMessage,
    RateLimitedError,
    ToolCall,
    ToolSchema,
)


def _parse_usage(value: Any) -> dict[str, int] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise MalformedResponseError("usage must be object")
    usage: dict[str, int] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, int) or isinstance(item, bool):
            raise MalformedResponseError("usage values must be int")
        usage[key] = item
    return usage


def _parse_tool_calls(value: Any) -> list[ToolCall]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise MalformedResponseError("tool_calls must be list")
    calls: list[ToolCall] = []
    for item in value:
        if not isinstance(item, dict):
            raise MalformedResponseError("tool call must be object")
        function = item.get("function")
        if not isinstance(function, dict):
            raise MalformedResponseError("tool call function missing")
        call_id = item.get("id")
        name = function.get("name")
        raw_arguments = function.get("arguments")
        if not isinstance(call_id, str) or not call_id:
            raise MalformedResponseError("tool call id invalid")
        if not isinstance(name, str) or not name:
            raise MalformedResponseError("tool call name invalid")
        if not isinstance(raw_arguments, str):
            raise MalformedResponseError("tool call arguments must be JSON string")
        try:
            arguments = json.loads(raw_arguments)
        except json.JSONDecodeError as exc:
            raise MalformedResponseError(f"invalid tool arguments JSON: {exc}") from exc
        if not isinstance(arguments, dict):
            raise MalformedResponseError("tool call arguments must decode to object")
        calls.append(ToolCall(call_id=call_id, name=name, arguments=arguments))
    return calls


def parse_chat_response(body: Any) -> LLMResponse:
    """把 chat completions JSON 转为统一 LLMResponse."""
    if not isinstance(body, dict):
        raise MalformedResponseError("response body must be object")
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise MalformedResponseError("response choices missing")
    choice = choices[0]
    if not isinstance(choice, dict):
        raise MalformedResponseError("choice must be object")
    message = choice.get("message")
    if not isinstance(message, dict):
        raise MalformedResponseError("choice message missing")
    content = message.get("content")
    if content is not None and not isinstance(content, str):
        raise MalformedResponseError("message content must be str | None")
    finish_reason = choice.get("finish_reason")
    if finish_reason is not None and not isinstance(finish_reason, str):
        raise MalformedResponseError("finish_reason must be str | None")
    return LLMResponse(
        content=content,
        tool_calls=_parse_tool_calls(message.get("tool_calls")),
        finish_reason=finish_reason,
        usage=_parse_usage(body.get("usage")),
    )


class OpenAICompatClient:
    """OpenAI chat completions 客户端, 只做 HTTP 序列化与响应映射."""

    api_key: str
    """Bearer 认证密钥."""
    model: str
    """请求使用的模型名."""
    base_url: str
    """接口基础地址, 自动去掉末尾斜杠."""
    timeout: float
    """请求超时秒数."""
    _client: httpx.Client
    """底层 HTTP 客户端."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str,
        base_url: str,
        timeout: float = 60.0,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._client = httpx.Client(timeout=timeout)

    def complete(
        self, messages: list[ProviderMessage], tools: list[ToolSchema]
    ) -> LLMResponse:
        """调用 chat completions 并映射响应与错误."""
        payload = {
            "model": self.model,
            "messages": messages,
            "tools": [
                {
                    "type": "function",
                    "function": {
                        "name": schema.get("name", ""),
                        "description": schema.get("description", ""),
                        "parameters": schema,
                    },
                }
                for schema in tools
            ],
            "tool_choice": "auto",
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        try:
            response = self._client.post(
                f"{self.base_url}/chat/completions",
                json=payload,
                headers=headers,
            )
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(f"request timed out: {exc}") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"transport error: {exc}") from exc
        except Exception as exc:  # SDK / transport 异常统一包装
            raise ProviderError(f"provider exception: {type(exc).__name__}: {exc}") from exc
        return self._map_response(response)

    @staticmethod
    def _map_response(response: httpx.Response) -> LLMResponse:
        status = response.status_code
        if status == 429:
            raise RateLimitedError("HTTP 429")
        if status >= 400:
            raise ProviderError(f"HTTP {status}: {response.text[:500]}")
        try:
            body = response.json()
        except ValueError as exc:
            raise MalformedResponseError(f"invalid JSON response: {exc}") from exc
        return parse_chat_response(body)
