"""事件 JSONL 序列化与原子文件导出."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from harness.eventlog.errors import ExportError
from harness.protocol import Event


def event_to_dict(event: Event) -> dict[str, Any]:
    """按固定 key 顺序生成事件字典."""
    return {
        "event_id": event.event_id,
        "run_id": event.run_id,
        "branch_id": event.branch_id,
        "seq": event.seq,
        "parent_id": event.parent_id,
        "step_id": event.step_id,
        "schema_version": event.schema_version,
        "type": event.type,
        "created_at": event.created_at,
        "payload": event.payload,
    }


def serialize_event(event: Event) -> str:
    """序列化为单行 JSON, 拒绝 NaN / Inf."""
    try:
        return json.dumps(
            event_to_dict(event),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ExportError(f"event {event.event_id} is not strict JSON: {exc}") from exc


def write_jsonl(events: list[Event], path: Path) -> None:
    """写临时文件后原子替换目标文件."""
    text = "".join(f"{serialize_event(event)}\n" for event in events)
    temp_path = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp_path.write_text(text, encoding="utf-8")
        temp_path.replace(path)
    except OSError as exc:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise ExportError(f"failed to write JSONL: {exc}") from exc
