"""A background turn's time limit counts from its background-turn permit.

An unattended turn waits for a permit inside ``DashboardState.run_background_turn``,
which runs inside the coroutine ``spawn_guarded_turn`` bounds at the turn's own
limit. If the limit started at dispatch, the wait would spend it: a turn queued past
a short limit (a session limit or ``agent.chat_turn_timeout_secs`` as low as 300 s)
would end with the "hit the limit and was stopped" card although it never ran, and a
turn that waited and then ran would be stopped before its limit's length of work.

Every case drives the real ``spawn_guarded_turn`` and ``run_background_turn`` on a
virtual loop clock, so no wall time passes and nothing sleeps for real.
"""

from __future__ import annotations

import asyncio
import inspect
from typing import Any, Callable

import pytest
from chat_test_helpers import _make_state
from loop_clock_helpers import FakeClock, fake_clock

from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.dashboard import turn_dispatch as td
from kiro_crew.dashboard.turn_dispatch import (
    TURN_TIMEOUT_KIND,
    _turn_budget_remaining,
    spawn_guarded_turn,
)
from kiro_crew.testing.wait import await_until

# The longest any case below runs on the virtual clock, in one-second steps: past
# the 1800 s permit wait plus the longest limit-and-run a case sets up.
_MAX_STEPS = 4000


def _error_rows(slot: Any) -> list[dict]:
    return [m for m in slot.messages if m.get("role") == "error"]


class _Turn:
    """The body of one turn: records when it started, its budget, and whether it ended."""

    def __init__(self, run_secs: float) -> None:
        self.run_secs = run_secs
        self.started_at: float | None = None
        self.budget_at_start: float | None = None
        self.finished = False

    async def body(self) -> None:
        self.started_at = asyncio.get_running_loop().time()
        self.budget_at_start = _turn_budget_remaining()
        # A virtual-clock sleep: FakeClock fires it from ``advance``.
        await asyncio.sleep(self.run_secs)
        self.finished = True


async def _walk(
    clock: FakeClock, task: "asyncio.Task[Any]", on_second: Callable[[int], None]
) -> float:
    """Advance the clock one second at a time until *task* ends; return its end time."""
    ended: list[float] = []
    ended_event = asyncio.Event()

    def _on_done(_t: "asyncio.Task[Any]") -> None:
        ended.append(asyncio.get_running_loop().time())
        ended_event.set()

    task.add_done_callback(_on_done)
    for second in range(_MAX_STEPS):
        if task.done():
            break
        on_second(second)
        await clock.advance(1.0)
        # A timer held by ``call_at`` (the permit wait's bound) moves to the ready
        # queue on one loop pass and runs on the next.
        for _ in range(3):
            await asyncio.sleep(0)
    await await_until(ended_event, what="the turn task to end")
    return ended[0]


async def _run_queued_turn(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
    *,
    session_limit: int | None,
    global_limit: float | None,
    release_holder_at: int | None,
    run_secs: float,
    turn_factory: Callable[[float], _Turn] = _Turn,
) -> tuple[Any, _Turn, float]:
    """Dispatch one unattended turn behind a cap of 1 held by another turn.

    The holder lets go at virtual second *release_holder_at* (never when ``None``).
    Returns the queued slot, its turn, and the turn task's end time measured from
    its dispatch.
    """
    state = _make_state(tmp_path)
    state.effective_max_background_turns = lambda: 1  # type: ignore[method-assign]
    holder = state.get_or_create_slot("w1", app="issue-radar")
    queued = state.get_or_create_slot("w2", app="issue-radar")
    if session_limit is not None:
        queued.turn_timeout_secs = session_limit
    if global_limit is not None:
        monkeypatch.setattr(
            "kiro_crew.dashboard.turn_dispatch.chat_turn_timeout_secs",
            lambda: global_limit,
        )

    held = asyncio.Event()
    release = asyncio.Event()

    async def _holds_the_permit() -> None:
        held.set()
        await release.wait()

    t1 = asyncio.ensure_future(state.run_background_turn(holder, _holds_the_permit()))
    await await_until(held)

    turn = turn_factory(run_secs)
    with fake_clock() as clock:
        dispatched_at = clock._time()
        task = spawn_guarded_turn(
            state, queued, state.run_background_turn(queued, turn.body())
        )
        queued.task = task
        # Let the dispatch reach the permit wait.
        for _ in range(5):
            await asyncio.sleep(0)
        assert state.background_turn_stats()["waiting"] == 1

        def _on_second(second: int) -> None:
            if release_holder_at is not None and second == release_holder_at:
                release.set()

        ended_at = await _walk(clock, task, _on_second)

    release.set()
    await await_until(t1)
    stats = state.background_turn_stats()
    assert {k: stats[k] for k in ("cap", "running", "waiting")} == {
        "cap": 1,
        "running": 0,
        "waiting": 0,
    }
    return queued, turn, ended_at - dispatched_at


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("session_limit", "global_limit"),
    [
        # The lowest limit a session may carry (CHAT_TURN_TIMEOUT_MIN).
        pytest.param(300, None, id="session-limit-5min"),
        # The shortest preset the session menu offers, the same length as the
        # 1800 s permit wait.
        pytest.param(1800, None, id="session-limit-30min-preset"),
        # A gateway whose agent.chat_turn_timeout_secs is 15 minutes.
        pytest.param(None, 900.0, id="global-limit-15min"),
        # The default 4-hour limit: the never-started card, as before.
        pytest.param(None, 14400.0, id="global-limit-default"),
    ],
)
async def test_a_turn_that_never_gets_a_permit_reads_never_started(
    tmp_path, monkeypatch, session_limit, global_limit
) -> None:
    queued, turn, _ended = await _run_queued_turn(
        tmp_path,
        monkeypatch,
        session_limit=session_limit,
        global_limit=global_limit,
        release_holder_at=None,
        run_secs=0.0,
    )

    assert turn.started_at is None, "the queued turn must not have run"
    errors = _error_rows(queued)
    assert len(errors) == 1, errors
    meta = errors[0].get("meta") or {}
    assert meta.get("kind") != TURN_TIMEOUT_KIND, (
        "a turn that never got a permit is reported as one its time limit stopped: "
        + str(errors[0].get("content"))
    )
    assert (
        meta.get(gn.GATEWAY_NOTICE_META_KEY)
        == gn.GATEWAY_NOTICE_BACKGROUND_TURN_ABANDONED
    )
    assert "never started: it waited 30 minutes" in str(errors[0].get("content"))


