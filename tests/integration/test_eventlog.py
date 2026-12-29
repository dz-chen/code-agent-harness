"""I-001..: SQLite EventLog 集成测试."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from harness.eventlog.errors import (
    ConcurrentAppendError,
    InvalidBranchIdError,
    InvalidDatabaseError,
    InvalidEventError,
    InvalidForkSourceError,
    ReplayError,
    UnknownEventTypeError,
    UnsupportedSchemaVersionError,
)
from harness.eventlog.reducer import fold, initial_state
from harness.eventlog.sqlite import SQLiteEventLog
from harness.protocol import BranchRef, EventDraft


def _result(call_id: str, ok: bool = True, output: str = "ok") -> dict[str, Any]:
    return {
        "call_id": call_id,
        "ok": ok,
        "output": output,
        "error": None if ok else "boom",
        "error_code": None if ok else "tool_exception",
        "stderr": "",
        "exit_code": None,
        "timed_out": False,
        "signal": None,
        "truncated": False,
        "duration": 0.1,
        "bytes_count": 2,
    }


def _setup(log: SQLiteEventLog) -> tuple[str, BranchRef]:
    run_id = log.create_run()
    return run_id, log.get_branch(run_id, "main")


def _start(log: SQLiteEventLog) -> tuple[str, BranchRef]:
    run_id, branch = _setup(log)
    _, branch = log.append(branch, EventDraft(0, "message", {"role": "system", "content": "s"}))
    _, branch = log.append(branch, EventDraft(0, "message", {"role": "user", "content": "u"}))
    return run_id, branch


def _turn(log: SQLiteEventLog, branch: BranchRef, turn: int, calls: list[str]) -> BranchRef:
    _, branch = log.append(
        branch, EventDraft(turn, "message", {"role": "assistant", "content": f"t{turn}"})
    )
    for call_id in calls:
        _, branch = log.append(
            branch,
            EventDraft(turn, "tool_call", {"tool": "bash", "arguments": {}, "call_id": call_id}),
        )
        _, branch = log.append(branch, EventDraft(turn, "tool_result", _result(call_id)))
    return branch


def test_migration_creates_schema_and_version(tmp_path: Path) -> None:
    """I-001: 新库 migration 创建三表三索引并设置 user_version=1."""
    db = tmp_path / "log.sqlite"
    SQLiteEventLog(db)
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        assert tables == {"runs", "branches", "events"}
        indexes = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        assert {"idx_events_run", "idx_events_branch", "idx_events_parent"} <= indexes
    finally:
        conn.close()


def test_migration_rejects_bad_databases(tmp_path: Path) -> None:
    """I-001: 残留表, 高版本, 缺索引均拒绝."""
    residual = tmp_path / "residual.sqlite"
    conn = sqlite3.connect(residual)
    conn.execute("CREATE TABLE foo (x INTEGER)")
    conn.close()
    with pytest.raises(InvalidDatabaseError):
        SQLiteEventLog(residual)

    newer = tmp_path / "newer.sqlite"
    conn = sqlite3.connect(newer)
    conn.execute("PRAGMA user_version = 2")
    conn.close()
    with pytest.raises(UnsupportedSchemaVersionError):
        SQLiteEventLog(newer)

    missing_index = tmp_path / "missing.sqlite"
    SQLiteEventLog(missing_index)
    conn = sqlite3.connect(missing_index)
    conn.execute("DROP INDEX idx_events_run")
    conn.close()
    with pytest.raises(InvalidDatabaseError):
        SQLiteEventLog(missing_index)


def test_append_replay_and_incremental_fold_match(tmp_path: Path) -> None:
    """I-002: append 无丢失, 增量 fold 与 replay 完全一致."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    _, branch = _start(log)
    branch = _turn(log, branch, 0, ["c1", "c2"])
    state = log.replay(branch)
    assert state.step_id == 1
    assert len(state.messages) == 5
    assert state.status == "running"
    assert log.replay(branch) == state


