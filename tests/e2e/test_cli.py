"""C-001..: CLI 端到端测试 (fixture runner 使用同一 CLI 入口)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

import harness.cli.main as cli_main
from harness.cli import app
from harness.eventlog.errors import ExportError
from harness.eventlog.sqlite import SQLiteEventLog
from harness.protocol import EventDraft, InfrastructureError
from tests.support.expected import compare_expected

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
runner = CliRunner()


def _workspace_copy(name: str, target: Path) -> Path:
    source = FIXTURES / name / "workspace"
    shutil.copytree(source, target)
    return target


def _run_fixture(
    name: str,
    tmp_path: Path,
    *,
    extra: list[str] | None = None,
    db: Path | None = None,
    output_dir: Path | None = None,
    workspace: Path | None = None,
) -> tuple[Any, Path, Path]:
    fixture_dir = FIXTURES / name
    workspace_path = workspace or _workspace_copy(name, tmp_path / "workspace")
    db_path = db or tmp_path / "runs" / "run.sqlite"
    out_path = output_dir or tmp_path / "out"
    args = [
        "run",
        "--task-file",
        str(fixture_dir / "task.txt"),
        "--workspace",
        str(workspace_path),
        "--db",
        str(db_path),
        "--output-dir",
        str(out_path),
        "--fixture",
        str(fixture_dir),
    ]
    if extra:
        args.extend(extra)
    return runner.invoke(app, args), db_path, out_path


@pytest.mark.parametrize("name", ["basic_submit", "multi_tool_and_failure", "timeout"])
def test_successful_fixtures(tmp_path: Path, name: str) -> None:
    """C-001: 成功 fixture 退出码 0, 导出 trajectory 与 answer, 状态符合 expected."""
    result, db_path, out_path = _run_fixture(name, tmp_path)
    assert result.exit_code == 0, result.output
    fixture_dir = FIXTURES / name
    manifest = json.loads((fixture_dir / "manifest.json").read_text())
    expected = json.loads((fixture_dir / "expected.json").read_text())
    assert manifest["expected_exit_code"] == 0
    jsonl_files = list(out_path.glob("*.jsonl"))
    assert len(jsonl_files) == 1
    records = [json.loads(line) for line in jsonl_files[0].read_text(encoding="utf-8").splitlines()]
    run_id = jsonl_files[0].stem
    log = SQLiteEventLog(db_path)
    state = log.replay(log.get_branch(run_id, "main"))
    compare_expected(records, state, expected)
    answer_file = out_path / f"{run_id}.answer.txt"
    assert answer_file.read_text(encoding="utf-8") == expected["final_answer"]
    assert expected["final_answer"] in result.output
    if name == "basic_submit":
        assert (tmp_path / "workspace" / "hello.txt").read_text() == "hi"


def test_failed_fixture_exports_trajectory_without_answer(tmp_path: Path) -> None:
    """C-002: failed run 退出码 1, 仍导出 trajectory, 不创建 answer 文件."""
    result, db_path, out_path = _run_fixture("failed_max_steps", tmp_path)
    assert result.exit_code == 1
    assert "max_steps" in result.output
    expected = json.loads((FIXTURES / "failed_max_steps" / "expected.json").read_text())
    jsonl_files = list(out_path.glob("*.jsonl"))
    assert len(jsonl_files) == 1
    records = [json.loads(line) for line in jsonl_files[0].read_text(encoding="utf-8").splitlines()]
    run_id = jsonl_files[0].stem
    log = SQLiteEventLog(db_path)
    state = log.replay(log.get_branch(run_id, "main"))
    compare_expected(records, state, expected)
    assert list(out_path.glob("*.answer.txt")) == []


def test_two_runs_share_main_branch_name(tmp_path: Path) -> None:
    """C-003: 同一 DB 的两个 run 各自拥有 main branch 且互不干扰."""
    db = tmp_path / "shared.sqlite"
    first, _, out1 = _run_fixture(
        "basic_submit", tmp_path / "one", db=db, output_dir=tmp_path / "out1"
    )
    second, _, out2 = _run_fixture(
        "basic_submit", tmp_path / "two", db=db, output_dir=tmp_path / "out2"
    )
    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    run_ids = {path.stem for path in list(out1.glob("*.jsonl")) + list(out2.glob("*.jsonl"))}
    assert len(run_ids) == 2
    log = SQLiteEventLog(db)
    conn = log._connect()
    try:
        rows = conn.execute("SELECT run_id, branch_id FROM branches").fetchall()
    finally:
        conn.close()
    assert len(rows) == 2 and all(row["branch_id"] == "main" for row in rows)


def test_parameter_errors_return_2_without_creating_run(tmp_path: Path) -> None:
    """C-004: 任务文件缺失, fixture 缺失, 非法参数均返回 2 且不建库."""
    db = tmp_path / "never.sqlite"
    result = runner.invoke(
        app,
        [
            "run",
            "--task-file",
            str(tmp_path / "missing.txt"),
            "--workspace",
            str(tmp_path),
            "--db",
            str(db),
            "--fixture",
            str(FIXTURES / "basic_submit"),
        ],
    )
    assert result.exit_code == 2
    assert not db.exists()

    result = runner.invoke(
        app,
        [
            "run",
            "--task-file",
            str(FIXTURES / "basic_submit" / "task.txt"),
            "--workspace",
            str(tmp_path),
            "--db",
            str(db),
            "--provider",
            "fake",
        ],
    )
    assert result.exit_code == 2
    assert not db.exists()

    result = runner.invoke(
        app,
        [
            "run",
            "--task-file",
            str(FIXTURES / "basic_submit" / "task.txt"),
            "--workspace",
            str(tmp_path),
            "--db",
            str(db),
            "--fixture",
            str(FIXTURES / "basic_submit"),
            "--max-steps",
            "0",
        ],
    )
    assert result.exit_code == 2
    assert not db.exists()


def test_openai_without_api_key_returns_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-005: OpenAI provider 缺 API key 返回配置错误且不建 run."""
    monkeypatch.delenv("HARNESS_OPENAI_API_KEY", raising=False)
    db = tmp_path / "never.sqlite"
    result = runner.invoke(
        app,
        [
            "run",
            "--task-file",
            str(FIXTURES / "basic_submit" / "task.txt"),
            "--workspace",
            str(tmp_path),
            "--db",
            str(db),
            "--provider",
            "openai",
        ],
    )
    assert result.exit_code == 2
    assert not db.exists()


