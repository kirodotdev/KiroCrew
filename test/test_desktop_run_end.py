"""When the desktop agent's run is over, and what its one Stop ends.

The hold runs on fakes, the chat is a real slot, and the one read of the chat's spawn tree
and its stop are stand-ins (the real ones: ``test_subagent_spawn_tree.py``).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew import crew_pause
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent.hold import (
    REASON_DONE,
    REASON_UNREADABLE,
    RUN_IDLE,
    RUN_PAUSED,
    RUN_RUNNING,
    RUN_STOPPED,
    Hold,
)
from kiro_crew.constants import SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard import desktop_run_end, stop_report_hold
from kiro_crew.dashboard.chat_utils_injected_rows import (
    APPROVAL_ANSWERED_PROMPT_KIND,
    SUBAGENT_COMPLETION_KIND,
)
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
from kiro_crew.dashboard.state_parts.slot_directory import SlotOrigin
from kiro_crew.subagent_manager import spawn_tree
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until


class _Tree:
    """The sub-agent manager's one read of a chat's spawn tree, and its stop. ``runs``: id ->
    (root, stubborn): how many passes of a stop it outlives."""

    def __init__(self) -> None:
        self.runs: dict[str, tuple[str, int]] = {}
        self.broken = False
        self.looks = 0
        self.passes = 0
        self.roots: list[str] = []

    async def at_work(self, _manager: Any, root: str) -> set[str]:
        self.looks += 1
        await asyncio.sleep(0)
        if self.broken:
            raise RuntimeError("store")
        return {run for run, (of, _left) in self.runs.items() if of == root}

    def press(self, _manager: Any, root: str) -> Any:
        """A stand-in of ``TreeStop``: owns ids, and looks at them."""
        stop = SimpleNamespace(closed=False)
        owned = {run for run, (of, _left) in self.runs.items() if of == root}
        self.roots.append(root)

        async def look() -> bool:
            self.passes += 1
            found = await self.at_work(None, root)
            owned.update(() if stop.closed else found)
            left = found & owned
            for run in left:
                of, stubborn = self.runs[run]
                if stubborn:
                    self.runs[run] = (of, stubborn - 1)
                else:
                    del self.runs[run]
            return not left

        stop.look, stop.ids = look, owned
        stop.close = lambda: setattr(stop, "closed", True)
        return stop


class _State:
    def __init__(self) -> None:
        self.subagents: Any = object()
        self.sessions = None
        self._slots: dict[str, _ChatSlot] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()

    def push_slots_update(self) -> None:
        pass


@pytest.fixture
def clock() -> list[float]:
    return [50.0]


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch, clock: list[float]) -> Iterator[Hold]:
    fresh = Hold(idle_reader=lambda _t: 3600.0, frontmost=lambda _p: True, clock=lambda: clock[0])
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    monkeypatch.setattr(desktop_run_end, "WATCH_SECS", 0.0)
    monkeypatch.setattr(desktop_run_end, "STOP_RETRY_SECS", 0.0)
    yield fresh
    fresh.reset()


@pytest.fixture
def desk(held: Hold, clock: list[float], monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    tree = _Tree()
    monkeypatch.setattr(spawn_tree, "tree_at_work", tree.at_work)
    monkeypatch.setattr(spawn_tree, "TreeStop", tree.press)
    state = _State()
    slot = _ChatSlot("desk-1")
    slot._origin = SlotOrigin.DESKTOP_AGENT
    state._slots[slot.key] = slot
    key = effective_session_key(slot)
    held.start_run(key)
    return SimpleNamespace(state=state, slot=slot, key=key, tree=tree, hold=held, clock=clock)


async def _over(desk: SimpleNamespace, reason: str = REASON_DONE) -> None:
    await async_wait_until(
        lambda: not desk.hold.snapshot().turn_open, describe=lambda: "the run's end"
    )
    assert (desk.hold.snapshot().state, desk.hold.snapshot().reason) == (RUN_IDLE, reason)


async def _watched(desk: SimpleNamespace) -> None:
    """The watch has gone round more often than it needs to end a run with nothing left."""
    clock, start = desk.rounds, desk.rounds.count
    await async_wait_until(
        lambda: clock.count > start + desktop_run_end.WATCH_LOOKS + 1,
        describe=lambda: f"the watch's rounds, {clock.count - start} so far",
    )


@pytest.fixture
def rounds(desk: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Counts the watch's rounds: each one starts with its sleep."""
    clock = SimpleNamespace(count=0)

    async def sleep(_secs: float) -> None:
        clock.count += 1
        await asyncio.tasks.sleep(0)

    monkeypatch.setattr(desktop_run_end, "asyncio", _Asyncio(sleep))
    desk.rounds = clock
    return clock


