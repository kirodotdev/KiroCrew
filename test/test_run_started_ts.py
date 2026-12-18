"""What the chat's live run clock reads off the gateway.

``run_started_ts`` on a slot's projection: the epoch second the running run was
stamped, and null between runs. ``turn_started_ts``: the epoch second the running
turn started, which the chat counts its live clock up from, and null while no turn
task runs in the slot.
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_runner, run_clock, slot_projection
from kiro_crew.dashboard.chat_delivery import TURN_ACTOR_META_KEY
from kiro_crew.dashboard.chat_utils import SYNTHETIC_RECOVERY_KIND
from kiro_crew.dashboard.state import SlotOrigin, _ChatSlot


class _Clocks:
    """``run_clock``'s ``time``: a run clock and a wall clock the test moves apart."""

    def __init__(self) -> None:
        self.mono = 42.25
        self.wall = 1_700_000_000.0

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall


@pytest.fixture
def clocks(monkeypatch: pytest.MonkeyPatch) -> _Clocks:
    fake = _Clocks()
    monkeypatch.setattr(run_clock, "time", fake)
    return fake


class TestRunStartedTs:
    def test_a_run_stamp_projects_as_the_wall_second_read_with_it(self, clocks: _Clocks) -> None:
        slot = _ChatSlot("stamp-clock")
        slot.task = SimpleNamespace()  # type: ignore[assignment]
        assert slot_projection._run_started_ts(slot) == 1_700_000_000.0

    def test_a_sleep_between_the_clocks_does_not_shift_the_projected_start(
        self, clocks: _Clocks
    ) -> None:
        slot = _ChatSlot("sleep-clock")
        slot.task = SimpleNamespace()  # type: ignore[assignment]
        # The machine slept an hour: the wall clock moved, the run clock did not.
        clocks.wall += 3_600.0
        clocks.mono += 5.0
        assert slot_projection._run_started_ts(slot) == 1_700_000_000.0

    def test_no_stamp_projects_as_null(self) -> None:
        assert slot_projection._run_started_ts(SimpleNamespace(_run_started_at=None)) is None
        assert slot_projection._run_started_ts(SimpleNamespace()) is None
        assert slot_projection._run_started_ts(SimpleNamespace(_run_started_at=1.0)) is None

    def test_an_idle_slot_projects_no_run_start(self) -> None:
        slot = _ChatSlot("idle-clock")
        slot._run_started_at = run_clock.now()
        assert slot.to_dict()["run_started_ts"] is None


def _running_task() -> MagicMock:
    task = MagicMock()
    task.done.return_value = False
    return task


def _start(slot: _ChatSlot, clocks: _Clocks, *, retry: bool = False) -> None:
    """Publish a new turn task an hour after the last, as a dispatch does; a
    *retry* is the ending turn's own retry, marked the way ``queue_drain`` marks it."""
    clocks.wall += 3_600.0
    clocks.mono += 3_600.0
    lineage = slot._turn_lineage_generation()
    slot.task = _running_task()  # type: ignore[assignment]
    if retry:
        slot._turn_lineage = (slot._turn_generation, lineage)
    # The turn passed the dispatch gates, so the run's stamp stays its run's.
    slot._turns_started += 1


class TestTurnStartedTs:
    def test_each_turn_of_an_open_run_projects_its_own_start(self, clocks: _Clocks) -> None:
        slot = _ChatSlot("turn-clock")
        _start(slot, clocks)
        first = clocks.wall
        slot.task = None
        _start(slot, clocks)
        row = slot.to_dict()
        assert row["run_started_ts"] == first
        assert row["turn_started_ts"] == first + 3_600.0

    def test_a_sleep_between_the_clocks_does_not_shift_the_turn_start(
        self, clocks: _Clocks
    ) -> None:
        slot = _ChatSlot("turn-sleep")
        _start(slot, clocks)
        started = clocks.wall
        clocks.wall += 3_600.0
        assert slot.to_dict()["turn_started_ts"] == started

    def test_a_turns_own_retry_keeps_the_turns_start(self, clocks: _Clocks) -> None:
        slot = _ChatSlot("turn-retry")
        _start(slot, clocks)
        started = clocks.wall
        _start(slot, clocks, retry=True)
        assert slot.to_dict()["turn_started_ts"] == started
        _start(slot, clocks, retry=True)
        assert slot.to_dict()["turn_started_ts"] == started
        _start(slot, clocks)
        assert slot.to_dict()["turn_started_ts"] == clocks.wall

    def test_no_turn_task_projects_no_turn_start(self, clocks: _Clocks) -> None:
        slot = _ChatSlot("turn-none")
        _start(slot, clocks)
        _start(slot, clocks, retry=True)
        slot.task = None
        assert slot.to_dict()["turn_started_ts"] is None
        # A send's reservation reads as running before its task lands.
        slot._turn_admission_reserved = True
        row = slot.to_dict()
        assert row["running"] is True
        assert row["turn_started_ts"] is None

    def test_a_finished_task_under_a_reservation_projects_no_turn_start(
        self, clocks: _Clocks
    ) -> None:
        slot = _ChatSlot("turn-finished")
        _start(slot, clocks)
        slot.task.done.return_value = True  # type: ignore[union-attr]
        # A send reserves the floor while the finished task still holds the slot.
        slot._turn_admission_reserved = True
        row = slot.to_dict()
        assert row["running"] is True
        assert row["turn_started_ts"] is None


def _spawn_closing_the_turn(_state, _slot, turn, *_args, **_kwargs) -> MagicMock:
    """A ``spawn_guarded_turn`` stand-in that closes the turn it is never going to run."""
    if inspect.iscoroutine(turn):
        turn.close()
    return MagicMock()


async def _drain_once(state, slot, **kwargs) -> None:
    with (
        patch.object(chat_runner, "spawn_guarded_turn", side_effect=_spawn_closing_the_turn),
        patch.object(chat_runner, "_run_chat", new=MagicMock()),
    ):
        assert await chat_runner._start_next_queued_turn(state, slot, **kwargs) is True


@pytest.mark.asyncio
@pytest.mark.parametrize(("own", "recovery_id"), [(True, "turn-a"), (False, "turn-b")])
async def test_a_drained_own_retry_keeps_its_turns_start(
    tmp_path, clocks: _Clocks, own: bool, recovery_id: str
) -> None:
    """The queue drain's own retry of the ending turn keeps that turn's start; any
    other queued turn starts the clock again."""
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("s1", origin=SlotOrigin.USER)
    slot.queue_append("first", directive_user_origin=True)
    await _drain_once(state, slot)
    started = clocks.wall
    clocks.wall += 90.0
    clocks.mono += 90.0
    meta = {TURN_ACTOR_META_KEY: "app", chat_runner._RECOVERY_TURN_META_KEY: recovery_id}
    slot.queue_insert(0, "retry", kind=SYNTHETIC_RECOVERY_KIND, meta=meta)
    await _drain_once(state, slot, predecessor_actor="app", predecessor_turn_id="turn-a")
    assert slot.turn_started_wall() == (started if own else started + 90.0)
