"""A session tool waits for a slow route as long as its MCP call allows.

The create and send routes have no bound of their own: on a busy host they take 60
to 200 s. kiro-cli gives a whole MCP call 120 s, and the gateway answers a resend of a
running request with the first post's reply (``session_control_replay``), so every post
of one call waits on the same work. Pinned here:

* a create or a send whose route finishes inside the call's budget is reported as
  done, under one request id, not as a lost reply;
* a route slower than the budget is still reported as a lost reply, and the tool
  stops waiting before the MCP call ends;
* ``work_dispatch``'s create and seed share one call budget.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew import mcp_session_once
from kiro_crew.mcp_dashboard import TABLE
from kiro_crew.mcp_tools.dashboard_client import DashboardRequest, InMemoryDashboardClient
from kiro_crew.mcp_tools.table import Caller, ToolContext
from kiro_crew.testing.clock import ManualClock

_LOST = {"error": "timed out", "transport_error": True}
_SEND = "POST /api/session-control/send"
_CREATE = "POST /api/session-control/create"
_CALLER = "dashboard:chat-1-100"

#: ``gateway._post``'s own wait when a post names none.
_DEFAULT_POST_WAIT = 30.0


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    clock = ManualClock()
    clock.install(monkeypatch, mcp_session_once)
    return clock


class _SlowRoute:
    """A route that needs *seconds* from its first post, as the gateway's replay serves it.

    A post whose wait ends before the work is done comes back lost, after its wait has
    passed on *clock*; one whose wait covers the rest gets the first post's reply.
    """

    def __init__(self, clock: ManualClock, seconds: float, reply: dict[str, Any]) -> None:
        self.clock, self.seconds, self.reply = clock, seconds, reply
        self.started: float | None = None
        self.ids: set[str] = set()

    def __call__(self, req: DashboardRequest) -> dict[str, Any]:
        now = self.clock.monotonic()
        if self.started is None:
            self.started = now
        self.ids.add(req.body["request_id"])
        wait = _DEFAULT_POST_WAIT if req.timeout is None else req.timeout
        done_at = self.started + self.seconds
        if now + wait < done_at:
            self.clock.advance(wait)
            return _LOST
        self.clock.advance(done_at - now)
        first = req.body["request_attempt"] == 0
        return {
            **self.reply,
            "request_id": req.body["request_id"],
            "replay": "first" if first else "replayed",
            **({} if first else {"replay_attempt": 0}),
        }


def _call(tool: str, args: dict[str, Any], routes: dict[str, Any]) -> str:
    dash = InMemoryDashboardClient({"GET /api/chat/slots": [], **routes})
    return TABLE.call(tool, args, ToolContext(dash, Caller.strict(_CALLER)))


def test_a_create_slower_than_three_default_posts_is_reported_opened(clock) -> None:
    route = _SlowRoute(clock, 100.0, {"ok": True, "target": "chat-9", "title": "worker"})
    out = _call("session_create", {"title": "worker"}, {_CREATE: route})
    assert "Opened `chat-9`" in out, out
    assert len(route.ids) == 1


def test_a_send_slower_than_three_default_posts_is_reported_delivered(clock) -> None:
    delivered = {"ok": True, "target": "chat-2", "started": True, "steered": False}
    route = _SlowRoute(clock, 100.0, delivered)
    out = _call("session_send", {"target": "chat-2", "message": "go"}, {_SEND: route})
    assert "Delivered to `chat-2`" in out, out
    assert len(route.ids) == 1


def test_a_create_slower_than_the_call_stops_waiting_before_the_call_ends(clock) -> None:
    route = _SlowRoute(clock, 150.0, {"ok": True, "target": "chat-9", "title": "worker"})
    began = clock.monotonic()
    out = _call("session_create", {"title": "worker"}, {_CREATE: route})
    assert "may still have been opened" in out and "after 1 try" in out, out
    assert clock.monotonic() - began <= mcp_session_once.CALL_BUDGET_SECS
    assert mcp_session_once.CALL_BUDGET_SECS < 120.0  # kiro-cli's whole MCP call


_ITEM = "it_0000abcd"
_WORKER = "chat-9-900"
_RECORD = "POST /api/work-ledger/record"


def _ledger(req: DashboardRequest) -> dict[str, Any]:
    return {"action": req.body["action"], "item": {"item_id": _ITEM}}


def test_work_dispatch_gives_its_seed_only_what_the_slow_create_left(clock) -> None:
    create = _SlowRoute(clock, 80.0, {"target": _WORKER, "title": "Fix it"})
    seed = _SlowRoute(clock, 60.0, {"target": _WORKER, "started": True})
    began = clock.monotonic()
    out = _call(
        "work_dispatch",
        {
            "title": "Fix it",
            "acceptance": {"kind": "pr_checks", "pr": "TBD", "repo": "o/r"},
            "agent": "kirocrew-worker",
            "agent_kind": "template",
            "seed": "Call work_brief first.",
        },
        {_RECORD: _ledger, _CREATE: create, _SEND: seed},
    )
    assert clock.monotonic() - began <= mcp_session_once.CALL_BUDGET_SECS
    # The create landed; the seed's reply did not come inside the call, so it is
    # reported as unknown, not left for kiro-cli to cut off with no reply at all.
    assert f"worker_session_key={_WORKER}" in out, out
    assert "seed" in out and "outcome_unknown" in out, out
    assert len(create.ids) == 1 and len(seed.ids) == 1


@pytest.fixture
def spent(clock, monkeypatch: pytest.MonkeyPatch) -> None:
    """A call with under 5 s of its budget left when its tool starts, as one that
    waited in the dispatcher's queue (``test_mcp_shared_stdio_loop`` drives the queue)."""
    monkeypatch.setattr(  # flake-ok: a manual-clock budget below MIN_POST_SECS, no real wait
        mcp_session_once, "CALL_BUDGET_SECS", 4.0, raising=False
    )


