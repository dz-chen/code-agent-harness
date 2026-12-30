"""U-009: 类与类成员 docstring 约束的 AST 门禁."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _is_docstring(node: ast.stmt | None) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        and bool(node.value.value.strip())
    )


def _member_names(node: ast.Assign | ast.AnnAssign) -> list[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return [target.id for target in targets if isinstance(target, ast.Name)]


def _self_attributes(node: ast.ClassDef) -> set[str]:
    attributes: set[str] = set()
    for child in ast.walk(node):
        if not isinstance(child, (ast.Assign, ast.AnnAssign)):
            continue
        targets = child.targets if isinstance(child, ast.Assign) else [child.target]
        for target in targets:
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "self"
            ):
                attributes.add(target.attr)
    return attributes


def _python_files() -> list[Path]:
    files = list((ROOT / "harness").rglob("*.py"))
    files.extend((ROOT / "tests").rglob("*.py"))
    return sorted(files)


def test_classes_and_members_have_docstrings() -> None:
    """U-009: 每个类, 类级成员与实例成员声明都有简短 docstring."""
    failures: list[str] = []
    for path in _python_files():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            if not _is_docstring(node.body[0]):
                failures.append(f"{path}: class {node.name} missing docstring")
            declared: set[str] = set()
            for index, item in enumerate(node.body):
                if not isinstance(item, (ast.Assign, ast.AnnAssign)):
                    continue
                names = _member_names(item)
                declared.update(names)
                following = node.body[index + 1] if index + 1 < len(node.body) else None
                if not _is_docstring(following):
                    failures.append(
                        f"{path}: class {node.name} member {names} missing docstring"
                    )
            for attribute in sorted(_self_attributes(node)):
                if attribute not in declared:
                    failures.append(
                        f"{path}: class {node.name} self.{attribute} missing documented declaration"
                    )
    assert not failures, "\n".join(failures)
