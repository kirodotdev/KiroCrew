"""A sliced slot-list pass waits while a person's own turn waits on its first frame.

A conductor message of about 50 loop steps, sent while a 1081-row pass
ran sliced, gave a slice to the pass at nearly every step and finished about 200 ms
behind the same message alone. The pass's slices now wait from the person's admission
(``turn_admission._turn_admit``) to the stream's first event (``chat_runner``), at
most ``THREAD_HOLD_MAX_SECS`` in all per pass. Pass times are a fake pass clock and the
cap's clock is ``cpu_lane._now``; no test reads the wall clock.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state, drain_background_tasks

from kiro_crew import cpu_lane, limits_off
from kiro_crew.context import ContextBuilder
from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard.state import DashboardState
from kiro_crew.dashboard.state_parts import slots_frame, slots_push
from kiro_crew.memory import MemoryStore
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.skills import SkillsLoader
from kiro_crew.testing.wait import (
    DEFAULT_INTERVAL_SECS,
    DEFAULT_PROGRESS_WINDOW_SECS,
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    finished,
)

#: These tests exercise the runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ROWS = 1000
ROWS_PER_SLICE = 100
#: Enough rows to slice (``_SLICED_PASS_MIN_ROWS``) where the count does not matter.
SOME = 200
#: Fake seconds one row costs: 100 rows to a slice, ten slices to a pass.
ROW_S = slots_frame.SLOT_PASS_SLICE_S / ROWS_PER_SLICE
STEPS = 50


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Ws(dict):
    closed = False

    def __init__(self, name: str) -> None:
        super().__init__(_is_dashboard_user=True)
        self.name = name

    __hash__ = object.__hash__
    __eq__ = object.__eq__  # type: ignore[assignment]


class _Turn:
    """A person's turn as cpu_lane sees it."""


@pytest.fixture
def pass_clock(monkeypatch, tmp_path) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(slots_push, "_pass_clock", fake)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.delenv(limits_off.ENV, raising=False)
    return fake


@pytest.fixture
def lane_clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(cpu_lane, "_now", fake)
    return fake


def _state(monkeypatch, clock: _Clock, built: list[str], n: int = ROWS) -> DashboardState:
    state = DashboardState(
        sessions=MagicMock(count=0),
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
    )
    state.is_yolo_active = lambda: False  # type: ignore[method-assign]
    return _fill(monkeypatch, state, clock, built, n)


def _fill(
    monkeypatch, state: DashboardState, clock: _Clock, built: list[str], n: int
) -> DashboardState:
    """*n* rows on *state*'s list, each built at ROW_S fake seconds, recorded in *built*."""
    state._serving_loop = asyncio.get_running_loop()
    with state.suspend_slots_push():
        for i in range(n):
            state.get_or_create_slot(f"chat-{i}").append("assistant", f"row {i}", "msg")
    real = DashboardState.serialize_slot

    def serialize_slot(slot, **kwargs):
        built.append(slot.key)
        clock.now += ROW_S
        return real(state, slot, **kwargs)

    monkeypatch.setattr(state, "serialize_slot", serialize_slot)
    state._slots_broadcast_interval = 0.0
    state._slots_last_pass_secs = 1.0  # the last pass outgrew a slice
    return state


def _lists(monkeypatch, state: DashboardState) -> list[dict]:
    out: list[dict] = []
    owner = _Ws("owner")
    state.register_ws(owner, owner=True)

    def send(_ws, msg):
        frame = json.loads(msg)
        if frame.get("type") == "slots":
            out.append(frame)

    monkeypatch.setattr(state, "_spawn_ws_send", send)
    return out


def _push(state: DashboardState, **kw: Any) -> None:
    state._slots_broadcast_last = -1e9
    state.push_slots_update(**kw)


def _wire(state: DashboardState, key: str) -> dict:
    return json.loads(json.dumps(DashboardState.serialize_slot(state, state._slots[key])))


def _parked() -> bool:
    return any(not w.done() for w in cpu_lane._background_gate()._waiters)


