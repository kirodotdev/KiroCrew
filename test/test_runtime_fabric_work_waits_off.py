"""With the Runtime Fabric off, ``kirocrew-work`` waits on its ledger routes as main does.

Main's ``mcp_work`` gives the ledger read and ``work_brief`` ``_LEDGER_READ_TIMEOUT_S``
(30 s), the rebuild ``_post``'s default (30 s), and each write
``mcp_work_once.call_deadline()`` (``CALL_BUDGET_S``, 65 s) at ``POST_TIMEOUT_S``
(30 s) a post. Off, the server's calls run in turn on its one tool thread, as on main
(``test_runtime_fabric_mcp_loop_off``). On, they run on the step pool: a route still
waits main's 30 s, and a write ends inside ``mcp_work_eval.ROUTE_TIMEOUT_SECS`` (55 s),
under the loop's stuck-step bound (``test_mcp_work_write_deadline``).
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew import mcp_work, mcp_work_eval, mcp_work_once
from kiro_crew.testing.clock import ManualClock

#: Main's values, read from main's ``mcp_work.py``, ``mcp_work_once.py`` and
#: ``mcp_core_parts/gateway.py``; on, this line's.
_ROUTE_WAIT = {False: 30.0, True: 30.0}
_WRITE_BUDGET = {False: 65.0, True: 55.0}
_POST_WAIT = 30.0


@pytest.fixture(params=[False, True], ids=["off", "on"])
def fabric(request) -> bool:
    if request.param:
        request.getfixturevalue("runtime_fabric_on")
    else:
        request.getfixturevalue("monkeypatch").setenv("KIROCREW_RUNTIME_FABRIC", "0")
    return request.param


def _routes(monkeypatch) -> list[float]:
    timeouts: list[float] = []

    def fake(path: str, body: Any = None, **kw: Any) -> dict:
        timeouts.append(kw.get("timeout", 30 if body is not None else 10))
        return {"brief": {}, "items": [], "conductor": {}, "status": "progress"}

    monkeypatch.setattr(mcp_work, "_get", fake)
    monkeypatch.setattr(mcp_work, "_post", fake)
    monkeypatch.setattr(mcp_work, "_strict_caller", lambda: ("dashboard:chat-5-worker", ""))
    return timeouts


@pytest.mark.parametrize("tool", ["work_brief", "work_ledger_read", "work_ledger_rebuild"])
def test_a_ledger_route_waits_as_main_off(fabric, monkeypatch, tool):
    timeouts = _routes(monkeypatch)

    mcp_work._call_tool_inner(tool, {})

    assert timeouts and set(timeouts) == {_ROUTE_WAIT[fabric]}, timeouts


@pytest.mark.parametrize(
    "tool, args",
    [
        ("work_report", {"status": "progress", "summary": "s"}),
        ("work_ledger_record", {"kind": "note", "text": "t"}),
        ("work_ledger_record", {"action": "close", "item_id": "it_1", "verdict": "pass"}),
        ("work_ask_record", {"item_id": "it_1", "question": "q"}),
    ],
    ids=["report", "record", "close-with-verdict", "ask"],
)
def test_a_write_gets_mains_deadline_off(fabric, monkeypatch, tool, args):
    _routes(monkeypatch)
    clock = ManualClock()
    clock.install(monkeypatch, mcp_work_once)
    clock.install(monkeypatch, mcp_work_eval)
    budgets: list[float] = []
    real = mcp_work_once.post_once

    def recording(post: Any, body: dict[str, Any], deadline: float) -> Any:
        budgets.append(deadline - clock.monotonic())
        return real(post, body, deadline)

    monkeypatch.setattr(mcp_work_once, "post_once", recording)

    mcp_work._call_tool_inner(tool, args)

    assert budgets and set(budgets) == {_WRITE_BUDGET[fabric]}, budgets


def test_each_post_of_a_lost_write_waits_as_main(fabric, monkeypatch):
    """Every reply lost: each post waits 30 s, and the write ends at its deadline."""
    clock = ManualClock()
    clock.install(monkeypatch, mcp_work_once)
    clock.install(monkeypatch, mcp_work_eval)
    start = clock.monotonic()
    waits: list[float] = []

    def lost(_body: dict[str, Any], wait: float) -> dict[str, Any]:
        waits.append(wait)
        clock.advance(wait)
        return {"error": "timed out", "transport_error": True}

    mcp_work_once.post_once(lost, {"x": 1}, mcp_work._write_deadline())

    assert waits[0] == _POST_WAIT and max(waits) <= _POST_WAIT, waits
    took = clock.monotonic() - start
    budget = _WRITE_BUDGET[fabric]
    assert budget - mcp_work_once.MIN_RESEND_S <= took <= budget + mcp_work_once.PAUSE_S, waits


@pytest.mark.parametrize("args", [{}, {"items": []}], ids=["from-ledger", "document"])
def test_a_check_tools_ledger_read_waits_as_main(fabric, monkeypatch, args):
    """``accept_eval``'s own ledger read waits main's 30 s, on (``read_for_eval``) and off."""
    timeouts = _routes(monkeypatch)

    mcp_work._call_tool_inner("accept_eval", args)

    assert timeouts and set(timeouts) == {_ROUTE_WAIT[fabric]}, timeouts


@pytest.mark.usefixtures("runtime_fabric_on")
def test_a_settles_read_of_one_items_events_waits_as_main(monkeypatch):
    """Settle's read of a ruled-fail item's own events is a read too: main's 30 s."""
    timeouts = _routes(monkeypatch)
    call = mcp_work_eval.ledger_eval({"settle": True}, {"items": []}, "chat-c")

    assert call._reported_since_fail("it_00000000") is False

    assert timeouts == [_ROUTE_WAIT[True]], timeouts