class _Asyncio:
    """``asyncio`` as the module under test sees it, with a sleep that is counted."""

    def __init__(self, sleep: Any) -> None:
        self.sleep = sleep

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)


@pytest.mark.asyncio
async def test_a_turn_with_no_helper_left_ends_the_run(desk) -> None:
    await desktop_run_end.turn_over(desk.state, desk.slot)
    await _over(desk)
    assert not desk.state._background_tasks


@pytest.mark.asyncio
async def test_the_run_goes_on_while_a_helper_has_work_and_then_ends(desk, rounds) -> None:
    desk.tree.runs["a"] = (desk.key, 0)
    await desktop_run_end.turn_over(desk.state, desk.slot)
    assert desk.hold.snapshot().helpers and desk.hold.snapshot().state == RUN_RUNNING
    # The reporting turn's end finds the other one: still one watch.
    await desktop_run_end.turn_over(desk.state, desk.slot)
    assert len(desk.state._background_tasks) == 1
    await _watched(desk)
    assert desk.hold.snapshot().turn_open
    desk.tree.runs.clear()
    await _over(desk)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "left",
    [
        "delivering",
        "queued report",
        "queued answer",
        "summary under way",
        "summary owed",
        "summary asked again",
    ],
)
async def test_the_report_of_the_helpers_is_work_of_the_run(desk, rounds, left: str) -> None:
    if left == "delivering":
        desk.slot._subagent_deliveries_inflight = 1
    elif left == "queued report":
        desk.slot.queue_append("done", kind=SUBAGENT_COMPLETION_KIND)
    elif left == "queued answer":
        desk.slot.queue_append("approved", kind=APPROVAL_ANSWERED_PROMPT_KIND)
    elif left == "summary under way":
        desk.slot._synthesis_inflight = True
    elif left == "summary asked again":
        desk.slot._synthesis_recheck = asyncio.get_running_loop().create_future()
    else:
        desk.slot._pending_synthesis = True
    await desktop_run_end.turn_over(desk.state, desk.slot)
    assert desk.hold.snapshot().helpers
    # The turn that reports: the watch waits for its end, which asks again.
    turn = asyncio.get_running_loop().create_future()
    desk.slot._task = turn  # type: ignore[assignment]
    desk.slot._subagent_deliveries_inflight = 0
    desk.slot._queue.clear()
    desk.slot._synthesis_inflight = desk.slot._pending_synthesis = False
    desk.slot._synthesis_recheck = None
    await _watched(desk)
    assert desk.hold.snapshot().turn_open
    desk.slot._task = None
    turn.cancel()
    await desktop_run_end.turn_over(desk.state, desk.slot)
    await _over(desk)


@pytest.mark.asyncio
async def test_a_card_the_turn_went_on_without_is_work_of_the_run(desk, rounds) -> None:
    """The answer can come long after the turn: until then the run has its desktop and its
    Stop, and the call the person approves finds a run to act in."""
    desk.slot._deferred_approvals["r1"] = object()  # type: ignore[assignment]
    await desktop_run_end.turn_over(desk.state, desk.slot)
    run = desk.hold.snapshot()
    assert run.helpers and run.state == RUN_RUNNING
    await _watched(desk)
    # Answered: the agent is still to be told.
    desk.slot._deferred_approvals.clear()
    desk.slot._card_answers_out = 1
    await _watched(desk)
    assert desk.hold.snapshot().turn_open
    # In the queue, where a sign-in can hold it: the approved call still needs its run.
    desk.slot._card_answers_out = 0
    desk.slot.queue_append("approved", kind=APPROVAL_ANSWERED_PROMPT_KIND)
    await _watched(desk)
    assert desk.hold.snapshot().turn_open
    # Told, or a plain no that starts no turn. The yes that is kept for its hour is no work.
    desk.slot._queue.clear()
    desk.slot._late_answers["call"] = object()  # type: ignore[assignment]
    await _over(desk)


