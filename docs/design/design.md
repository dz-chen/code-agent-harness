# 架构与契约设计文档

> 状态: reviewed  
> 定位: 本文件是最小实现的架构与契约唯一真源, 供编码阶段直接消费; 末尾收录全部已定稿的架构决策 (ADR).  
> 变更规则: 契约变更须先改本文件, 经确认后再改代码; 更新本文件不自动归档, 仅当明确要求归档时, 才将旧版放入 `docs/design/archived/design_v{N}.md`.  
> 目录稳定性: 第 3 节按 `harness/` 模块逐一成节, 标题为模块名且固定不变; 每个模块统一用 "职责与边界 / 对外契约 / 验证方式" 三个子标题, 含关键流程的模块在末尾追加 "关键流程" 子标题 (当前为 EventLog, Loop); 后续迭代只改内容不改标题, 新增模块则追加同构小节. 第 1, 2 节与末尾 ADR 节标题亦固定.

## 1. 项目定位与架构

### 1.1 目标

交付一条端到端竖切: 从任务描述出发, 经原生 tool use 循环, 落盘可回放可 fork 的事件, 产出最终答案与完整 trajectory. 当前为最小实现, 聚焦运行时与事件层的地基.

### 1.2 范围

当前范围:

- 工程骨架: uv + pyproject + ruff + mypy + pytest + GitHub Actions CI.
- 统一契约: 公共类型与 Protocol (位于 `harness/protocol.py`), 事件模型, 工具结果统一格式, 运行时对象模型.
- 具体实现: SQLite EventLog (replay / fork / JSONL 导出), <300 行原生循环, bash + submit 工具, provider 抽象与 FakeLLM.
- 可测试性: FakeLLM + 故障注入点 + 固定 fixture 自动验收.

当前明确不做 (契约预留扩展点, 实现留待后续演进):

- checkpoint 续跑, 重试退避与降级, 上下文预算与压缩, 容器沙箱, repo-map, trace, 评测流水线, 消融, 子 agent / HITL / 安全.
- 工具注册表预留 MCP 外部工具与 skills 脚本接入点, 当前不实现.

### 1.3 总体架构与依赖方向

分层架构图 (箭头为静态 import 依赖, 层内无横向依赖, 与下方运行时调用流分离):

```mermaid
flowchart TB
    subgraph entry["入口层"]
        cli["cli"]
    end
    subgraph core["核心层"]
        loop["loop"]
    end
    subgraph impl["实现层"]
        eventlog["eventlog"]
        llm["llm"]
        tools["tools"]
        context["context"]
    end
    subgraph contract["契约层"]
        protocol["protocol"]
    end

    cli --> loop
    cli --> eventlog
    cli --> llm
    cli --> tools
    cli --> context
    loop --> protocol
    eventlog --> protocol
    llm --> protocol
    tools --> protocol
    context --> protocol
```

核心 `loop` 只依赖 `protocol` 抽象, 不依赖任何实现模块 (依赖倒置); 实现层由 `cli` 组装注入. 依赖单向: `tools` 与 `context` 不 import `eventlog`; `eventlog` 不 import `loop` 或 `llm`.

运行时调用流 (与 import 方向分离):

```
CLI -> EventLog.create_run / get_branch
CLI -> Loop.run(branch, max_steps)
Loop -> EventLog.replay(branch)
Loop -> ContextBuilder.build(State.messages) -> ProviderMessage
Loop -> LLMClient.complete(provider_messages, ToolRegistry.schemas())
Loop -> ToolRegistry.dispatch(name, arguments)
Loop -> EventLog.append(branch, draft) -> reducer.fold(state, event)
CLI -> EventLog.export_jsonl(state.branch, path)
```

全局规则:

- SQLite 存储, JSONL 导出, reducer 均归属 `eventlog`, 不单设 storage 模块.
- 所有模块只使用 `pathlib`, 不使用 `os.path`.

## 2. 全局契约

定义于 `harness/protocol.py`, 是跨模块共享的类型与接口契约, 无实现, 无第三方依赖; 各模块只引用不重复定义. `harness/__init__.py` 仅 re-export 公共契约, 白名单: `JSONValue`, `JSONDict`, `Message`, `ProviderMessage`, `ToolSchema`, `EventType`, `SCHEMA_VERSION`, `Event`, `EventDraft`, `RunStatus`, `BranchRef`, `ErrorInfo`, `State`, `NeutralToolCall`, `NeutralAssistantMessage`, `NeutralToolMessage`, `ToolResult`, `ToolCall`, `LLMResponse`, `LLMError`, `MalformedResponseError`, `ProviderError`, `RateLimitedError`, `LLMTimeoutError`, `LLMClient`, `Tool`, `ToolRegistry`, `ContextBuilder`, `StateReducer`, `EventLog`; 不导出 `Loop` 或具体实现异常.


### 2.1 事件模型

#### 公共类型与事件定义

所有事件继承 `Event` 基类, 字段统一, 可序列化为 JSONL.

```python
from dataclasses import dataclass, replace
from typing import Literal, TypeAlias, TypedDict

JSONValue: TypeAlias = (
    None | bool | int | float | str
    | list["JSONValue"] | dict[str, "JSONValue"]
)
JSONDict: TypeAlias = dict[str, JSONValue]
Message: TypeAlias = JSONDict          # provider-neutral 消息
ProviderMessage: TypeAlias = JSONDict  # provider 特定消息
ToolSchema: TypeAlias = JSONDict       # JSON Schema
EventType = Literal["message", "tool_call", "tool_result", "checkpoint", "error"]
SCHEMA_VERSION = 1

@dataclass(frozen=True)
class Event:
    """事件基类: 事件流的最小不可变单元."""
    event_id: str                 # UUID4, 全局唯一
    run_id: str                   # 所属 run 标识
    branch_id: str                # 所属 branch 标识
    seq: int                      # 全局单调递增, 由存储分配
    parent_id: str | None         # 树上父事件 id, None 表示根
    step_id: int                  # 事件所属 LLM turn 序号, 从 0 起
    schema_version: int           # 事件 schema 版本, 当前为 SCHEMA_VERSION
    type: EventType               # 事件类型
    created_at: str               # ISO8601 UTC
    payload: JSONDict             # 类型特定负载, 保证 JSON 可序列化

@dataclass(frozen=True)
class EventDraft:
    """append 前的事件草稿: 不含由存储分配的身份字段与 parent_id."""
    step_id: int                  # 所属 LLM turn 序号
    type: EventType
    payload: JSONDict
```

#### append 与 payload 写入约定

`EventLog.append(branch, draft)` 深拷贝并序列化 `draft.payload`, 以 `branch.head_event_id` 做乐观并发校验, 从当前 head 自动推导 `parent_id`, 并分配 `event_id`, `run_id`, `branch_id`, `seq`, `schema_version`, `created_at`, 返回 `(Event, BranchRef)`. `payload` 类型为可变 `JSONDict`, 不承诺 Python 层深度不可变; 仅承诺 append 前深拷贝, 提交后调用方不得修改传入对象, 测试只验证 SQLite 内容不受后续修改影响.

#### 五类事件 payload

通用规则: 每类 payload 均为 `JSONDict`, 必填字段齐全且类型精确, 拒绝未知字段 (额外 key 一律视为非法), 该校验由 `append` 事务内在写入前执行 (见 3.1 关键流程). 字段类型说明: `str` 要求 Python `str`, `bool` 要求 `bool` (不接受 0/1), `JSONDict` 要求 `dict` 且满足 `JSONValue`.

- `message`: 必填 `role` ∈ `{"system", "user", "assistant"}` 与 `content: str`; 无其它字段. role 为 assistant 时 `content` 可为文本, 与工具调用分属不同事件 (见下方消息规范化).
- `tool_call`: 必填 `tool: str`, `arguments: JSONDict`, `call_id: str`; 无其它字段.
- `tool_result`: 即工具结果统一格式 (见 2.2, 含全部必填字段), 额外必填 `call_id: str` 关联对应 tool_call; 无其它字段.
- `checkpoint`: 必填 `state_ref: str`, `note: str`; 当前只落类型占位, 不生成快照.
- `error`: 必填 `code: str`, `message: str`, `recoverable: bool`; 无其它字段.

#### 事件不变量

- 已提交事件的 `seq` 全局唯一且严格单调递增, 由 SQLite `AUTOINCREMENT` 分配, 用于 JSONL 导出排序; 允许事务回滚造成的序号间隙, 不要求连续.
- `parent_id` 指向已存在的 `event_id`, 构成树 (允许分叉, 不可成环), 且必须与当前事件同 run.
- 事件 append-only, 永不更新或删除, 保证 replay 与 fork 的确定性.

#### step_id 与 schema_version 语义

