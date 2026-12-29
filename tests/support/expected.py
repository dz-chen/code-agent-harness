"""expected.json 比较与 ignore_fields 路径规则."""

from __future__ import annotations

import copy
import re
from typing import Any

from harness.protocol import State

PATH_TOKEN = re.compile(r"([A-Za-z0-9_]+|\*)|\[(\d+|\*)\]")


def parse_path(path: str) -> list[str]:
    """解析点分路径, 数组段规范为 [i]."""
    tokens: list[str] = []
    position = 0
    for match in PATH_TOKEN.finditer(path):
        if match.start() != position and path[position : match.start()] not in (".", ""):
            raise ValueError(f"invalid path: {path}")
        position = match.end()
        key, index = match.groups()
        if key is not None:
            tokens.append(key)
        else:
            tokens.append(f"[{index}]")
    if position != len(path):
        raise ValueError(f"invalid path: {path}")
    return tokens


def _segment_matches(pattern: str, actual: str) -> bool:
    if pattern == "*":
        return not actual.startswith("[")
    if pattern == "[*]":
        return actual.startswith("[") and actual.endswith("]") and actual[1:-1].isdigit()
    return pattern == actual


def path_matches(pattern: str, path: str) -> bool:
    """匹配单层 * 通配与 [i] 数组下标."""
    pattern_tokens = parse_path(pattern)
    path_tokens = parse_path(path)
    if len(pattern_tokens) != len(path_tokens):
        return False
    return all(_segment_matches(p, a) for p, a in zip(pattern_tokens, path_tokens, strict=True))


def iter_leaf_paths(value: Any, prefix: str = "") -> list[tuple[str, Any]]:
    """展开全部标量叶路径."""
    if isinstance(value, dict):
        leaves: list[tuple[str, Any]] = []
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else key
            leaves.extend(iter_leaf_paths(item, child))
        return leaves
    if isinstance(value, list):
        leaves = []
        for index, item in enumerate(value):
            leaves.extend(iter_leaf_paths(item, f"{prefix}[{index}]"))
        return leaves
    return [(prefix, value)]


def _rule_matches(rule: str | dict[str, str], path: str, value: Any) -> bool:
    if isinstance(rule, str):
        return path_matches(rule, path)
    if not isinstance(value, (str, int, float, bool)):
        return False
    return re.fullmatch(rule["regex"], str(value)) is not None


def _specificity(rule: str | dict[str, str], path: str) -> tuple[bool, int]:
    pattern = rule if isinstance(rule, str) else rule["path"]
    exact = isinstance(rule, str) and pattern == path
    literal = sum(1 for token in parse_path(pattern) if "*" not in token)
    return (not exact, -literal)


def select_ignore_rule(
    path: str, value: Any, rules: list[str | dict[str, str]]
) -> str | dict[str, str] | None:
    """按列表顺序取首个命中规则, 精确路径优先于通配/正则."""
    matches = [
        (index, rule) for index, rule in enumerate(rules) if _rule_matches(rule, path, value)
    ]
    if not matches:
        return None
    matches.sort(key=lambda item: (*_specificity(item[1], path), item[0]))
    return matches[0][1]


def filter_ignored(value: Any, rules: list[str | dict[str, str]]) -> Any:
    """返回移除全部命中 ignore_fields 路径后的副本."""
    if not rules:
        return copy.deepcopy(value)

    def walk(node: Any, prefix: str) -> Any:
        if isinstance(node, dict):
            result: dict[str, Any] = {}
            for key, item in node.items():
                child = f"{prefix}.{key}" if prefix else key
                if select_ignore_rule(child, item, rules) is not None:
                    continue
                result[key] = walk(item, child)
            return result
        if isinstance(node, list):
            items: list[Any] = []
            for index, item in enumerate(node):
                child = f"{prefix}[{index}]"
                if select_ignore_rule(child, item, rules) is not None:
                    continue
                items.append(walk(item, child))
            return items
        return node

    return walk(value, "")


def get_path(record: Any, path: str) -> Any:
    """按精确路径读取值, 不存在抛 KeyError."""
    current = record
    for token in parse_path(path):
        if token.startswith("["):
            current = current[int(token[1:-1])]
        else:
            current = current[token]
    return current


def compare_expected(records: list[dict[str, Any]], state: State, expected: dict[str, Any]) -> None:
    """按 expected.json 断言事件序列, 工具顺序, 终止状态与 payload."""
    assert [record["type"] for record in records] == expected["expected_events"]
    order = [record["payload"]["tool"] for record in records if record["type"] == "tool_call"]
    assert order == expected["tool_call_order"]
    assert state.status == expected["final_status"]
    assert state.final_answer == expected["final_answer"]
    assert state.termination_code == expected["termination_code"]
    for assertion in expected.get("payload_assertions", []):
        record = records[assertion["event"]]
        assert get_path(record, assertion["path"]) == assertion["value"], assertion