@pytest.mark.asyncio
async def test_a_run_set_aside_at_its_card_ends_once_nothing_of_it_is_left(desk, rounds) -> None:
    desk.slot._deferred_approvals["r1"] = object()  # type: ignore[assignment]
    await desktop_run_end.turn_over(desk.state, desk.slot)
    mine = desk.hold.snapshot().run_id
    other = desk.hold.start_run("dashboard:desk-2", past=mine)
    await _watched(desk)
    assert desk.hold.is_aside(desk.key)
    desk.slot._deferred_approvals.clear()  # a plain no, which starts no turn
    await async_wait_until(lambda: not desk.hold.is_open(mine), describe=lambda: "its end")
    assert desk.hold.snapshot() == other, "and the other one goes on"
    await async_wait_until(lambda: not desk.state._background_tasks, describe=lambda: "no watch")


@pytest.mark.asyncio
async def test_another_may_go_before_a_running_run_at_its_card_alone(desk) -> None:
    agent = SimpleNamespace(state=desk.state, hold=desk.hold, run_slot=lambda _run: desk.slot)
    assert await desktop_run_end.run_at_card(agent) == 0
    desk.slot._deferred_approvals["r1"] = SimpleNamespace(future=asyncio.Future())
    waits = desk.hold.turn_left_helpers(desk.hold.snapshot().run_id).run_id
    assert await desktop_run_end.run_at_card(agent) == waits
    desk.hold.pause()
    assert await desktop_run_end.run_at_card(agent) == 0
    desk.hold.resume()
    assert await desktop_run_end.run_at_card(agent) == waits
    desk.hold.stop(ending=True)
    assert await desktop_run_end.run_at_card(agent) == 0


@pytest.mark.asyncio
async def test_a_stop_on_the_chat_page_ends_the_run_with_a_card_open(desk) -> None:
    desk.slot._deferred_approvals["r1"] = object()  # type: ignore[assignment]
    await desktop_run_end.turn_over(desk.state, desk.slot)
    stop_report_hold.hold(desk.state, desk.slot)
    assert not desk.hold.snapshot().turn_open


@pytest.mark.asyncio
@pytest.mark.parametrize("kept", ["summary", "report"])
async def test_what_only_the_persons_next_turn_starts_does_not_keep_the_run(desk, kept) -> None:
    """A summary whose store stayed unreadable, or a report behind a sign-in."""
    if kept == "summary":
        desk.slot._pending_synthesis = True
    else:
        desk.slot.queue_append("a finished", kind=SUBAGENT_COMPLETION_KIND)
    await desktop_run_end.turn_over(desk.state, desk.slot)
    await _over(desk)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["at the turn's end", "later", "while paused"])
async def test_helpers_nobody_can_read_end_the_run_and_it_says_so(desk, when: str) -> None:
    desk.tree.runs["a"] = (desk.key, 0)
    desk.tree.broken = when == "at the turn's end"
    await desktop_run_end.turn_over(desk.state, desk.slot)
    if when == "while paused":
        desk.hold.pause()
    desk.tree.broken = True
    await _over(desk, REASON_UNREADABLE)
    assert desk.hold.refusal_for("computer_click", desk.key) == hold_mod.REFUSAL_NOT_RUNNING


def test_only_the_last_runs_that_lost_their_helpers_are_told_apart() -> None:
    hold, ids = hold_mod.Hold(), []
    for _ in range(hold_mod.LOST_KEPT + 1):
        ids.append(hold.start_run("dashboard:desk").run_id)
        hold.turn_ended("dashboard:desk", reason=REASON_UNREADABLE, run_id=ids[-1])
    assert [hold.was_lost(run_id) for run_id in ids] == [False] + [True] * hold_mod.LOST_KEPT


@pytest.mark.asyncio
async def test_a_stop_on_the_chat_page_or_a_closed_chat_ends_the_run(desk) -> None:
    desk.tree.runs["a"] = (desk.key, 0)
    turn = _turn(desk)
    stop_report_hold.hold(desk.state, desk.slot)
    assert desk.hold.snapshot().turn_open
    turn.set_result(None)
    await desktop_run_end.turn_over(desk.state, desk.slot)
    await _over(desk)
    desk.slot._reports_held = False
    # With no turn to end it is over at the press: the next message ends that hold.
    desk.hold.start_run(desk.key)
    await desktop_run_end.turn_over(desk.state, desk.slot)
    stop_report_hold.hold(desk.state, desk.slot)
    assert not desk.hold.snapshot().turn_open
    desk.slot._reports_held = False
    desk.hold.start_run(desk.key)
    await desktop_run_end.turn_over(desk.state, desk.slot)
    assert desk.hold.snapshot().helpers
    desk.state._slots.clear()
    await _over(desk)


