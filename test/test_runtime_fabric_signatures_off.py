"""With the Runtime Fabric off, the keywords and return values it added to main's functions
change nothing.

Each test pins one Guard 3 row whose main test pins a signature the PR widened (a default
keyword, a return value): the off path takes main's value, or ignores the new one.
Every test turns the switch off itself, so a run that turns it on for the whole suite
still checks the off path here.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import kiro_crew

_SRC = Path(kiro_crew.__file__).resolve().parent


@pytest.fixture(autouse=True)
def _off(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")


def _keyword_callers(func_name: str, keyword: str) -> set[str]:
    """The source files with a call to ``*.func_name(..., keyword=...)`` or ``func_name(...)``."""
    found: set[str] = set()
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            callee = node.func
            name = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
            if name == func_name and any(kw.arg == keyword for kw in node.keywords):
                found.add(path.relative_to(_SRC).as_posix())
    return found


def test_only_worker_recovery_hands_the_queue_drain_a_before_dispatch() -> None:
    """E1: ``queue_drain._start_next_queued_turn(before_dispatch=)`` is passed only by the
    fabric's worker recovery, a module main does not have and that runs only on."""
    assert _keyword_callers("_start_next_queued_turn", "before_dispatch") == {
        "dashboard/worker_recovery.py"
    }


def test_a_worker_selection_scope_changes_neither_the_guard_nor_the_withheld_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E2-E4: ``scope`` / ``ref_scope`` reach the session start's guard and its withheld
    list; off both take main's inputs whatever scope arrives."""
    from kiro_crew import worker_mcp_selection
    from kiro_crew.acp import runtime_session_setup as setup

    def _never(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the worker selection is read only with the fabric on")

    monkeypatch.setattr(worker_mcp_selection, "narrowed_spec", _never)
    monkeypatch.setattr(worker_mcp_selection, "without_selection_withheld", _never)
    spec = {"mcpServers": {"a": {}, "b": {}}, "tools": ["@a", "@b"]}
    withheld = (("b", "reason"),)
    scope = (("a",), True)
    assert setup._narrowed_for_guard(spec, scope) is spec
    assert setup.withheld_for_scope(withheld, scope, "agent") is withheld


@pytest.mark.parametrize("backend", ["kas", "claude", None])
def test_a_cold_start_holds_one_permit(backend: object) -> None:
    """E5: ``_held_start_permit(backend=)``'s second permit is none off, for any backend."""
    from kiro_crew import cold_start_sizing

    sem = SimpleNamespace(held=lambda _priority: pytest.fail("no second permit off"))
    permit = cold_start_sizing.unshared_permit(sem, backend, object())
    assert isinstance(permit, contextlib.nullcontext)


def test_a_session_release_returns_nothing_and_releases_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E6: the allocation's ``release`` now returns a bool; off its one caller drops it and
    releases through main's path only."""
    from kiro_crew import claims_fabric
    from kiro_crew.session_parts import claims

    def _never(*_a: Any, **_k: Any) -> None:
        raise AssertionError("the fabric's release runs only with it on")

    monkeypatch.setattr(claims_fabric, "release", _never)
    calls: list[tuple[str, dict[str, bool]]] = []

    def _release(key: str, **kwargs: bool) -> bool:
        calls.append((key, kwargs))
        return True

    boundary = SimpleNamespace(release=_release)
    sessions = SimpleNamespace(parent_turns=None, _allocation_boundary=lambda: boundary)
    assert claims.release(sessions, "dashboard:c1", cleanup=True, wake_queue=True) is None  # type: ignore[arg-type,func-returns-value]
    assert calls == [("dashboard:c1", {"cleanup": True, "wake_queue": True})]


def test_the_workflow_pool_prepares_nothing_ahead() -> None:
    """E7: ``new_conversation(end_old_in_background=True)`` comes only from a pool that
    prepares workers ahead, and off a workflow run's pool is main's: nothing ahead, no
    spare."""
    from kiro_crew.workflows.agent_pool import build_pooled_agent_fn

    _fn, pool = build_pooled_agent_fn(SimpleNamespace(), run_id="r1")
    default = pool._default
    assert default._prepare_ahead is False
    assert default._spare == 0
    asyncio.run(pool.shutdown())


def _guarded_by_the_switch(tree: ast.AST, target: ast.AST) -> bool:
    """Whether *target* sits inside an ``if`` whose test calls ``runtime_fabric_on()``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and any(
            isinstance(n, ast.Call) and getattr(n.func, "id", "") == "runtime_fabric_on"
            for n in ast.walk(node.test)
        ):
            if any(child is target for stmt in node.body for child in ast.walk(stmt)):
                return True
    return False


def test_a_forward_names_its_sender_only_with_the_fabric_on() -> None:
    """E8: ``forward_from_stub(sent_by=)`` is passed only from ``sender``, and the daemon
    sets ``sender`` only under the switch, so off no forward carries one."""
    path = _SRC / "mcp_gateway" / "daemon" / "connection.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    readers = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "sender_of"
    ]
    assert readers, "the daemon no longer reads a sender: re-point this pin"
    assert all(_guarded_by_the_switch(tree, node) for node in readers)
    assert _keyword_callers("forward_from_stub", "sent_by") == set()  # only via **{...}
