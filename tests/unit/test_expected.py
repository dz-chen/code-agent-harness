"""U-007: JSONL 序列化与 ignore_fields 路径规则."""

from __future__ import annotations

from typing import Any

import pytest

from harness.eventlog.errors import ExportError
from harness.eventlog.jsonl import event_to_dict, serialize_event
from harness.protocol import SCHEMA_VERSION, Event
from tests.support.expected import filter_ignored, get_path, path_matches, select_ignore_rule


def _event() -> Event:
    return Event(
        event_id="e1",
        run_id="run",
        branch_id="main",
        seq=1,
        parent_id=None,
        step_id=0,
        schema_version=SCHEMA_VERSION,
        type="message",
        created_at="2026-01-01T00:00:00+00:00",
        payload={"role": "user", "content": "x"},
    )


def test_event_to_dict_and_serialize_fixed_order() -> None:
    """U-007: JSONL 字段顺序固定且可反序列化."""
    event = _event()
    record = event_to_dict(event)
    assert list(record) == [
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
    line = serialize_event(event)
    assert '"schema_version":1' in line
    assert line.index('"event_id"') < line.index('"payload"')


def test_serialize_rejects_non_standard_json() -> None:
    """U-007: NaN 等非标准 JSON 值被拒绝."""
    event = _event()
    bad = Event(**{**event.__dict__, "payload": {"role": "user", "content": float("nan")}})
    with pytest.raises(ExportError):
        serialize_event(bad)


def test_path_matching_with_wildcard_and_index() -> None:
    """U-007: 点分路径支持 [i] 与单层 * 通配."""
    assert path_matches("events[*].payload.output", "events[0].payload.output")
    assert not path_matches("events[*].payload", "events[0].payload.output")
    assert not path_matches("events[1].payload", "events[0].payload")


def test_filter_ignored_exact_wildcard_and_regex() -> None:
    """U-007: 精确, 通配与正则忽略同时生效."""
    record: dict[str, Any] = {
        "seq": 3,
        "events": [{"payload": {"output": "hello\n", "duration": 1.2, "ok": True}}],
    }
    rules: list[str | dict[str, str]] = [
        "seq",
        "events[*].payload.duration",
        {"path": "events[*].payload.output", "regex": r"^hello\s*$"},
    ]
    filtered = filter_ignored(record, rules)
    assert filtered == {"events": [{"payload": {"ok": True}}]}


def test_exact_rule_beats_regex_and_list_order_breaks_ties() -> None:
    """U-007: 精确路径优先于通配/正则; 同级按列表顺序."""
    rules: list[str | dict[str, str]] = [
        {"path": "payload.*", "regex": r"^x$"},
        "payload.content",
    ]
    chosen = select_ignore_rule("payload.content", "x", rules)
    assert chosen == "payload.content"
    tie = ["a.*", "a.b"]
    assert select_ignore_rule("a.c", 1, tie) == "a.*"


def test_get_path_reads_nested_record() -> None:
    """U-007: get_path 供 payload 断言使用."""
    assert get_path({"payload": {"ok": False}}, "payload.ok") is False