@pytest.mark.asyncio
async def test_a_run_of_an_older_panel_ends_with_its_turn(desk) -> None:
    """That panel would show no Stop while the helpers work on."""
    desk.tree.runs["a"] = (desk.key, 0)
    desk.hold.start_run(desk.key, ends_with_turn=True)
    await desktop_run_end.turn_over(desk.state, desk.slot)
    await _over(desk)


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["the turn", "its helpers"])
async def test_computer_use_turned_off_closes_the_run_with_its_work(desk, when: str) -> None:
    """Else every caller that no transport attests stays a desktop caller (``identity``)."""
    desk.tree.runs["a"] = (desk.key, 0)
    if when == "its helpers":
        await desktop_run_end.turn_over(desk.state, desk.slot)
    desk.hold.computer_use_off()
    if when == "the turn":
        await desktop_run_end.turn_over(desk.state, desk.slot)
    await async_wait_until(lambda: not desk.hold.snapshot().turn_open, describe=lambda: "its end")
    assert desk.hold.snapshot().state == RUN_STOPPED


@pytest.mark.asyncio
async def test_another_chats_turn_and_helpers_move_nothing(desk) -> None:
    other = _ChatSlot("chat-2")
    desk.state._slots[other.key] = other
    desk.tree.runs["x"] = (effective_session_key(other), 0)
    await desktop_run_end.turn_over(desk.state, other)
    assert desk.hold.snapshot().state == RUN_RUNNING and not desk.hold.snapshot().helpers
    await desktop_run_end.turn_over(desk.state, desk.slot)
    await _over(desk)


@pytest.mark.asyncio
async def test_a_paused_run_stays_paused_until_its_helpers_are_gone(desk) -> None:
    desk.tree.runs["a"] = (desk.key, 0)
    await desktop_run_end.turn_over(desk.state, desk.slot)
    desk.hold.pause()
    desk.tree.runs.clear()
    await async_wait_until(lambda: not desk.hold.snapshot().turn_open, describe=lambda: "the watch")
    assert desk.hold.snapshot().state == RUN_PAUSED


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", ["a report is on its way", "a turn runs"])
async def test_unreadable_work_ends_the_run_whatever_else_goes_on(desk, busy: str) -> None:
    desk.tree.runs["a"] = (desk.key, 0)
    await desktop_run_end.turn_over(desk.state, desk.slot)
    if busy == "a turn runs":
        turn = asyncio.get_running_loop().create_future()
        desk.slot._task = turn  # type: ignore[assignment]
    else:
        desk.slot._subagent_deliveries_inflight = 1
    desk.tree.broken = True
    looks = desk.tree.looks
    await _over(desk, REASON_UNREADABLE)
    assert desk.tree.looks == looks + 1  # once is enough: it is no quiet look
    desk.slot._task = None


# ── the one Stop ──


