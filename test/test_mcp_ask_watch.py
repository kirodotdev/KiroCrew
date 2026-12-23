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
from dataclasses import dataclass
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
        #: What happened, in order: ``("poll", ask)`` when a request names a card,
        #: ``("ran_out", (names, at))`` when a request that began at log index *at*
        #: held a whole slice and nothing it names ended, and ``("read", ask)`` when a
        #: card's own read returns its answer.
        self.log: list[tuple[str, Any]] = []
        #: How far ahead each pending call put its next poll, in real seconds.
        self.ahead: list[float] = []
        self._any = threading.Condition()

    def answer(self, ask_id: str) -> int:
        """Answer the card; the log index from which every request sees the answer."""
        with self._any:
            mark = len(self.log)
            self.answered[ask_id].set()
            self._any.notify_all()
        return mark

    def _named(self, ask_ids: list[str]) -> int:
        """A request names *ask_ids*; the log index it began at."""
        with self._any:  # so a poll noted after an answer was made after it
            at = len(self.log)
            for a in ask_ids:
                self.polls[a].append(time.monotonic())
                self.log.append(("poll", a))
        return at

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
            at = self._named(names)
            deadline = time.monotonic() + SLICE
            with self._any:
                while not any(self.answered[a].is_set() for a in names):
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    self._any.wait(left)
            ready = [a for a in names if self.answered[a].is_set()]
            if not ready:
                self.log.append(("ran_out", (frozenset(names), at)))
            return {"ready": ready, "missing": []}
        ask_id = path.split("/")[3]
        at = self._named([ask_id])
        done = self.answered[ask_id]
        if not body.get("peek"):
            done.wait(SLICE)
        if done.is_set():
            self.log.append(("read", ask_id))
            return {"status": "answered", "questions": [{"question": "q"}], "answers": {"q": "a"}}
        if not body.get("peek"):
            self.log.append(("ran_out", (frozenset([ask_id]), at)))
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
        def next_poll_at(self):
            due = super().next_poll_at()
            # The value the call hands its wait, never how long the wait took.
            gateway.ahead.append(due - mcp_core.time.monotonic())
            return due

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


@dataclass(frozen=True)
class Reading:
    """What one run of :func:`measure` counted. No field is a wall-clock span: a slow
    runner makes every slice cost more seconds but adds no slice and no poll."""

    #: Requests that named the answered card from its answer to its read.
    answer_polls: int
    #: Whole slices that ran out one after another from the answer to its read.
    answer_slices: int
    #: Most whole slices that ran out one after another, in the steady state, while
    #: one card went unpolled.
    gap_slices: int
    #: Furthest ahead (real seconds) a pending call put its next poll.
    ahead: float


def measure(monkeypatch, parked: int, *, failing_watches: float = 0, held: int = 0) -> Reading:
    """Park *parked* cards, answer one once every card was polled a few times, and
    count. Shared with ``test_ask_queue_budget_is_inside_the_outcome_retention_grace``."""
    gateway = _Gateway(parked, failing_watches=failing_watches)
    holds = [_HeldRead(2.0 / SCALE) for _ in range(held)]
    harness = _park(monkeypatch, gateway, parked, holds)
    ask = f"ask-{parked // 2}"
    try:
        assert harness.wait_for(
            lambda: all(len(p) >= 3 for p in gateway.polls.values()), timeout=FALLBACK_TIMEOUT_SECS
        ), "some parked card was never polled"
        # The steady state: from here every card is polled three more times.
        steady = len(gateway.log)
        seen = {a: len(p) for a, p in gateway.polls.items()}
        assert harness.wait_for(
            lambda: all(len(p) >= seen[a] + 3 for a, p in gateway.polls.items()),
            timeout=FALLBACK_TIMEOUT_SECS,
        ), "some parked card stopped being polled"
        mark = gateway.answer(ask)
        assert harness.wait_for(
            lambda: any(r[0] == parked // 2 for r in harness.responses),
            timeout=FALLBACK_TIMEOUT_SECS,
        )
        log = list(gateway.log)
    finally:
        for done in gateway.answered.values():
            done.set()
        for hold in holds:
            hold.stop.set()
        harness.close()
    # Up to the answer's read: past it that card's call has ended and is not polled.
    read = log.index(("read", ask), mark)
    return Reading(
        answer_polls=sum(1 for e in log[mark:read] if e == ("poll", ask)),
        answer_slices=_unpolled_slices(log, mark, read, ask, polls_reset=False),
        gap_slices=max(_unpolled_slices(log, steady, read, a) for a in gateway.answered),
        ahead=max(gateway.ahead, default=0.0),
    )


def _unpolled_slices(
    log: list[tuple[str, Any]], lo: int, hi: int, ask: str, *, polls_reset: bool = True
) -> int:
    """The longest run of whole slices in ``log[lo:hi]`` that ran out one after
    another without naming *ask*, each begun after its last poll (and after *lo*) and
    after the run's previous slice ended: a lower bound on slices it went unpolled,
    which parallel requests cannot inflate and a slow runner cannot add to."""
    most = run = 0
    since = ended = lo
    for i in range(lo, hi):
        kind, what = log[i]
        if kind == "poll" and what == ask and polls_reset:
            since, ended, run = i, i, 0
        elif kind == "ran_out" and ask not in what[0] and what[1] >= max(since, ended):
            run, ended = run + 1, i
            most = max(most, run)
    return most


# 500 is the dashboard's bound on live asks (``_AGENT_ASK_RETENTION_LIMIT``).
@pytest.mark.parametrize("parked", [64, 500])
@pytest.mark.parametrize(
    "failing_watches, held",
    [(0, 0), (1, 0), (float("inf"), 0), (0, 4)],
    ids=["watching", "one-failed-watch", "no-watch-route", "beside-4-held-reads"],
)
def test_an_answer_reaches_its_call_within_ten_seconds(monkeypatch, parked, failing_watches, held):
    """The ruled bar is each answer within 10 s: two 5 s slices. Counted, not timed:
    the first request that names the card after the answer sees it (a watch, then
    the card's own read), at most one whole slice runs out before that read, and a
    pending call never puts its next poll more than one slice ahead."""
    r = measure(monkeypatch, parked, failing_watches=failing_watches, held=held)
    assert r.answer_polls <= 2, r
    assert r.answer_slices <= 1, r
    assert r.ahead <= SLICE * (1 + 1e-9), r  # the sum now + slice may round up
    # Every parked card is polled every slice (``mcp_ask_watch``); one slice of slack.
    assert r.gap_slices <= 2, r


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