async def _runs_to_its_end_unheld(task: asyncio.Task) -> None:
    """*task* (a pass past its budget) finishes without waiting again: every step builds."""
    for _ in range(10_000):
        if task.done():
            return
        assert not _parked(), "the pass waited again past its budget"
        await asyncio.sleep(0)
    raise AssertionError("the pass did not finish in 10000 loop steps")


def _row(frame: dict, key: str) -> dict:
    return next(row for row in frame["data"] if row["key"] == key)


@pytest.mark.asyncio
async def test_no_slice_runs_while_a_persons_many_step_turn_waits_on_its_first_frame(
    monkeypatch, pass_clock
):
    built: list[str] = []
    state = _state(monkeypatch, pass_clock, built)
    lists = _lists(monkeypatch, state)
    during: list[int] = []
    before: dict = {}

    async def person() -> None:
        turn = _Turn()
        cpu_lane.person_frame_open(turn)  # as turn_admission._turn_admit opens it
        start = len(built)
        for _ in range(STEPS):
            await asyncio.sleep(0)
        before.update(_wire(state, "chat-7"))
        state._slots["chat-7"].append("assistant", "newest", "msg")
        _push(state)  # the turn's own push while the pass waits: that round sends it
        during.append(len(built) - start)
        cpu_lane.person_frame_close(turn)  # as the stream's first event closes it

    # As chat_send: the turn's task is spawned, then the message's own push starts the pass.
    task = asyncio.create_task(person())
    _push(state)
    sliced = state._slots_pass_task
    assert sliced is not None, "the pass did not start sliced"
    await finished(task, "the person's turn")
    await finished(sliced, "the pass")
    # The pass waits before its first row too, so it builds none while the person waits.
    assert during == [0], f"rows built while the person waited: {during}"
    assert len(lists) == 1, [len(f["data"]) for f in lists]
    assert len(lists[0]["data"]) == ROWS
    # The list sent after the wait is the newest: the row moved during the turn.
    after = _wire(state, "chat-7")
    moved = {k for k in after if before.get(k) != after[k]}
    assert moved, "the turn's row change moved no field"
    assert {k: _row(lists[0], "chat-7").get(k) for k in moved} == {k: after[k] for k in moved}


@pytest.mark.asyncio
async def test_back_to_back_person_turns_hold_one_pass_two_seconds_in_all(
    monkeypatch, pass_clock, lane_clock
):
    built: list[str] = []
    state = _state(monkeypatch, pass_clock, built, n=SOME)
    lists = _lists(monkeypatch, state)
    first = _Turn()
    cpu_lane.person_frame_open(first)
    _push(state)
    sliced = state._slots_pass_task
    await async_wait_until(_parked, describe=lambda: "the pass waits for the first turn")
    held = len(built)
    second = _Turn()
    cpu_lane.person_frame_open(second)
    lane_clock.now += 1.5
    cpu_lane.person_frame_close(first)
    await async_wait_until(_parked, describe=lambda: "the pass waits again, 0.5 s left")
    assert len(built) == held
    third = _Turn()
    cpu_lane.person_frame_open(third)
    lane_clock.now += 1.0
    cpu_lane.person_frame_close(second)
    try:
        # 2.5 s spent of 2.0: the pass runs sliced with the third turn still waiting.
        await _runs_to_its_end_unheld(sliced)
        assert len(lists) == 1 and len(lists[0]["data"]) == SOME
        assert third in cpu_lane._background_gate().framing
    finally:
        cpu_lane.person_frame_close(third)


@pytest.mark.asyncio
async def test_the_cap_is_per_pass_so_the_next_pass_waits_again(
    monkeypatch, pass_clock, lane_clock
):
    built: list[str] = []
    state = _state(monkeypatch, pass_clock, built, n=SOME)
    _lists(monkeypatch, state)
    turn = _Turn()
    cpu_lane.person_frame_open(turn)
    try:
        _push(state)
        await async_wait_until(_parked, describe=lambda: "the first pass waits")
        lane_clock.now += 2.5
        first = state._slots_pass_task
        cpu_lane._background_gate()._wake()
        await _runs_to_its_end_unheld(first)
        _push(state)
        second = state._slots_pass_task
        assert second is not None and second is not first
        await async_wait_until(_parked, describe=lambda: "a new pass waits on its own budget")
    finally:
        cpu_lane.person_frame_close(turn)
    await finished(second, "the second pass")