- `step_id` 是事件所属的 LLM turn 序号, 不是事件计数: 同一轮内的 assistant message, 全部 tool_call 与 tool_result 共用同一个 `step_id`; user / system message 属于其触发的那一轮 (首轮为 0), 但不推进 turn; `max_steps` 只限制 LLM 调用轮数. `State.step_id` 的推进规则见下方 `fold`.
- schema 版本: `schema_version` 随事件与 JSONL 每行记录, 当前为 1. 系统只支持 `schema_version == 1`: `append` 拒绝任何非 1 的写入, `replay` 遇 `schema_version != 1` 抛 `UnsupportedEventSchemaError`; 未知 `type` 不是合法事件, `append` 与 `replay` 均拒绝 (见 3.1). 后续若新增可选字段须升版本, 并配套 SQLite migration 与对应版本的读取补齐规则; 破坏性变更同样升版本并提供 migration. `schema_version` 仅保证导出字段向后兼容, 不代表系统可从 JSONL 恢复 (见 3.1).

#### 运行时状态模型 (由事件 fold 派生, 不单独持久化)

```python
RunStatus = Literal["running", "succeeded", "failed"]

@dataclass(frozen=True)
class BranchRef:
    """分支一等引用: 以 (run_id, branch_id) 定位; head_event_id 为快照与乐观并发校验值."""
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
    branch: BranchRef                        # 当前分支与 head
    messages: list[Message]                  # provider-neutral 对话历史
    assistant_message_index_by_turn: dict[int, int]  # turn -> messages 中 canonical assistant 消息下标; reducer 派生, 不发给 provider
    call_tool_map: dict[str, str]            # call_id -> 工具名, 供 fold 识别 submit
    pending_tool_calls: dict[str, str]       # 尚无 tool_result 的 call_id -> 工具名
    completed_tool_calls: set[str]           # 已有 tool_result 的 call_id, 用于重复检测
    step_id: int                             # 下一个允许调用 LLM 的 turn 序号
    status: RunStatus                        # 运行状态, 完全由事件派生
    termination_code: str | None             # 终止码, 如 max_steps / no_tool_call
    last_error: ErrorInfo | None             # 最近终止错误
    final_answer: str | None                 # 成功 submit 的最终答案
```

`State` 是可变 dataclass, 但 `branch` 为 frozen: `fold` 必须以 `replace(state.branch, head_event_id=event.event_id)` 替换分支引用, 禁止直接给 `BranchRef.head_event_id` 赋值 (否则触发 `FrozenInstanceError`).

状态语义:

- `submit` 成功 -> `status="succeeded"`, `final_answer` 取该 submit 结果的 `output`.
- `max_steps`, `no_tool_call`, 不可恢复的 LLM / 工具异常 -> `status="failed"`, `termination_code` 为对应码, `last_error` 记原因.
- 终止态 (`status != "running"`) 拒绝在该 branch 上普通 append; 续跑须从历史点 fork 出新 branch, 新 branch 的 `status` 由其自身事件重新派生.
- `runs` 表不存 status, 运行状态完全由 replay 派生, 唯一事实来源是事件流.

#### provider-neutral 消息结构

供 `State.messages` 与 provider adapter 使用; 以下 TypedDict 均为 `Message` 的结构化约束, 字段满足 `JSONValue`:

```python
class NeutralToolCall(TypedDict):
    """canonical assistant 消息内的一条工具调用."""
    call_id: str
    name: str
    arguments: JSONDict                      # 结构化的 dict, 非 JSON 字符串

class NeutralAssistantMessage(TypedDict):
    """canonical assistant 消息: 文本与工具调用合并为一条."""
    role: Literal["assistant"]
    content: str | None
    tool_calls: list[NeutralToolCall]

class NeutralToolMessage(TypedDict):
    """工具结果消息."""
    role: Literal["tool"]
    call_id: str
    content: str                             # 恒为 tool_result payload 的 JSON 字符串
    ok: bool
```


- `system` / `user` 消息为 `{"role": "system" | "user", "content": str}`.
- `NeutralToolMessage.content = json.dumps(tool_result_payload, ensure_ascii=False, allow_nan=False, sort_keys=True)`, 成功与失败统一携带 `ok`, `output`, `error`, `error_code`, `stderr`, `exit_code`, `timed_out`, `signal`, `truncated` (不含 `duration` / `bytes_count` 等非语义字段), 保证失败信息可完整进入 provider message 供模型纠错. tool message 不带 `name`, 由 `call_id` 关联调用.
- `submit` 的 tool_result 只落事件流用于回放, 因 submit 成功后循环终止, 不回传给模型.
- `usage` 与 `finish_reason` 不落事件, 仅保留在 `LLMResponse` 供 tracing 消费; `finish_reason` 不影响 Loop, Loop 只看 `tool_calls` 与停止条件.
- `ProviderMessage` 固定为 OpenAI chat 消息格式 (见 2.3 消息分层唯一约定): `ContextBuilder` 独占 neutral → 该格式的转换, `OpenAICompatClient` 只做 HTTP 序列化与响应映射, `FakeLLM` 接收同一格式.

#### Event 到消息的映射与规范化

由 `fold` 维护 `State.messages`, 事件格式与 provider 消息格式分离:


- `message` (role=system/user) -> 追加对应消息; `message` (role=assistant) -> 追加 canonical assistant 消息 `{"role": "assistant", "content": str | None, "tool_calls": []}`, 并在 `assistant_message_index_by_turn[event.step_id]` 记录其下标.
- `tool_call` -> 取 `idx = assistant_message_index_by_turn.get(event.step_id)`; 若不存在则先追加 `content=None` 的 canonical assistant 消息并记录下标; 再把 `{"call_id", "name", "arguments"}` 追加到 `state.messages[idx]["tool_calls"]`; 写入 `call_tool_map[call_id] = tool`.
- `tool_result` -> 追加 `{"role": "tool", "call_id", "content": output, "ok": ok}`, 紧跟对应 tool_call.
- `checkpoint`, `error` -> 不产生 LLM 消息.
- 不变量: 一个 `step_id` 最多一条 assistant message event; `content=None` 时不产生 message event; 同一 turn 的多个 `tool_call` 合并到同一条 canonical assistant 消息 (`State.messages` 层面); 但事件流层面按逐个调用落盘, 顺序为 assistant message 事件在全部 `tool_call` 之前, 此后每个 `tool_call` 紧随其自身 `tool_result` (即 `tool_call(c1) -> tool_result(c1) -> tool_call(c2) -> tool_result(c2)`, 与 3.2 伪代码一致); `tool_result` 按 `call_id` 追加 tool message; 空字符串 `""` 与 `None` 是两个不同状态.
- `fold` 通过 `assistant_message_index_by_turn` 按 `event.step_id` 定位 canonical assistant 消息, 不依赖"最近一条"; replay 始终从根开始 fold, 因此从任意合法历史点派生都能得到确定的消息结构.
- `context.build` 接收 `state.messages` 并转换为目标 provider 的输入格式, 不再另行拼装 system (system 已作为事件落盘).

#### 状态派生 fold

`reducer.fold(state, event) -> State` 的契约 (唯一实现位于 `harness/eventlog/reducer.py`, 见 3.1; `EventLog.replay` 与 Loop 共用, Loop 通过注入的 `StateReducer` 调用):

```python
def fold(state: State, event: Event) -> State:
    """按事件增量派生 State (Event 与 BranchRef 均为 frozen, 只做不可变替换)."""
    state.branch = replace(state.branch, head_event_id=event.event_id)
    if event.type in ("tool_call", "tool_result") or (
        event.type == "message" and event.payload["role"] == "assistant"
    ):
        state.step_id = max(state.step_id, event.step_id + 1)
    # 按上表映射 messages, 维护 assistant_message_index_by_turn 与 call_tool_map
    # tool_call -> pending_tool_calls[call_id] = tool
    # tool_result -> 必须在 pending 中, 移入 completed_tool_calls, 按 JSON 规则生成 content
    # tool_result 对应 submit 且 ok=True -> status="succeeded", final_answer=output
    # error 且 recoverable=False -> status="failed", termination_code=code, last_error=ErrorInfo(...), 不推进 step_id
    return state
```

- `State.step_id` 表示下一次允许调用 LLM 的 turn: `system` / `user` `message`, `checkpoint` 与 terminal `error` (`recoverable=False`) 不推进 `step_id`; 同一 turn 的 assistant / `tool_call` / `tool_result` 事件 `step_id` 相同, 故 `max` 幂等, 一轮结束后 `state.step_id` 恰为下一 turn 序号.
- terminal `error` 不参与下一轮计算: 终止态 `State.step_id` 保持触发终止前的 next turn, 不因 error 事件自身 `step_id` 再推进. 可恢复 `error` (`recoverable=True`) 仅记录不中断, 也不推进.
- `tool_result` 关联约束: `call_id` 必须存在于 `pending_tool_calls`, 处理后移入 `completed_tool_calls`; 孤立 `call_id`, 重复 `tool_result`, 或 `submit` 无对应 submit call 均抛 `ReplayError`; `call_id` 唯一范围为当前 branch 的祖先闭包.
- `submit` 只有在对应 `tool_call` 已存在且 `ok=True` 时才置 `succeeded`; 首个成功 submit 置位后禁止继续 append.

#### fold 示例

终止事件后的最终 `State` (设本轮 `turn = 2`, 即触发前 `state.step_id = 2`; 终止 `error` 事件的 `step_id` 一律取本轮 `turn = 2`, 终止后 `State.step_id` 保留 `fold` 已推进的值):