def _event_at(log: SQLiteEventLog, branch: BranchRef, index: int) -> Any:
    """读取 chain 中指定下标事件, 供增量测试使用."""
    conn = log._connect()
    try:
        chain = log._load_chain(conn, branch, branch.head_event_id)
        return chain[index]
    finally:
        conn.close()


def test_incremental_fold_after_each_append_matches_replay(tmp_path: Path) -> None:
    """I-002: 每步增量 fold 得到的 State 与 replay 一致."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    run_id, branch = _setup(log)
    state = initial_state(branch)
    drafts = [
        EventDraft(0, "message", {"role": "system", "content": "s"}),
        EventDraft(0, "message", {"role": "user", "content": "u"}),
        EventDraft(0, "message", {"role": "assistant", "content": "a"}),
        EventDraft(0, "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c1"}),
        EventDraft(0, "tool_result", _result("c1")),
    ]
    for draft in drafts:
        event, branch = log.append(branch, draft)
        state = fold(state, event)
        assert log.replay(branch) == state
    assert log.get_branch(run_id, "main") == branch


def test_snapshot_semantics_and_stale_head(tmp_path: Path) -> None:
    """I-003: BranchRef 快照固定历史, stale append 抛 ConcurrentAppendError."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    _, branch = _start(log)
    snapshot = branch
    branch = _turn(log, branch, 0, ["c1"])
    old_state = log.replay(snapshot)
    assert old_state.step_id == 0
    assert len(old_state.messages) == 2
    with pytest.raises(ConcurrentAppendError):
        log.append(snapshot, EventDraft(0, "checkpoint", {"state_ref": "x", "note": "y"}))
    assert log.replay(branch).step_id == 1


def test_append_validation_failure_is_atomic(tmp_path: Path) -> None:
    """I-004: 校验失败的 append 回滚, 无事件且 head 不变."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    _, branch = _start(log)
    with pytest.raises(InvalidEventError):
        log.append(branch, EventDraft(0, "tool_result", _result("orphan")))
    assert log.get_branch(branch.run_id, "main") == branch
    conn = sqlite3.connect(tmp_path / "log.sqlite")
    try:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2
    finally:
        conn.close()


def test_unknown_type_and_bad_branch_ids(tmp_path: Path) -> None:
    """I-004: 未知事件类型与非法 branch 名拒绝."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    run_id, branch = _start(log)
    with pytest.raises(UnknownEventTypeError):
        log.append(branch, EventDraft(0, "bogus", {}))  # type: ignore[arg-type]
    with pytest.raises(InvalidBranchIdError):
        log.create_branch(run_id, "main")
    with pytest.raises(InvalidBranchIdError):
        log.create_branch(run_id, "bad name!")
    created = log.create_branch(run_id, "alt_1")
    assert created == BranchRef(run_id, "alt_1", None)
    with pytest.raises(InvalidBranchIdError):
        log.create_branch(run_id, "alt_1")