@pytest.mark.asyncio
async def test_a_turn_admitted_mid_pass_holds_its_next_slice_on_the_same_budget(
    monkeypatch, pass_clock, lane_clock
):
    built: list[str] = []
    state = _state(monkeypatch, pass_clock, built)
    lists = _lists(monkeypatch, state)
    first, second = _Turn(), _Turn()
    building = state.serialize_slot

    def admits_mid_pass(slot, **kwargs):
        if len(built) == 150:  # inside the pass's second slice
            cpu_lane.person_frame_open(second)
        return building(slot, **kwargs)

    monkeypatch.setattr(state, "serialize_slot", admits_mid_pass)
    cpu_lane.person_frame_open(first)
    _push(state)
    sliced = state._slots_pass_task
    try:
        await async_wait_until(_parked, describe=lambda: "the pass waits at its start")
        lane_clock.now += 1.5
        cpu_lane.person_frame_close(first)
        # The slice boundary after row 150 waits: the rows stop at that slice's end.
        await async_wait_until(_parked, describe=lambda: "the pass waits mid-pass")
        stopped = len(built)
        assert 150 < stopped <= 150 + 2 * ROWS_PER_SLICE, stopped
        for _ in range(20):
            await asyncio.sleep(0)
        assert len(built) == stopped, "the pass built rows while the second turn waited"
        lane_clock.now += 1.0
        cpu_lane._background_gate()._wake()
        # 2.5 s spent in two waits of one pass: it runs to its end with the turn waiting.
        await _runs_to_its_end_unheld(sliced)
        assert len(lists) == 1 and len(lists[0]["data"]) == ROWS
    finally:
        cpu_lane.person_frame_close(second)


@pytest.mark.asyncio
async def test_no_limits_cpu_lane_lifts_the_wait(monkeypatch, pass_clock):
    monkeypatch.setenv(limits_off.ENV, limits_off.CPU_LANE)
    built: list[str] = []
    state = _state(monkeypatch, pass_clock, built, n=SOME)
    lists = _lists(monkeypatch, state)
    turn = _Turn()
    cpu_lane.person_frame_open(turn)
    try:
        _push(state)
        await _runs_to_its_end_unheld(state._slots_pass_task)
        assert len(lists) == 1
    finally:
        cpu_lane.person_frame_close(turn)


@pytest.mark.asyncio
async def test_a_short_list_and_an_inline_push_still_send_at_once(monkeypatch, pass_clock):
    built: list[str] = []
    state = _state(monkeypatch, pass_clock, built, n=40)  # under _SLICED_PASS_MIN_ROWS
    lists = _lists(monkeypatch, state)
    turn = _Turn()
    cpu_lane.person_frame_open(turn)
    try:
        _push(state)
        assert len(lists) == 1 and state._slots_pass_task is None
        big: list[str] = []
        state = _state(monkeypatch, pass_clock, big, n=SOME)
        lists = _lists(monkeypatch, state)
        _push(state, inline=True)
        assert len(lists) == 1 and state._slots_pass_task is None
    finally:
        cpu_lane.person_frame_close(turn)


# -- the window's open and close sites, through a real turn ----------------------------------


def _turn_state(tmp_path, monkeypatch, stream):
    builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "workspace"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
    )
    state = _make_state(tmp_path, context_builder=builder)
    state.context_builder.build_message = MagicMock(return_value=("task", None))
    state.context_builder.ensure_store = AsyncMock(return_value=object())
    provider = MagicMock()
    provider.stream = stream
    state.sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    state.sessions.consume_replay_suppression = MagicMock(return_value=False)
    state.sessions.consume_needs_reinjection = MagicMock(return_value=False)
    state.sessions.record_failure = AsyncMock()
    monkeypatch.setattr(chat_runner, "title_then_refresh", AsyncMock())
    monkeypatch.setattr(chat_runner, "generate_session_summary", AsyncMock())
    return state


def _framing() -> int:
    return len(cpu_lane._background_gate().framing)


