"""typer CLI 入口: 组装依赖, 运行 loop, 导出结果."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import typer

from harness.cli.config import ConfigError, RunConfig, resolve_config
from harness.context.builder import OpenAIContextBuilder
from harness.eventlog.errors import ExportError
from harness.eventlog.reducer import StateReducerImpl
from harness.eventlog.sqlite import SQLiteEventLog
from harness.llm.fake import FakeLLM
from harness.llm.openai import OpenAICompatClient
from harness.loop.loop import Loop
from harness.protocol import (
    EventDraft,
    InfrastructureError,
    LLMError,
    LLMResponse,
    LLMTimeoutError,
    MalformedResponseError,
    ProviderError,
    RateLimitedError,
    State,
    ToolCall,
)
from harness.tools.bash import BashTool
from harness.tools.registry import DefaultToolRegistry
from harness.tools.submit import SubmitTool

app = typer.Typer(add_completion=False)


@app.callback()
def _root() -> None:
    """harness 命令行根组; 保持 run 作为显式子命令."""


ERROR_CLASSES: dict[str, type[LLMError]] = {
    "malformed_response": MalformedResponseError,
    "provider_error": ProviderError,
    "rate_limited": RateLimitedError,
    "llm_timeout": LLMTimeoutError,
    "llm_exception": LLMError,
}


def load_fake_script(fixture_dir: Path) -> list[LLMResponse | LLMError]:
    """读取 llm.json, 异常项转为 LLMError 保留到对应 turn 抛出."""
    path = fixture_dir / "llm.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"invalid llm.json: {exc}") from exc
    if not isinstance(data, list):
        raise ConfigError("llm.json must be a list")
    return [_parse_script_item(item) for item in data]


def _parse_error_item(error: dict[str, Any]) -> LLMError:
    code = str(error.get("code", "provider_error"))
    message = str(error.get("message", "scripted error"))
    error_class = ERROR_CLASSES.get(code)
    if error_class is None:
        code = "llm_exception"
        error_class = LLMError
    return error_class(message, code=code)


def _parse_script_item(item: Any) -> LLMResponse | LLMError:
    if not isinstance(item, dict):
        return MalformedResponseError("script item must be object")
    error = item.get("error")
    if isinstance(error, dict):
        return _parse_error_item(error)
    try:
        content = item.get("content")
        if content is not None and not isinstance(content, str):
            raise MalformedResponseError("content must be str | None")
        raw_calls = item.get("tool_calls", [])
        if not isinstance(raw_calls, list):
            raise MalformedResponseError("tool_calls must be list")
        calls: list[ToolCall] = []
        for raw in raw_calls:
            if not isinstance(raw, dict):
                raise MalformedResponseError("tool call must be object")
            call_id = raw.get("call_id")
            name = raw.get("name")
            arguments = raw.get("arguments")
            if not isinstance(call_id, str) or not isinstance(name, str):
                raise MalformedResponseError("tool call id/name invalid")
            if not isinstance(arguments, dict):
                raise MalformedResponseError("tool call arguments must be object")
            calls.append(ToolCall(call_id, name, arguments))
        finish_reason = item.get("finish_reason")
        if finish_reason is not None and not isinstance(finish_reason, str):
            raise MalformedResponseError("finish_reason must be str | None")
        usage = item.get("usage")
        if usage is not None:
            if not isinstance(usage, dict) or any(
                not isinstance(value, int) or isinstance(value, bool) for value in usage.values()
            ):
                raise MalformedResponseError("usage must map str to int")
        return LLMResponse(content, calls, finish_reason, usage)
    except LLMError as exc:
        return exc


def _build_llm(config: RunConfig) -> Any:
    if config.provider == "fake":
        assert config.fixture_dir is not None
        return FakeLLM(load_fake_script(config.fixture_dir))
    api_key = os.environ.get("HARNESS_OPENAI_API_KEY")
    if not api_key:
        raise ConfigError("HARNESS_OPENAI_API_KEY is required")
    return OpenAICompatClient(api_key, model=config.model, base_url=config.base_url)


def build_loop(log: SQLiteEventLog, config: RunConfig, llm: Any) -> Loop:
    """组装 registry, context, reducer 与 loop."""
    registry = DefaultToolRegistry(
        config.workspace,
        tool_timeout=config.tool_timeout,
        stdout_limit_bytes=config.stdout_limit_bytes,
        stderr_limit_bytes=config.stderr_limit_bytes,
    )
    registry.register(
        BashTool(
            config.workspace,
            timeout=config.tool_timeout,
            stdout_limit_bytes=config.stdout_limit_bytes,
            stderr_limit_bytes=config.stderr_limit_bytes,
        )
    )
    registry.register(SubmitTool())
    return Loop(log, llm, registry, OpenAIContextBuilder(), StateReducerImpl())


def _export_last(log: SQLiteEventLog, run_id: str, branch: Any, path: Path) -> None:
    try:
        current = log.get_branch(run_id, "main")
    except Exception:
        current = branch
    try:
        log.export_jsonl(current, path)
    except (ExportError, InfrastructureError):
        pass


def _finish_success(state: State, config: RunConfig, log: SQLiteEventLog, path: Path) -> int:
    try:
        log.export_jsonl(state.branch, path)
    except (ExportError, InfrastructureError) as exc:
        typer.echo(f"export failed: {exc}", err=True)
        return 1
    assert state.final_answer is not None
    typer.echo(state.final_answer)
    try:
        config.output_dir.mkdir(parents=True, exist_ok=True)
        (config.output_dir / f"{state.branch.run_id}.answer.txt").write_text(
            state.final_answer, encoding="utf-8"
        )
    except OSError as exc:
        typer.echo(f"answer write failed: {exc}", err=True)
        return 1
    return 0


def _finish_failed(state: State, log: SQLiteEventLog, path: Path) -> int:
    try:
        log.export_jsonl(state.branch, path)
    except (ExportError, InfrastructureError) as exc:
        typer.echo(f"export failed: {exc}", err=True)
        return 1
    message = state.last_error.message if state.last_error is not None else ""
    typer.echo(f"{state.termination_code}: {message}")
    return 1


def _execute(config: RunConfig, task_text: str, llm: Any) -> int:
    try:
        log = SQLiteEventLog(config.db)
        run_id = log.create_run()
        branch = log.get_branch(run_id, "main")
    except Exception as exc:
        typer.echo(f"runtime initialization failed: {exc}", err=True)
        return 1
    output_path = config.output_dir / f"{run_id}.jsonl"
    try:
        _, branch = log.append(
            branch,
            EventDraft(0, "message", {"role": "system", "content": config.system_prompt}),
        )
        _, branch = log.append(
            branch, EventDraft(0, "message", {"role": "user", "content": task_text})
        )
    except InfrastructureError as exc:
        typer.echo(f"infrastructure error: {exc}", err=True)
        _export_last(log, run_id, branch, output_path)
        return 1
    try:
        # 执行 loop.run()!!!
        state = build_loop(log, config, llm).run(branch, max_steps=config.max_steps)
    except InfrastructureError as exc:
        typer.echo(f"infrastructure error: {exc}", err=True)
        _export_last(log, run_id, branch, output_path)
        return 1
    except Exception as exc:
        typer.echo(f"loop failed: {type(exc).__name__}: {exc}", err=True)
        _export_last(log, run_id, branch, output_path)
        return 1
    if state.status == "succeeded":
        return _finish_success(state, config, log, output_path)
    return _finish_failed(state, log, output_path)


@app.command("run")
def run(
    task_file: Path = typer.Option(..., "--task-file"),
    workspace: Path | None = typer.Option(None, "--workspace"),
    db: Path | None = typer.Option(None, "--db"),
    output_dir: Path | None = typer.Option(None, "--output-dir"),
    max_steps: int | None = typer.Option(None, "--max-steps"),
    provider: str | None = typer.Option(None, "--provider"),
    fixture: Path | None = typer.Option(None, "--fixture"),
    system_prompt: str | None = typer.Option(None, "--system-prompt"),
    model: str | None = typer.Option(None, "--model"),
    base_url: str | None = typer.Option(None, "--base-url"),
) -> None:
    """运行一次 harness."""
    try:
        config = resolve_config(
            workspace=workspace,
            db=db,
            output_dir=output_dir,
            max_steps=max_steps,
            provider=provider,
            fixture=fixture,
            system_prompt=system_prompt,
            model=model,
            base_url=base_url,
        )
        llm = _build_llm(config)
    except ConfigError as exc:
        typer.echo(f"configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from None
    except Exception as exc:  # 后端初始化异常按配置错误处理
        typer.echo(f"configuration error: {exc}", err=True)
        raise typer.Exit(code=2) from None
    try:
        task_text = task_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        typer.echo(f"task file error: {exc}", err=True)
        raise typer.Exit(code=2) from None
    raise typer.Exit(code=_execute(config, task_text, llm))


if __name__ == "__main__":
    app()
