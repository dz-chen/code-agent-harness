# 测试spec

> 定位: 本文件是 `docs/design/design.md` 的测试细则配套文档, 定义测试分层, 用例编号, fixture schema, 故障注入, expected 比较语义与覆盖矩阵. 架构契约与测试原则以 design.md 为准, 本文件不重复契约正文. 具体 fixture 数据放 `tests/fixtures/<name>/`, 不在每个 fixture 内重复解释规范.

## 1. 测试分层与用例编号

用例编号格式 `<层>-<序号>` (如 `U-001`, `I-003`, `E-002`, `C-001`, `F-004`), 测试代码在 pytest 函数名或注释中引用编号, 便于追踪覆盖缺口.

| 层 | 前缀 | 范围 | 依赖 |
| --- | --- | --- | --- |
| 纯单元 | U | `reducer.fold` / `validate_event`, payload 与 schema 校验, `ContextBuilder` 转换, `ToolRegistry` 分发, `LLMResponse` 解析, JSONL 序列化与忽略路径规则 | 无外部依赖 |
| EventLog 集成 | I | SQLite migration, append / replay, stale head 乐观并发, fork 边界, 祖先闭包导出, 事务回滚 | 真实临时 SQLite |
| Loop 集成 | L | 多轮, 多工具调用, 失败工具结果, submit, max_steps, LLM 与基础设施异常 | FakeLLM + fake tools + 真实 SQLite EventLog |
| CLI 端到端 | C | 退出码, stdout, trajectory, answer 文件, 失败路径 | 临时 DB / workspace / output-dir |
| 故障注入 | F | 区分各类故障的注入方式与期望表现 (见第 4 节) | 按故障类型 |

## 2. fixture 目录与 schema

每个 fixture 位于 `tests/fixtures/<name>/`, 使用独立 DB 与 `--output-dir`, workspace 复制到临时目录, 不共享状态. 目录结构:

```
tests/fixtures/<name>/
├── manifest.json
├── task.txt
├── workspace/          # 初始目录副本
├── llm.json            # --provider fake 时读取
└── expected.json
```

- `manifest.json`: `{"schema_version": 1, "provider": "fake", "max_steps": <int>, "workspace": "workspace", "expected_exit_code": <int>, "tool_timeout": <float>, "stdout_limit_bytes": <int>, "stderr_limit_bytes": <int>, "system_prompt": <str>}`. `manifest.schema_version` 与 event `schema_version` 同为 1 但相互独立; `tool_timeout` 为 bash 工具超时配置.
- `task.txt`: user message 文本; `workspace/`: 初始目录副本.
- `llm.json`: 有序 `LLMResponse` 脚本, 每项形如 `{"content": null, "tool_calls": [{"call_id": "...", "name": "...", "arguments": {...}}], "finish_reason": "tool_calls", "usage": null}`; 异常项形如 `{"error": {"code": "rate_limited", "message": "..."}}`. 脚本按 turn 推进, 异常项消耗一个 turn 并产生对应 `error` event; 脚本耗尽抛 `ProviderError`. 重复 `call_id` 由 Loop 整轮预校验产生 `duplicate_call_id` error event.

## 3. 故障注入方式

故障类型不同, 注入方式也不同, 不压成单一泛化 fixture:

| 故障 | 注入方式 | 期望表现 |
| --- | --- | --- |
| provider 错误 / 429 / 超时 / malformed response | `llm.json` 的异常项或非法结构项 | `Loop` 落对应 `error` event, 返回 failed `State` |
| 参数非法 (`invalid_arguments`) | `llm.json` 中 tool_call 的 `arguments` 不满足工具 schema | `ToolRegistry.dispatch` 返回 `ToolResult(ok=False, error_code="invalid_arguments")`, 进入事件流由模型纠错 |
| 命令失败 (非零退出码) | `llm.json` 中 bash 命令返回非零退出码 | `ToolResult(ok=False, error_code="nonzero_exit", exit_code=<非零>)`, 进入事件流 |
| bash 超时 | `llm.json` 中 bash 命令休眠超过 `manifest.tool_timeout` | `ToolResult(ok=False, timed_out=True, error_code="tool_timeout")`, 进程组被终止 |
| 工具实现异常 (`tool_exception`) | 测试内注入的 fake `Tool` 实现, 其 `execute` 主动抛异常 | `ToolRegistry.dispatch` 捕获并转为 `ToolResult(ok=False, error_code="tool_exception")`, 不穿透到 Loop |

说明: bash 命令失败通常是非零退出码, 不等于 Python `Tool.execute` 抛异常; 因此"命令失败"与"工具实现异常"分开注入, 不通过 bash 命令伪装 `tool_exception`. bash 真正执行的命令只覆盖确定, 可移植, 快速的场景.

