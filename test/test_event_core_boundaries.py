"""Import boundaries of the event-routing core (SOLID: depend on abstractions).

Read from each module's source (``ast``), so an import inside a function, under
``TYPE_CHECKING``, or through ``importlib.import_module("...")`` counts too.

- ``event_core`` imports the standard library and itself only.
- A source module under ``event_handlers`` imports the standard library and
  ``event_core`` only: never a sibling handler module, the gateway, the dashboard,
  a session, a mate or a Bot module.
- The runtime port imports ``event_core`` only; the watch side reaches it through
  ``LoopDrivesQuery``, never the other way round.
- The scheduler (``deadline_clock``, when present) knows no Bot, session, dashboard,
  mate, gateway or watch module.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
PKG = SRC / "kiro_crew"

#: Modules nothing in the core may reach (prefix match on the dotted name).
FORBIDDEN = (
    "kiro_crew.dashboard",
    "kiro_crew.slack",
    "kiro_crew.session",
    "kiro_crew.sessions",
    "kiro_crew.session_parts",
    "kiro_crew.mate",
    "kiro_crew.member",
    "kiro_crew.bot",
    "kiro_crew.crew",
    "kiro_crew.autonudge",
    "kiro_crew.autonudge_service",
    "kiro_crew.monitoring",
    "kiro_crew.conductor",
    "kiro_crew.ledger_wake",
    "kiro_crew.channel_host",
    "kiro_crew.heartbeat",
    "kiro_crew.cron",
    "kiro_crew.cron_service",
)


def imports_of(path: Path, package: str = "") -> set[str]:
    """Every module *path* imports, at any depth, with relative imports resolved."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = package or ".".join(path.relative_to(SRC).with_suffix("").parts[:-1])
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".")
                parts = parts[: len(parts) - node.level + 1]
                base = ".".join(parts + ([base] if base else []))
            found.add(base)
            found.update(f"{base}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Call):
            func = node.func
            name = getattr(func, "attr", getattr(func, "id", ""))
            if name in ("import_module", "__import__") and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found.add(arg.value)
    return found


def _stdlib(name: str) -> bool:
    return name.split(".")[0] in sys.stdlib_module_names or name == "__future__"


def _under(name: str, prefixes: tuple[str, ...]) -> bool:
    return any(name == p or name.startswith(p + ".") or name.startswith(p + "_") for p in prefixes)


def _modules(package: str) -> list[Path]:
    return sorted((PKG / package).glob("*.py"))


@pytest.mark.parametrize("path", _modules("event_core"), ids=lambda p: p.name)
def test_event_core_imports_only_itself_and_the_standard_library(path: Path) -> None:
    bad = {
        n for n in imports_of(path) if not _stdlib(n) and not n.startswith("kiro_crew.event_core")
    }
    assert not bad, f"{path.name} imports {sorted(bad)}"


@pytest.mark.parametrize(
    "path", [p for p in _modules("event_handlers") if p.name != "__init__.py"], ids=lambda p: p.name
)
def test_a_source_module_imports_only_the_core(path: Path) -> None:
    own = f"kiro_crew.event_handlers.{path.stem}"
    bad = set()
    for name in imports_of(path):
        if _stdlib(name) or name.startswith("kiro_crew.event_core"):
            continue
        if name in ("kiro_crew.event_handlers", own) or name.startswith(own + "."):
            continue
        bad.add(name)
    assert not bad, f"{path.name} imports {sorted(bad)}"


def test_handler_modules_never_import_each_other() -> None:
    names = {p.stem for p in _modules("event_handlers") if p.name != "__init__.py"}
    for stem in names:
        imported = imports_of(PKG / "event_handlers" / f"{stem}.py")
        siblings = {f"kiro_crew.event_handlers.{other}" for other in names - {stem}}
        assert not (imported & siblings), f"{stem} imports {sorted(imported & siblings)}"


@pytest.mark.parametrize("module", ["runtime_port.py", "routing_core.py"])
def test_the_runtime_port_and_mode_switch_reach_no_service(module: str) -> None:
    bad = {n for n in imports_of(PKG / module) if _under(n, FORBIDDEN)}
    assert not bad, f"{module} imports {sorted(bad)}"


def test_the_scheduler_knows_no_bot_session_or_watch() -> None:
    path = PKG / "deadline_clock.py"
    if not path.exists():
        pytest.skip("the shared clock has not landed in this tree")
    bad = {n for n in imports_of(path) if _under(n, FORBIDDEN)}
    assert not bad, f"deadline_clock imports {sorted(bad)}"


def test_the_scan_catches_every_import_spelling(tmp_path: Path) -> None:
    probe = tmp_path / "probe.py"
    text = (
        "from typing import TYPE_CHECKING\n"
        "if TYPE_CHECKING:\n    from kiro_crew.dashboard import x\n"
        "def f():\n    import kiro_crew.slack.gateway\n"
        "    importlib.import_module('kiro_crew.autonudge')\n"
        "from . import router\n"
    )
    probe.write_text(text, encoding="utf-8")
    found = imports_of(probe, package="kiro_crew.event_core")
    assert {"kiro_crew.dashboard", "kiro_crew.slack.gateway", "kiro_crew.autonudge"} <= found
    assert "kiro_crew.event_core.router" in found


def test_the_delivery_path_reaches_the_watch_side_only_through_its_query_port() -> None:
    """``session_deliver`` asks "does a loop drive this thread?" of a ``LoopDrivesQuery``."""
    watch = ("kiro_crew.autonudge", "kiro_crew.ledger_wake", "kiro_crew.monitoring")
    bad = {n for n in imports_of(PKG / "dashboard" / "session_deliver.py") if _under(n, watch)}
    assert not bad, f"session_deliver imports {sorted(bad)}"


@pytest.mark.parametrize("path", _modules("automation_model"), ids=lambda p: p.name)
def test_the_automation_model_imports_only_itself_and_the_standard_library(path: Path) -> None:
    bad = {
        n
        for n in imports_of(path)
        if not _stdlib(n) and not n.startswith("kiro_crew.automation_model")
    }
    assert not bad, f"{path.name} imports {sorted(bad)}"
