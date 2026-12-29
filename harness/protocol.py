"""跨模块共享的类型与接口契约; 无实现, 无第三方依赖."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, TypeAlias, TypedDict, runtime_checkable

JSONValue: TypeAlias = (
    None | bool | int | float | str | list["JSONValue"] | dict[str, "JSONValue"]
)
JSONDict: TypeAlias = dict[str, JSONValue]
Message: TypeAlias = JSONDict
ProviderMessage: TypeAlias = JSONDict
ToolSchema: TypeAlias = JSONDict
EventType = Literal["message", "tool_call", "tool_result", "checkpoint", "error"]
SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Event:
    """事件基类: 事件流的最小不可变单元."""

    event_id: str
    run_id: str
    branch_id: str
    seq: int
    parent_id: str | None
    step_id: int
    schema_version: int
    type: EventType
    created_at: str
    payload: JSONDict


@dataclass(frozen=True)
class EventDraft:
    """append 前的事件草稿: 不含由存储分配的身份字段与 parent_id."""

    step_id: int
    type: EventType
    payload: JSONDict


RunStatus = Literal["running", "succeeded", "failed"]


@dataclass(frozen=True)
class BranchRef:
    """分支一等引用: 以 (run_id, branch_id) 定位; head_event_id 为快照值."""

    run_id: str
    branch_id: str
    head_event_id: str | None


@dataclass(frozen=True)
class ErrorInfo:
    """终止错误信息."""

    code: str
    message: str
    recoverable: bool


@dataclass
class State:
    """从事件前缀派生的运行时状态."""

    branch: BranchRef
    messages: list[Message]
    assistant_message_index_by_turn: dict[int, int]
    call_tool_map: dict[str, str]
    pending_tool_calls: dict[str, str]
    completed_tool_calls: set[str]
    step_id: int
    status: RunStatus
    termination_code: str | None
    last_error: ErrorInfo | None
    final_answer: str | None


class NeutralToolCall(TypedDict):
    """canonical assistant 消息内的一条工具调用."""

    call_id: str
    name: str
    arguments: JSONDict


class NeutralAssistantMessage(TypedDict):
    """canonical assistant 消息: 文本与工具调用合并为一条."""

    role: Literal["assistant"]
    content: str | None
    tool_calls: list[NeutralToolCall]


class NeutralToolMessage(TypedDict):
    """工具结果消息."""

    role: Literal["tool"]
    call_id: str
    content: str
    ok: bool


@dataclass(frozen=True)
class ToolResult:
    """工具结果统一格式."""

    ok: bool
    output: str
    error: str | None
    error_code: str | None
    stderr: str
    exit_code: int | None
    timed_out: bool
    signal: int | None
    truncated: bool
    duration: float
    bytes_count: int


@dataclass(frozen=True)
class ToolCall:
    """模型发出的一次工具调用."""

    call_id: str
    name: str
    arguments: JSONDict


@dataclass(frozen=True)
class LLMResponse:
    """模型响应统一格式, 由 provider 原始响应转换而来."""

    content: str | None
    tool_calls: list[ToolCall]
    finish_reason: str | None
    usage: dict[str, int] | None


class LLMError(Exception):
    """LLM 调用错误基类: code 可由子类默认或调用方覆盖."""

    default_code = "llm_exception"

    def __init__(self, message: str, code: str | None = None) -> None:
        """保存错误消息与错误码."""
        super().__init__(message)
        self.code = code or self.default_code
        self.message = message


class MalformedResponseError(LLMError):
    """响应解析或结构非法."""

    default_code = "malformed_response"


class ProviderError(LLMError):
    """provider 报错."""

    default_code = "provider_error"


class RateLimitedError(LLMError):
    """HTTP 429."""

    default_code = "rate_limited"


class LLMTimeoutError(LLMError):
    """请求超时."""

    default_code = "llm_timeout"


class InfrastructureError(Exception):
    """EventLog 持久化失败, 供 Loop 传播与 CLI 捕获."""


@runtime_checkable
class LLMClient(Protocol):
    """模型调用抽象: 只接收 provider-specific 消息."""

    def complete(
        self, messages: list[ProviderMessage], tools: list[ToolSchema]
    ) -> LLMResponse:
        """调用模型并返回统一响应."""
        ...


@runtime_checkable
class Tool(Protocol):
    """工具抽象."""

    @property
    def name(self) -> str:
        """工具名."""
        ...

    @property
    def schema(self) -> ToolSchema:
        """传给 LLM 的 JSON Schema."""
        ...

    def execute(self, arguments: JSONDict) -> ToolResult:
        """执行工具并返回统一结果."""
        ...


@runtime_checkable
class ToolRegistry(Protocol):
    """工具注册表与分发: 保证不向 Loop 抛异常."""

    def register(self, tool: Tool) -> None:
        """注册工具."""
        ...

    def dispatch(self, name: str, arguments: JSONDict) -> ToolResult:
        """分发调用并捕获所有工具错误."""
        ...

    def schemas(self) -> list[ToolSchema]:
        """返回全部工具 schema."""
        ...


@runtime_checkable
class ContextBuilder(Protocol):
    """把 provider-neutral 消息转换为目标 provider 的输入格式."""

    def build(self, messages: list[Message]) -> list[ProviderMessage]:
        """转换消息列表."""
        ...


@runtime_checkable
class StateReducer(Protocol):
    """状态转换抽象, 唯一实现在 eventlog/reducer.py."""

    def fold(self, state: State, event: Event) -> State:
        """按事件增量派生状态."""
        ...

    def validate_event(self, state: State, event: Event) -> None:
        """校验候选事件, 非法抛 InvalidEventError."""
        ...


@runtime_checkable
class EventLog(Protocol):
    """事件存储与树状状态访问抽象, 以 BranchRef 为唯一定位方式."""

    def create_run(self) -> str:
        """创建 run 与初始 main branch."""
        ...

    def create_branch(self, run_id: str, branch_id: str) -> BranchRef:
        """创建空 branch."""
        ...

    def get_branch(self, run_id: str, branch_id: str) -> BranchRef:
        """读取 branch 当前 head."""
        ...

    def append(self, branch: BranchRef, draft: EventDraft) -> tuple[Event, BranchRef]:
        """追加事件并推进 head."""
        ...

    def fork(self, branch: BranchRef, source_event_id: str, new_branch_id: str) -> BranchRef:
        """从完整 turn 边界创建新 branch."""
        ...

    def replay(self, branch: BranchRef) -> State:
        """按快照 head 派生状态."""
        ...

    def export_jsonl(self, branch: BranchRef, path: Path) -> None:
        """按快照 head 导出祖先闭包."""
        ...

    def export_current_jsonl(self, run_id: str, branch_id: str, path: Path) -> None:
        """按数据库当前 head 导出."""
        ...