## 4. expected.json 与比较语义

`expected.json`: 显式列出期望的事件类型与顺序, 关键 payload 断言 (工具调用顺序, 最终 `status` / `final_answer` / `termination_code`), 以及 `ignore_fields`. 未列入 `ignore_fields` 的字段须精确比对, 不使用宽松的"只比对非空字段约束".

`ignore_fields` 路径语法 (点分路径, 数组用 `[i]`, 通配符 `*` 匹配单层 key 或数组元素):
- 字符串项: 精确路径, 如 `["seq", "event_id", "created_at", "duration", "bytes_count"]`, 或 `["payload.duration", "events[*].event_id"]`.
- 对象项: `{"path": "<路径>", "regex": "<正则>"}`, 表示对该路径的值做正则匹配而非精确相等, 如 `{"path": "payload.output", "regex": "^hello\\s*$"}`.
- 多条规则命中同一路径时, 按 `ignore_fields` 列表顺序取第一条; 精确忽略优先于对其子路径的正则忽略 (路径前缀更深者先生效).
- 身份/时间/耗时类字段 (`event_id`, `created_at`, `seq`, `duration`, `bytes_count`) 通常忽略, 避免随机 UUID 与时钟波动进入 golden 文件; 真正需要验证的字段单独做断言.

比对流程: 按 `seq` 升序逐项比对 trajectory 与最终 `State`, 允许 `seq` 因事务回滚存在间隙; 先应用 `ignore_fields` 再逐字段精确/正则比较; failed run 同时校验不创建 answer 文件且 stdout 含终止信息.

golden 数据 (`expected.json`) 由规格定义并经人工审阅生成或更新, 不得由实现结果自动导出, 避免出现"实现错, 快照也跟着更新"的假通过.

## 5. 完整 fixture 示例 (`basic_submit`)

- `manifest.json`: `{"schema_version": 1, "provider": "fake", "max_steps": 3, "workspace": "workspace", "expected_exit_code": 0, "tool_timeout": 5.0, "stdout_limit_bytes": 65536, "stderr_limit_bytes": 16384, "system_prompt": "You are a coding agent."}`
- `task.txt`: `Create hello.txt with content "hi" using bash, then submit.`
- `workspace/`: 空目录.
- `llm.json`:
```json
[
  {"content": null, "tool_calls": [{"call_id": "c1", "name": "bash", "arguments": {"command": "printf hi > hello.txt"}}], "finish_reason": "tool_calls", "usage": null},
  {"content": null, "tool_calls": [{"call_id": "c2", "name": "submit", "arguments": {"answer": "done"}}], "finish_reason": "tool_calls", "usage": null}
]
```
- `expected.json`: `{"expected_events": ["message", "message", "tool_call", "tool_result", "tool_call", "tool_result"], "final_status": "succeeded", "final_answer": "done", "tool_call_order": ["bash", "submit"], "ignore_fields": ["seq", "event_id", "created_at", "duration", "bytes_count"]}`

## 6. 覆盖矩阵

以下场景须有对应用例 (编号在编码阶段分配并回填):

- 单元 (U): `reducer.fold` 与 `validate_event` 各事件类型与非法分支; 五类 payload 必填/类型/未知字段拒绝; `schema_version != 1` 拒绝; `ContextBuilder` 转换 (canonical assistant / tool / system / user 消息); `ToolRegistry` 分发与五类 Tool 错误码; `LLMResponse` 解析与状态码映射; JSONL 序列化与 `ignore_fields` 路径规则.
- EventLog 集成 (I): 顺序 append 无丢失无乱序; 已提交 `seq` 单调 (允许回滚间隙); 同 branch 多次 replay 结果一致; 任意合法祖先事件 fork 不污染源分支; fork 到合法完整 turn 边界成功, 非完整 turn 边界拒绝 (含同 turn 两个 tool_call 仅完成第一个); 同 turn 多 tool_call 均完成后 fork 成功; fork 分支导出含完整祖先前缀; 导出 JSONL 字段与 SQLite 查询结果一致; 事件写入与 head 更新事务原子化; stale BranchRef 抛 `ConcurrentAppendError`; 非法 parent / 跨 run parent 与 head / 非祖先 fork source / 未知 type / 重复 branch 名拒绝; migration 失败回滚与 schema 校验清单.
- Loop 集成 (L): FakeLLM 跑通完整 trajectory; 多轮上下文正确传递, 工具结果进入下一轮消息; 一轮多工具调用不额外消耗 `max_steps`; 完整事件序列每步 `State.step_id` 与 design.md 2.1 示例一致; 四类停止条件与异常路径 (malformed_response / provider_error / rate_limited / llm_timeout / invalid_tool_order / duplicate_call_id / max_steps / no_tool_call) 各有用例; 整轮预校验 (重复 `call_id`, 孤立或重复 `tool_result`, 非法 `arguments`, submit 无对应 call, submit 非最后一个调用报 `invalid_tool_order`) 只落一个 error event 且无部分非法 tool_call 落盘; `content=None` 的 tool-only 响应; 终止事件后 `State.step_id` 与最终 `State` 表一致; 失败工具结果按 JSON 格式进入 provider message; 基础设施错误 (`EventLog.append` 失败) 抛 `InfrastructureError` 而非伪造 error event.
- CLI 端到端 (C): 两个 run 同名 `main` branch; 按 README 一条命令冷启动跑通一次 run; 退出码与输出文件路径符合契约; 参数错误返回 2; failed run 仍导出 trajectory 且不创建 answer 文件; 成功 trajectory 含全部 Loop 事件且 CLI 导出使用 `state.branch`; `InfrastructureError` 时用最后已知 head 尽力导出并返回退出码 1.

