"""No new module global that a core or cron MCP tool module writes at runtime.

AGENTS.md (LLM-facing capabilities): "MCP tools MUST be stateless (no module
global holds per-caller data)". docs/architecture/mcp.md says why: one server
process serves many sessions, so anything the process remembers is shared by all
of them. This scans the ``kirocrew-core`` and ``kirocrew-cron`` tool modules for a
module global that a function writes: a name a function declares ``global`` and
assigns, or a module-level dict / list / set a function stores into or mutates.
Each one found must be listed in ``ALLOWED`` with what it holds; a new one fails
until a reviewer sees it there.
"""

from __future__ import annotations

import ast
from pathlib import Path

import source_corpus

#: Written module globals that hold no caller data, by module, with what each holds.
ALLOWED: dict[str, dict[str, str]] = {
    "mcp_core.py": {
        "_KNOWLEDGE_CACHE": "knowledge store keyed on the DB and config file signature",
    },
    "mcp_core_parts/gateway.py": {
        "_API": "resolved gateway URL",
        "_API_PORT": "resolved gateway port",
        "_API_UNIX_SOCKET": "resolved gateway socket path",
    },
    "mcp_tools/sessions.py": {
        "_LISTING_LOGS": "transcript readers keyed by sessions directory; each call filters by its own session",
    },
}

_MUTABLE_FACTORIES = frozenset(
    {"dict", "list", "set", "defaultdict", "OrderedDict", "deque", "Counter"}
)
_MUTATORS = frozenset(
    {
        "append",
        "appendleft",
        "add",
        "update",
        "setdefault",
        "pop",
        "popitem",
        "clear",
        "extend",
        "insert",
        "remove",
        "discard",
    }
)


def _is_mutable(value: ast.expr | None) -> bool:
    if isinstance(value, (ast.Dict, ast.List, ast.Set, ast.DictComp, ast.ListComp, ast.SetComp)):
        return True
    if isinstance(value, ast.Call):
        func = value.func
        name = (
            func.id
            if isinstance(func, ast.Name)
            else func.attr if isinstance(func, ast.Attribute) else ""
        )
        return name in _MUTABLE_FACTORIES
    return False


def _module_containers(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and _is_mutable(stmt.value):
            names.update(t.id for t in stmt.targets if isinstance(t, ast.Name))
        elif (
            isinstance(stmt, ast.AnnAssign)
            and _is_mutable(stmt.value)
            and isinstance(stmt.target, ast.Name)
        ):
            names.add(stmt.target.id)
    return names


def _subscripted(target: ast.expr, containers: set[str]) -> str | None:
    if (
        isinstance(target, ast.Subscript)
        and isinstance(target.value, ast.Name)
        and target.value.id in containers
    ):
        return target.value.id
    return None


def written_globals(source: str) -> set[str]:
    tree = ast.parse(source)
    containers = _module_containers(tree)
    written: set[str] = set()
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        declared = {
            name for node in ast.walk(fn) if isinstance(node, ast.Global) for name in node.names
        }
        for node in ast.walk(fn):
            targets: list[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets = [node.target]
            elif isinstance(node, ast.Delete):
                targets = node.targets
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                recv = node.func.value
                if (
                    isinstance(recv, ast.Name)
                    and recv.id in containers
                    and node.func.attr in _MUTATORS
                ):
                    written.add(recv.id)
            for target in targets:
                if (
                    isinstance(target, ast.Name)
                    and target.id in declared
                    and not isinstance(node, ast.Delete)
                ):
                    written.add(target.id)
                name = _subscripted(target, containers)
                if name:
                    written.add(name)
    return written


def _tool_modules(pkg: Path) -> list[Path]:
    return sorted(
        [*pkg.glob("mcp_core*.py"), *pkg.glob("mcp_cron*.py")]
        + [*(pkg / "mcp_core_parts").rglob("*.py"), *(pkg / "mcp_tools").rglob("*.py")]
    )


def _found() -> dict[str, set[str]]:
    pkg = source_corpus.src_root()
    found: dict[str, set[str]] = {}
    for path in _tool_modules(pkg):
        names = written_globals(path.read_text(encoding="utf-8"))
        if names:
            found[path.relative_to(pkg).as_posix()] = names
    return found


def test_the_scan_reaches_the_tool_modules() -> None:
    rels = {
        p.relative_to(source_corpus.src_root()).as_posix()
        for p in _tool_modules(source_corpus.src_root())
    }
    assert {
        "mcp_core.py",
        "mcp_cron.py",
        "mcp_tools/learn.py",
        "mcp_core_parts/identity.py",
    } <= rels


def test_no_tool_module_writes_an_unlisted_global() -> None:
    new = [
        f"{module}: {name}"
        for module, names in sorted(_found().items())
        for name in sorted(names - ALLOWED.get(module, {}).keys())
    ]
    assert new == [], (
        "An MCP tool module writes a module global at runtime (AGENTS.md: MCP tools "
        "MUST be stateless; docs/architecture/mcp.md). Keep per-caller state in the "
        "gateway, or, when it holds no caller data, list it in ALLOWED with what it "
        "holds:\n" + "\n".join(new)
    )


def test_an_allowed_global_that_is_gone_is_removed() -> None:
    found = _found()
    stale = [
        f"{module}: {name}"
        for module, names in sorted(ALLOWED.items())
        for name in sorted(names.keys() - found.get(module, set()))
    ]
    assert stale == [], "Remove these from ALLOWED:\n" + "\n".join(stale)


def test_written_globals_finds_writes_not_reads() -> None:
    source = "\n".join(
        [
            "_BY_SESSION: dict[str, str] = {}",
            "_SEEN = set()",
            "_READ_ONLY = {'a': 1}",
            "_COUNT = 0",
            "_PLAIN = None",
            "def f(key):",
            "    global _COUNT",
            "    _COUNT += 1",
            "    _BY_SESSION[key] = 'x'",
            "    _SEEN.add(key)",
            "    return _READ_ONLY.get(key), _PLAIN",
            "def g():",
            "    local = {}",
            "    local['k'] = 1",
        ]
    )
    assert written_globals(source) == {"_BY_SESSION", "_SEEN", "_COUNT"}