@pytest.mark.asyncio
async def test_a_turn_that_waited_gets_its_whole_limit_from_the_permit(
    tmp_path, monkeypatch
) -> None:
    """Waits 200 s, then runs 250 s under a 300 s limit: past 300 - 200, under 300."""
    queued, turn, _ended = await _run_queued_turn(
        tmp_path,
        monkeypatch,
        session_limit=300,
        global_limit=None,
        release_holder_at=200,
        run_secs=250.0,
    )

    assert turn.finished, _error_rows(queued)
    assert _error_rows(queued) == []
    # What code inside the turn sizes its waits against is the limit the timer
    # enforces from the permit on, not what the wait left of it.
    assert turn.budget_at_start == pytest.approx(300.0)


@pytest.mark.asyncio
async def test_a_turn_that_waited_and_runs_past_its_limit_is_still_stopped(
    tmp_path, monkeypatch
) -> None:
    """Waits 200 s, then runs past its 300 s limit: stopped 300 s after its permit."""
    queued, turn, ended = await _run_queued_turn(
        tmp_path,
        monkeypatch,
        session_limit=300,
        global_limit=None,
        release_holder_at=200,
        run_secs=1000.0,
    )

    assert turn.started_at is not None and not turn.finished
    errors = _error_rows(queued)
    assert len(errors) == 1, errors
    assert (errors[0].get("meta") or {}).get("kind") == TURN_TIMEOUT_KIND
    assert "hit the 5-minute limit and was stopped" in str(errors[0].get("content"))
    # Stopped at permit + limit (the holder lets go during virtual second 200).
    assert 500.0 <= ended < 503.0, ended


