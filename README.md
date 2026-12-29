# code-agent-harness

可评估, 可回放的 Coding Agent Harness. L0 提供原生 tool use 循环, SQLite 事件溯源, replay / fork, bash + submit 工具与 JSONL trajectory 导出.

## 安装

需要 Python 3.12 与 uv.

```bash
uv sync
```

## 快速运行

```bash
uv run harness run \
  --task-file tests/fixtures/basic_submit/task.txt \
  --workspace tmp/harness-workspace \
  --db tmp/harness-db.sqlite \
  --output-dir tmp/harness-out \
  --provider fake \
  --fixture tests/fixtures/basic_submit \
  --max-steps 3
```

运行前将 `tests/fixtures/basic_submit/workspace` 复制到 `--workspace`, 避免修改 fixture 本身.

## 输出与退出码

- `<output-dir>/<run_id>.jsonl`: 完整 trajectory, 成功与失败都导出.
- `<output-dir>/<run_id>.answer.txt`: 仅成功时写入最终答案.
- 退出码 `0`: 成功; `1`: 运行失败或导出失败; `2`: 参数或配置错误.

## 开发检查

```bash
uv run ruff check .
uv run mypy harness
uv run pytest
```