`error` 事件的 `code` (也即 `termination_code` 与 `last_error.code`) 取自终止码全集: `max_steps`, `no_tool_call`, `duplicate_call_id`, `invalid_tool_order`, `malformed_response`, `provider_error`, `rate_limited`, `llm_timeout`, `llm_exception`; 无"子码"字段, 校验失败的具体原因写入 `message`.

| 终止事件                          | `status`    | `termination_code` | `last_error`                                  | `step_id` | `final_answer`    |
| ----------------------------- | ----------- | ------------------ | --------------------------------------------- | --------- | ----------------- |
| `error(max_steps)`            | `failed`    | `max_steps`        | `ErrorInfo("max_steps", ..., False)`          | `2`       | `None`            |
| `error(no_tool_call)`         | `failed`    | `no_tool_call`     | `ErrorInfo("no_tool_call", ..., False)`       | `3`       | `None`            |
| `error(provider_error)`       | `failed`    | `provider_error`   | `ErrorInfo("provider_error", ..., False)`     | `2`       | `None`            |
| `error(invalid_tool_order)`   | `failed`    | `invalid_tool_order` | `ErrorInfo("invalid_tool_order", ..., False)` | `2`       | `None`            |
| 成功 `submit` result            | `succeeded` | `None`             | `None`                                        | `3`       | submit 的 `output` |
| `tool_result(ok=False)` 可恢复失败 | `running`   | `None`             | `None`                                        | `3`       | `None`            |

说明: `no_tool_call` 与成功 `submit` 前已落 `assistant` message (`step=2`), `fold` 已将 `State.step_id` 推进到 `3`, 终止 `error` 自身不推进故保持 `3`; `max_steps` / `provider_error` / `invalid_tool_order` 在落 `assistant` message 之前终止, 故 `State.step_id` 仍为 `2`.

完整事件序列 (展示每步 `State.step_id`, 初始 `State.step_id = 0`, `max_steps = 2`):

```
user(step=0)        -> state.step_id = 0    # user 不推进; Loop 取 turn=0 调用 LLM
assistant(step=0)   -> state.step_id = 1    # 记录 assistant_message_index_by_turn[0]
tool_call(step=0)   -> state.step_id = 1    # 追加到 turn=0 的 canonical assistant 消息
tool_result(step=0) -> state.step_id = 1
assistant(step=1)   -> state.step_id = 2    # Loop 取 turn=1 调用 LLM; 完成后 step_id=2 >= max_steps, 下轮触发 max_steps 终止
tool_call(step=1)   -> state.step_id = 2
tool_result(step=1) -> state.step_id = 2
```

`max_steps` 的检查在 Loop 每轮开始处 (`state.step_id >= max_steps`), 因此 `max_steps=2` 恰好允许 2 轮 LLM 调用.

### 2.2 工具结果统一格式

所有工具执行结果统一为 `ToolResult`, 禁止工具自定义返回格式.

```python
@dataclass(frozen=True)
class ToolResult:
    """工具结果统一格式."""
    ok: bool                      # 执行是否成功
    output: str                   # 标准输出或最终文本; 失败时可含部分输出供模型纠错
    error: str | None             # 失败信息, 成功时为 None
    error_code: str | None        # 结构化错误码, 成功时为 None
    stderr: str                   # 标准错误
    exit_code: int | None         # 进程退出码, 非进程类工具或超时被杀时为 None
    timed_out: bool               # 是否超时
    signal: int | None            # 终止信号编号, 无则为 None (非 POSIX 恒为 None)
    truncated: bool               # output 或 stderr 任一流被截断
    duration: float               # 执行耗时, 单位秒, 使用 monotonic clock
    bytes_count: int              # 原始 stdout + stderr 字节数 (截断前)
```

字段语义与截断边界:

- `ok=False` 时 `error` 与 `error_code` 必填; `output` 可含部分 stdout, `stderr` 记标准错误, 二者均受截断策略约束. 进程类工具命令非零退出时 `error_code="nonzero_exit"`, `error` 记退出码摘要; 这是与 `unknown_tool` / `invalid_arguments` / `tool_exception` / `tool_timeout` 并列的工具错误码, 表示命令正常启动但以非零状态结束.
- `ok` 的判定: 进程类工具以 `exit_code == 0` 且未超时为准; 非进程类工具以执行无异常为准.
- 截断常量: `stdout_limit_bytes` 与 `stderr_limit_bytes` 分别限制两流上限 (L0 默认 64 KiB / 16 KiB, 由配置提供).
- 按字节截断; 先按字节截断再以 UTF-8 `errors="replace"` 解码, 多字节字符落在边界时用替换字符.
- `bytes_count = raw_stdout_bytes + raw_stderr_bytes` (截断前); `truncated = stdout_truncated or stderr_truncated`; `error` 字段不截断.
- 超时处理: 先 SIGTERM 再 SIGKILL 终止整个进程组, 保留已读取的 stdout/stderr; `timed_out=True`, `exit_code=None`, `signal` 为终止信号 (非 POSIX 为 None); `timed_out=True` 必须同时置 `error_code="tool_timeout"`.
- Tool timeout 归属: bash 超时由 `BashTool` 自身执行并返回 `tool_timeout`; `ToolRegistry` 不负责强制终止任意 Python Tool, 也不提供 timeout 参数给 `Tool.execute`.

### 2.3 核心接口 (Protocol)

#### LLM 交互类型与异常

```python
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

@dataclass(frozen=True)
class ToolCall:
    """模型发出的一次工具调用."""
    call_id: str                  # 在所属 branch 祖先闭包内唯一
    name: str
    arguments: JSONDict

@dataclass(frozen=True)
class LLMResponse:
    """模型响应统一格式, 由 provider 原始响应转换而来."""
    content: str | None           # 允许为空, 此时应有 tool_calls
    tool_calls: list[ToolCall]
    finish_reason: str | None
    usage: dict[str, int] | None  # 如 prompt_tokens / completion_tokens

class LLMError(Exception):
    """LLM 调用错误基类: code 可由子类默认或调用方覆盖."""
    default_code: str = "llm_exception"
    def __init__(self, message: str, code: str | None = None) -> None:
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
```

#### 核心接口 Protocol

```python
@runtime_checkable
class LLMClient(Protocol):
    """模型调用抽象: 只接收 provider-specific 消息, 便于注入 FakeLLM."""
    def complete(
        self,
        messages: list[ProviderMessage],
        tools: list[ToolSchema],
    ) -> LLMResponse: ...

@runtime_checkable
class Tool(Protocol):
    """工具抽象."""
    @property
    def name(self) -> str: ...
    @property
    def schema(self) -> ToolSchema: ...     # JSON Schema, 传给 LLM
    def execute(self, arguments: JSONDict) -> ToolResult: ...

@runtime_checkable
class ToolRegistry(Protocol):
    """工具注册表与分发: 保证不向 Loop 抛异常."""
    def register(self, tool: Tool) -> None: ...
    def dispatch(self, name: str, arguments: JSONDict) -> ToolResult: ...
    def schemas(self) -> list[ToolSchema]: ...

@runtime_checkable
class ContextBuilder(Protocol):
    """把 provider-neutral 消息转换为目标 provider 的输入格式."""
    def build(self, messages: list[Message]) -> list[ProviderMessage]: ...

@runtime_checkable
class StateReducer(Protocol):
    """状态转换抽象, 唯一实现在 eventlog/reducer.py."""
    def fold(self, state: State, event: Event) -> State: ...
    def validate_event(self, state: State, event: Event) -> None: ...  # 非法抛 InvalidEventError

@runtime_checkable
class EventLog(Protocol):
    """事件存储与树状状态访问抽象, 以 BranchRef 为唯一定位方式."""
    def create_run(self) -> str: ...
    def create_branch(self, run_id: str, branch_id: str) -> BranchRef: ...
    def get_branch(self, run_id: str, branch_id: str) -> BranchRef: ...
    def append(self, branch: BranchRef, draft: EventDraft) -> tuple[Event, BranchRef]: ...
    def fork(self, branch: BranchRef, source_event_id: str, new_branch_id: str) -> BranchRef: ...
    def replay(self, branch: BranchRef) -> State: ...
    def export_jsonl(self, branch: BranchRef, path: Path) -> None: ...
    def export_current_jsonl(self, run_id: str, branch_id: str, path: Path) -> None: ...
```

#### 错误码与异常处理

