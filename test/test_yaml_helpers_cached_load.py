"""``load_yaml_file`` / ``load_yaml_text`` in `test/yaml_helpers.py`: one parse, a copy per call."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml
from yaml_helpers import load_yaml_file, load_yaml_text

_REPO = Path(__file__).resolve().parents[1]


def test_a_checked_in_workflow_reads_as_safe_load_reads_it() -> None:
    path = _REPO / ".github" / "workflows" / "ci.yml"

    text = path.read_text(encoding="utf-8")

    assert load_yaml_file(path) == yaml.safe_load(text)


def test_an_edit_to_what_one_caller_got_does_not_reach_the_next() -> None:
    text = "jobs:\n  a:\n    steps: [x]\n"
    first = load_yaml_text(text)
    first["jobs"]["a"]["steps"].append("y")
    first["added"] = True

    assert load_yaml_text(text) == {"jobs": {"a": {"steps": ["x"]}}}


def test_a_changed_file_is_parsed_again(tmp_path: Path) -> None:
    path = tmp_path / "w.yml"
    path.write_text("a: 1\n", encoding="utf-8")
    assert load_yaml_file(path) == {"a": 1}

    path.write_text("a: 2\n", encoding="utf-8")

    assert load_yaml_file(path) == {"a": 2}


def test_an_anchor_shared_in_the_document_stays_shared_in_the_copy() -> None:
    doc = load_yaml_text("base: &b {k: 1}\nother: *b\n")

    assert doc["base"] is doc["other"]


# A statement run at import runs at collection, on every xdist worker of every
# shard, and the pure-Python parse of one spec file costs over a second there.
def _is_safe_load(call: ast.Call) -> bool:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id == "safe_load"
    if not (isinstance(func, ast.Attribute) and func.attr == "safe_load"):
        return False
    owner = func.value
    if isinstance(owner, ast.Name):
        return owner.id == "yaml"
    # `__import__("yaml").safe_load(...)`
    return (
        isinstance(owner, ast.Call)
        and isinstance(owner.func, ast.Name)
        and owner.func.id == "__import__"
        and [getattr(arg, "value", None) for arg in owner.args] == ["yaml"]
    )


def _calls(node: ast.AST) -> list[ast.Call]:
    """Calls ``node`` makes itself, not those inside a nested def or lambda."""
    found, stack = [], [node]
    while stack:
        current = stack.pop()
        if current is not node and isinstance(
            current, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda
        ):
            continue
        if isinstance(current, ast.Call):
            found.append(current)
        stack.extend(ast.iter_child_nodes(current))
    return found


def _run_at_import(body: list[ast.stmt]) -> list[ast.AST]:
    """Module and class statements, and the decorators of every def and class."""
    nodes: list[ast.AST] = []
    for stmt in body:
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
            nodes.extend(stmt.decorator_list)
        elif isinstance(stmt, ast.ClassDef):
            nodes.extend(stmt.decorator_list)
            nodes.extend(_run_at_import(stmt.body))
        else:
            nodes.append(stmt)
    return nodes


def _import_time_parses(tree: ast.Module) -> list[int]:
    """Lines where import calls ``safe_load``, directly or via module-level defs."""
    defs = {
        stmt.name: [c for part in stmt.body for c in _calls(part)]
        for stmt in tree.body
        if isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    parsers = {name for name, calls in defs.items() if any(map(_is_safe_load, calls))}
    # A def that calls a parser parses too, however deep the chain.
    grew = True
    while grew:
        grew = False
        for name, calls in defs.items():
            if name not in parsers and any(
                isinstance(c.func, ast.Name) and c.func.id in parsers for c in calls
            ):
                parsers.add(name)
                grew = True
    return [
        call.lineno
        for node in _run_at_import(tree.body)
        for call in _calls(node)
        if _is_safe_load(call) or (isinstance(call.func, ast.Name) and call.func.id in parsers)
    ]


def test_a_module_level_helper_that_parses_is_caught() -> None:
    tree = ast.parse(
        "import yaml\n"
        "def _load(p):\n"
        "    return yaml.safe_load(p.read_text())\n"
        "DOC = _load(P)\n"
        "@pytest.mark.parametrize('j', list(yaml.safe_load(T)))\n"
        "def test_j(j):\n"
        "    yaml.safe_load(T)\n"
    )

    assert _import_time_parses(tree) == [4, 5]


def test_a_parse_two_helpers_deep_is_caught() -> None:
    tree = ast.parse(
        "def _load(t):\n"
        "    return __import__('yaml').safe_load(t)\n"
        "def _steps():\n"
        "    return list(_load(T))\n"
        "@pytest.mark.parametrize('s', _steps())\n"
        "def test_s(s):\n"
        "    pass\n"
    )

    assert _import_time_parses(tree) == [5]


@pytest.mark.xdist_group(name="tree_scan_test_yaml_helpers_cached_load")
def test_no_test_module_parses_yaml_at_import_with_safe_load() -> None:
    offenders = []
    for path in sorted((_REPO / "test").rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if "safe_load(" not in text:
            continue
        for lineno in _import_time_parses(ast.parse(text)):
            offenders.append(f"{path.relative_to(_REPO).as_posix()}:{lineno}")

    assert not offenders, (
        "parse a checked-in YAML file at import with load_yaml_file(path) or "
        f"load_yaml_text(text) from test/yaml_helpers.py: {offenders}"
    )
