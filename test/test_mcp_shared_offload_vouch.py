"""Offloaded calls running side by side keep their own directive vouch.

``session_directive`` keeps the vouch in one process slot, safe on main because one
call runs at a time. With the runtime fabric on a shared backend runs every call whole
on the step pool (``OnStepPool``), many at once, so one call's ``clear_vouch`` or
``vouch`` must not reach another's check. Each run below is ``mcp_core._call_tool_body``'s
order: clear the vouch, run the tool, check the result with ``refuse_if_markerless``.
"""

from __future__ import annotations

import threading
from typing import Any, Callable

import pytest

from kiro_crew import session_directive
from kiro_crew.mcp_shared_calls import DeferredTool, map_deferred
from kiro_crew.mcp_shared_calls_fabric import OnStepPool, RankedStepPool
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_TOOL = "nothing_to_do"


def _directive(reason: str) -> str:
    return session_directive.encode(_TOOL, {"reason": reason}, f"ok {reason}")


def _wait(event: threading.Event) -> None:
    assert event.wait(FALLBACK_TIMEOUT_SECS)


@pytest.fixture
def pool(monkeypatch):
    # A fresh process slot, so whatever an offloaded call installs goes at teardown.
    monkeypatch.setattr(session_directive, "_VOUCHED", [])
    steps = RankedStepPool(2, "t-vouch")
    yield steps
    steps.shutdown()


def _call(tool: Callable[[], "str | DeferredTool"]) -> OnStepPool:
    """One offloaded call in ``_call_tool_body``'s order."""

    def run() -> "str | DeferredTool":
        session_directive.clear_vouch()
        result = tool()
        if isinstance(result, DeferredTool):
            return map_deferred(
                result, lambda text: session_directive.refuse_if_markerless(_TOOL, text)
            )
        return session_directive.refuse_if_markerless(_TOOL, result)

    return OnStepPool(run)


def _step(pool: RankedStepPool, call: OnStepPool) -> Any:
    return pool.submit(call.step)


def test_another_calls_clear_does_not_refuse_this_calls_directive(pool) -> None:
    vouched, cleared = threading.Event(), threading.Event()
    text = _directive("a")

    def a() -> str:
        out = session_directive.vouch(text)
        vouched.set()
        _wait(cleared)
        return out

    def b() -> str:
        _wait(vouched)
        return "b done"

    call_b = _call(b)
    fut_a = _step(pool, _call(a))
    _wait(vouched)
    # B's call starts (and clears the vouch) while A's is still running.
    fut_b = _step(pool, call_b)
    assert session_directive.is_refusal(fut_b.result(FALLBACK_TIMEOUT_SECS))  # no marker
    cleared.set()
    result = fut_a.result(FALLBACK_TIMEOUT_SECS)
    assert result == text and not session_directive.is_refusal(result)


def test_another_calls_vouch_does_not_honour_this_calls_bytes(pool) -> None:
    a_cleared, b_vouched = threading.Event(), threading.Event()
    text = _directive("shared")

    def a() -> str:
        a_cleared.set()
        _wait(b_vouched)
        return text  # the same bytes, never vouched by this call

    def b() -> str:
        _wait(a_cleared)
        out = session_directive.vouch(text)
        b_vouched.set()
        return out

    fut_a = _step(pool, _call(a))
    _wait(a_cleared)
    fut_b = _step(pool, _call(b))
    assert fut_b.result(FALLBACK_TIMEOUT_SECS) == text
    result = fut_a.result(FALLBACK_TIMEOUT_SECS)
    assert not session_directive.has_marker(result)


class _Deferred(DeferredTool):
    """A tool that emits its directive on a later step."""

    def __init__(self, emit: Callable[[], str]) -> None:
        self._emit = emit

    def due_at(self) -> float:
        return 0.0

    def step(self) -> str | None:
        return self._emit()


def test_a_deferred_call_checks_its_own_vouch_on_its_later_step(pool) -> None:
    text_a, text_b = _directive("deferred-a"), _directive("b")
    b_vouched, b_go = threading.Event(), threading.Event()

    def emit_a() -> str:
        out = session_directive.vouch(text_a)
        b_go.set()
        _wait(b_vouched)
        return out

    def b() -> str:
        _wait(b_go)
        out = session_directive.vouch(text_b)
        b_vouched.set()
        return out

    call_a = _call(lambda: _Deferred(emit_a))
    assert _step(pool, call_a).result(FALLBACK_TIMEOUT_SECS) is None  # parked
    fut_a = _step(pool, call_a)
    _wait(b_go)
    # B's call clears and vouches its own while A's later step runs.
    fut_b = _step(pool, _call(b))
    assert fut_b.result(FALLBACK_TIMEOUT_SECS) == text_b
    assert fut_a.result(FALLBACK_TIMEOUT_SECS) == text_a

    # And A's later step is not honoured by B's vouch for the same bytes.
    a_go, b_done = threading.Event(), threading.Event()

    def echo() -> str:
        a_go.set()
        _wait(b_done)
        return text_b

    def b2() -> str:
        _wait(a_go)
        out = session_directive.vouch(text_b)
        b_done.set()
        return out

    call_echo = _call(lambda: _Deferred(echo))
    assert _step(pool, call_echo).result(FALLBACK_TIMEOUT_SECS) is None
    fut_echo = _step(pool, call_echo)
    _wait(a_go)
    assert _step(pool, _call(b2)).result(FALLBACK_TIMEOUT_SECS) == text_b
    assert not session_directive.has_marker(fut_echo.result(FALLBACK_TIMEOUT_SECS))
