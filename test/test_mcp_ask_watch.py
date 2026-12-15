"""Parked agent asks on one shared backend are watched in one long-poll, so a
person's answer reaches its call within about one slice at any depth.

A step that held a step-pool thread for a whole slice per card would put
``ceil(parked / 8)`` slices between two polls of one card: 626 s at 1000 parked,
which is how long an answer waits, and past the dashboard's 120 s grace a live
call's card is withdrawn. These run real ``_AskStep`` calls on the real stdio loop
against an in-process gateway whose slice is scaled down.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from test_mcp_shared_deferred_tools import _LoopHarness, _tools_call_named

from kiro_crew import mcp_ask_watch, mcp_core
from kiro_crew.mcp_shared import DeferredTool
from kiro_crew.mcp_tools import _ask_watch_fabric as ask_watch
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: The watch is the runtime fabric's: off, a parked call waits on its own route, as on
#: main (``test_runtime_fabric_ask_watch_off``). ``no-watch-route`` below is a tool
#: process that reads on under a gateway that is off, whose watch answers 404.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

#: The gateway's slice here; the real one is ``ASK_WAIT_SLICE_SECS`` (5 s).
SLICE = float(__import__("os").environ.get("ASK_WATCH_SLICE", "0.5"))
SCALE = 5.0 / SLICE


class _Gateway:
    """``/wait``, ``/watch`` and the keepalive, as the dashboard answers them."""

    def __init__(self, n: int, *, failing_watches: float = 0) -> None:
        self.answered = {f"ask-{i}": threading.Event() for i in range(n)}
        self.polls: dict[str, list[float]] = {a: [] for a in self.answered}
        self.keepalives: dict[str, int] = {}
        #: Watch requests answered with an error before the route works (inf: never).
        self.failing_watches = failing_watches
        self.watch_sizes: list[int] = []
        self._any = threading.Condition()

    def answer(self, ask_id: str) -> None:
        with self._any:
            self.answered[ask_id].set()
            self._any.notify_all()

    def post(self, path: str, body: Any = None, *, timeout: float = 0, session_key: Any = None):
        body = body or {}
        if path == "/api/session-keepalive":
            self.keepalives[session_key] = self.keepalives.get(session_key, 0) + 1
            return {}
        if path == "/api/agent-ask/watch":
            if self.failing_watches > 0:
                self.failing_watches -= 1
                return {"error": "not found"}
            names = [t["ask_id"] for t in body["asks"] if t["token"] == f"tok:{t['session_key']}"]
            self.watch_sizes.append(len(names))
            for a in names:
                self.polls[a].append(time.monotonic())
            deadline = time.monotonic() + SLICE
            with self._any:
                while not any(self.answered[a].is_set() for a in names):
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self._any.wait(left)
            return {"ready": [a for a in names if self.answered[a].is_set()], "missing": []}
        ask_id = path.split("/")[3]
        self.polls[ask_id].append(time.monotonic())
        done = self.answered[ask_id]
        if not body.get("peek"):
            done.wait(SLICE)
        if done.is_set():
            return {"status": "answered", "questions": [{"question": "q"}], "answers": {"q": "a"}}
        return {"status": "pending"}


class _HeldRead(DeferredTool):
    """Another parked kind that holds a pool thread for a while each step, like a
    spawn's held read (up to 2 s) or a resume probe."""

    def __init__(self, hold: float) -> None:
        self.hold = hold
        self.stop = threading.Event()

    def due_at(self) -> float:
        return 0.0

    def step(self) -> str | None:
        return "done" if self.stop.wait(self.hold) else None


def _park(monkeypatch, gateway: _Gateway, n: int, held: list[_HeldRead] = ()):
    """*n* asks parked on one loop, each its own session, beside the *held* calls;
    returns the harness."""
    monkeypatch.setattr(mcp_core, "_post", gateway.post)
    monkeypatch.setattr(
        ask_watch, "KEEPALIVE_SECS", 60.0 / SCALE
    )  # flake-ok: time-scaled by SCALE; the test converts every reading back
    monkeypatch.setattr(
        ask_watch, "ASK_WAIT_SLICE_SECS", SLICE
    )  # flake-ok: the time-scaled slice; every reading is converted back by SCALE
    monkeypatch.setattr(
        mcp_ask_watch, "WATCH_OFF_SECS", 30.0 / SCALE
    )  # flake-ok: time-scaled by SCALE; the test converts every reading back
    sessions = iter(range(n))
    extra = iter(held)
    local = threading.local()

    def _token():
        return {"X-Session-Token": f"tok:{local.sk}"} if getattr(local, "sk", "") else {}

    monkeypatch.setattr(mcp_core, "_session_token_header", _token)

    class _Step(ask_watch.ask_step_class()):
        def watch_ticket(self):
            local.sk = self.sk
            try:
                return super().watch_ticket()
            finally:
                local.sk = ""

    def call_tool(name, args):
        if name == "held":
            return next(extra)
        i = next(sessions)
        return _Step(f"chat-{i}", f"ask-{i}", confirmed=True)

    harness = _LoopHarness(monkeypatch, call_tool)
    for i in range(len(held)):
        harness.send(_tools_call_named(f"held-{i}", "held"))
    for i in range(n):
        harness.send(_tools_call_named(i, "ask_question"))
    return harness


