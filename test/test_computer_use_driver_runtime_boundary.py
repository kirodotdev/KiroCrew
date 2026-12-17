"""Core computer-use code reaches the downloaded driver only through its two seams.

``computer_use/driver_runtime/`` is the downloaded driver's own code. The session
facts, the launch environment and the Linux launch catalog every driver shares
live in core (``desktop_session``, ``desktop_env``, ``launch_linux``), so no module
outside ``driver_runtime`` imports the driver's session claims, its environment or
a launch catalog of its own. Only the backend selector and the setup document,
which each have a branch for the downloaded driver, import its install record,
backend or supervisor.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "kiro_crew"
DRIVER_RUNTIME = "kiro_crew.computer_use.driver_runtime"
#: The package imported whole, which reaches every module in it.
WHOLE = "*"
#: What only the downloaded driver may import.
DRIVER_ONLY = frozenset({"session", "env", "linux_apps", WHOLE})
#: What only the downloaded driver's branches import.
UPSTREAM_BRANCH = frozenset({"install", "backend", "supervisor"})
#: The modules with a branch for the downloaded driver.
UPSTREAM_BRANCH_OWNERS = frozenset({"setup.py", "backend.py"})
#: Shared code every driver runs: it imports nothing of the downloaded driver.
SHARED = ("desktop_session.py", "desktop_env.py", "launch_linux.py")


def _core_modules() -> list[Path]:
    runtime = SRC / "computer_use" / "driver_runtime"
    return sorted(p for p in SRC.rglob("*.py") if runtime not in p.parents)


def _computer_use_modules() -> list[Path]:
    return sorted((SRC / "computer_use").glob("*.py"))


def _absolute(node: ast.ImportFrom, path: Path) -> str:
    """The module *node* imports from, with a relative import resolved against *path*."""
    if node.level == 0:
        return node.module or ""
    package = path.relative_to(SRC.parent).with_suffix("").parts
    if path.name != "__init__.py":
        package = package[:-1]
    base = package[: len(package) - node.level + 1]
    return ".".join((*base, *([node.module] if node.module else [])))


def _submodule(module: str) -> str:
    return module[len(DRIVER_RUNTIME) + 1 :].split(".")[0]


def _driver_runtime_imports(path: Path, source: "str | None" = None) -> list[tuple[str, bool]]:
    """Each ``driver_runtime`` submodule *path* imports, and whether at module level.

    ``*`` stands for the package imported whole. *source* stands in for the file's
    text when given.
    """
    if source is None:
        source = path.read_text(encoding="utf-8")
    if "driver_runtime" not in source:
        return []
    tree = ast.parse(source, filename=str(path))
    top_level = {id(node) for node in tree.body}
    found: list[tuple[str, bool]] = []
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.ImportFrom):
            module = _absolute(node, path)
            if module == DRIVER_RUNTIME:
                names = [alias.name for alias in node.names]
            elif module.startswith(DRIVER_RUNTIME + "."):
                names = [_submodule(module)]
            elif DRIVER_RUNTIME.startswith(module + "."):
                tail = DRIVER_RUNTIME[len(module) + 1 :]
                names = [WHOLE for alias in node.names if alias.name == tail]
        if isinstance(node, ast.Import):
            names = [
                _submodule(alias.name) if alias.name != DRIVER_RUNTIME else WHOLE
                for alias in node.names
                if alias.name == DRIVER_RUNTIME or alias.name.startswith(DRIVER_RUNTIME + ".")
            ]
        found += [(name, id(node) in top_level) for name in names]
    return found


def _rel(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


def _offenders(paths: list[Path], banned: frozenset[str]) -> dict[str, list[str]]:
    found = {
        _rel(path): sorted({name for name, _top in _driver_runtime_imports(path)} & banned)
        for path in paths
    }
    return {rel: names for rel, names in found.items() if names}


def test_no_core_module_imports_what_only_the_downloaded_driver_uses() -> None:
    assert _offenders(_core_modules(), DRIVER_ONLY) == {}


def test_only_the_upstream_branches_import_the_downloaded_driver() -> None:
    owners = {f"computer_use/{name}" for name in UPSTREAM_BRANCH_OWNERS}
    offenders = _offenders(_computer_use_modules(), UPSTREAM_BRANCH)
    assert set(offenders) <= owners, offenders


def test_the_backend_selector_imports_the_downloaded_driver_only_in_its_branches() -> None:
    imports = _driver_runtime_imports(SRC / "computer_use" / "backend.py")
    assert imports, "the backend selector has no branch for the downloaded driver"
    assert not [name for name, top in imports if top]


@pytest.mark.parametrize("name", SHARED)
def test_the_shared_modules_import_nothing_of_the_downloaded_driver(name: str) -> None:
    assert _driver_runtime_imports(SRC / "computer_use" / name) == []


def test_the_scan_sees_every_spelling_of_an_import() -> None:
    source = (
        "import kiro_crew.computer_use.driver_runtime.session\n"
        "from kiro_crew.computer_use.driver_runtime import env as e\n"
        "from .driver_runtime import install\n"
        "from . import driver_runtime\n"
        "import kiro_crew.computer_use.driver_runtime\n"
        "def lazy():\n"
        "    from kiro_crew.computer_use.driver_runtime.linux_apps import thing\n"
    )
    probe = SRC / "computer_use" / "probe.py"
    assert sorted(_driver_runtime_imports(probe, source)) == sorted(
        [
            ("env", True),
            ("install", True),
            ("linux_apps", False),
            ("session", True),
            (WHOLE, True),
            (WHOLE, True),
        ]
    )