async def _run(state, person: bool = True, **turn: Any) -> None:
    slot = state.get_or_create_slot("person-first")
    slot.append("user", "hello")
    await finished(
        chat_runner._run_chat(state, slot, "hello", _directive_user_origin=person, **turn),
        "the turn",
    )
    await finished(drain_background_tasks(state), "background tasks")


@pytest.mark.asyncio
@pytest.mark.parametrize("person, open_while_waiting", [(True, 1), (False, 0)])
async def test_a_persons_turn_opens_the_window_and_its_first_event_closes_it(
    tmp_path, monkeypatch, person, open_while_waiting
):
    seen: list[int] = []

    async def stream(*_a, **_k):
        seen.append(_framing())
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        seen.append(_framing())
        yield LLMEvent(kind=EVENT_COMPLETE)

    await _run(_turn_state(tmp_path, monkeypatch, stream), person=person)
    # A background turn (a worker, a conductor's wake) never holds a slice.
    assert seen == [open_while_waiting, 0]
    assert _framing() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["error", "no_frame"])
async def test_a_turn_ending_before_any_event_closes_the_window(tmp_path, monkeypatch, ending):
    seen: list[int] = []

    async def stream(*_a, **_k):
        seen.append(_framing())
        if ending == "error":
            raise RuntimeError("the backend failed before any event")
        return
        yield  # an async generator with no event

    await _run(_turn_state(tmp_path, monkeypatch, stream))
    assert seen and set(seen) == {1}, seen  # an empty answer is retried on the same turn
    assert _framing() == 0


@pytest.mark.asyncio
async def test_a_turn_cancelled_before_its_first_event_closes_the_window(tmp_path, monkeypatch):
    waiting = asyncio.Event()

    async def stream(*_a, **_k):
        waiting.set()
        await asyncio.Event().wait()  # cancelled here, as a Stop cancels the turn's task
        yield LLMEvent(kind=EVENT_COMPLETE)

    state = _turn_state(tmp_path, monkeypatch, stream)
    slot = state.get_or_create_slot("person-first")
    slot.append("user", "hello")
    task = asyncio.create_task(
        chat_runner._run_chat(state, slot, "hello", _directive_user_origin=True)
    )
    await finished(waiting.wait(), "the stream waits")
    assert _framing() == 1
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):  # the runner may end the turn itself
        await finished(task, "the cancelled turn")
    assert _framing() == 0
    await finished(drain_background_tasks(state), "background tasks")


# -- the budget is per round; a close wakes only for a waiting turn; no stale waiter --


@pytest.mark.asyncio
async def test_a_pass_kept_alive_by_pushes_still_waits_in_each_new_round(
    monkeypatch, pass_clock, lane_clock
):
    """A fleet's pushes keep one pass task looping for minutes: each round waits afresh."""
    built: list[str] = []
    state = _state(monkeypatch, pass_clock, built, n=SOME)
    _lists(monkeypatch, state)
    windows = [_Turn(), _Turn(), _Turn()]
    opened_at: list[int] = []
    building = state.serialize_slot

    def last_row_admits_the_next_person(slot, **kwargs):
        row = building(slot, **kwargs)
        if len(built) % SOME == 0 and len(opened_at) < len(windows):
            _push(state)  # a worker's push: the task makes one more round
            cpu_lane.person_frame_open(windows[len(opened_at)])
            opened_at.append(len(built))
        return row

    monkeypatch.setattr(state, "serialize_slot", last_row_admits_the_next_person)
    _push(state)
    sliced = state._slots_pass_task
    try:
        for n, spent in ((1, 1.5), (2, 1.0)):  # 2.5 s waited in all over two rounds of one task
            await async_wait_until(
                lambda: _parked() and len(opened_at) == n,
                describe=lambda: f"round {n} waits: built={len(built)} opened={opened_at}",
            )
            lane_clock.now += spent
            cpu_lane.person_frame_close(windows[n - 1])
        await async_wait_until(
            lambda: (_parked() and len(opened_at) == 3) or sliced.done(),
            describe=lambda: "the third person's round waits or the pass ends",
        )
        assert len(built) == opened_at[-1], "rows built while the third person waited"
    finally:
        for turn in windows:
            cpu_lane.person_frame_close(turn)
    await finished(sliced, "the pass")