### 6.1 用例编号映射 (编码阶段回填)

| 编号 | 覆盖内容 | 测试位置 |
| --- | --- | --- |
| U-001 | 公共契约类型, 异常默认码与导出白名单 | `tests/unit/test_protocol.py` |
| U-002 | reducer fold/validate 各事件类型, payload 五类 schema, 非法顺序与终止态 | `tests/unit/test_reducer.py` |
| U-003 | ContextBuilder neutral -> OpenAI chat 转换与非法结构 | `tests/unit/test_context.py` |
| U-004 | ToolRegistry 注册, 分发, 参数校验, 工具异常隔离与五类错误码 | `tests/unit/test_tools.py` |
| U-005 | submit 契约与 bash 执行, 截断, UTF-8 边界, 非零退出与超时 | `tests/unit/test_tools.py` |
| U-006 | FakeLLM, 响应解析, 请求序列化, HTTP 状态码与超时映射 | `tests/unit/test_llm.py` |
| U-007 | JSONL 固定字段序列化与非标准 JSON 拒绝, ignore_fields 路径规则 | `tests/unit/test_expected.py` |
| U-008 | CLI 配置优先级与非法配置 | `tests/unit/test_config.py` |
| U-009 | 类与类成员 docstring 约束的 AST 门禁 | `tests/unit/test_docstrings.py` |
| I-001..I-004 | migration, schema 校验与回滚, replay 一致性, stale head, 事务原子性 | `tests/integration/test_eventlog.py` |
| I-005..I-007 | fork 完整 turn 边界, 分支隔离, 非祖先拒绝, terminal 只读 fork | `tests/integration/test_eventlog.py` |
| I-008 | 跨 run replay, 损坏 parent 与不支持事件版本拒绝 | `tests/integration/test_eventlog.py` |
| I-009..I-013 | JSONL 导出, seq 单调, 1e4 规模, 缓存并发安全 | `tests/integration/test_eventlog.py` |
| L-001..L-003 | 完整 trajectory, 多轮消息, 多工具调用, 工具失败后纠错 | `tests/integration/test_loop.py` |
| L-004..L-007 | max_steps, no_tool_call, LLM 异常映射, 未知错误码归一, 脚本耗尽 | `tests/integration/test_loop.py` |
| L-008..L-009 | 整轮预校验无部分落盘, 重复 call_id, submit 顺序, content=None | `tests/integration/test_loop.py` |
| L-010..L-011 | 基础设施错误传播且不伪造 error event, InvalidEventError 包装 | `tests/integration/test_loop.py` |
| C-001..C-003 | 成功 fixture, failed fixture, 多 run 共享 main branch 名 | `tests/e2e/test_cli.py` |
| C-004..C-005 | 参数错误返回 2 且不建 run, OpenAI 缺 API key | `tests/e2e/test_cli.py` |
| C-006..C-008 | InfrastructureError 导出当前 head, 导出失败, 脚本异常项 | `tests/e2e/test_cli.py` |
| F-001 | provider 错误 / 429 / 超时 / malformed response | L-006, C-008 |
| F-002 | 参数非法 (`invalid_arguments`) | U-004, `multi_tool_and_failure` |
| F-003 | 命令非零退出 (`nonzero_exit`) | U-005, `multi_tool_and_failure` |
| F-004 | bash 超时 (`tool_timeout`) | U-005, `timeout` |
| F-005 | 工具实现异常 (`tool_exception`) | U-004 |
| F-006 | 基础设施错误与导出失败 | L-010, C-006, C-007 |