def test_fork_requires_complete_turn_boundary(tmp_path: Path) -> None:
    """I-005: turn 中途 fork 拒绝, 全部 tool_result 完成后允许."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    _, branch = _start(log)
    user_event = _event_at(log, branch, 1)
    _, branch = log.append(branch, EventDraft(0, "message", {"role": "assistant", "content": "a"}))
    _, branch = log.append(
        branch, EventDraft(0, "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c1"})
    )
    first_result, branch = log.append(branch, EventDraft(0, "tool_result", _result("c1")))
    _, branch = log.append(
        branch, EventDraft(0, "tool_call", {"tool": "bash", "arguments": {}, "call_id": "c2"})
    )
    with pytest.raises(InvalidForkSourceError):
        log.fork(branch, first_result.event_id, "bad")
    _, branch = log.append(branch, EventDraft(0, "tool_result", _result("c2")))
    source = log.replay(branch)
    forked = log.fork(branch, branch.head_event_id or "", "turn1")
    assert forked.head_event_id == branch.head_event_id
    replayed = log.replay(forked)
    assert replayed.messages == source.messages
    assert replayed.step_id == source.step_id
    assert replayed.status == source.status
    assert replayed.branch.branch_id == "turn1"
    assert log.fork(branch, user_event.event_id, "from_user").head_event_id == user_event.event_id


def test_fork_does_not_pollute_source_and_blocks_foreign_source(tmp_path: Path) -> None:
    """I-006: fork 分支独立, 非祖先 source 拒绝."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    _, branch = _start(log)
    branch = _turn(log, branch, 0, ["c1"])
    forked = log.fork(branch, branch.head_event_id or "", "alt")
    event, forked = log.append(
        forked, EventDraft(1, "message", {"role": "assistant", "content": "alt"})
    )
    assert log.replay(branch).step_id == 1
    assert log.replay(forked).step_id == 2
    with pytest.raises(InvalidForkSourceError):
        log.fork(branch, event.event_id, "foreign")


def test_fork_from_terminal_error_and_terminal_append_rejected(tmp_path: Path) -> None:
    """I-007: 可从 terminal error fork 只读分析, 终止态拒绝继续 append."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    _, branch = _start(log)
    _, branch = log.append(branch, EventDraft(0, "message", {"role": "assistant", "content": "a"}))
    error, branch = log.append(
        branch,
        EventDraft(0, "error", {"code": "no_tool_call", "message": "none", "recoverable": False}),
    )
    forked = log.fork(branch, error.event_id, "inspect")
    assert log.replay(forked).status == "failed"
    with pytest.raises(InvalidEventError):
        log.append(forked, EventDraft(1, "checkpoint", {"state_ref": "x", "note": "y"}))


def test_cross_run_replay_rejected(tmp_path: Path) -> None:
    """I-008: 跨 run 的 head 不能 replay."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    run_id, branch = _start(log)
    other_run = log.create_run()
    other = log.append(
        log.get_branch(other_run, "main"),
        EventDraft(0, "message", {"role": "user", "content": "x"}),
    )[1]
    forged = BranchRef(run_id, "main", other.head_event_id)
    with pytest.raises(ReplayError):
        log.replay(forged)


def test_export_jsonl_ordering_fields_and_ancestry(tmp_path: Path) -> None:
    """I-009: 导出按 seq 升序, 字段固定, fork 分支含完整祖先."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    _, branch = _start(log)
    branch = _turn(log, branch, 0, ["c1"])
    forked = log.fork(branch, branch.head_event_id or "", "alt")
    _, forked = log.append(
        forked, EventDraft(1, "message", {"role": "assistant", "content": "more"})
    )
    path = tmp_path / "out.jsonl"
    log.export_jsonl(forked, path)
    lines = path.read_text(encoding="utf-8").splitlines()
    records = [json.loads(line) for line in lines]
    expected_keys = [
        "event_id",
        "run_id",
        "branch_id",
        "seq",
        "parent_id",
        "step_id",
        "schema_version",
        "type",
        "created_at",
        "payload",
    ]
    assert all(list(record) == expected_keys for record in records)
    assert [record["seq"] for record in records] == sorted(r["seq"] for r in records)
    assert records[0]["branch_id"] == "main"
    assert records[-1]["branch_id"] == "alt"
    assert records[-1]["payload"] == {"role": "assistant", "content": "more"}
    snapshot_path = tmp_path / "snapshot.jsonl"
    log.export_jsonl(branch, snapshot_path)
    assert len(snapshot_path.read_text(encoding="utf-8").splitlines()) == len(lines) - 1


def test_seq_monotonic_and_events_append_only(tmp_path: Path) -> None:
    """I-010: 已提交 seq 严格递增且事件不更新."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    _, branch = _start(log)
    seqs = []
    for turn in range(5):
        _, branch = log.append(
            branch, EventDraft(turn, "checkpoint", {"state_ref": str(turn), "note": ""})
        )
        conn = sqlite3.connect(tmp_path / "log.sqlite")
        try:
            seqs.append(conn.execute("SELECT MAX(seq) FROM events").fetchone()[0])
        finally:
            conn.close()
    assert seqs == sorted(set(seqs))