def test_a_close_for_a_turn_that_never_waited_wakes_nobody():
    async def run() -> None:
        gate = cpu_lane._background_gate()
        waiter = asyncio.get_running_loop().create_future()
        gate._waiters.append(waiter)
        try:
            cpu_lane.person_frame_close(_Turn())  # a worker's stream event
            assert not waiter.done()
            turn = _Turn()
            cpu_lane.person_frame_open(turn)
            cpu_lane.person_frame_close(turn)
            assert waiter.done()
        finally:
            if waiter in gate._waiters:
                gate._waiters.remove(waiter)

    asyncio.run(run())


@pytest.mark.asyncio
async def test_a_timed_out_or_cancelled_wait_leaves_no_waiter(monkeypatch):
    monkeypatch.delenv(limits_off.ENV, raising=False)
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", DEFAULT_INTERVAL_SECS)
    gate = cpu_lane._background_gate()
    turn = _Turn()
    cpu_lane.person_frame_open(turn)
    try:
        await finished(asyncio.create_task(cpu_lane.person_frame_wait()), "a wait that times out")
        assert not gate._waiters
        monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", FALLBACK_TIMEOUT_SECS)
        task = asyncio.create_task(cpu_lane.person_frame_wait())
        await async_wait_until(_parked, describe=lambda: "the wait parks")
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        assert not gate._waiters
    finally:
        cpu_lane.person_frame_close(turn)


@pytest.mark.asyncio
async def test_a_steer_before_the_first_answer_closes_the_window(tmp_path, monkeypatch):
    seen: list[int] = []

    async def stream(*_a, **_k):
        seen.append(_framing())
        yield LLMEvent(kind="steer_queued")
        seen.append(_framing())
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    await _run(_turn_state(tmp_path, monkeypatch, stream))
    assert seen == [1, 0]
    assert _framing() == 0


