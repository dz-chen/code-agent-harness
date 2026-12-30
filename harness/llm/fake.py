"""按脚本回放的确定性 LLM 测试替身."""

from __future__ import annotations

from harness.protocol import (
    LLMError,
    LLMResponse,
    ProviderError,
    ProviderMessage,
    ToolSchema,
)


class FakeLLM:
    """有序脚本驱动的 LLMClient, 脚本耗尽抛 ProviderError."""

    script: list[LLMResponse | LLMError]
    """按调用顺序消费的响应或异常脚本."""
    calls: list[tuple[list[ProviderMessage], list[ToolSchema]]]
    """每次 complete 收到的消息与工具 schema 记录."""
    _index: int
    """下一条待消费脚本项下标."""

    def __init__(self, script: list[LLMResponse | LLMError]) -> None:
        self.script = list(script)
        self._index = 0
        self.calls: list[tuple[list[ProviderMessage], list[ToolSchema]]] = []

    def complete(
        self, messages: list[ProviderMessage], tools: list[ToolSchema]
    ) -> LLMResponse:
        """记录输入并返回或抛出下一条脚本项."""
        self.calls.append((messages, tools))
        if self._index >= len(self.script):
            raise ProviderError("FakeLLM script exhausted")
        item = self.script[self._index]
        self._index += 1
        if isinstance(item, LLMError):
            raise item
        return item