def measure(monkeypatch, parked: int, *, failing_watches: float = 0, held: int = 0):
    """``(answer_s, max_gap_s)`` in real seconds: a card answered once every card has
    been polled a few times, and the longest any card went unpolled, counted to the
    end. Shared with ``test_ask_queue_budget_is_inside_the_outcome_retention_grace``."""
    gateway = _Gateway(parked, failing_watches=failing_watches)
    holds = [_HeldRead(2.0 / SCALE) for _ in range(held)]
    harness = _park(monkeypatch, gateway, parked, holds)
    try:
        assert harness.wait_for(
            lambda: all(len(p) >= 3 for p in gateway.polls.values()), timeout=FALLBACK_TIMEOUT_SECS
        ), "some parked card was never polled"
        took = _answer_seconds(harness, gateway, parked // 2)
        end = time.monotonic()
        gaps = [
            b - a for p in gateway.polls.values() for a, b in zip([*p, end][:-1], [*p, end][1:])
        ]
    finally:
        for done in gateway.answered.values():
            done.set()
        for hold in holds:
            hold.stop.set()
        harness.close()
    return took, max(gaps) * SCALE


def _answer_seconds(harness, gateway: _Gateway, ask: int) -> float:
    start = time.monotonic()
    gateway.answer(f"ask-{ask}")
    assert harness.wait_for(
        lambda: any(r[0] == ask for r in harness.responses), timeout=FALLBACK_TIMEOUT_SECS
    )
    return (time.monotonic() - start) * SCALE


# 500 is the dashboard's bound on live asks (``_AGENT_ASK_RETENTION_LIMIT``).
@pytest.mark.parametrize("parked", [64, 500])
@pytest.mark.parametrize(
    "failing_watches, held",
    [(0, 0), (1, 0), (float("inf"), 0), (0, 4)],
    ids=["watching", "one-failed-watch", "no-watch-route", "beside-4-held-reads"],
)
def test_an_answer_reaches_its_call_within_ten_seconds(monkeypatch, parked, failing_watches, held):
    took, gap = measure(monkeypatch, parked, failing_watches=failing_watches, held=held)
    assert (
        took <= 10.0
    ), took  # flake-ok: the ruled bar (each answer within 10 s) this guard measures
    # A live card is polled well inside the dashboard's 120 s grace, so it is kept.
    assert gap < 60.0, gap  # flake-ok: half the 120 s grace, the bar this guard measures


def test_each_watched_call_still_pings_its_keepalive(monkeypatch):
    gateway = _Gateway(50)
    harness = _park(monkeypatch, gateway, 50)
    try:
        assert harness.wait_for(
            lambda: all(gateway.keepalives.get(f"chat-{i}", 0) >= 2 for i in range(50)),
            timeout=FALLBACK_TIMEOUT_SECS,
        ), gateway.keepalives
    finally:
        for done in gateway.answered.values():
            done.set()
        harness.close()


def test_a_failed_watch_is_logged_once_per_off_period_without_a_token(monkeypatch, caplog):
    import logging

    caplog.set_level(logging.WARNING, logger="kiro_crew.mcp_ask_watch")
    gateway = _Gateway(8, failing_watches=float("inf"))
    harness = _park(monkeypatch, gateway, 8)
    try:
        assert harness.wait_for(lambda: all(len(p) >= 3 for p in gateway.polls.values()))
    finally:
        for done in gateway.answered.values():
            done.set()
        harness.close()
    lines = [r.getMessage() for r in caplog.records if r.name == "kiro_crew.mcp_ask_watch"]
    assert lines and all("ask watch failed" in line for line in lines)
    assert not any("tok:" in line for line in lines)
