"""U-008: CLI 配置优先级与校验."""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.cli.config import ConfigError, resolve_config


def _resolve(tmp_path: Path, **overrides: object) -> object:
    defaults: dict[str, object] = {
        "workspace": tmp_path,
        "db": None,
        "output_dir": None,
        "max_steps": None,
        "provider": "fake",
        "fixture": None,
        "system_prompt": None,
        "model": None,
        "base_url": None,
    }
    defaults.update(overrides)
    return resolve_config(**defaults)  # type: ignore[arg-type]


def test_cli_overrides_manifest_and_defaults(tmp_path: Path) -> None:
    """U-008: 优先级 CLI flag > manifest > 默认值."""
    fixture = tmp_path / "fixture"
    (fixture / "workspace").mkdir(parents=True)
    (fixture / "llm.json").write_text("[]", encoding="utf-8")
    (fixture / "manifest.json").write_text(
        '{"provider": "fake", "max_steps": 7, "tool_timeout": 2.5, "workspace": "workspace"}',
        encoding="utf-8",
    )
    config = _resolve(tmp_path, fixture=fixture, max_steps=3, workspace=None)
    assert config.max_steps == 3
    assert config.tool_timeout == 2.5
    assert config.workspace == fixture / "workspace"
    assert config.db == Path(".runs/run.sqlite")
    assert config.output_dir == Path(".runs")


def test_invalid_manifest_values_raise_config_error(tmp_path: Path) -> None:
    """U-008: manifest 取值非法或 provider 未知时报配置错误."""
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "llm.json").write_text("[]", encoding="utf-8")
    (fixture / "manifest.json").write_text('{"max_steps": 0}', encoding="utf-8")
    with pytest.raises(ConfigError):
        _resolve(tmp_path, fixture=fixture)
    with pytest.raises(ConfigError):
        _resolve(tmp_path, fixture=fixture, provider="bogus")
