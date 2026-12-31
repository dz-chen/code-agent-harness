"""SQLite EventLog: migration, append, replay, fork 与导出."""

from __future__ import annotations

import copy
import json
import re
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.eventlog.errors import (
    ConcurrentAppendError,
    EventLogError,
    InvalidBranchIdError,
    InvalidDatabaseError,
    InvalidEventError,
    InvalidForkSourceError,
    ReplayError,
    UnknownEventTypeError,
    UnsupportedEventSchemaError,
    UnsupportedSchemaVersionError,
)
from harness.eventlog.jsonl import write_jsonl
from harness.eventlog.reducer import (
    StateReducerImpl,
    candidate_event,
    fold,
    initial_state,
)
from harness.protocol import (
    SCHEMA_VERSION,
    BranchRef,
    Event,
    EventDraft,
    InfrastructureError,
    State,
)

EVENT_TYPES = ("message", "tool_call", "tool_result", "checkpoint", "error")
BRANCH_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
SCHEMA_SQL = """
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
    type            TEXT NOT NULL CHECK (
        type IN ('message','tool_call','tool_result','checkpoint','error')
    ),
    payload_json    TEXT NOT NULL CHECK (json_valid(payload_json)),
    created_at      TEXT NOT NULL,
    FOREIGN KEY (run_id, branch_id) REFERENCES branches(run_id, branch_id)
);
CREATE INDEX idx_events_run ON events(run_id);
CREATE INDEX idx_events_branch ON events(branch_id);
CREATE INDEX idx_events_parent ON events(parent_id);
"""
EXPECTED_COLUMNS: dict[str, dict[str, tuple[str, int]]] = {
    "runs": {"run_id": ("TEXT", 0), "created_at": ("TEXT", 1)},
    "branches": {
        "run_id": ("TEXT", 1),
        "branch_id": ("TEXT", 1),
        "head_event_id": ("TEXT", 0),
        "created_at": ("TEXT", 1),
    },
    "events": {
        "seq": ("INTEGER", 0),
        "event_id": ("TEXT", 1),
        "run_id": ("TEXT", 1),
        "branch_id": ("TEXT", 1),
        "parent_id": ("TEXT", 0),
        "step_id": ("INTEGER", 1),
        "schema_version": ("INTEGER", 1),
        "type": ("TEXT", 1),
        "payload_json": ("TEXT", 1),
        "created_at": ("TEXT", 1),
    },
}
REQUIRED_INDEXES = {"idx_events_run", "idx_events_branch", "idx_events_parent"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _rollback(conn: sqlite3.Connection) -> None:
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


def _row_to_event(row: sqlite3.Row) -> Event:
    schema_version = int(row["schema_version"])
    if schema_version != SCHEMA_VERSION:
        raise UnsupportedEventSchemaError(f"unsupported schema_version {schema_version}")
    event_type = row["type"]
    if event_type not in EVENT_TYPES:
        raise ReplayError(f"unknown event type {event_type}")
    try:
        payload = json.loads(row["payload_json"])
    except (TypeError, ValueError) as exc:
        raise ReplayError(f"invalid payload JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ReplayError("payload is not an object")
    return Event(
        event_id=row["event_id"],
        run_id=row["run_id"],
        branch_id=row["branch_id"],
        seq=int(row["seq"]),
        parent_id=row["parent_id"],
        step_id=int(row["step_id"]),
        schema_version=schema_version,
        type=event_type,
        created_at=row["created_at"],
        payload=payload,
    )


class SQLiteEventLog:
    """[重要] protocol中 EventLog 的实现(见protocl.py)  
    SQLite 事件存储实现, 所有读写以 BranchRef 定位."""

    db_path: Path
    """SQLite 数据库文件路径."""
    _state_cache: dict[tuple[str, str], tuple[str, State]]
    """同一实例最近一次成功 append 的状态缓存, 仅作加速."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # 仅加速同一实例的顺序 append; 命中与否都以 SQLite 中的 head 校验为准.
        self._state_cache: dict[tuple[str, str], tuple[str, State]] = {}
        conn = self._connect()
        try:
            self._migrate(conn)
        finally:
            conn.close()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """初始化或校验数据库 schema.

        先确认外键约束已开启: user_version 为 0 且无残留表时, 在单个事务内
        建表建索引并设置 user_version=1, 失败则整体回滚; 为 1 时只校验完整性;
        高于 1 或存在残留表时拒绝打开, 防止误用未知或半初始化的数据库.

        注: 这里的 schema/migrate 与 protocol.py 中契约的 schema/migrate 不是一回事.
        前者是数据库的, 后者是契约的
        """
        enabled = conn.execute("PRAGMA foreign_keys").fetchone()[0]
        if enabled != 1:
            raise InvalidDatabaseError("failed to enable foreign_keys")
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version > 1:
            raise UnsupportedSchemaVersionError(f"unsupported user_version {version}")
        if version == 1:
            self._validate_schema(conn)
            return
        tables = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        if tables:
            raise InvalidDatabaseError("user_version 0 but residual tables exist")
        try:
            conn.execute("BEGIN IMMEDIATE")
            for statement in SCHEMA_SQL.split(";"):
                if statement.strip():
                    conn.execute(statement)
            conn.execute("PRAGMA user_version = 1")
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            _rollback(conn)
            raise InvalidDatabaseError(f"migration failed: {exc}") from exc
        self._validate_schema(conn)

    def _validate_schema(self, conn: sqlite3.Connection) -> None:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        if tables != set(EXPECTED_COLUMNS):
            raise InvalidDatabaseError("unexpected table set")
        for table, expected in EXPECTED_COLUMNS.items():
            info = {row["name"]: row for row in conn.execute(f"PRAGMA table_info({table})")}
            if set(info) != set(expected):
                raise InvalidDatabaseError(f"column set mismatch for {table}")
            for column, (kind, notnull) in expected.items():
                if info[column]["type"].upper() != kind or int(info[column]["notnull"]) != notnull:
                    raise InvalidDatabaseError(f"column definition mismatch: {table}.{column}")
        indexes = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
        }
        if not REQUIRED_INDEXES.issubset(indexes):
            raise InvalidDatabaseError("required index missing")
        events_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='events'"
        ).fetchone()[0]
        if "CHECK" not in events_sql.upper():
            raise InvalidDatabaseError("events table CHECK constraint missing")
        version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if version != 1:
            raise InvalidDatabaseError("user_version mismatch")

    def create_run(self) -> str:
        """原子创建 run 与初始 branch main."""
        run_id = uuid.uuid4().hex
        now = _now()
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO runs (run_id, created_at) VALUES (?, ?)", (run_id, now))
            conn.execute(
                "INSERT INTO branches (run_id, branch_id, head_event_id, created_at) "
                "VALUES (?, ?, ?, ?)",
                (run_id, "main", None, now),
            )
            conn.execute("COMMIT")
            return run_id
        except sqlite3.Error as exc:
            _rollback(conn)
            raise InfrastructureError(f"create_run failed: {exc}") from exc
        finally:
            conn.close()

    @staticmethod
    def _validate_branch_id(branch_id: str) -> None:
        if branch_id == "main" or not BRANCH_PATTERN.match(branch_id):
            raise InvalidBranchIdError(f"invalid branch_id: {branch_id}")

    @staticmethod
    def _insert_branch(
        conn: sqlite3.Connection, run_id: str, branch_id: str, head: str | None
    ) -> None:
        exists = conn.execute(
            "SELECT 1 FROM branches WHERE run_id = ? AND branch_id = ?", (run_id, branch_id)
        ).fetchone()
        if exists is not None:
            raise InvalidBranchIdError(f"branch already exists: {branch_id}")
        run = conn.execute("SELECT 1 FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if run is None:
            raise InvalidBranchIdError(f"run not found: {run_id}")
        conn.execute(
            "INSERT INTO branches (run_id, branch_id, head_event_id, created_at) "
            "VALUES (?, ?, ?, ?)",
            (run_id, branch_id, head, _now()),
        )

    def create_branch(self, run_id: str, branch_id: str) -> BranchRef:
        """创建 head 为 None 的非 main branch."""
        self._validate_branch_id(branch_id)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._insert_branch(conn, run_id, branch_id, None)
            conn.execute("COMMIT")
            return BranchRef(run_id, branch_id, None)
        except EventLogError:
            _rollback(conn)
            raise
        except sqlite3.Error as exc:
            _rollback(conn)
            raise InfrastructureError(f"create_branch failed: {exc}") from exc
        finally:
            conn.close()

    def get_branch(self, run_id: str, branch_id: str) -> BranchRef:
        """读取 branch 当前 head."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT head_event_id FROM branches WHERE run_id = ? AND branch_id = ?",
                (run_id, branch_id),
            ).fetchone()
            if row is None:
                raise ReplayError(f"branch not found: {run_id}/{branch_id}")
            return BranchRef(run_id, branch_id, row["head_event_id"])
        except sqlite3.Error as exc:
            raise InfrastructureError(f"get_branch failed: {exc}") from exc
        finally:
            conn.close()

    def _load_chain(
        self, conn: sqlite3.Connection, branch: BranchRef, head_event_id: str | None
    ) -> list[Event]:
        if head_event_id is None:
            return []
        rows = conn.execute(
            """WITH RECURSIVE ancestors(event_id) AS (
                SELECT ?
                UNION
                SELECT e.parent_id FROM events e
                JOIN ancestors a ON e.event_id = a.event_id
                WHERE e.parent_id IS NOT NULL
            )
            SELECT e.* FROM events e JOIN ancestors a ON e.event_id = a.event_id""",
            (head_event_id,),
        ).fetchall()
        by_id = {row["event_id"]: row for row in rows}
        chain: list[Event] = []
        seen: set[str] = set()
        current: str | None = head_event_id
        while current is not None:
            if current in seen:
                raise ReplayError("cycle detected in event tree")
            seen.add(current)
            row = by_id.get(current)
            if row is None:
                raise ReplayError(f"missing event: {current}")
            if row["run_id"] != branch.run_id:
                raise ReplayError("event run_id mismatch")
            event = _row_to_event(row)
            chain.append(event)
            current = event.parent_id
        chain.reverse()
        return chain

    @staticmethod
    def _derive_state(branch: BranchRef, chain: list[Event]) -> State:
        state = initial_state(branch)
        reducer = StateReducerImpl()
        for event in chain:
            try:
                reducer.validate_event(state, event)
            except EventLogError as exc:
                raise ReplayError(f"invalid event history: {exc}") from exc
            state = fold(state, event)
        return state

    def replay(self, branch: BranchRef) -> State:
        """按传入 BranchRef 的快照 head 重放."""
        conn = self._connect()
        try:
            exists = conn.execute(
                "SELECT 1 FROM branches WHERE run_id = ? AND branch_id = ?",
                (branch.run_id, branch.branch_id),
            ).fetchone()
            if exists is None:
                raise ReplayError("branch not found")
            chain = self._load_chain(conn, branch, branch.head_event_id)
            return self._derive_state(branch, chain)
        except sqlite3.Error as exc:
            raise InfrastructureError(f"replay failed: {exc}") from exc
        finally:
            conn.close()

    @staticmethod
    def _copy_payload(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise InvalidEventError("payload must be object")
        try:
            text = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True)
            copied = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise InvalidEventError(f"payload is not strict JSON: {exc}") from exc
        if not isinstance(copied, dict):
            raise InvalidEventError("payload must be object")
        return copied

    def append(self, branch: BranchRef, draft: EventDraft) -> tuple[Event, BranchRef]:
        """[重要]单事务追加: 并发校验, 派生 State, 校验, 写事件, 推进 head."""
        if draft.type not in EVENT_TYPES:
            raise UnknownEventTypeError(f"unknown event type: {draft.type}")
        payload = self._copy_payload(draft.payload)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT head_event_id FROM branches WHERE run_id = ? AND branch_id = ?",
                (branch.run_id, branch.branch_id),
            ).fetchone()
            if row is None:
                raise ReplayError("branch not found")
            if row["head_event_id"] != branch.head_event_id:
                raise ConcurrentAppendError("stale branch head")
            cache_key = (branch.run_id, branch.branch_id)
            cached = self._state_cache.get(cache_key)
            if cached is not None and cached[0] == branch.head_event_id:
                state = copy.deepcopy(cached[1])
            else:
                chain = self._load_chain(conn, branch, branch.head_event_id)
                state = self._derive_state(branch, chain)
            candidate = candidate_event(
                state, EventDraft(step_id=draft.step_id, type=draft.type, payload=payload)
            )
            StateReducerImpl().validate_event(state, candidate)
            event_id = uuid.uuid4().hex
            created_at = _now()
            cursor = conn.execute(
                """INSERT INTO events
                (event_id, run_id, branch_id, parent_id, step_id, schema_version, type,
                 payload_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    event_id,
                    branch.run_id,
                    branch.branch_id,
                    branch.head_event_id,
                    draft.step_id,
                    SCHEMA_VERSION,
                    draft.type,
                    json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True),
                    created_at,
                ),
            )
            updated = conn.execute(
                """UPDATE branches SET head_event_id = ?
                WHERE run_id = ? AND branch_id = ? AND head_event_id IS ?""",
                (event_id, branch.run_id, branch.branch_id, branch.head_event_id),
            )
            if updated.rowcount != 1:
                raise ConcurrentAppendError("stale branch head")
            conn.execute("COMMIT")
            assert cursor.lastrowid is not None
            assert cursor.lastrowid is not None
            event = Event(
                event_id=event_id,
                run_id=branch.run_id,
                branch_id=branch.branch_id,
                seq=int(cursor.lastrowid),
                parent_id=branch.head_event_id,
                step_id=draft.step_id,
                schema_version=SCHEMA_VERSION,
                type=draft.type,
                created_at=created_at,
                payload=payload,
            )
            self._state_cache[cache_key] = (event_id, fold(state, event))
            return event, BranchRef(branch.run_id, branch.branch_id, event_id)
        except EventLogError:
            _rollback(conn)
            raise
        except sqlite3.Error as exc:
            _rollback(conn)
            raise InfrastructureError(f"append failed: {exc}") from exc
        finally:
            conn.close()

    @staticmethod
    def _is_initial_user(chain: list[Event], index: int) -> bool:
        event = chain[index]
        if event.type != "message" or event.payload["role"] != "user":
            return False
        return not any(
            prior.type in ("tool_call", "tool_result", "error")
            or (prior.type == "message" and prior.payload["role"] in ("assistant", "user"))
            for prior in chain[:index]
        )

    @staticmethod
    def _is_terminal_error(event: Event) -> bool:
        return event.type == "error" and not bool(event.payload["recoverable"])

    @staticmethod
    def _is_successful_submit(chain: list[Event], index: int) -> bool:
        event = chain[index]
        if event.type != "tool_result" or not event.payload["ok"]:
            return False
        call_id = event.payload["call_id"]
        return any(
            prior.type == "tool_call"
            and prior.payload["call_id"] == call_id
            and prior.payload["tool"] == "submit"
            for prior in chain[:index]
        )

    @staticmethod
    def _is_complete_turn_end(chain: list[Event], index: int) -> bool:
        event = chain[index]
        if event.type != "tool_result":
            return False
        turn_events = [
            (position, item)
            for position, item in enumerate(chain)
            if item.step_id == event.step_id and item.type in ("tool_call", "tool_result")
        ]
        if not turn_events or turn_events[-1][0] != index:
            return False
        call_ids = {item.payload["call_id"] for _, item in turn_events if item.type == "tool_call"}
        result_ids = {
            item.payload["call_id"] for _, item in turn_events if item.type == "tool_result"
        }
        return bool(call_ids) and call_ids == result_ids

    def _is_fork_boundary(self, chain: list[Event], index: int) -> bool:
        return (
            self._is_initial_user(chain, index)
            or self._is_terminal_error(chain[index])
            or self._is_successful_submit(chain, index)
            or self._is_complete_turn_end(chain, index)
        )

    def fork(self, branch: BranchRef, source_event_id: str, new_branch_id: str) -> BranchRef:
        """[重要] 从完整 turn 边界创建新 branch, 不复制事件."""
        self._validate_branch_id(new_branch_id)
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT 1 FROM branches WHERE run_id = ? AND branch_id = ?",
                (branch.run_id, branch.branch_id),
            ).fetchone()
            if row is None:
                raise ReplayError("branch not found")
            chain = self._load_chain(conn, branch, branch.head_event_id)
            index = next(
                (i for i, item in enumerate(chain) if item.event_id == source_event_id), -1
            )
            if index < 0:
                raise InvalidForkSourceError("source event not in ancestor closure")
            if not self._is_fork_boundary(chain, index):
                raise InvalidForkSourceError("source event is not a complete turn boundary")
            self._insert_branch(conn, branch.run_id, new_branch_id, source_event_id)
            conn.execute("COMMIT")
            return BranchRef(branch.run_id, new_branch_id, source_event_id)
        except EventLogError:
            _rollback(conn)
            raise
        except sqlite3.Error as exc:
            _rollback(conn)
            raise InfrastructureError(f"fork failed: {exc}") from exc
        finally:
            conn.close()

    def export_jsonl(self, branch: BranchRef, path: Path) -> None:
        """按快照 head 导出祖先闭包."""
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            chain = self._load_chain(conn, branch, branch.head_event_id)
            conn.execute("COMMIT")
        except sqlite3.Error as exc:
            _rollback(conn)
            raise InfrastructureError(f"export read failed: {exc}") from exc
        finally:
            conn.close()
        write_jsonl(sorted(chain, key=lambda event: event.seq), path)

    def export_current_jsonl(self, run_id: str, branch_id: str, path: Path) -> None:
        """读取数据库当前 head 后导出."""
        branch = self.get_branch(run_id, branch_id)
        self.export_jsonl(branch, path)