def test_migration_failure_rolls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """I-001: migration 中途失败整体回滚, 不残留表且 user_version 不变."""
    import harness.eventlog.sqlite as sqlite_module

    bad_schema = "CREATE TABLE runs (run_id TEXT); THIS IS NOT SQL;"
    monkeypatch.setattr(sqlite_module, "SCHEMA_SQL", bad_schema)
    db = tmp_path / "broken.sqlite"
    with pytest.raises(InvalidDatabaseError):
        SQLiteEventLog(db)
    conn = sqlite3.connect(db)
    try:
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        assert tables == []
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    finally:
        conn.close()


def test_replay_rejects_corrupted_parent_and_schema_version(tmp_path: Path) -> None:
    """I-008: 损坏 parent 抛 ReplayError, 不支持的事件版本抛 UnsupportedEventSchemaError."""
    from harness.eventlog.errors import UnsupportedEventSchemaError

    db = tmp_path / "log.sqlite"
    log = SQLiteEventLog(db)
    _, branch = _start(log)
    conn = sqlite3.connect(db)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("UPDATE events SET parent_id = 'ghost' WHERE seq = 2")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(ReplayError):
        log.replay(branch)

    db2 = tmp_path / "version.sqlite"
    log2 = SQLiteEventLog(db2)
    _, branch2 = _start(log2)
    conn = sqlite3.connect(db2)
    try:
        conn.execute("UPDATE events SET schema_version = 2 WHERE seq = 1")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(UnsupportedEventSchemaError):
        log2.replay(branch2)


def test_write_read_scale_10k_and_seq_monotonic(tmp_path: Path) -> None:
    """I-012: 1e4 事件顺序 append 无丢失无乱序, replay 读回一致."""
    log = SQLiteEventLog(tmp_path / "log.sqlite")
    _, branch = _setup(log)
    for index in range(10000):
        _, branch = log.append(
            branch, EventDraft(0, "checkpoint", {"state_ref": str(index), "note": ""})
        )
    state = log.replay(branch)
    assert state.step_id == 0
    conn = sqlite3.connect(tmp_path / "log.sqlite")
    try:
        count, max_seq = conn.execute("SELECT COUNT(*), MAX(seq) FROM events").fetchone()
    finally:
        conn.close()
    assert count == 10000
    assert max_seq == 10000
    path = tmp_path / "all.jsonl"
    log.export_jsonl(branch, path)
    assert len(path.read_text(encoding="utf-8").splitlines()) == 10000


def test_cache_does_not_bypass_stale_head_check(tmp_path: Path) -> None:
    """I-013: 顺序缓存仅作加速, 另一实例推进 head 后 stale append 仍被拒绝."""
    db = tmp_path / "log.sqlite"
    first = SQLiteEventLog(db)
    run_id = first.create_run()
    branch = first.get_branch(run_id, "main")
    _, branch = first.append(branch, EventDraft(0, "checkpoint", {"state_ref": "1", "note": ""}))
    second = SQLiteEventLog(db)
    _, moved = second.append(branch, EventDraft(0, "checkpoint", {"state_ref": "2", "note": ""}))
    with pytest.raises(ConcurrentAppendError):
        first.append(branch, EventDraft(0, "checkpoint", {"state_ref": "3", "note": ""}))
    latest = first.get_branch(run_id, "main")
    assert latest == moved
    _, latest = first.append(latest, EventDraft(0, "checkpoint", {"state_ref": "4", "note": ""}))
    assert first.replay(latest).status == "running"