class _Stops:
    """The slot stop path: what it was asked, and what the turn does as it is stopped."""

    def __init__(self) -> None:
        self.asked: list[bool] = []
        self.spared: list[set[str]] = []
        self.pressed_at: set[float] = set()
        self.answer: Any = {"ok": True}
        self.during: Any = lambda _slot: None

    async def __call__(self, _state: Any, slot: Any, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["source"] == "desktop_agent"
        self.asked.append(kwargs["escalate"])
        self.spared.append(kwargs["spare"])
        self.pressed_at.add(kwargs["pressed_at"])
        self.during(slot)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def stops(monkeypatch: pytest.MonkeyPatch) -> _Stops:
    from kiro_crew.dashboard import chat_handlers

    seen = _Stops()
    monkeypatch.setattr(chat_handlers, "stop_slot_turn", seen)
    return seen


def _press(desk: SimpleNamespace, slot: Any = None) -> desktop_run_end.RunStop:
    run = desk.hold.stop(ending=True)
    return desktop_run_end.RunStop(desk.state, run, slot or desk.slot)


def _turn(desk: SimpleNamespace) -> Any:
    """A turn of the chat; ``set_result`` ends it."""
    turn = asyncio.get_running_loop().create_future()
    turn.add_done_callback(lambda done: _leave(desk.slot, done))
    desk.slot._task = turn  # type: ignore[assignment]
    desk.slot._turns_started += 1
    return turn


def _leave(slot: Any, done: Any) -> None:
    if slot._task is done:
        slot._task = None


async def _more_looks(desk: SimpleNamespace) -> None:
    passes = desk.tree.passes
    await async_wait_until(lambda: desk.tree.passes > passes + 3, describe=lambda: "more looks")


@pytest.mark.asyncio
async def test_stop_ends_every_helper_and_no_report_starts_a_turn(desk, stops) -> None:
    turn = _turn(desk)

    def during(slot: Any) -> None:
        # What the turn asked for just before it stopped, and what that reported.
        desk.tree.runs["late"] = (desk.key, 0)
        slot.queue_append("late finished", kind=SUBAGENT_COMPLETION_KIND)
        turn.set_result(None)

    stops.during = during
    desk.tree.runs |= {"a": (desk.key, 0), "other": ("dashboard:chat-9", 0)}
    desk.slot.queue_append("a finished", kind=SUBAGENT_COMPLETION_KIND)
    desk.slot.queue_append("and then this", kind="")
    desk.slot._pending_synthesis = True
    stop = _press(desk)
    # Taken in the moment of the press, so no turn that starts next can release them.
    assert [item["content"] for item in desk.slot._queue] == ["and then this"]
    assert not desk.slot._pending_synthesis
    await asyncio.wait_for(stop.work, timeout=30)
    assert stops.asked == [True] and set(desk.tree.runs) == {"other"}
    assert [item["content"] for item in desk.slot._queue] == ["and then this"]
    assert not desk.slot._held_reports
    run = desk.hold.snapshot()
    assert (run.state, run.helpers, run.turn_open) == (RUN_STOPPED, False, False)


@pytest.mark.asyncio
async def test_a_stop_is_over_as_soon_as_its_turn_is(desk, stops, monkeypatch) -> None:
    """A turn saves how it ended before it is gone, so the first look always comes too early."""
    monkeypatch.setattr(desktop_run_end, "STOP_RETRY_SECS", FALLBACK_TIMEOUT_SECS)
    turn = _turn(desk)
    stop = _press(desk)
    await async_wait_until(lambda: desk.tree.passes > 1, describe=lambda: "a look at the turn")
    turn.set_result(None)
    await asyncio.wait_for(stop.work, timeout=FALLBACK_TIMEOUT_SECS / 2)
    assert not desk.hold.snapshot().helpers


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why", ["it takes long", "its cancel fails", "nobody can read", "the turn's stop fails"]
)
async def test_a_stop_goes_on_until_nothing_is_left(desk, stops, why: str) -> None:
    turn = None
    if why == "it takes long":
        turn = _turn(desk)
    elif why == "its cancel fails":
        desk.tree.runs["a"] = (desk.key, 10**9)
    elif why == "nobody can read":
        desk.tree.broken = True
    else:
        turn = _turn(desk)
        stops.answer = OSError("no such session")
    stop = _press(desk)
    await _more_looks(desk)
    # It says that it still stops, and the run's own turn end changes nothing.
    await desktop_run_end.turn_over(desk.state, desk.slot)
    desk.hold.turn_ended(desk.key)
    run = desk.hold.snapshot()
    assert (run.state, run.as_payload()["helpers"]) == (RUN_STOPPED, True)
    # Tried again only where it was not taken, and never as a second press.
    assert stops.asked[0] is True and not any(stops.asked[1:])
    assert bool(stops.asked[1:]) is (why == "the turn's stop fails")
    desk.tree.runs = {run: (of, 0) for run, (of, _left) in desk.tree.runs.items()}
    desk.tree.broken = False
    if turn is not None:
        turn.set_result(None)
    await asyncio.wait_for(stop.work, timeout=30)
    assert not desk.tree.runs and not desk.hold.snapshot().helpers