- LLM 异常类与 `code`: `MalformedResponseError` -> `malformed_response`, `ProviderError` -> `provider_error`, `RateLimitedError` -> `rate_limited`, `LLMTimeoutError` -> `llm_timeout`, 其他 `LLMError` -> `llm_exception`.
- Tool 错误码: `unknown_tool` (未注册), `invalid_arguments` (参数校验失败), `tool_exception` (已注册工具执行抛异常), `tool_timeout` (执行超时), `nonzero_exit` (命令以非零退出码结束).
- LLM adapter 必须把所有 provider 异常 (含 SDK 抛普通异常但 HTTP 429 / 超时的情形) 转换为对应 `LLMError` 子类; Loop 不得收到未包装的 provider 异常. `context.build` 与 `tools.schemas()` 自身抛 `MalformedResponseError` (终止码 `malformed_response`, 属 `LLMError` 子类), 由 Loop 既有 except 分支捕获落 `error` event, 不由 CLI 裸兜底.
- `ToolRegistry.dispatch` 保证不向 Loop 抛异常: 未注册工具返回 `unknown_tool`, 参数非法返回 `invalid_arguments`, 已注册工具抛异常时转为 `ToolResult(ok=False, error_code="tool_exception", ...)`. 工具异常以 `ToolResult` 形式进入事件流, 由模型纠错, 不单独产生 `error` 事件.
- `LLMClient.complete` 失败向上抛 `LLMError` 子类, 由 Loop 捕获并落 `error` 事件终止; 非 `LLMError` 的非持久化异常同样由 Loop 转为 `error` event 后返回 failed `State`, 不向 CLI 抛普通异常. 但 `EventLog.append` 的持久化失败 (含落 `error` event 再次失败) 属基础设施错误, Loop 向 CLI 抛 `InfrastructureError`, 不伪造已落盘 (见 3.2).

#### 接口间数据契约与校验边界

- 消息分层唯一约定: `State.messages` 为 provider-neutral `Message`; `ContextBuilder.build` 独占 neutral → provider-specific 的转换, 输出 `ProviderMessage`; `LLMClient.complete` 只接收 `list[ProviderMessage]`. `ProviderMessage` 固定为 OpenAI chat 消息格式:
  - `system` / `user`: `{"role": "system" | "user", "content": str}`.
  - `assistant`: `{"role": "assistant", "content": str | None, "tool_calls": [{"id": <call_id>, "type": "function", "function": {"name": str, "arguments": <JSON 字符串>}}]}` (无 tool_calls 时省略或为空数组; `arguments` 由 `NeutralToolCall.arguments` 的 dict 经 `json.dumps` 得到).
  - `tool`: `{"role": "tool", "tool_call_id": <call_id>, "content": str}` (由 `NeutralToolMessage.call_id` 映为 `tool_call_id`, 不带 `name`).
  - `OpenAICompatClient` 只负责把该格式序列化进请求体 `messages` 字段与解析响应, `FakeLLM` 直接接收同一格式, 不再做二次转换.
- append 与 fold 语义校验边界: `reducer.fold` 是状态派生的唯一规则来源, 并导出纯校验函数 `validate_event(state: State, event: Event) -> None` (非法则抛 `InvalidEventError` 子类), 供 `append` 与 `replay` 共用; 事务内校验顺序与不变量见 3.1 关键流程.
- FakeLLM 脚本为有序 `LLMResponse` 列表; `ToolCall.call_id` 唯一范围为所属 branch 祖先闭包.

### 2.4 编码与类型约定

- 配置用 dataclass, CLI 用 typer, 模板用 jinja (当前无模板需求, 不引入).
- 全面类型标注, 内置泛型用 `list` / `dict`, 不用 `List` / `Dict`; 公共接口统一使用 `JSONValue` / `JSONDict` / `Message` / `ProviderMessage` / `ToolSchema` 分层类型, 不退回 `dict[str, object]`.
- 函数代码 (不含注释) 尽量 <50 行, 最大 <100 行; 每个类与成员变量有 docstring, 重要的函数 或者 >30 行函数有 docstring.
- 捕获具体异常, 避免裸 `except:`.

### 2.5 实现类与异常归属

具体实现类与构造签名 (Protocol 见 2.3, 此处给编码用的具名类):

| 模块 | 实现类 | 构造签名 |
| --- | --- | --- |
| `eventlog` | `SQLiteEventLog` | `__init__(self, db_path: Path)` |
| `eventlog` | `StateReducerImpl` | `__init__(self)` (实现 `fold` / `validate_event`, 位于 `eventlog/reducer.py`) |
| `tools` | `DefaultToolRegistry` | `__init__(self, workspace_root: Path, *, tool_timeout: float, stdout_limit_bytes: int, stderr_limit_bytes: int)` |
| `tools` | `BashTool` | `__init__(self, workspace_root: Path, *, timeout: float, stdout_limit_bytes: int, stderr_limit_bytes: int)` |
| `tools` | `SubmitTool` | `__init__(self)` |
| `llm` | `OpenAICompatClient` | `__init__(self, api_key: str, *, model: str, base_url: str, timeout: float = 60.0)` |
| `llm` | `FakeLLM` | `__init__(self, script: list[LLMResponse])` |
| `context` | `OpenAIContextBuilder` | `__init__(self)` (实现 `ContextBuilder`, neutral → OpenAI chat 格式) |
| `loop` | `Loop` | `__init__(self, log: EventLog, llm: LLMClient, tools: ToolRegistry, context: ContextBuilder, reducer: StateReducer)` |
| `cli` | `app` | typer 应用, `run` 命令参数见 3.9 |

异常层次与归属 (公共异常在 `harness/protocol.py` 或对应模块定义, 均不进 `__init__.py` re-export 白名单):

```
Exception
├── LLMError                     # protocol.py, 见 2.3
│   ├── MalformedResponseError
│   ├── ProviderError
│   ├── RateLimitedError
│   └── LLMTimeoutError
├── EventLogError                # eventlog, 以下均属持久化/一致性错误
│   ├── InvalidEventError        # validate_event 拒绝候选事件 (payload schema / 顺序 / call_id)
│   ├── InvalidForkSourceError   # fork source 非完整 turn 边界
│   ├── ConcurrentAppendError    # stale head 乐观并发校验失败
│   ├── ReplayError              # replay 遇破坏树结构 / 孤立工具结果
│   ├── UnknownEventTypeError    # append 遇未知事件类型
│   ├── InvalidBranchIdError     # create_branch 非法 branch_id
│   ├── UnsupportedSchemaVersionError  # migration 遇 user_version > 1
│   ├── UnsupportedEventSchemaError    # replay 遇 event schema_version != 1
│   ├── InvalidDatabaseError     # migration schema 校验失败
│   └── ExportError              # JSONL 导出失败 (含非标准 JSON 值)
└── InfrastructureError          # protocol.py (不入白名单), 包装 EventLog 持久化失败 (见下)
```

包装责任与边界:
- `InfrastructureError` 定义于 `harness/protocol.py` (不加入 `__init__.py` re-export 白名单), 供 eventlog 抛出, loop 传播, cli 捕获三方共用, 不违反 1.3 的分层依赖.
- `SQLiteEventLog.append` 捕获底层 `sqlite3.Error` 并包装为 `InfrastructureError` 向 Loop 抛出 (含为落 `error` event 再次 append 失败); Loop 不重复包装, 直接向 CLI 传播, 不伪造已落盘.
- `validate_event` 与 `append` 语义校验一致, 理论上整轮预校验通过后 `append` 不应再抛 `InvalidEventError`; 若仍抛, 视为违反不变量, Loop 将其包装为 `InfrastructureError` 上报 CLI, 而非吞掉.
- CLI 捕获 `InfrastructureError` 时, 通过 `log.get_branch(run_id, "main")` 重新读取最后已知 head 尽力导出 trajectory 并返回退出码 1; 不再依赖局部变量中可能过时的 `BranchRef`.

## 3. 模块设计准则


### 3.1 EventLog (`harness/eventlog/`)

#### 职责与边界

事件 dataclass, schema, SQLite 存储, reducer, replay, fork, JSONL 导出; 是运行期唯一事实来源, 不 import `loop` 或 `llm`. 内部文件划分: `model.py` (事件与对象模型), `reducer.py` (`fold` 的唯一实现), `sqlite.py` (存储), `jsonl.py` (导出). 上游由 Loop 调用 `append`, 下游向 Context / Tracing / Eval 提供事件与导出; 不单设 storage 模块. `EventLog` 是唯一合法写入口, 不支持手工 SQL 写入或直接修改 branch head.

#### 对外契约

对外实现 2.3 的 `EventLog` Protocol (签名以 2.3 为准, 此处不重复). 所有方法以 `BranchRef` 的 `(run_id, branch_id)` 定位; `head_event_id` 为快照值与乐观并发校验值. SQLite schema:

```sql
PRAGMA foreign_keys = ON;

CREATE TABLE runs (
    run_id        TEXT PRIMARY KEY,
    created_at    TEXT NOT NULL
);
CREATE TABLE branches (
    run_id        TEXT NOT NULL,
    branch_id     TEXT NOT NULL,
    head_event_id TEXT REFERENCES events(event_id),
    created_at    TEXT NOT NULL,
    PRIMARY KEY (run_id, branch_id),
    FOREIGN KEY (run_id) REFERENCES runs(run_id)
);
CREATE TABLE events (
    seq             INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT NOT NULL UNIQUE,
    run_id          TEXT NOT NULL,
    branch_id       TEXT NOT NULL,
    parent_id       TEXT REFERENCES events(event_id),
    step_id         INTEGER NOT NULL CHECK (step_id >= 0),
    schema_version  INTEGER NOT NULL CHECK (schema_version > 0),
    type            TEXT NOT NULL CHECK (type IN ('message','tool_call','tool_result','checkpoint','error')),
    payload_json    TEXT NOT NULL CHECK (json_valid(payload_json)),
    created_at      TEXT NOT NULL,
    FOREIGN KEY (run_id, branch_id) REFERENCES branches(run_id, branch_id)
);
CREATE INDEX idx_events_run ON events(run_id);
CREATE INDEX idx_events_branch ON events(branch_id);
CREATE INDEX idx_events_parent ON events(parent_id);
```