class _TickingClock:
    """``cpu_lane._now``: each read moves it one tick, and a test moves it further."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += DEFAULT_INTERVAL_SECS
        return self.now


@pytest.mark.asyncio
async def test_a_rounds_second_wait_times_out_on_what_its_budget_has_left(monkeypatch):
    """The second wait of a round runs its REAL timeout: the budget left, not a whole budget."""
    monkeypatch.delenv(limits_off.ENV, raising=False)
    clock = _TickingClock()
    monkeypatch.setattr(cpu_lane, "_now", clock)
    monkeypatch.setattr(cpu_lane, "THREAD_HOLD_MAX_SECS", FALLBACK_TIMEOUT_SECS)
    first, second = _Turn(), _Turn()
    cpu_lane.person_frame_open(first)
    try:
        task = asyncio.create_task(cpu_lane.person_frame_wait(step=False))
        await async_wait_until(_parked, describe=lambda: "the round's first wait parks")
        # The first wait spends all but two ticks; the next turn keeps the window open.
        clock.now += FALLBACK_TIMEOUT_SECS - 3 * DEFAULT_INTERVAL_SECS
        cpu_lane.person_frame_open(second)
        cpu_lane.person_frame_close(first)
        # One tick of real timeout is left: the wait ends long before a whole budget.
        await finished(task, "the second wait", timeout=DEFAULT_PROGRESS_WINDOW_SECS)
        assert second in cpu_lane._background_gate().framing
    finally:
        cpu_lane.person_frame_close(first)
        cpu_lane.person_frame_close(second)


@pytest.mark.asyncio
async def test_an_untimed_nested_turns_first_event_closes_the_window(tmp_path, monkeypatch):
    """A nested ``/prompts get`` turn is not timed; its first event still closes the window."""
    seen: list[int] = []

    async def stream(*_a, **_k):
        seen.append(_framing())
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        seen.append(_framing())
        yield LLMEvent(kind=EVENT_COMPLETE)

    await _run(_turn_state(tmp_path, monkeypatch, stream), _prompt_depth=1)
    assert seen == [1, 0]
    assert _framing() == 0


# -- a pass the send's own push starts before dispatch: the turn opens the gate first ------


@pytest.mark.asyncio
async def test_a_send_whose_push_starts_the_pass_before_dispatch_opens_the_gate_before_any_row(
    tmp_path, monkeypatch, pass_clock
):
    """chat_send.py's order: the admission ``finally`` pushes (a leading edge, so the sliced
    pass task exists first), then the turn is dispatched, then the push after dispatch
    coalesces. The real dispatch path runs: spawn_guarded_turn's wrapper task, then the
    turn's own task (turn_dispatch._bounded_turn), then _run_chat to _turn_admit's gate."""
    from kiro_crew.dashboard.turn_dispatch import spawn_guarded_turn
    from kiro_crew.shared_crew import admission_entry
    from kiro_crew.shared_crew.admission_gate import Admission

    async def stream(*_a, **_k):
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text="Done.")
        yield LLMEvent(kind=EVENT_COMPLETE)

    built: list[str] = []
    state = _fill(monkeypatch, _turn_state(tmp_path, monkeypatch, stream), pass_clock, built, ROWS)
    lists = _lists(monkeypatch, state)
    monkeypatch.setattr(state, "broadcast_context_usage", lambda *_a, **_k: None)  # a mock's usage
    slot = state.get_or_create_slot("person-first")
    slot.append("user", "hello")
    at_gate: list[int] = []
    at_close: list[int] = []
    opening, closing = cpu_lane.person_frame_open, cpu_lane.person_frame_close

    def records_rows_built(turn: Any) -> None:
        at_gate.append(len(built))
        opening(turn)

    def records_rows_at_close(turn: Any) -> None:
        if turn in cpu_lane._background_gate().framing:  # the close that ends the window
            at_close.append(len(built))
        closing(turn)

    monkeypatch.setattr(cpu_lane, "person_frame_open", records_rows_built)
    monkeypatch.setattr(cpu_lane, "person_frame_close", records_rows_at_close)
    _push(state)  # the admission `finally`'s push: a leading edge
    sliced = state._slots_pass_task
    assert sliced is not None, "the pass did not start sliced"
    task = spawn_guarded_turn(
        state,
        slot,
        admission_entry.admitted_or_direct(
            slot.key,
            Admission(None, "passthrough"),
            state.run_background_turn(
                slot, chat_runner._run_chat(state, slot, "hello", _directive_user_origin=True)
            ),
            still_live=lambda: True,
            on_ended=lambda: None,
        ),
    )
    state._slots_broadcast_interval = FALLBACK_TIMEOUT_SECS  # the push after dispatch coalesces
    state.push_slots_update()
    try:
        await finished(task, "the person's turn")
        await finished(sliced, "the pass")
    finally:
        timer = state._slots_broadcast_timer
        if timer is not None:
            timer.cancel()
    assert at_gate == [0], (
        f"the pass built {at_gate} rows before the person's turn opened its gate: the dispatch "
        "now takes more task hops than the two (spawn_guarded_turn's wrapper, then the turn) "
        "that slots_push._sliced_slots_pass yields for before a round's first gate check"
    )
    assert at_close == at_gate, (
        f"rows built at the gate's open {at_gate} and close {at_close}: the pass built rows "
        "while the person's turn waited on its first frame (its yields must come before the "
        "round's gate check, not after it)"
    )
    assert len(lists) == 1 and len(lists[0]["data"]) == ROWS + 1
    await finished(drain_background_tasks(state), "background tasks")


@pytest.mark.asyncio
async def test_with_no_person_turn_a_sliced_pass_sends_the_inline_list_once(
    monkeypatch, pass_clock
):
    built: list[str] = []
    state = _state(monkeypatch, pass_clock, built, n=SOME)
    lists = _lists(monkeypatch, state)
    _push(state, inline=True)
    assert len(lists) == 1 and state._slots_pass_task is None
    _push(state)
    sliced = state._slots_pass_task
    assert sliced is not None, "the pass did not start sliced"
    await _runs_to_its_end_unheld(sliced)
    assert len(lists) == 2, [len(f["data"]) for f in lists]
    assert lists[1]["data"] == lists[0]["data"]