@pytest.mark.asyncio
async def test_a_compaction_is_waited_out_and_never_cut_by_one_press(
    desk, stops, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_handlers

    compacting = [True]
    monkeypatch.setattr(chat_handlers, "_compaction_in_flight", lambda _state, _key: compacting[0])
    turn = _turn(desk)
    stops.answer = {"ok": True, "compacting": True}
    stop = _press(desk)
    await _more_looks(desk)
    assert stops.asked == [True]
    compacting[0], stops.answer = False, {"ok": True}
    stops.during = lambda _slot: turn.set_result(None)
    await asyncio.wait_for(stop.work, timeout=30)
    assert stops.asked == [True, False]


@pytest.mark.asyncio
async def test_a_second_press_is_for_the_same_turn_and_the_same_work(desk, stops) -> None:
    turn = _turn(desk)
    desk.slot.queue_append("before the press", kind="")
    stop = _press(desk)
    await _more_looks(desk)
    after = desk.slot.queue_append("after the press", kind="")
    stop.press_again()
    await async_wait_until(lambda: len(stops.asked) == 2, describe=lambda: "the second press")
    assert stops.asked == [True, True] and len(desk.tree.roots) == 1
    # A message the chat took after the first press is no part of what that stops.
    assert stops.spared == [set(), {after}] and len(stops.pressed_at) == 1
    turn.set_result(None)
    await asyncio.wait_for(stop.work, timeout=30)


@pytest.fixture
def drained(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from kiro_crew.dashboard.handlers import crew_pause as pause_routes

    slots: list[str] = []

    async def drain(_state: Any, slot: Any) -> str:
        assert not crew_pause.holds_slot(slot)
        slots.append(slot.key)
        return "drained"

    monkeypatch.setattr(pause_routes, "drain_held_queue", drain)
    return slots


@pytest.mark.asyncio
async def test_the_chat_waits_for_the_stop_and_then_goes_on(desk, stops, drained) -> None:
    desk.tree.runs["a"] = (desk.key, 10**9)
    stop = _press(desk)
    assert crew_pause.holds_slot(desk.slot)
    desk.slot.queue_append("my own words", kind="")
    await _more_looks(desk)
    assert crew_pause.holds_slot(desk.slot) and drained == []
    desk.tree.runs["a"] = (desk.key, 0)
    await asyncio.wait_for(stop.work, timeout=30)
    await async_wait_until(lambda: drained == ["desk-1"], describe=lambda: "the queue's start")


@pytest.mark.asyncio
async def test_a_stop_that_cannot_finish_lets_the_chat_go(
    desk, stops, drained, monkeypatch
) -> None:
    monkeypatch.setattr(desktop_run_end, "STOP_KEEP_SECS", 0.0)
    desk.tree.broken = True
    stop = _press(desk)
    desk.slot.queue_append("my own words", kind="")
    await async_wait_until(lambda: drained == ["desk-1"], describe=lambda: "the queue's start")
    # The run still says that it stops, and what the chat starts now is none of the Stop's.
    assert desk.hold.snapshot().helpers and not stop.work.done()
    desk.tree.runs["theirs"] = (desk.key, 0)
    desk.slot.queue_append("theirs finished", kind=SUBAGENT_COMPLETION_KIND)
    desk.tree.broken = False
    await asyncio.wait_for(stop.work, timeout=30)
    assert set(desk.tree.runs) == {"theirs"} and len(desk.slot._queue) == 2


@pytest.mark.asyncio
async def test_the_press_takes_the_notice_of_a_result_that_was_not_delivered(desk, stops) -> None:
    failed = f"{SUBAGENT_COMPLETION_PREFIX}\nAgent `abc12345` failed: result delivery failed"
    desk.slot._pending_subagent_failures += [failed, "The session restarted"]
    await asyncio.wait_for(_press(desk).work, timeout=30)
    assert desk.slot._pending_subagent_failures == ["The session restarted"]


@pytest.mark.asyncio
async def test_a_closed_chats_helpers_are_stopped_and_no_other_chat(desk, stops) -> None:
    desk.state._slots.clear()
    other = _ChatSlot("desk-2")
    desk.state._slots[other.key] = other
    desk.tree.runs |= {"a": (desk.key, 0), "b": (effective_session_key(other), 0)}
    run = desk.hold.stop(ending=True)
    stop = desktop_run_end.RunStop(
        desk.state, run, desktop_run_end.slot_of(desk.state, run.session_key)
    )
    await asyncio.wait_for(stop.work, timeout=30)
    assert set(desk.tree.runs) == {"b"} and stops.asked == []
    assert desk.tree.roots == [desk.key]
