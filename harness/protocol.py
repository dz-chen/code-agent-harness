"""跨模块共享的类型与接口契约; 无实现, 无第三方依赖."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, TypeAlias, TypedDict, runtime_checkable

# =============================================================================
# 1. 基础 JSON 类型与事件常量
# =============================================================================

JSONValue: TypeAlias = (
    None | bool | int | float | str | list["JSONValue"] | dict[str, "JSONValue"]
)
JSONDict: TypeAlias = dict[str, JSONValue]
Message: TypeAlias = JSONDict
ProviderMessage: TypeAlias = JSONDict
ToolSchema: TypeAlias = JSONDict
EventType = Literal["message", "tool_call", "tool_result", "checkpoint", "error"]
SCHEMA_VERSION = 1


# =============================================================================
# 2. 事件模型
# =============================================================================

@dataclass(frozen=True)
class Event:
    """事件基类: 事件流的最小不可变单元.  
    
    schema_version说明:   
        表述的是 "事件契约的版本号",表示 这条事件记录的字段结构和语义遵循哪一版约定?
        例如当前第 1 版约定是:   
        - 每条事件固定有 event_id, run_id, branch_id, seq, parent_id,
          step_id, schema_version, type, created_at, payload
        - message, tool_call, tool_result, checkpoint, error 五类 payload
          各有固定的必填字段, 类型和是否允许未知字段
        - tool_result 有哪些语义字段, 哪些字段不进入模型消息
        - State.step_id 如何推进, 什么事件可以接在什么事件之后
        如果以后:
        -  payload 新增可选字段
        - 字段类型或含义变化
        - 新增事件类型
        - 修改某类事件的校验规则
        旧事件和新事件的解释方式就可能不同. 这时需要把 SCHEMA_VERSION 升到 2,
        并为旧版本事件提供读取规则或 migration, 而不是悄悄改变第 1 版的含义
    """

    event_id: str
    """事件唯一标识, UUID4."""
    run_id: str
    """所属 run 标识."""
    branch_id: str
    """所属 branch 标识."""
    seq: int
    """存储分配的全局单调递增序号."""
    parent_id: str | None
    """父事件 id, None 表示根."""
    step_id: int
    """事件所属 LLM turn 序号, 从 0 起."""
    schema_version: int
    """事件 schema 版本."""
    type: EventType
    """事件类型."""
    created_at: str
    """创建时间, ISO8601 UTC."""
    payload: JSONDict
    """事件类型相关负载."""


@dataclass(frozen=True)
class EventDraft:
    """append 前的事件草稿: 不含由存储分配的身份字段与 parent_id.  
    存储分配的字段:create_at, seq, schema_version等
    """

    step_id: int
    """所属 LLM turn 序号."""
    type: EventType
    """事件类型."""
    payload: JSONDict
    """事件类型相关负载."""


# =============================================================================
# 3. 运行状态模型
# =============================================================================

RunStatus = Literal["running", "succeeded", "failed"]


@dataclass(frozen=True)
class BranchRef:
    """分支一等引用: 以 (run_id, branch_id) 定位; head_event_id 为快照值."""

    run_id: str
    """所属 run 标识."""
    branch_id: str
    """分支标识."""
    head_event_id: str | None
    """快照与乐观并发校验使用的 head 事件 id.  
    => 即分支最末尾的事件id
    """


@dataclass(frozen=True)
class ErrorInfo:
    """终止错误信息."""

    code: str
    """终止码."""
    message: str
    """错误消息."""
    recoverable: bool
    """是否可恢复."""


@dataclass
class State:
    """从事件前缀派生的运行时状态."""

    branch: BranchRef
    """当前分支与 head 引用."""
    messages: list[Message]
    """provider-neutral(服务商无关的) 对话历史."""
    assistant_message_index_by_turn: dict[int, int]
    """turn(即step_id) 到 canonical(标准的) assistant 消息下标(即messages[]下标)的映射."""
    call_tool_map: dict[str, str]
    """call_id 到工具名的映射."""
    pending_tool_calls: dict[str, str]
    """尚无 tool_result 的 call_id 到工具名映射."""
    completed_tool_calls: set[str]
    """已有 tool_result 的 call_id 集合."""
    step_id: int
    """下一个允许调用 LLM 的 turn 序号."""
    status: RunStatus
    """当前运行状态."""
    termination_code: str | None
    """终止码, 运行中为 None."""
    last_error: ErrorInfo | None
    """最近终止错误信息."""
    final_answer: str | None
    """成功 submit 的最终答案."""


# =============================================================================
# 4. Provider-neutral 消息模型
# =============================================================================

class NeutralToolCall(TypedDict):
    """canonical(标准的) assistant 消息内的一条工具调用.  
    neutral 表示中立的,与模型提供商无关的  
    """

    call_id: str
    """工具调用 id."""
    name: str
    """工具名."""
    arguments: JSONDict
    """结构化参数 dict."""


class NeutralAssistantMessage(TypedDict):
    """canonical assistant 消息: 文本与工具调用合并为一条."""

    role: Literal["assistant"]
    """消息角色."""
    content: str | None
    """assistant 文本, 可为 None."""
    tool_calls: list[NeutralToolCall]
    """本轮工具调用列表."""


class NeutralToolMessage(TypedDict):
    """工具结果消息."""

    role: Literal["tool"]
    """消息角色."""
    call_id: str
    """关联的工具调用 id."""
    content: str
    """tool_result 语义字段的 JSON 字符串."""
    ok: bool
    """工具执行是否成功."""


# =============================================================================
# 5. 工具结果模型
# =============================================================================

@dataclass(frozen=True)
class ToolResult:
    """工具结果统一格式."""

    ok: bool
    """执行是否成功."""
    output: str
    """标准输出或最终文本."""
    error: str | None
    """失败信息, 成功时为 None."""
    error_code: str | None
    """结构化错误码, 成功时为 None."""
    stderr: str
    """标准错误输出."""
    exit_code: int | None
    """进程退出码, 非进程工具或超时时为 None."""
    timed_out: bool
    """是否超时."""
    signal: int | None
    """终止信号编号, 无则为 None."""
    truncated: bool
    """任一流是否被截断."""
    duration: float
    """执行耗时, 单位秒."""
    bytes_count: int
    """截断前 stdout 与 stderr 总字节数."""


# =============================================================================
# 6. LLM 交互模型
# =============================================================================

@dataclass(frozen=True)
class ToolCall:
    """模型发出的一次工具调用."""

    call_id: str
    """在所属 branch 祖先闭包内唯一的调用 id."""
    name: str
    """工具名."""
    arguments: JSONDict
    """结构化参数 dict."""


@dataclass(frozen=True)
class LLMResponse:
    """模型响应统一格式, 由 provider 原始响应转换而来."""

    content: str | None
    """响应文本, 允许为 None."""
    tool_calls: list[ToolCall]
    """模型发出的工具调用列表."""
    finish_reason: str | None
    """provider 返回的结束原因."""
    usage: dict[str, int] | None
    """token 用量统计."""


# =============================================================================
# 7. 异常层级
# =============================================================================

class LLMError(Exception):
    """LLM 调用错误基类: code 可由子类默认或调用方覆盖."""

    default_code = "llm_exception"
    """默认错误码."""
    code: str
    """错误码."""
    message: str
    """错误消息."""

    def __init__(self, message: str, code: str | None = None) -> None:
        """保存错误消息与错误码."""
        super().__init__(message)
        self.code = code or self.default_code
        self.message = message


class MalformedResponseError(LLMError):
    """响应解析或结构非法."""

    default_code = "malformed_response"
    """默认错误码."""


class ProviderError(LLMError):
    """provider 报错."""

    default_code = "provider_error"
    """默认错误码."""


class RateLimitedError(LLMError):
    """HTTP 429."""

    default_code = "rate_limited"
    """默认错误码."""


class LLMTimeoutError(LLMError):
    """请求超时."""

    default_code = "llm_timeout"
    """默认错误码."""


class InfrastructureError(Exception):
    """EventLog 持久化失败, 供 Loop 传播与 CLI 捕获."""


# =============================================================================
# 8. 核心接口 Protocol
# =============================================================================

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
        """[重要]按事件增量派生状态.  
        => 根据上一个状态(入参 state) 和 当前事件(入参event), 转换到下一个状态(出参state)
        """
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
