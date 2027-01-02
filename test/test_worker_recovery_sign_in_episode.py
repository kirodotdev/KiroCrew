"""A sign-out is one episode: one bell, one canary at a time, and it ends with its last worker.

The episode's state on the recovery (``signed_out``, ``noticed_sign_out``, ``canary``)
must be gone once the last worker leaves the wait, by whichever way it leaves: its
canary came back fine, a Stop, or the chat closed. Otherwise the next sign-out rings
no bell and its first poll sends every parked worker at once.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Callable

import pytest
from test_worker_recovery import _patch_ring, _Slot
from test_worker_recovery_reports import _Clock, _fake_clock

from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.testing.wait import finished

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _harness(
    monkeypatch, names: list[str], engine: Callable[[Any, _Clock, str], None]
) -> tuple[Any, _Clock, list[str], list[str]]:
    """A recovery over *names* (each a slot), the bell recorded, *engine* as each resume."""
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    rec = wr._Recovery(SimpleNamespace(_slots={n: _Slot(n) for n in names}))
    clock = _fake_clock(monkeypatch, rec)
    rec._ensure_running = lambda: None  # type: ignore[method-assign]
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    sent: list[str] = []

    async def resume(name: str, reason: str, detail: str, *_p: Any) -> None:
        sent.append(name)
        engine(rec, clock, name)

    monkeypatch.setattr(rec, "_resume", resume)
    return rec, clock, rung, sent


def _sign_out(rec: Any, name: str) -> None:
    turn = SimpleNamespace(slot=rec.state._slots[name], state=rec.state, session_key=name)
    rec.park_signed_out(turn, "chat_stopped_signed_out")


def _run(rec: Any) -> None:
    asyncio.run(finished(rec._run(), "rec._run()"))


def _fine(rec: Any, clock: _Clock, name: str) -> None:
    return None  # the engine answered: the sign-in is back


@pytest.mark.parametrize("n", [1, 2])
def test_a_sign_out_after_a_recovered_one_rings_one_bell(monkeypatch, n: int) -> None:
    """Outcome 1: with one worker and with several, the next sign-out rings again."""
    names = [f"w{i}" for i in range(n)]
    rec, _clock, rung, _sent = _harness(monkeypatch, names, _fine)
    for name in names:
        _sign_out(rec, name)
    _run(rec)
    assert (rec.canary, rec.noticed_sign_out, rec.signed_out) == ("", False, set())
    for name in names:
        _sign_out(rec, name)
    assert rung == ["chat_stopped_signed_out"] * 2


def test_a_worker_still_signed_out_rings_no_bell_at_each_poll(monkeypatch) -> None:
    """Outcome 2: a sole canary that comes back signed out three times: one bell."""
    tries = {"n": 0}

    def engine(rec: Any, clock: _Clock, name: str) -> None:
        tries["n"] += 1
        if tries["n"] < 4:
            _sign_out(rec, name)  # the engine said signed out again: parked again

    rec, _clock, rung, sent = _harness(monkeypatch, ["w"], engine)
    _sign_out(rec, "w")
    _run(rec)
    assert sent == ["w"] * 4 and rung == ["chat_stopped_signed_out"]
    assert (rec.canary, rec.noticed_sign_out, rec.signed_out) == ("", False, set())


def test_a_slow_canary_that_comes_back_signed_out_rings_no_second_bell(monkeypatch) -> None:
    """Outcome 2 on a busy queue: the canary's turn spans a poll before it is refused. The
    poll waits for its answer; it does not read the silence as the sign-in being back."""

    beside: list[bool] = []

    def engine(rec: Any, clock: _Clock, name: str) -> None:
        if len(sent) == 1:
            rec.state._slots[name].running = True  # still running at the next poll
        elif name == "x":
            beside.append(rec.state._slots["w"].running)

    rec, clock, rung, sent = _harness(monkeypatch, ["w", "x"], engine)
    _sign_out(rec, "w")
    _sign_out(rec, "x")
    wait_for = wr.asyncio.wait_for

    async def waited(aw: Any, timeout: float) -> None:
        try:
            await wait_for(aw, timeout)
        finally:
            slot = rec.state._slots["w"]
            if slot.running and clock.mono > 1000.0 + 2.5 * wr.SIGN_IN_POLL_SECS:
                slot.running = False
                _sign_out(rec, "w")  # refused: parked again, two polls after it was sent

    monkeypatch.setattr(wr.asyncio, "wait_for", waited, raising=False)
    _run(rec)
    assert rung == ["chat_stopped_signed_out"]
    assert sent[:2] == ["w", "x"] and beside == [False], "x waits for the canary's answer"


def test_the_episode_after_a_recovery_starts_with_one_canary(monkeypatch) -> None:
    """Outcome 3: no stale canary name, so the next sign-out's first poll sends one."""
    refused = {"on": False}

    def engine(rec: Any, clock: _Clock, name: str) -> None:
        if refused["on"] and len(sent) == 2:
            _sign_out(rec, name)  # the second episode's canary: still signed out

    rec, _clock, _rung, sent = _harness(monkeypatch, ["w", "a", "b"], engine)
    _sign_out(rec, "w")
    _run(rec)
    assert sent == ["w"]
    refused["on"] = True
    _sign_out(rec, "a")
    _sign_out(rec, "b")
    _run(rec)
    assert sent[1:] == ["a", "b", "a"], sent


