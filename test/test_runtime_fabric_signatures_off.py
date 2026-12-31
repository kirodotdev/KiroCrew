"""With the Runtime Fabric off, the keywords and return values it added to main's functions
change nothing.

Each test pins one Guard 3 row whose main test pins a signature the PR widened (a default
keyword, a return value) or a field main's runtime does not have: the off path takes
main's value, ignores the new one, or does not read the field.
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


def _trees_naming(name: str) -> list[tuple[Path, ast.AST]]:
    """Each package source whose text names *name*, parsed; the rest are not parsed."""
    found = []
    for path in sorted(_SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if name in text:
            found.append((path, ast.parse(text)))
    return found


def _keyword_callers(func_name: str, keyword: str) -> set[str]:
    """The source files with a call to ``*.func_name(..., keyword=...)`` or ``func_name(...)``."""
    found: set[str] = set()
    for path, tree in _trees_naming(func_name):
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


def _is_switch_read(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and getattr(node.func, "id", "") == "runtime_fabric_on"


def _guarded_by_the_switch(tree: ast.AST, target: ast.AST) -> bool:
    """Whether *target* runs only with the switch on: inside an ``if`` whose test calls
    ``runtime_fabric_on()``, or in the ``else`` of ``if not runtime_fabric_on():``."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        negated = isinstance(node.test, ast.UnaryOp) and isinstance(node.test.op, ast.Not)
        if negated and _is_switch_read(node.test.operand):
            branch = node.orelse
        elif any(_is_switch_read(n) for n in ast.walk(node.test)):
            branch = node.body
        else:
            continue
        if any(child is target for stmt in branch for child in ast.walk(stmt)):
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


def _guard_calls() -> list[tuple[str, ast.Call, ast.AST]]:
    """Each call to ``*._guard_unresolved_mcp_refs(...)`` in the package, with its file."""
    found = []
    for path, tree in _trees_naming("_guard_unresolved_mcp_refs"):
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and getattr(node.func, "attr", "") == "_guard_unresolved_mcp_refs"
            ):
                found.append((path.relative_to(_SRC).as_posix(), node, tree))
    return found


def _empty_off(tree: ast.AST, name: str) -> bool:
    """Whether every assignment of *name* is ``(...) if runtime_fabric_on() else ()``."""
    values = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets)
    ]
    return bool(values) and all(
        isinstance(value, ast.IfExp)
        and _is_switch_read(value.test)
        and isinstance(value.orelse, ast.Tuple)
        and not value.orelse.elts
        for value in values
    )


def test_a_session_start_hands_the_guard_mains_arguments() -> None:
    """E4: the runtime guard's ``ref_scope`` goes out only as one unpacked tuple that is
    empty with the switch off, so off each session start calls it with main's five
    arguments, which a test double written for main's signature accepts."""
    calls = _guard_calls()
    assert calls, "no call to the guard: re-point this pin"
    scoped = set()
    for rel, node, tree in calls:
        extra = [arg for arg in node.args if isinstance(arg, ast.Starred)]
        assert len(node.args) - len(extra) <= 5 and not node.keywords, rel
        for arg in extra:
            assert _empty_off(tree, getattr(arg.value, "id", "")), rel
            scoped.add(rel)
    assert scoped == {"acp/runtime_session_create.py", "acp/runtime_session_load.py"}


def test_a_leaving_session_reads_no_workflow_step_map() -> None:
    """``unregister_session`` prunes the workflow-step map only with the switch on, which
    alone fills it: off it runs on a runtime with main's fields and none of the fabric's."""
    import os

    from kiro_crew.acp import runtime_session_registry

    runtime = SimpleNamespace(
        pid=os.getpid(),
        _session_queues={"sess-1": object()},
        _session_cwds={},
        _mcp_reports=dict,
        _switched_model_record=dict,
        _session_activity_at={},
        _mcp_sign_in_ended_hooks={},
        _mcp_consent_hooks={},
        _mcp_sign_in_offers={},
        _routed_requests={},
        _turn_active_sessions={"sess-1"},
        _announced_children={"child": "sess-1"},
        _announced_overflow=0,
        _subagent_owner=None,
    )
    runtime_session_registry.unregister_session(runtime, "sess-1")  # type: ignore[arg-type]
    assert runtime._session_queues == {} and runtime._announced_children == {}
    assert not hasattr(runtime, "_workflow_step_nodes")