- `PRAGMA foreign_keys = ON` 必须对每个 SQLite connection 执行, 且在事务之前设置.
- `events` 单一 append-only log, 不更新不删除; `branches` 保存 `head_event_id`, 可移动; `runs` 只存 run 身份, 不存 status.
- 约束分工: 外键, CHECK, `json_valid` 由 SQLite 强制; 以下在同一写事务内手动检查并抛具体异常: `parent_id` 存在且与当前事件同 run, parent 是当前 head 或其祖先, 跨 run head 或 parent 拒绝 (`ReplayError`), branch 名冲突拒绝, 未知 `type` 拒绝 (`UnknownEventTypeError`), replay 遇破坏树结构的数据抛 `ReplayError` 不静默修复; 禁止手工 SQL 修改 head (应用层只经 `append` / `fork` 写入). 由于 fork 允许 head 指向源 branch 的事件, 不能要求 head 与 branch 的 `branch_id` 相同, 但必须校验 `run_id` 一致.
- `BranchRef` 快照语义统一: `append` 以 `branch.head_event_id` 做乐观并发校验 (`UPDATE branches SET head_event_id = ? WHERE run_id = ? AND branch_id = ? AND head_event_id IS ?`), 更新行数不为 1 时抛 `ConcurrentAppendError` 并整体回滚, 成功返回 `(Event, BranchRef(新 head))`; `replay(branch)` 与 `export_jsonl(branch)` 均以 `branch.head_event_id` 为快照回放/导出, 同一 `BranchRef` 始终代表同一历史状态; `export_current_jsonl(run_id, branch_id, path)` 另实时读取数据库当前 head 导出. Loop 与 CLI 每次 append 后用返回的新 `BranchRef` 更新引用.
- run / branch / head 语义: `create_run` 原子创建 run 与初始 branch `main` (head 为 None), 返回 `run_id`; `create_branch(run_id, branch_id)` 只能创建非 `main` branch (`create_branch(run_id, "main")` 抛 `InvalidBranchIdError`), `branch_id` 匹配 `[A-Za-z0-9_.-]+`, 长度 1..64, 非空 `run_id`, 同 run 内唯一; 新建 branch 的 head 为 None. `create_branch` 与 `fork` 共用同一内部事务 helper, `fork` 不调用会独立提交的 public `create_branch`, 避免设置 head 失败时残留 head=None 的空 branch (失败整体回滚). `fork(branch, source_event_id, new_branch_id)` 的 source 须位于 `branch.head_event_id` 的祖先闭包内, 且属于**完整 turn 边界事件** (见本节 关键流程); 创建 branch 与设置 head 原子完成.
- JSONL 导出 (祖先闭包): `export_jsonl(branch)` 以 `branch.head_event_id` 为起点沿 `parent_id` 回溯到根导出完整祖先闭包 (含来自源 branch 的继承事件), 按 `seq` 升序, 每行保留事件原始 `branch_id` 与 `schema_version`. 文件写入语义: 写临时文件后原子 rename 覆盖目标文件, UTF-8 编码, 每行末尾 newline, 固定 key 顺序 (`event_id, run_id, branch_id, seq, parent_id, step_id, schema_version, type, created_at, payload`), 单条 read transaction 固定 head, 导出期间禁止 append, 非标准 JSON 值 (`NaN` / `Inf`) 由 `json.dumps(allow_nan=False)` 拒绝并抛 `ExportError`.

```json
{"event_id":"...","run_id":"...","branch_id":"...","seq":1,"parent_id":null,"step_id":0,"schema_version":1,"type":"message","created_at":"2026-12-25T...","payload":{"role":"user","content":"..."}}
```

用途: 供外部评测与审阅消费 (trajectory 导出), SQLite replay 是系统内部能力, 当前不支持 JSONL import/restore; `schema_version` 只保证导出字段向后兼容.

- 数据库 migration: 打开 connection -> 设置并验证 `PRAGMA foreign_keys = 1` -> 读 `PRAGMA user_version`: `0` 且空库则在 `BEGIN IMMEDIATE` 事务中创建三张表, 成功后设 `user_version = 1`; `1` 则校验 schema 完整性不重复迁移; `> 1` 抛 `UnsupportedSchemaVersionError`; `0` 但存在残留表抛 `InvalidDatabaseError`; 任意迁移失败整体 rollback 且 `user_version` 保持原值; 可在迁移后执行 `PRAGMA integrity_check`. schema 校验清单: `sqlite_master` 中恰好存在 `runs`, `branches`, `events` 三张表与 `idx_events_run`, `idx_events_branch`, `idx_events_parent` 三个索引; `PRAGMA table_info` 列集合, 类型, NOT NULL 与 CHECK 匹配 DDL; `PRAGMA foreign_key_list` 外键匹配 DDL; `PRAGMA user_version == 1`; 任一不符抛 `InvalidDatabaseError`. 事件 `schema_version` 与数据库 `user_version` 相互独立, 不要求相等.
- 不变量: 同一 branch 反复 replay 得同一 `State`; fork 分支 replay 前缀与原分支一致; Loop 内增量 `fold` 得到的 `State` 与 `replay(branch)` 完全一致. `State` 相等性用 dataclass equality, `dict` 按键值比较不按插入顺序, `messages` 只允许定义字段不允许多余字段; canonical JSON 形式按字段声明顺序序列化, 供 fixture 比对.

#### 验证方式

- 顺序 append 无丢失无乱序, 写读 1e4 事件量级一致 (单次 append 因事务内需 replay 派生 State 为 O(n), 故验收规模取 1e4 而非更高); 已提交 `seq` 单调 (允许回滚间隙).
- 同一 branch 多次 replay 结果一致; 任意合法祖先事件 fork 不污染源分支; fork 分支导出包含完整祖先前缀; 导出 JSONL 的字段与 SQLite 查询结果一致; 事件写入与 head 更新事务原子化.
- stale BranchRef 抛 `ConcurrentAppendError`; 非法 parent, 跨 run parent/head, 非祖先或非完整 turn 边界 fork source, 未知 type, 重复 branch 名, migration 失败回滚的单测.

#### 关键流程

- 树状 parent 指针与 fork: `append` 自动以目标 branch 当前 head 的 `event_id` 作为 `parent_id`, 首事件为 None; `EventDraft` 不含 `parent_id`, 调用方不能自由指定; `fork` 不复制事件, 仅新增 branch 行指向 `source_event_id`, 源 branch 不受影响.
- fork 边界 (完整 turn 边界): `source_event_id` 必须是目标 branch 祖先闭包内且满足以下之一的事件: (1) 初始 `user` event; (2) 某一 turn 的**最后一个** `tool_result`, 且该 turn 的全部 `tool_call` 集合与 `tool_result` 集合完全相等 (即该 turn 所有调用均已完成); (3) terminal `error`; (4) 成功 `submit` result. EventLog 在事务内读取 source 所属 turn 的完整祖先事件, 校验该 turn 的 `tool_call` 与 `tool_result` 集合相等且 source 是该 turn 最后一个事件, 否则抛 `InvalidForkSourceError` (例如同 turn 两个 `tool_call` 仅完成第一个时 fork 必须拒绝). 从终止事件本身 fork 只允许只读分析, 新 branch 的祖先闭包仍含该 terminal event 故 replay 后保持 `succeeded`/`failed`; 真正续跑须选择 terminal 之前的完整 turn 边界作为 source. 不支持在 turn 中途 (`assistant` / `tool_call` 之后且 `tool_result` 未齐) fork, 避免产生无 pending tool call 状态的语义不完整对话. fork 定位服务于控制变量评测对照与 state 派生一致性验证, 而非面向用户的产品功能; 分支合并与可视化后续叠加, 不改契约.
- replay 与 state 派生: 从 `branch.head_event_id` 沿 `parent_id` 回溯至根, 反转得时间序列, 从初始 `State` 依次调用 `reducer.fold(state, event)` (见 2.1) 派生最终 `State`; `checkpoint` 仅推进 head.
- append 与 fold 语义校验边界: `append` 在同一写事务内按 `branch.head_event_id` 从当前快照派生 `State` (即 `replay(branch)`), 对候选事件调用 `reducer.validate_event(state, event)` (含 payload schema, `tool_result` 的 pending/completed, `call_id` 唯一, 事件顺序) 后再写事件行并更新 head; 校验失败抛 `InvalidEventError` 并整体回滚, 保证 append 成功后 `reducer.fold` 不再因事件合法性抛异常. `validate_event` 构造的候选 `Event` 只能依赖 `type`, `step_id`, `payload` 与当前 `state` (`event_id`, `seq`, `parent_id`, `schema_version`, `created_at` 由 `append` 分配, 校验时不参与). 事务顺序为: 校验乐观并发 head -> 派生 State -> `validate_event` -> 写 `events` 行 -> `UPDATE branches SET head_event_id`, 任一步失败整体回滚. Loop 的整轮预校验与之配合, 任何非法事件均不落盘.