@pytest.mark.parametrize(
    ("tool", "args", "says"),
    [
        ("session_create", {"title": "w", "folder": "A/B"}, "could not create a session"),
        ("session_fork", {"source": "chat-2", "folder": "A/B"}, "could not fork the session"),
        (
            "work_dispatch",
            {
                "title": "Fix it",
                "acceptance": {"kind": "pr_checks", "pr": "TBD", "repo": "o/r"},
                "agent": "kirocrew-worker",
                "agent_kind": "template",
                "seed": "Call work_brief first.",
            },
            "call_budget_spent",
        ),
    ],
)
def test_a_call_with_no_time_left_writes_nothing(spent, tool, args, says) -> None:
    dash = InMemoryDashboardClient({"GET /api/chat/slots": [], "GET /api/chat/folders": []})
    out = TABLE.call(tool, args, ToolContext(dash, Caller.strict(_CALLER)))
    assert says in out and "no time left" in out, out
    assert [r.route for r in dash.requests if r.method != "GET"] == []


def test_work_dispatch_sends_no_seed_the_call_has_no_time_left_for(clock) -> None:
    create = _SlowRoute(clock, 107.0, {"target": _WORKER, "title": "Fix it"})
    seed = _SlowRoute(clock, 1.0, {"target": _WORKER, "started": True})
    waits: list[float | None] = []

    def _record(req: DashboardRequest) -> dict[str, Any]:
        waits.append(req.timeout)
        return _ledger(req)

    out = _call(
        "work_dispatch",
        {
            "title": "Fix it",
            "acceptance": {"kind": "pr_checks", "pr": "TBD", "repo": "o/r"},
            "agent": "kirocrew-worker",
            "agent_kind": "template",
            "seed": "Call work_brief first.",
        },
        {_RECORD: _record, _CREATE: create, _SEND: seed},
    )
    # The bind waits only for the 3 s the create left; the seed is not sent at all.
    assert waits[0] == 30.0 and waits[1] == pytest.approx(3.0), waits
    assert not seed.ids
    assert "call_budget_spent" in out and "Seed it with session_send" in out, out