@pytest.mark.asyncio
async def test_a_turn_stopped_while_it_waits_leaves_no_card_and_no_timer(
    tmp_path,
) -> None:
    """Stop during the wait: no limit card, the permit count back to zero, no timer left."""
    state = _make_state(tmp_path)
    state.effective_max_background_turns = lambda: 1  # type: ignore[method-assign]
    holder = state.get_or_create_slot("w1", app="issue-radar")
    queued = state.get_or_create_slot("w2", app="issue-radar")
    queued.turn_timeout_secs = 300
    held = asyncio.Event()
    release = asyncio.Event()

    async def _holds_the_permit() -> None:
        held.set()
        await release.wait()

    t1 = asyncio.ensure_future(state.run_background_turn(holder, _holds_the_permit()))
    await await_until(held)
    turn = _Turn(0.0)
    with fake_clock() as clock:
        task = spawn_guarded_turn(
            state, queued, state.run_background_turn(queued, turn.body())
        )
        queued.task = task
        for _ in range(5):
            await asyncio.sleep(0)
        assert state.background_turn_stats()["waiting"] == 1
        await clock.advance(100.0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await await_until(task)
        # The held limit left no limit timer to fire later.
        armed = [h for _t, h in clock._scheduled if not h.cancelled()]
        assert not [h for h in armed if "_on_deadline" in repr(h)], armed

    assert turn.started_at is None
    assert _error_rows(queued) == []
    release.set()
    await await_until(t1)
    stats = state.background_turn_stats()
    assert {k: stats[k] for k in ("cap", "running", "waiting")} == {
        "cap": 1,
        "running": 0,
        "waiting": 0,
    }


@pytest.mark.asyncio
@pytest.mark.skipif(
    not hasattr(asyncio, "eager_task_factory"), reason="eager tasks need Python 3.12"
)
async def test_an_eager_turn_that_holds_its_limit_first_still_reads_never_started(
    tmp_path, monkeypatch
) -> None:
    """An eager task reaches the hold before the wrapper arms the timer: none is armed."""
    loop = asyncio.get_running_loop()
    previous_factory = loop.get_task_factory()
    loop.set_task_factory(asyncio.eager_task_factory)
    try:
        queued, turn, _ended = await _run_queued_turn(
            tmp_path,
            monkeypatch,
            session_limit=300,
            global_limit=None,
            release_holder_at=None,
            run_secs=0.0,
        )
    finally:
        loop.set_task_factory(previous_factory)

    assert turn.started_at is None
    errors = _error_rows(queued)
    assert len(errors) == 1, errors
    meta = errors[0].get("meta") or {}
    assert (
        meta.get(gn.GATEWAY_NOTICE_META_KEY)
        == gn.GATEWAY_NOTICE_BACKGROUND_TURN_ABANDONED
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("app", ["issue-radar", None], ids=["free-permit", "attended"])
async def test_a_turn_that_does_not_wait_keeps_its_limit_from_dispatch(
    tmp_path, app
) -> None:
    """An attended turn, or an unattended one with a free permit, is bounded as before."""
    state = _make_state(tmp_path)
    slot = (
        state.get_or_create_slot("w1", app=app)
        if app
        else state.get_or_create_slot("w1")
    )
    assert slot.unattended is bool(app)
    slot.turn_timeout_secs = 300
    turn = _Turn(1000.0)
    with fake_clock() as clock:
        dispatched_at = clock._time()
        task = spawn_guarded_turn(
            state, slot, state.run_background_turn(slot, turn.body())
        )
        slot.task = task
        ended = await _walk(clock, task, lambda _second: None)

    # Measured from dispatch, not compared to the absolute clock: the virtual clock
    # starts at the host's monotonic time, so a relative tolerance on it grows with
    # the host's uptime. The body starts on the first virtual second at most (1.0
    # here); the 1e-9 margin covers the rounding of that large base time.
    assert turn.started_at is not None
    started_after = turn.started_at - dispatched_at
    assert 0.0 <= started_after <= 1.0 + 1e-9, started_after
    # The wrapper arms the limit on the same loop step the body starts in, so the
    # body sees the whole limit: nothing re-bases it.
    assert turn.budget_at_start == pytest.approx(300.0)
    errors = _error_rows(slot)
    assert len(errors) == 1, errors
    assert (errors[0].get("meta") or {}).get("kind") == TURN_TIMEOUT_KIND
    assert 300.0 <= ended - dispatched_at < 302.0, ended - dispatched_at
    assert state.background_turn_stats()["running"] == 0


class _HoldsAgain(_Turn):
    """A turn that asks for the limit hold again once it runs, and never starts it."""

    async def body(self) -> None:
        td.hold_turn_limit()
        await super().body()


@pytest.mark.asyncio
async def test_a_hold_the_running_turn_asks_for_does_not_stop_its_limit(
    tmp_path, monkeypatch
) -> None:
    """One hold per turn: only the permit wait holds the limit, later code cannot."""
    queued, turn, ended = await _run_queued_turn(
        tmp_path,
        monkeypatch,
        session_limit=300,
        global_limit=None,
        release_holder_at=200,
        run_secs=1000.0,
        turn_factory=_HoldsAgain,
    )

    assert turn.started_at is not None and not turn.finished
    errors = _error_rows(queued)
    assert len(errors) == 1, errors
    assert (errors[0].get("meta") or {}).get("kind") == TURN_TIMEOUT_KIND
    assert 500.0 <= ended < 503.0, ended


class _KeepsItsCoroutine(_Turn):
    """A turn whose body coroutine the test can inspect after the dispatch ends."""

    def body(self) -> Any:  # type: ignore[override]
        self.coro = super().body()
        return self.coro


@pytest.mark.asyncio
async def test_a_limit_that_cannot_be_armed_at_the_permit_ends_the_turn_unstarted(
    tmp_path, monkeypatch
) -> None:
    """Arming the limit at the permit raises: the body is closed unrun, marked unstarted."""
    real_hold = td.hold_turn_limit

    def _hold_that_cannot_arm() -> Callable[[], None]:
        real_hold()

        def _start() -> None:
            raise RuntimeError("the loop refused the limit timer")

        return _start

    unstarted: list[Any] = []
    real_mark = td.mark_turn_unstarted

    def _mark(slot: Any) -> None:
        unstarted.append(slot)
        real_mark(slot)

    monkeypatch.setattr(td, "hold_turn_limit", _hold_that_cannot_arm)
    monkeypatch.setattr(td, "mark_turn_unstarted", _mark)
    queued, turn, _ended = await _run_queued_turn(
        tmp_path,
        monkeypatch,
        session_limit=300,
        global_limit=None,
        release_holder_at=200,
        run_secs=0.0,
        turn_factory=_KeepsItsCoroutine,
    )

    assert turn.started_at is None
    assert isinstance(turn, _KeepsItsCoroutine)
    assert inspect.getcoroutinestate(turn.coro) == inspect.CORO_CLOSED
    assert unstarted == [queued]
    # It never ran, so nothing reports it as stopped by its limit.
    kinds = [(m.get("meta") or {}).get("kind") for m in _error_rows(queued)]
    assert TURN_TIMEOUT_KIND not in kinds, kinds
