"""CLI 配置解析: CLI flag > fixture manifest > 默认值."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_SYSTEM_PROMPT = "You are a coding agent. Use tools to complete the task."
DEFAULT_MAX_STEPS = 50
DEFAULT_TOOL_TIMEOUT = 30.0
DEFAULT_STDOUT_LIMIT = 65536
DEFAULT_STDERR_LIMIT = 16384
DEFAULT_PROVIDER = "openai"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_BASE_URL = "https://api.openai.com/v1"


class ConfigError(Exception):
    """参数或配置错误, 对应退出码 2."""


@dataclass(frozen=True)
class RunConfig:
    """一次 run 的全部配置."""

    max_steps: int
    """LLM 调用轮数上限."""
    tool_timeout: float
    """bash 工具超时秒数."""
    stdout_limit_bytes: int
    """stdout 截断字节上限."""
    stderr_limit_bytes: int
    """stderr 截断字节上限."""
    system_prompt: str
    """写入事件流的 system prompt."""
    workspace: Path
    """bash 工具工作目录."""
    db: Path
    """SQLite 事件库路径."""
    output_dir: Path
    """trajectory 与 answer 输出目录."""
    provider: str
    """LLM provider 类型, fake 或 openai."""
    model: str
    """模型名称."""
    base_url: str
    """OpenAI 兼容接口基础地址."""
    fixture_dir: Path | None
    """fixture 目录, 无则为 None."""


def read_manifest(fixture_dir: Path | None) -> dict[str, Any]:
    """读取 fixture manifest; 不存在时返回空配置."""
    if fixture_dir is None:
        return {}
    manifest_path = fixture_dir / "manifest.json"
    if not manifest_path.exists():
        return {}
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"invalid manifest: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("manifest must be object")
    return data


def _pick(cli_value: Any, manifest: dict[str, Any], key: str, default: Any) -> Any:
    if cli_value is not None:
        return cli_value
    if key in manifest:
        return manifest[key]
    return default


def _as_int(value: Any, key: str, minimum: int) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ConfigError(f"{key} must be int >= {minimum}")
    return value


def _as_float(value: Any, key: str) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        raise ConfigError(f"{key} must be positive number")
    return float(value)


def resolve_config(
    *,
    workspace: Path | None,
    db: Path | None,
    output_dir: Path | None,
    max_steps: int | None,
    provider: str | None,
    fixture: Path | None,
    system_prompt: str | None,
    model: str | None,
    base_url: str | None,
) -> RunConfig:
    """合并配置来源并校验取值."""
    fixture_dir = fixture
    if fixture_dir is not None and not fixture_dir.is_dir():
        if fixture_dir.is_file() and fixture_dir.name == "manifest.json":
            fixture_dir = fixture_dir.parent
        else:
            raise ConfigError(f"fixture directory not found: {fixture_dir}")
    manifest = read_manifest(fixture_dir)
    chosen_provider = str(_pick(provider, manifest, "provider", DEFAULT_PROVIDER))
    if chosen_provider not in ("fake", "openai"):
        raise ConfigError(f"unknown provider: {chosen_provider}")
    if chosen_provider == "fake" and (
        fixture_dir is None or not (fixture_dir / "llm.json").is_file()
    ):
        raise ConfigError("--provider fake requires --fixture with llm.json")
    resolved_max = _as_int(
        _pick(max_steps, manifest, "max_steps", DEFAULT_MAX_STEPS), "max_steps", 1
    )
    timeout = _as_float(_pick(None, manifest, "tool_timeout", DEFAULT_TOOL_TIMEOUT), "tool_timeout")
    stdout_limit = _as_int(
        _pick(None, manifest, "stdout_limit_bytes", DEFAULT_STDOUT_LIMIT),
        "stdout_limit_bytes",
        0,
    )
    stderr_limit = _as_int(
        _pick(None, manifest, "stderr_limit_bytes", DEFAULT_STDERR_LIMIT),
        "stderr_limit_bytes",
        0,
    )
    if workspace is not None:
        resolved_workspace = workspace
    elif isinstance(manifest.get("workspace"), str):
        if fixture_dir is None:
            raise ConfigError("manifest workspace requires fixture directory")
        resolved_workspace = fixture_dir / manifest["workspace"]
    else:
        resolved_workspace = Path.cwd()
    if not resolved_workspace.is_dir():
        raise ConfigError(f"workspace not found: {resolved_workspace}")
    resolved_db = db if db is not None else Path(".runs/run.sqlite")
    resolved_output = output_dir if output_dir is not None else resolved_db.parent
    prompt = _pick(system_prompt, manifest, "system_prompt", DEFAULT_SYSTEM_PROMPT)
    if not isinstance(prompt, str):
        raise ConfigError("system_prompt must be str")
    resolved_model = str(_pick(model, manifest, "model", DEFAULT_MODEL))
    resolved_base = str(_pick(base_url, manifest, "base_url", DEFAULT_BASE_URL))
    return RunConfig(
        max_steps=resolved_max,
        tool_timeout=timeout,
        stdout_limit_bytes=stdout_limit,
        stderr_limit_bytes=stderr_limit,
        system_prompt=prompt,
        workspace=resolved_workspace,
        db=resolved_db,
        output_dir=resolved_output,
        provider=chosen_provider,
        model=resolved_model,
        base_url=resolved_base,
        fixture_dir=fixture_dir,
    )