def test_a_stop_of_the_only_parked_worker_ends_the_sign_out(monkeypatch) -> None:
    """The class: a Stop is an exit too. The next sign-out rings, and the stopped worker's
    name is no canary."""
    rec, _clock, rung, _sent = _harness(monkeypatch, ["w", "v"], _fine)
    monkeypatch.setattr(rec, "_resume", lambda *_a, **_k: asyncio.sleep(0))

    async def stop() -> None:
        _sign_out(rec, "w")
        rec.canary = "w"  # its resume was refused signed out: parked again, then stopped
        await rec.stop_waits(rec.state._slots["w"], held=False)

    asyncio.run(stop())
    assert (rec.canary, rec.noticed_sign_out, rec.signed_out) == ("", False, set())
    _sign_out(rec, "v")
    assert rung == ["chat_stopped_signed_out"] * 2


def test_a_stop_of_the_canary_in_flight_keeps_the_rest_to_one_canary(monkeypatch) -> None:
    """A Stop that ends the canary's turn proves nothing of the sign-in: the next poll
    sends one parked worker, not all of them, and the episode keeps its one bell."""

    def engine(rec: Any, clock: _Clock, name: str) -> None:
        if len(sent) == 1:
            _sign_out(rec, name)  # the new canary: still signed out

    rec, _clock, rung, sent = _harness(monkeypatch, ["w", "a", "b"], engine)
    for name in ("w", "a", "b"):
        _sign_out(rec, name)
    rec.signed_out.discard("w")
    rec.canary = "w"  # out as the canary when its turn was stopped
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: ("c", "item", SimpleNamespace()))
    monkeypatch.setattr(wr, "auto_resume_on", lambda: True)

    async def told(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(rec, "_stopped", told)
    turn = SimpleNamespace(slot=rec.state._slots["w"], state=rec.state, session_key="w")
    asyncio.run(rec.on_dead_turn(turn, "stopped", "", None))
    _run(rec)
    assert sent == ["a", "b", "a"] and rung == ["chat_stopped_signed_out"]


def test_a_canary_whose_chat_closed_ends_the_sign_out(monkeypatch) -> None:
    """A closed chat is gone from the slots: its canary is not out, so the episode ends."""
    rec, _clock, rung, sent = _harness(monkeypatch, ["w", "v"], _fine)
    _sign_out(rec, "w")
    del rec.state._slots["w"]
    _run(rec)
    assert sent == ["w"] and (rec.canary, rec.noticed_sign_out) == ("", False)
    _sign_out(rec, "v")
    assert rung == ["chat_stopped_signed_out"] * 2


class _TimedSlot:
    """A canary's slot whose turn starts at once and runs *polls* sign-in polls. With
    *answers* the turn streams a reply at once (``_chunk_seq`` moves past the send's)."""

    def __init__(self, key: str, clock: _Clock, polls: float, answers: bool = True) -> None:
        self.key, self.clock, self.polls, self.answers = key, clock, polls, answers
        self.messages: list[dict] = []
        self._queue: list[Any] = []
        self._last_turn_auth_required = False
        self.started_at: float | None = None

    @property
    def _chunk_seq(self) -> int:
        return int(self.answers and self.started_at is not None)

    @property
    def turn_running(self) -> bool:
        if self.started_at is None:
            return False
        return self.clock.mono < self.started_at + self.polls * wr.SIGN_IN_POLL_SECS

    @property
    def running(self) -> bool:
        return self.turn_running


def _lift_times(monkeypatch, polls: int) -> tuple[float, dict[str, float]]:
    """When each other parked worker is first sent, in seconds after the canary ``a``
    (the first name, so the first canary) was sent."""
    at: dict[str, float] = {}

    def engine(rec: Any, clock: _Clock, name: str) -> None:
        at.setdefault(name, clock.mono)
        if name == "a":
            rec.state._slots["a"].started_at = clock.mono  # its turn starts at once

    rec, clock, _rung, _sent = _harness(monkeypatch, ["a", "b", "c", "d"], engine)
    rec.state._slots["a"] = _TimedSlot("a", clock, polls)
    for name in ("a", "b", "c", "d"):
        _sign_out(rec, name)
    _run(rec)
    return at["a"], {n: at[n] - at["a"] for n in ("b", "c", "d")}


def test_the_others_go_on_one_poll_after_the_canarys_turn_answered(monkeypatch) -> None:
    """A canary whose turn answers and runs three polls: the other parked workers do not
    wait for its whole turn. One poll after it answered, they go on."""
    _sent_at, after = _lift_times(monkeypatch, polls=3)
    assert max(after.values()) < 2 * wr.SIGN_IN_POLL_SECS, after


def test_a_canary_that_never_starts_holds_the_others_one_poll_only(monkeypatch) -> None:
    """A canary whose resume sits in its queue and never starts: the wait for its turn
    lasts one poll, then the others go on as they did before that wait existed."""
    at: dict[str, float] = {}

    def engine(rec: Any, clock: _Clock, name: str) -> None:
        at.setdefault(name, clock.mono)
        if name == "a":
            rec.state._slots["a"]._queue.append("held")  # queued, never started

    rec, clock, rung, _sent = _harness(monkeypatch, ["a", "b", "c"], engine)
    for name in ("a", "b", "c"):
        _sign_out(rec, name)
    wait_for = wr.asyncio.wait_for

    async def waited(aw: Any, timeout: float) -> None:
        try:
            await wait_for(aw, timeout)
        finally:
            if clock.mono > 1000.0 + 10 * wr.SIGN_IN_POLL_SECS:  # a wait without end: stop
                rec.signed_out.clear()
                rec.canary = ""

    monkeypatch.setattr(wr.asyncio, "wait_for", waited, raising=False)
    _run(rec)
    after = {n: at.get(n, float("inf")) - at["a"] for n in ("b", "c")}
    assert max(after.values()) < 3 * wr.SIGN_IN_POLL_SECS, after
    assert rung == ["chat_stopped_signed_out"]


def _probe_run(
    monkeypatch, polls: float, *, ends: str, answers: bool = False
) -> tuple[list[tuple[str, float]], list[str]]:
    """The canary ``a``'s first turn starts at its send and runs *polls* polls (streaming a
    reply with *answers*), then ends: ``signed_out`` parks it again, ``fine`` ends well,
    ``never`` runs on. The sign-in is out until that first turn ends (with *answers*, it
    is back at the send): any other resume sent while it is out is refused signed out. Each send with its time after ``a``'s
    first send, and the bells."""
    sent: list[tuple[str, float]] = []
    box: dict[str, float] = {}

    def engine(rec: Any, clock: _Clock, name: str) -> None:
        box.setdefault("t0", clock.mono)
        sent.append((name, clock.mono - box["t0"]))
        slot = rec.state._slots[name]
        if name == "a" and slot.started_at is None and "end" not in box:
            slot.started_at = clock.mono
            box["end"] = clock.mono + polls * wr.SIGN_IN_POLL_SECS
        elif ends == "never" or (not answers and clock.mono < box.get("end", 0.0)):
            _sign_out(rec, name)  # the sign-in is still out: refused at once

    rec, clock, rung, _sent = _harness(monkeypatch, ["a", "b", "c"], engine)
    slot = rec.state._slots["a"] = _TimedSlot("a", clock, polls, answers)
    for name in ("a", "b", "c"):
        _sign_out(rec, name)
    wait_for = wr.asyncio.wait_for

    async def waited(aw: Any, timeout: float) -> None:
        try:
            await wait_for(aw, timeout)
        finally:
            if slot.started_at is not None and clock.mono >= box["end"] and ends != "never":
                slot.started_at = None  # the turn ended
                if ends == "signed_out":
                    _sign_out(rec, "a")
            if clock.mono > 1000.0 + 20 * wr.SIGN_IN_POLL_SECS:  # a wait without end: stop
                rec.signed_out.clear()
                rec.canary = ""

    monkeypatch.setattr(wr.asyncio, "wait_for", waited, raising=False)
    _run(rec)
    return sent, rung


def test_a_running_probe_turn_with_no_answer_holds_the_others(monkeypatch) -> None:
    """(a) The poll fires while the probe's turn runs with no answer yet: nobody is sent."""
    sent, _rung = _probe_run(monkeypatch, 2.5, ends="signed_out")
    before_end = [name for name, at in sent if at < 2.5 * wr.SIGN_IN_POLL_SECS]
    assert before_end == ["a"], sent


def test_a_probe_turn_that_then_fails_signed_out_rings_no_second_bell(monkeypatch) -> None:
    """(b) That turn then fails signed out: the probe parks again, the next worker is sent
    alone, the rest stay parked until it is back, and the outage rings one bell."""
    sent, rung = _probe_run(monkeypatch, 2.5, ends="signed_out")
    assert [name for name, _at in sent] == ["a", "b", "a", "c"], sent
    assert sent[1][1] < sent[2][1], sent
    assert rung == ["chat_stopped_signed_out"]


@pytest.mark.parametrize("answers", [True, False])
def test_a_probe_turn_that_ends_well_sends_everyone_once(monkeypatch, answers: bool) -> None:
    """(c) The probe's turn answers, or ends with no signed-out failure: everyone is sent
    once, and the outage rang one bell."""
    sent, rung = _probe_run(monkeypatch, 1.5, ends="fine", answers=answers)
    assert sorted(name for name, _at in sent) == ["a", "b", "c"], sent
    assert rung == ["chat_stopped_signed_out"]


def test_a_silent_probe_turn_holds_the_others_only_to_the_bound(monkeypatch) -> None:
    """(d) A probe whose turn stays silent: the others wait for its first answer up to the
    bound (six polls), then go on."""
    sent, _rung = _probe_run(monkeypatch, 100.0, ends="never")
    first = min(at for name, at in sent if name != "a")
    assert 6 * wr.SIGN_IN_POLL_SECS <= first <= 8 * wr.SIGN_IN_POLL_SECS, sent


def test_a_running_probe_that_streams_a_reply_lets_the_others_go_at_the_next_poll(
    monkeypatch,
) -> None:
    """The reply is the signal: the probe's turn still runs, but its chat's ``_chunk_seq``
    moved past the send's, so the next poll sends the others without waiting for the end."""
    sent, rung = _probe_run(monkeypatch, 2.5, ends="fine", answers=True)
    others = [at for name, at in sent if name != "a"]
    assert len(others) == 2 and max(others) < 2 * wr.SIGN_IN_POLL_SECS, sent
    assert rung == ["chat_stopped_signed_out"]


def test_a_worker_still_signed_out_does_not_keep_the_others_waiting(monkeypatch) -> None:
    """Two harnesses with a sign-in each: only the second one's is back."""

    def engine(rec: Any, clock: _Clock, name: str) -> None:
        if name == "a" and len(sent) < 5:
            _sign_out(rec, name)

    rec, _clock, _rung, sent = _harness(monkeypatch, ["a", "b"], engine)
    _sign_out(rec, "a")
    _sign_out(rec, "b")
    _run(rec)
    assert sent[:2] == ["a", "b"]
