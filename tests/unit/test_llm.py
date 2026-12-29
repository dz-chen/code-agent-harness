"""U-006: FakeLLM, 响应解析与 OpenAI 兼容状态码映射."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from harness.llm.fake import FakeLLM
from harness.llm.openai import OpenAICompatClient, parse_chat_response
from harness.protocol import (
    LLMResponse,
    LLMTimeoutError,
    MalformedResponseError,
    ProviderError,
    RateLimitedError,
    ToolCall,
)


def _body(**message_changes: Any) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": "hi"}
    message.update(message_changes)
    return {
        "choices": [{"message": message, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 2},
    }


def _client(handler: Any) -> OpenAICompatClient:
    client = OpenAICompatClient("key", model="m", base_url="http://test/v1", timeout=1.0)
    client._client = httpx.Client(transport=httpx.MockTransport(handler))
    return client


def test_fake_llm_returns_script_and_exhausts() -> None:
    """U-006: FakeLLM 按顺序返回脚本, 耗尽抛 ProviderError."""
    first = LLMResponse("a", [], None, None)
    llm = FakeLLM([first])
    messages = [{"role": "user", "content": "u"}]
    assert llm.complete(messages, []) is first
    assert llm.calls[0][0] == messages
    with pytest.raises(ProviderError):
        llm.complete(messages, [])


def test_parse_response_with_tool_calls_and_usage() -> None:
    """U-006: 响应解析 content, tool_calls JSON arguments, usage 与 finish_reason."""
    body = _body(
        content=None,
        tool_calls=[
            {
                "id": "c1",
                "type": "function",
                "function": {"name": "bash", "arguments": '{"command":"ls"}'},
            }
        ],
    )
    body["choices"][0]["finish_reason"] = "tool_calls"
    parsed = parse_chat_response(body)
    assert parsed.content is None
    assert parsed.finish_reason == "tool_calls"
    assert parsed.tool_calls == [ToolCall(call_id="c1", name="bash", arguments={"command": "ls"})]
    assert parsed.usage == {"prompt_tokens": 1, "completion_tokens": 2}


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"choices": []},
        {"choices": [{}]},
        _body(content=1),
        _body(tool_calls=[{"id": "c", "function": {"name": "bash", "arguments": "[]"}}]),
        _body(tool_calls=[{"id": "c", "function": {"name": "bash", "arguments": "{"}}]),
        _body(tool_calls=[{"id": "c", "function": {"name": "bash", "arguments": 1}}]),
    ],
)
def test_parse_response_malformed(body: dict[str, Any]) -> None:
    """U-006: 结构或 arguments JSON 非法抛 MalformedResponseError."""
    with pytest.raises(MalformedResponseError):
        parse_chat_response(body)


def test_request_serialization_and_headers() -> None:
    """U-006: 请求发往 chat/completions, 带认证与工具 schema."""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=_body())

    client = _client(handler)
    schema = {
        "name": "bash",
        "type": "object",
        "properties": {"command": {"type": "string"}},
    }
    result = client.complete([{"role": "user", "content": "u"}], [schema])
    assert result.content == "hi"
    request = captured[0]
    assert request.url == httpx.URL("http://test/v1/chat/completions")
    assert request.headers["Authorization"] == "Bearer key"
    payload = json.loads(request.content)
    assert payload["model"] == "m"
    assert payload["tool_choice"] == "auto"
    assert payload["tools"][0]["function"]["name"] == "bash"
    assert payload["tools"][0]["function"]["parameters"] == schema


@pytest.mark.parametrize(
    ("status", "error_class"),
    [
        (400, ProviderError),
        (401, ProviderError),
        (403, ProviderError),
        (404, ProviderError),
        (500, ProviderError),
        (429, RateLimitedError),
    ],
)
def test_http_status_mapping(status: int, error_class: type[Exception]) -> None:
    """U-006: HTTP 状态码映射为对应 LLMError 子类."""
    client = _client(lambda request: httpx.Response(status, text="err"))
    with pytest.raises(error_class):
        client.complete([], [])


def test_timeout_and_transport_errors_are_wrapped() -> None:
    """U-006: 读超时与传输异常分别包装, 不泄漏裸异常."""

    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    def connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(LLMTimeoutError):
        _client(timeout).complete([], [])
    with pytest.raises(ProviderError):
        _client(connect).complete([], [])


def test_invalid_json_body_raises_malformed() -> None:
    """U-006: 非 JSON 响应体抛 MalformedResponseError."""
    client = _client(lambda request: httpx.Response(200, text="not json"))
    with pytest.raises(MalformedResponseError):
        client.complete([], [])