### 3.2 Loop (`harness/loop/`)

#### 职责与边界

L0 主循环, <300 行, 无框架, 原生 tool use; 只依赖 `harness/protocol.py` 的 Protocol 与注入的 `StateReducer`, 不直接依赖 SQLite 或具体 provider.

#### 对外契约

可执行签名 (唯一入口, 所有依赖经构造函数注入):

```python
class Loop:
    """L0 原生 tool use 主循环."""
    def __init__(
        self,
        log: EventLog,
        llm: LLMClient,
        tools: ToolRegistry,
        context: ContextBuilder,
        reducer: StateReducer,
    ) -> None: ...

    def run(self, branch: BranchRef, *, max_steps: int) -> State: ...
```

`tool_schemas` 由 `tools.schemas()` 获取; `context.build` 接收 `state.messages`; `reducer.fold` 为唯一状态转换入口; `run` 返回终止后的 `State`, 调用方据 `state.status` 判断结果与退出码.

停止条件 (优先级自上而下), 每种结束均对应 `RunStatus`:

1. `submit` 成功工具被调用 -> `status="succeeded"`, 记录 `final_answer`.
2. `step_id >= max_steps` -> `status="failed"`, 记 `Error(max_steps)`.
3. 模型未产生任何 tool_call 且未 submit -> `status="failed"`, 记 `Error(no_tool_call)`.
4. LLM 抛 `LLMError` (含整轮预校验失败) -> `status="failed"`, 记对应 `Error` (见 2.3 错误码与异常处理).

整轮响应预校验与 submit 语义: 在写入本轮任何事件前, 先对整轮 `LLMResponse` 做确定性校验 (本轮 `call_id` 互不重复且不与祖先闭包冲突, `arguments` 为合法 `JSONDict`, `submit` 数量至多 1, 若出现 submit 则必须是本轮 `tool_calls` 的最后一个否则报 `invalid_tool_order`, `tool_call` / `tool_result` 结构合法). 校验失败只落一个不可恢复 `error` event, 其 `code` 取具体终止码 (`duplicate_call_id` / `invalid_tool_order` / `malformed_response`, 见 2.1 终止码全集), 不落部分非法 `tool_call`, 保证不产生非法历史. 因 submit 已被限定为最后一个调用, 执行时不会出现"submit 成功后跳过后续调用"或多次 submit 的轨迹不完整情形; `final_answer` 只取首个成功 submit 的 `output`; submit 失败 (`ok=False`) 不结束循环, 由模型纠错. 终止态不再 append 普通事件, 续跑须 fork 新 branch.

多工具调用的非原子执行: 一轮内多个 `tool_call` 按列表顺序逐个执行并逐个 append `tool_call` / `tool_result`, 非原子事务; 前序调用可能已产生外部副作用 (如 bash 写文件) 并落盘, 后续调用若遇基础设施错误或进程中断, 历史只含已完成的部分结果, 事件流停在最后一个成功 append 的 head. L0 接受这种部分执行语义, 不回滚已发生的副作用, 也不自动重放未完成的 `tool_call`; 中断后的续跑须从完整 turn 边界 fork, 由模型依据已有部分结果决定下一步 (见 3.9 与第 5 节).

异常边界与兜底: 区分两类失败.
- 可记录运行错误: `LLMError` 子类, `context.build` / `tools.schemas()` / `fold` 的异常及其他非持久化异常, `Loop.run` 捕获后落一个不可恢复 `error` event 并返回 failed `State`, 不向 CLI 抛普通异常.
- 基础设施错误: `EventLog.append` 抛出的持久化异常 (含 SQLite 连接失效及为落 `error` event 再次 append 失败), 属 `Loop` 无法写入事件的情形, 允许向 CLI 抛专门的 `InfrastructureError` (包装原始异常), 不吞掉也不伪造已落盘; `State.branch` 仅保证指向最后一次成功 append 的 head, 不保证该 error 已记录. CLI 对 `InfrastructureError` 用最后已知 head 尽力导出 trajectory 并返回退出码 1 (见 3.9).

#### 验证方式

- 固定 fixture 用 FakeLLM 跑通并落盘完整 trajectory; 多轮上下文正确传递, 工具结果进入下一轮消息; 一轮多工具调用不额外消耗 `max_steps`; 完整事件序列的每步 `State.step_id` 与 2.1 示例一致.
- 四类停止条件与异常路径 (malformed_response / provider_error / rate_limited / llm_timeout / invalid_tool_order / duplicate_call_id) 各有对应用例, replay 后能还原终止状态与原因.
- 整轮预校验用例: 重复 `call_id`, 孤立或重复 `tool_result`, 非法 `arguments`, submit 无对应 call 时只落一个 error event 且无部分非法 tool_call 落盘, CLI 仍可导出失败 trajectory.

#### 关键流程

```
state = log.replay(branch)
while state.status == "running":
    if state.step_id >= max_steps:            # 停止条件: LLM 轮数上限
        draft = EventDraft(state.step_id, "error",
                           {"code": "max_steps", "message": "step limit", "recoverable": False})
        event, branch = log.append(branch, draft)
        state = reducer.fold(state, event); break
    turn = state.step_id                      # 本轮所有事件共用同一 step_id
    try:
        provider_messages: list[ProviderMessage] = context.build(state.messages)
        schemas = tools.schemas()
        resp: LLMResponse = llm.complete(provider_messages, schemas)
        validate_response(resp, state)        # 整轮预校验, 含 submit 必须是最后一个调用
    except Exception as exc:                  # 含 LLMError 子类与未预期异常, 统一转 error event
        code = exc.code if isinstance(exc, LLMError) else "llm_exception"
        draft = EventDraft(turn, "error", {"code": code, "message": str(exc), "recoverable": False})
        event, branch = log.append(branch, draft)
        state = reducer.fold(state, event); break
    if resp.content is not None:              # content=None 时不产生 message event
        draft = EventDraft(turn, "message", {"role": "assistant", "content": resp.content})
        event, branch = log.append(branch, draft)
        state = reducer.fold(state, event)
    if not resp.tool_calls:                   # 无工具调用且未 submit
        draft = EventDraft(turn, "error",
                           {"code": "no_tool_call", "message": "no tool call", "recoverable": False})
        event, branch = log.append(branch, draft)
        state = reducer.fold(state, event); break
    for call in resp.tool_calls:
        draft = EventDraft(turn, "tool_call",
                           {"call_id": call.call_id, "tool": call.name, "arguments": call.arguments})
        event, branch = log.append(branch, draft)
        state = reducer.fold(state, event)
        result = tools.dispatch(call.name, call.arguments)   # 保证不抛异常
        draft = EventDraft(turn, "tool_result", {"call_id": call.call_id, **asdict(result)})
        event, branch = log.append(branch, draft)
        state = reducer.fold(state, event)
        if call.name == "submit" and result.ok:
            break                             # reducer.fold 已据成功 submit 置 succeeded
return state
```

`EventDraft` (见 2.1) 统一承载事件草稿, `step_id` 取本轮 `turn` (同一轮所有事件共用), `parent_id` 由 `append` 从当前 head 推导; 每次 `append` 返回 `(event, branch)` 后立刻以 `reducer.fold` 更新 `state`, 循环内不直接修改 `state` 字段. 预算控制: 当前只做 `max_steps` 轮数上限, token/成本预算后续扩展.

### 3.3 Tools (`harness/tools/`)

#### 职责与边界

注册表, 工具分发, 工具结果统一格式构造; 只依赖 `harness/protocol.py`, 不 import `eventlog` 内部实现.

#### 对外契约

对外实现 2.3 的 `ToolRegistry` Protocol (签名以 2.3 为准, 此处不重复). `dispatch` 保证不向 Loop 抛异常, 按失败原因返回 `ToolResult(ok=False, error_code=...)`: `unknown_tool` (未注册), `invalid_arguments` (参数校验失败), `tool_exception` (已注册工具执行抛异常), `tool_timeout` (超时), `nonzero_exit` (命令非零退出). 所有工具返回 `ToolResult` (见 2.2).

`submit` 契约: 参数 JSON Schema 为 `{"type": "object", "required": ["answer"], "properties": {"answer": {"type": "string"}}}`, `answer` 必填且为 string, 允许空字符串; 缺少或非 string 返回 `invalid_arguments`; submit 执行失败只产生 `ToolResult(ok=False)` 不终止循环; 首个成功 submit 的 `output` 设置 `final_answer` 并置 `succeeded`, 之后禁止继续 append.

L0 工具集为单 bash 动作工具 + submit 完成信号工具.