def test_infrastructure_error_exports_last_head_and_returns_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C-006: InfrastructureError 时用最后已知 head 尽力导出并返回 1."""

    class _FailingLoop:
        """CLI 基础设施错误测试替身."""

        log: Any
        """被注入的 EventLog."""

        def __init__(self, log: Any, *args: Any, **kwargs: Any) -> None:
            self.log = log

        def run(self, branch: Any, *, max_steps: int) -> Any:
            self.log.append(
                branch,
                EventDraft(0, "message", {"role": "assistant", "content": "partial"}),
            )
            raise InfrastructureError("disk failure")

    monkeypatch.setattr(cli_main, "Loop", _FailingLoop)
    result, _, out_path = _run_fixture("basic_submit", tmp_path)
    assert result.exit_code == 1
    jsonl_files = list(out_path.glob("*.jsonl"))
    assert len(jsonl_files) == 1
    records = [json.loads(line) for line in jsonl_files[0].read_text(encoding="utf-8").splitlines()]
    assert [record["type"] for record in records] == ["message", "message", "message"]
    assert records[-1]["payload"]["content"] == "partial"
    assert list(out_path.glob("*.answer.txt")) == []


def test_export_failure_returns_1(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """C-007: trajectory 导出失败返回退出码 1 且不写 answer."""

    def fail_export(self: SQLiteEventLog, branch: Any, path: Path) -> None:
        raise ExportError("disk full")

    monkeypatch.setattr(SQLiteEventLog, "export_jsonl", fail_export)
    result, _, out_path = _run_fixture("basic_submit", tmp_path)
    assert result.exit_code == 1
    assert list(out_path.glob("*.answer.txt")) == []


def test_fixture_scripted_llm_error_is_recorded(tmp_path: Path) -> None:
    """C-008: llm.json 的异常项在对应 turn 抛出并落 error, 仍导出失败 trajectory."""
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "manifest.json").write_text(
        '{"provider": "fake", "max_steps": 2, "workspace": "workspace"}', encoding="utf-8"
    )
    (fixture / "workspace").mkdir()
    (fixture / "llm.json").write_text(
        '[{"error": {"code": "rate_limited", "message": "slow down"}}]', encoding="utf-8"
    )
    (fixture / "task.txt").write_text("do it", encoding="utf-8")
    db = tmp_path / "db.sqlite"
    out = tmp_path / "out"
    result = runner.invoke(
        app,
        [
            "run",
            "--task-file",
            str(fixture / "task.txt"),
            "--db",
            str(db),
            "--output-dir",
            str(out),
            "--fixture",
            str(fixture),
        ],
    )
    assert result.exit_code == 1
    assert "rate_limited" in result.output
    jsonl = list(out.glob("*.jsonl"))[0]
    records = [json.loads(line) for line in jsonl.read_text().splitlines()]
    assert records[-1]["type"] == "error"
    assert records[-1]["payload"]["code"] == "rate_limited"
    assert list(out.glob("*.answer.txt")) == []