- `bash`: 唯一动作工具, 参数 `{"command": str}`. 以 `workspace_root` 为工作目录执行 shell 命令, 不做容器, 返回 `ToolResult` (见 2.2, 超时归属亦见 2.2). 安全边界声明: **L0 bash 不提供安全隔离, 不承诺路径隔离, 网络隔离, 凭据隔离或命令级安全 (不阻止 `cd ..`, 绝对路径, 符号链接, 子进程, 网络或凭据读取); 仅适用于受信任机器与受信任任务.** 完整隔离由后续容器沙箱提供.
- `submit`: 完成信号工具, 参数 `{"answer": str}`. 不执行副作用, 返回 `ok=True, output=answer`, 由 `reducer.fold` 据成功 submit 置 `succeeded`.

#### 验证方式

- 参数校验与 `invalid_arguments`; 命令非零退出返回 `ToolResult(ok=False, error_code="nonzero_exit")` 且 `error` 与 `exit_code` 正确; 已注册工具抛异常被转为 `tool_exception` 而不穿透.
- 超时强杀并记录 `timed_out` / `signal` / `error_code="tool_timeout"`; 截断边界与 `bytes_count` / `truncated` 标记; 未注册工具与 `submit` 参数校验 (含缺 answer 与空 answer) 行为.

### 3.4 LLM (`harness/llm/`)

#### 职责与边界

`LLMClient` 实现, 模型调用与测试替身; 只依赖 2.3 的 Protocol.

#### 对外契约

对外实现 2.3 的 `LLMClient` Protocol (签名以 2.3 为准, 此处不重复). 将 provider 原始响应统一转换为 `LLMResponse`. 转换或解析失败抛 `MalformedResponseError`, 网络/超时/429 抛 `ProviderError` / `LLMTimeoutError` / `RateLimitedError`, 由 Loop 落 `error` 事件终止. 所有 provider 异常必须包装为 `LLMError` 子类, 不得向 Loop 泄漏裸异常; HTTP 429 但 SDK 抛普通异常时由 adapter 识别并转 `RateLimitedError`.

`OpenAICompatClient` (基于 `httpx`) 与 `FakeLLM`. `OpenAICompatClient` 只接收 `list[ProviderMessage]` (OpenAI chat 格式, 由 `ContextBuilder` 转换, 见 2.3), 负责 HTTP 序列化与响应映射, 不做 neutral→provider 转换; `FakeLLM` 同样接收 `list[ProviderMessage]`, 按预设脚本 (有序 `LLMResponse` 列表, 见 2.3 LLM 交互类型与异常) 返回响应, 脚本耗尽时抛 `ProviderError`; 使 loop 与 EventLog 测试不依赖真实模型与网络, 保证 CI 确定性.

`OpenAICompatClient` 最小 adapter 契约:

- endpoint: `POST {base_url}/chat/completions`, `base_url` 默认 `https://api.openai.com/v1`; header `Authorization: Bearer {HARNESS_OPENAI_API_KEY}`.
- 请求体: `{"model": <--model>, "messages": <ProviderMessage 列表>, "tools": [{"type": "function", "function": {"name": ..., "description": ..., "parameters": <ToolSchema>}} for schema in tools], "tool_choice": "auto"}`; `ToolSchema` 直接作为 `parameters`.
- assistant tool call 的 `arguments` 在 provider 侧为 JSON 字符串, adapter 经 `json.loads` 转为 `JSONDict` 后填入 `ToolCall.arguments`; 解析失败抛 `MalformedResponseError`.
- 响应映射: `choices[0].message.content` -> `LLMResponse.content`, `choices[0].message.tool_calls` -> `list[ToolCall]`, `choices[0].finish_reason` -> `finish_reason`, `usage` -> `usage`.
- HTTP 状态码映射: `400` -> `ProviderError`, `401` / `403` -> `ProviderError`, `404` -> `ProviderError`, `429` -> `RateLimitedError`, `5xx` -> `ProviderError`, 读超时 -> `LLMTimeoutError`; 其余 SDK 异常包装为 `ProviderError`, 不向 Loop 泄漏裸异常.
- request timeout 默认 60s, 由配置提供; L0 不做重试 (重试留待后续版本).

#### 验证方式

- `FakeLLM` 脚本回放一致; `LLMResponse` 转换单测 (含 `call_id`, `usage`, 空 `content`); 脚本耗尽与 429 识别单测.
- 注入 malformed_response, provider_error, rate_limited, llm_timeout, 超长输出各若干次, 均抛对应异常并被 Loop 捕获落盘.

### 3.5 Context (`harness/context/`)

#### 职责与边界

消息组装器, 供 loop 生成 LLM 输入, 只处理 `list[Message]` 结构.

#### 对外契约

对外实现 2.3 的 `ContextBuilder` Protocol (签名以 2.3 为准, 此处不重复). `context.build(state.messages)` 把 provider-neutral 消息转换为目标 provider 的输入格式, 不新增跨模块契约, 不拼装 system (system 已作为事件落盘); 转换失败抛 `MalformedResponseError` (见 2.3 错误码与异常处理).

#### 验证方式

- 转换正确性单测 (canonical assistant 消息, tool message, system/user 消息); 与 Loop 联调确认输入符合 `LLMClient` 契约.

### 3.6 Checkpoint (`harness/checkpoint/`)

#### 职责与边界

此模块当前不做.

#### 对外契约

此模块当前不做.

#### 验证方式

此模块当前不做.

### 3.7 Sandbox (`harness/sandbox/`)

#### 职责与边界

此模块当前不做.

#### 对外契约

此模块当前不做.

#### 验证方式

此模块当前不做.

### 3.8 Tracing (`harness/tracing/`)

#### 职责与边界

此模块当前不做.

#### 对外契约

此模块当前不做.

#### 验证方式

此模块当前不做.

### 3.9 CLI (`harness/cli/`)

#### 职责与边界

typer 命令行入口, 组装依赖并启动 loop.

#### 对外契约

遵循 2.4 的 typer 选型约束, `pyproject.toml` 定义 `[project.scripts] harness = "harness.cli:app"`. 命令:

```
uv run harness run --task-file <path> --workspace <path> --db <path> \
  --output-dir <path> --max-steps <int> --provider <fake|openai> \
  [--fixture <path>] [--system-prompt <str>] [--model <name>] [--base-url <url>]
```

唯一初始化顺序 (先读 task-file 再 create_run, 读取失败不创建 run; run_id 由 EventLog 生成, CLI 不自行生成; system prompt 落事件流):

```
task_text = Path(task_file).read_text(encoding="utf-8")   # 失败返回退出码 2, 不创建 run
run_id = log.create_run()            # 原子创建 run 与初始 branch main
main = log.get_branch(run_id, "main")
_, main = log.append(main, EventDraft(0, "message", {"role": "system", "content": system_prompt}))  # 失败返回退出码 1
_, main = log.append(main, EventDraft(0, "message", {"role": "user", "content": task_text}))        # 失败返回退出码 1
state = Loop(log, llm, tools, context, reducer).run(main, max_steps=max_steps)
log.export_jsonl(state.branch, output_dir / f"{run_id}.jsonl")
```

配置清单 (优先级: 命令行显式 flag > `--fixture/manifest.json` > 默认值; `--provider openai` 时 manifest 缺省则用默认值):

| 配置项 | 默认值 | CLI flag | manifest 字段 |
| --- | --- | --- | --- |
| `max_steps` | `50` | `--max-steps` | `max_steps` |
| `tool_timeout` | `30.0` (秒) | 无 (仅 manifest/配置) | `tool_timeout` |
| `stdout_limit_bytes` | `65536` | 无 | `stdout_limit_bytes` |
| `stderr_limit_bytes` | `16384` | 无 | `stderr_limit_bytes` |
| `system_prompt` | CLI 固定默认模板 | `--system-prompt` | `system_prompt` |
| `workspace` | 当前目录 | `--workspace` | `workspace` |
| `db` | `.runs/run.sqlite` | `--db` | 无 |
| `output_dir` | `--db` 所在目录 | `--output-dir` | 无 |
| `provider` | `openai` | `--provider` | `provider` |
| `model` | `gpt-4o-mini` | `--model` | 无 |
| `base_url` | `https://api.openai.com/v1` | `--base-url` | 无 |

- 任务来源: `--task-file` 提供 user message; system prompt 作为 `message(role="system")` 事件落盘, 保证 LLM 输入可复现; 各配置项默认值与优先级见上方配置清单.
- trajectory 导出必须使用 `loop.run` 返回的 `state.branch` (指向最后一次成功 append 的 head), 不得继续使用传入 Loop 的旧 `main` 引用; `Loop.run` 对所有可记录运行错误返回 failed `State` 而非抛普通异常, 因此这类失败也含真实 error event. 若 `Loop.run` 抛 `InfrastructureError` (持久化失败), CLI 用最后已知 head (初始为 `main`, 之后为最近一次成功 append 的 `BranchRef`) 尽力导出 trajectory 并返回退出码 1, 且不伪造 error event; 导出本身失败同样返回退出码 1.
- FakeLLM 配置: `--provider fake` 时从 `--fixture/llm.json` 读取脚本; `--fixture` 未提供或文件不存在返回参数错误 2; fixture runner 直接使用同一 CLI 入口, 不另造路径.
- OpenAI 配置: API key 环境变量 `HARNESS_OPENAI_API_KEY`; `--model` 默认 `gpt-4o-mini`; `--base-url` 可选; request timeout 由配置提供; 配置缺失返回退出码 2; API 错误映射为对应 `LLMError` 子类.
- 结果输出: trajectory 写 `<output-dir>/<run_id>.jsonl` (成功与失败均导出, 使用 `state.branch`); `succeeded` 时 `final_answer` 打印到 stdout 并写入 `<output-dir>/<run_id>.answer.txt`; `failed` 时不创建 answer 文件, stdout 输出 `termination_code` 与 `last_error.message`. trajectory 导出失败时 CLI 返回退出码 1; task-file 读取失败返回 2 且不创建 run; `.runs/` 与父目录自动创建.
- 退出码: `0` = succeeded, `1` = failed 或运行期错误, `2` = 参数或配置错误.
- 恢复与 fork 命令后续扩展; 进程中断不可恢复: branch 保留 running 历史, 用户须从完整 turn 边界 fork, 未完成的 tool_call 不自动重放.

#### 验证方式

- 按 README 一条命令冷启动跑通一次 run; 退出码与输出文件路径符合契约; 参数错误返回 2; failed run 仍导出 trajectory 且不创建 answer 文件.

### 3.10 Eval (`harness/eval/`)

#### 职责与边界

此模块当前不做.

#### 对外契约

此模块当前不做.

#### 验证方式

此模块当前不做.

## 4. 可测试性与验收

测试原则: 用 `FakeLLM` 与 JSON fixture 驱动全部验收, 不依赖真实模型与网络; 故障按类型分别注入, 明确区分 provider 错误, 参数非法, 命令失败, 工具实现异常, 超时, 基础设施错误与导出失败; golden 数据由规格定义并经人工审阅, 不由实现结果自动导出. 测试分层, 用例编号, fixture schema, 故障注入方式, expected 比较语义与覆盖矩阵详见 `docs/design/testing.md`.

必须验证的不变量 (验收门槛):
- `pytest` 空跑及契约单测通过, `ruff check .` 与 `mypy harness` 通过, CI 触发成功.
- 事件可序列化为 JSONL 且字段有类型标注与 `schema_version` 单测.
- 固定 fixture 用 FakeLLM 跑通, 完整 trajectory 落盘, 最终状态与期望一致.
- 增量 `reducer.fold` 与 `replay(branch)` 结果一致; 任意合法祖先事件 fork 不污染源分支; 同 branch 多次 replay 结果一致; stale BranchRef 抛 `ConcurrentAppendError`.
- append 成功后 `reducer.fold` 不再因事件合法性失败; SQLite 顺序 append 无丢失无乱序 (当前单进程验证, 多进程并发不属于 L0).
- 失败路径: 可记录运行错误落 error event 并返回 failed `State`; 基础设施错误抛 `InfrastructureError` 且 CLI 用最后已知 head 尽力导出并返回退出码 1.

## 5. 开放问题与扩展预留

待决策的开放问题:

- 是否引入 SWE-agent 式 ACI 命令集: 当前坚持单 bash, 后续以工具格式对照实验验证收益.
- env/runtime 访问宿主其他目录如何处理: 当前仅以 `workspace_root` 为工作目录, 容器挂载与隔离后续设计.
- 任务中断恢复: 当前预留 `Checkpoint` 事件与 `branches` 表, 快照机制后续实现; L0 进程中断不可恢复, 须从完整 turn 边界 fork.

扩展点 (接口预留, 当前不实现): MCP 外部工具接入点, skills 脚本沙箱执行接入点, provider 抽象 (LiteLLM), repo-map 检索, 多层压缩策略, prompt caching.

## 6. 架构决策记录 (ADR)

本段只收录少数关键的"为什么"及其否决方案, 供编码阶段与后续迭代参照, 防止 AI 把刻意定下的取舍改回去; 接口的"是什么"见第 2, 3 节, 测试细则见 `docs/design/testing.md`.

### ADR-001: 核心循环不用框架, 自研与复用边界

- 决策: 核心 loop 用原生 tool use 从零实现, 不引入 agent 编排框架.
- 理由: 事件是唯一事实来源, 树状 fork, 可移动 head, 续跑都要求 state 由单一日志确定性派生, 框架托管的黑盒状态机难以满足; 同时避免"套壳"质疑, 使运行时内部完全可控可测.
- 被否决方案: LangGraph 等编排框架 (状态与检查点由框架托管, 无法保证事件溯源与任意点 fork); 整体复用 SWE-agent / OpenHands (黑盒 loop 与观察格式化不利于定制工具格式, 上下文策略等实验变量).
- 复用边界: 自研 loop, eventlog, checkpoint, tools, sandbox, context, tracing; 复用 typer (CLI), dataclass (配置), jinja (模板), SQLite (存储), uv / ruff / mypy / pytest (工具链); 评测骨架与 provider 抽象仅复用边界清晰的成熟组件, 不让框架渗透核心 loop.

### ADR-002: 工具集收敛为 bash + submit, L0 bash 降级为受信任执行器

- 决策: 最小实现只提供 bash (唯一动作工具) 与 submit (完成信号) 两个工具; L0 bash 仅作受信任环境执行器, 不提供安全隔离.
- 理由 (单 bash): 一个通用 shell 工具即可覆盖读文件, 检索, 改代码, 跑测试全部动作, 减少 tool schema 与分发复杂度, 让 L0 保持 <300 行; 补丁格式, 检索, 沙箱策略可后续叠加而不改契约.
- 理由 (submit 作完成信号): 显式调用工具表明完成, 把"结束"编码为一条可回放的 `tool_call` + `tool_result` 事件, 停止条件确定, 无需解析自然语言; 比文本标记更结构化, 比"无 tool_call 即结束"更不易误判.
- 理由 (不做隔离): 容器级路径/网络/凭据隔离超出 L0 竖切范围, 与其承诺无法兑现的边界, 不如明确限定在受信任机器与受信任任务, 完整隔离留待后续容器沙箱.
- 被否决方案: 多工具 ACI 命令集 (早期复杂度高, 收益需对照实验验证); 文本完成标记 (依赖字符串约定, 易漏判); 无 tool_call 即结束 (模型提前停会误判为完成); 在裸 bash 上承诺路径/网络隔离 (兑现不了, 制造虚假安全保证).

### ADR-003: 事件溯源, SQLite 主存 + JSONL 导出, 单 log + parent 指针 fork

- 决策: SQLite 为运行期唯一事实来源, 单表 `events` append-only 且以 `parent_id` 构树, `runs` / `branches` / `events` 三表与 `BranchRef` 表达 run / branch / head, 写入事件与更新 head 同事务; fork 只新增分支指针不复制事件; JSONL 按 `seq` 导出供外部评测与审阅消费, 不支持系统内 import/restore.
- 理由 (SQLite 主存): 支持按 `run_id` / `parent_id` 索引查询, 事务保证 append 原子性与 `seq` 严格递增, 为并发写锁与续跑打基础, 比裸文件更易保证一致性.
- 理由 (JSONL 导出): 评测消费 trajectory, 外部审阅; 纯文本可 diff 可版本化, 并满足"所有事件可序列化为 JSONL"的硬契约.
- 理由 (单 log + parent 指针 fork): 其价值在评测对照与架构一致性, 而非产品化亮点. 单表 append-only 让事件永不复制永不改写, fork 零成本且源分支不受影响, 使同一批任务能从共享前缀派生不同实验变体 (控制变量, 省墙钟), 同时证明 state 纯粹由 log 确定性派生; 实现保持最薄, 不做 UI 与分支合并, trajectory 可视化留待后续.
- 被否决方案: 每分支独立线性 log 并复制共享前缀 (共享前缀存储冗余, 分支增多时放大); 纯 JSONL 无索引主存 (随机访问与并发写锁弱, fork 定位慢); 直接持久化 state 快照 (丢失因果链, 无法 fork 到任意历史点).

### ADR-004: 单一事实来源与校验/失败边界

- 决策: `state` 只由事件日志确定性派生 (不另存独立真源, 如 `runs.status`); `reducer` 导出纯函数 `validate_event(state, event)` 作为事件合法性唯一规则来源, `append` 在事务内按当前快照派生 State 后调用, 保证 append 成功后 fold 不再因合法性失败; 区分可记录运行错误 (落 error event 返回 failed State) 与基础设施错误 (抛 `InfrastructureError` 交 CLI 用最后已知 head 尽力导出, 不伪造 error event).
- 理由: 状态派生与合法性校验若分散在多处实现, 会各自演化并最终不一致; 单一纯函数让 EventLog, reducer, Loop 共用同一套规则, 也便于单测. 持久化失败是 Loop 本身无法写入事件的情形, 强行"兜底"只会伪造历史或吞掉错误, 如实上报才能正确导出不完整 trajectory.
- 被否决方案: 在 `runs` 表另存 status (与 replay 派生状态可能冲突); 把校验规则复制到 EventLog 与 reducer 两处 (重复且易漂移); 对所有异常一律落 error event (持久化失效时办不到, 且掩盖基础设施故障).
