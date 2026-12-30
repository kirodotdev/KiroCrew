"""After an unplanned exit, an idle dashboard chat holding boot notices gets one turn.

Real ``DashboardState`` slots (``chat_test_helpers._make_state``) and the real
counts file on a tmp data home; the queue drain is a recorder that starts the turn
as the slot's own task, so no runtime starts.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_resume_all_helpers import _drain, _frames
from chat_test_helpers import _make_state

from kiro_crew import crew_pause
from kiro_crew import subagent_restart_resume as rr
from kiro_crew.constants import SUBAGENT_COMPLETION_PREFIX
from kiro_crew.dashboard import chat_resume_all as resume_all
from kiro_crew.dashboard import crash_wake as cw
from kiro_crew.dashboard import session_control, session_deliver
from kiro_crew.dashboard.chat_delivery import START_BACKGROUND_META_KEY
from kiro_crew.dashboard.chat_utils_injected_rows import AUTOMATION_NOTICE_KIND
from kiro_crew.dashboard.system_notices import is_gateway_subagent_card
from kiro_crew.testing.wait import async_wait_until

NOTICE = "[Subagent completion event]\nAgent `a1` interrupted by a gateway restart."


@pytest.fixture(autouse=True)
def _pinned_home(tmp_path, _floor_monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(home))


class _Turns:
    """The queue drain as a recorder: each start is a turn the test ends."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, takes: bool = True) -> None:
        self.started: list[str] = []
        self.wake_counts: list[int] = []
        self.metas: list[dict] = []
        self.turns: dict[str, asyncio.Future] = {}
        self.takes = takes
        self.consume = False
        self.ends_counted = 0
        monkeypatch.setattr(session_deliver, "drain_behind_waiting", self._drain)
        monkeypatch.setattr(session_control, "containment_meta", lambda _s, _slot: {"fence": 1})
        real_note = cw._note_unread

        def _note(*args):  # type: ignore[no-untyped-def]
            real_note(*args)
            self.ends_counted += 1

        monkeypatch.setattr(cw, "_note_unread", _note)

    async def _drain(self, _state, slot, ids_before):  # type: ignore[no-untyped-def]
        assert ids_before == set()
        self.wake_counts.append(rr.resumes_so_far(cw.WAKE_KEY_PREFIX + f"dashboard:{slot.key}"))
        if not self.takes:
            return False
        (entry,) = slot._queue
        assert (entry["content"], entry["kind"]) == (cw.WAKE_TEXT, AUTOMATION_NOTICE_KIND)
        self.metas.append(dict(entry.get("meta") or {}))
        slot._queue.clear()
        if self.consume:
            slot._pending_subagent_failures.clear()
        self.turns[slot.key] = asyncio.get_running_loop().create_future()
        slot.task = asyncio.ensure_future(self.turns[slot.key])
        self.started.append(slot.key)
        return True

    def end(self, key: str) -> None:
        self.turns[key].set_result(None)

    async def end_and_settle(self, state, slot) -> None:  # type: ignore[no-untyped-def]
        """End *slot*'s turn, then wait for what its end scheduled."""
        counted = self.ends_counted
        self.end(slot.key)
        # The turn's end runs the unread count; what it schedules is drained next.
        await async_wait_until(lambda: self.ends_counted > counted)
        await _drain(state)

    def running(self) -> int:
        return sum(1 for f in self.turns.values() if not f.done())


def _tab(state, name: str = "chat-7", notices: tuple[str, ...] = (NOTICE,)):  # type: ignore[no-untyped-def]
    slot = state.get_or_create_slot(name)
    slot.append("user", "spawn the fixes", "msg msg-u")
    slot.append("assistant", "Spawned 3 runs.", "msg msg-a")
    slot._pending_subagent_failures.extend(notices)
    return slot


def _cut_under_a_reminder(slot) -> None:  # type: ignore[no-untyped-def]
    """A turn a restart cut, then a reminder's turn that ran and answered after it."""
    from kiro_crew.dashboard.cut_turn import cut_turn_end
    from kiro_crew.dashboard.state import is_turn_interrupted

    slot.append("user", "and fix the docs too", "msg msg-u")
    slot.append("assistant", "I start", "msg msg-a")
    slot.append(
        "error", "The gateway restarted", "msg msg-e", meta={"kind": "gateway_restart_interruption"}
    )
    slot.append("user", "[Wake-up] note RED", "msg msg-u", meta={"inboxDeliveryId": "sch_a_1"})
    slot.append("assistant", "RED", "msg msg-a")
    assert not is_turn_interrupted(slot.messages)
    assert cut_turn_end(slot.messages) is not None


def _stop_card(slot) -> None:  # type: ignore[no-untyped-def]
    slot.append("system", "Stopped", "msg msg-sys", meta={"kind": "stop_event"})


# ── one chat ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_idle_dashboard_parent_holding_notices_takes_one_turn(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    slot = _tab(state)

    assert await cw.wake_for_notices(state, slot) is True

    assert turns.started == ["chat-7"]
    # Counted before the dispatch: a crash in between spends the wake.
    assert turns.wake_counts == [1]


def _refuse(why: str, state, slot, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    if why == "running":
        task = MagicMock()
        task.done.return_value = False
        slot.task = task
    elif why == "queued":
        slot.queue_append("an older message")
    elif why == "paused":
        monkeypatch.setattr(crew_pause, "holds_slot", lambda _slot: True)
    elif why == "resume-all-owes":
        # Resume all goes on with this chat's stopped turn first.
        monkeypatch.setattr(crew_pause, "resume_owes", lambda _slot: True)
    elif why == "stop-held":
        slot._reports_held = True
    elif why == "stop-card":
        _stop_card(slot)
        # A cut run's card below the Stop is no part of that turn.
        slot.append("assistant", NOTICE, "msg msg-a")
        assert is_gateway_subagent_card(slot.messages[-1])
    elif why == "remote":
        slot.executor = "remote"
    elif why == "no-notice":
        slot._pending_subagent_failures.clear()
    elif why == "interrupted":
        # Its own newest turn was cut: that turn is Resume's.
        slot.append("user", "and fix the docs too", "msg msg-u")
    elif why == "cut-under-a-reminder":
        _cut_under_a_reminder(slot)
    elif why in ("channel", "cron"):
        slot.linked_session_key = "slack:1700000000.000100" if why == "channel" else "cron:nightly"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why",
    [
        "running",
        "queued",
        "paused",
        "resume-all-owes",
        "stop-held",
        "stop-card",
        "remote",
        "no-notice",
        "interrupted",
        "cut-under-a-reminder",
        "channel",
        "cron",
    ],
)
async def test_a_chat_that_cannot_take_a_turn_now_is_not_woken(tmp_path, monkeypatch, why):
    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    slot = _tab(state)
    _refuse(why, state, slot, monkeypatch)

    assert await cw.wake_for_notices(state, slot) is False

    assert turns.started == [] and turns.wake_counts == []
    assert rr.resumes_so_far(cw.WAKE_KEY_PREFIX + "dashboard:chat-7") == 0


@pytest.mark.asyncio
async def test_a_wake_the_drain_refuses_leaves_nothing_queued(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch, takes=False)
    state = _make_state(tmp_path)
    slot = _tab(state)

    assert await cw.wake_for_notices(state, slot) is False

    assert turns.wake_counts == [1] and not slot._queue


def test_the_newest_turns_stop_card_is_read_past_cut_run_cards():
    card = {"role": "assistant", "content": NOTICE}
    stop = {"role": "system", "content": "Stopped", "meta": {"kind": "stop_event"}}
    reply = {"role": "assistant", "content": "Done."}
    assert cw.ended_with_stop([reply, stop, card]) is True
    assert cw.ended_with_stop([stop, reply, card]) is False
    assert cw.ended_with_stop([]) is False
    # A notice posted into the tab after the Stop (a Task Runner line) starts no turn.
    notice = {"role": "assistant", "content": "Task done", "meta": {"kind": "taskrunner_notice"}}
    assert cw.ended_with_stop([reply, stop, notice]) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("meanwhile", ["discarded", "admission"])
async def test_what_changes_during_the_count_still_refuses(tmp_path, monkeypatch, meanwhile):
    """The count awaits: a discard of the notices, or admission turned on, refuses after it."""
    from kiro_crew.shared_crew import admission_entry

    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    slot = _tab(state)
    spend, enforced = cw._spend_wake, [False]
    monkeypatch.setattr(admission_entry, "admission_enforced", lambda: enforced[0])

    def _spend(chat, notices):  # type: ignore[no-untyped-def]
        spent = spend(chat, notices)
        if meanwhile == "discarded":
            slot._pending_subagent_failures.clear()
        enforced[0] = meanwhile == "admission"
        return spent

    monkeypatch.setattr(cw, "_spend_wake", _spend)

    assert await cw.wake_for_notices(state, slot) is False
    assert turns.started == [] and not slot._queue


@pytest.mark.asyncio
async def test_a_discard_during_the_admission_check_still_refuses(tmp_path, monkeypatch):
    """The admission check awaits too: notices discarded meanwhile refuse the wake."""
    from kiro_crew.shared_crew import admission_entry

    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    slot = _tab(state)

    def _enforced():  # type: ignore[no-untyped-def]
        slot._pending_subagent_failures.clear()
        return False

    monkeypatch.setattr(admission_entry, "admission_enforced", _enforced)

    assert await cw.wake_for_notices(state, slot) is False
    assert turns.started == [] and not slot._queue


# ── the caps ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_chat_is_woken_at_most_twice_a_day(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch)
    turns.consume = False
    state = _make_state(tmp_path)
    slot = _tab(state, notices=("n1", "n2", "n3"))

    for _ in range(cw.MAX_CRASH_WAKES):
        assert await cw.wake_for_notices(state, slot) is True
        await turns.end_and_settle(state, slot)
        slot._pending_subagent_failures[:] = [f"fresh-{len(turns.started)}"]
    assert await cw.wake_for_notices(state, slot) is False

    assert turns.wake_counts == [1, 2]


@pytest.mark.asyncio
async def test_an_unreadable_counts_file_reads_as_spent(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    slot = _tab(state)
    rr.counts_path().mkdir(parents=True)  # a directory: every read raises

    assert await cw.wake_for_notices(state, slot) is False
    assert turns.wake_counts == []


@pytest.mark.asyncio
async def test_a_notice_the_woken_turn_left_unread_is_woken_at_most_twice(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    first, second = _tab(state, "first"), _tab(state, "second")

    for slot in (first, second):
        assert await cw.wake_for_notices(state, slot) is True
        await turns.end_and_settle(state, slot)
    # Each turn ended with the notice put back unread: two attempts spent on it.
    assert rr.resumes_so_far(cw.notice_key(NOTICE)) == 2
    third = _tab(state, "third")
    assert await cw.wake_for_notices(state, third) is False


@pytest.mark.asyncio
async def test_a_notice_the_woken_turn_read_is_not_counted(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch)
    turns.consume = True
    state = _make_state(tmp_path)
    slot = _tab(state)

    assert await cw.wake_for_notices(state, slot) is True
    await turns.end_and_settle(state, slot)

    assert rr.resumes_so_far(cw.notice_key(NOTICE)) == 0
    counts = json.loads(rr.counts_path().read_text(encoding="utf-8"))
    assert set(counts) == {cw.WAKE_KEY_PREFIX + "dashboard:chat-7"}


# ── the wake entry of Resume all ─────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_wake_entry_picks_idle_dashboard_parents_holding_notices(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    _tab(state, "a")
    _tab(state, "b")
    _tab(state, "quiet", notices=())
    busy = _tab(state, "busy")
    busy._turn_admission_reserved = True
    interrupted = state.get_or_create_slot("interrupted")
    interrupted.append("user", "cut short", "msg msg-u")
    frames = _frames(state)
    parents = frozenset(
        {f"dashboard:{n}" for n in ("a", "b", "quiet", "busy", "interrupted", "gone")}
        | {"cron:nightly", "subagent:p1"}
    )

    status, body = resume_all.start_resume_all(state, {"app": ""}, wakes=parents, user_origin=False)
    assert (status, body["total"]) == (202, 2)
    await async_wait_until(lambda: len(turns.started) == 2)
    for key in ("a", "b"):
        turns.end(key)
    await _drain(state)

    assert turns.started == ["a", "b"]
    ((_event, outcome),) = [c.args for c in frames.call_args_list]
    assert outcome["resumed"] == ["a", "b"] and outcome["skipped"] == []
    assert not interrupted._queue, "an interrupted chat is Resume's, not the wake's"


@pytest.mark.asyncio
async def test_a_chat_whose_own_turn_was_cut_is_not_picked_even_holding_notices(
    tmp_path, monkeypatch
):
    _Turns(monkeypatch)
    state = _make_state(tmp_path)
    _tab(state, "idle")
    cut = _tab(state, "cut")
    cut.append("user", "and fix the docs too", "msg msg-u")
    _cut_under_a_reminder(_tab(state, "under"))

    picked = cw.collect_wake_candidates(
        state, {"dashboard:idle", "dashboard:cut", "dashboard:under"}
    )

    assert [name for name, _slot in picked] == ["idle"]


@pytest.mark.asyncio
async def test_a_wake_run_marks_no_chat_waiting_and_tags_its_outcome(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    # One past the bound, so one candidate is still undispatched while the others run.
    names = [f"s{i}" for i in range(resume_all.RESUME_ALL_MAX_RUNNING + 1)]
    for i, name in enumerate(names):
        _tab(state, name, notices=(f"{NOTICE} ({i})",))
    frames = _frames(state)
    parents = frozenset(f"dashboard:{name}" for name in names)

    status, _body = resume_all.start_resume_all(state, {"app": ""}, wakes=parents)
    assert status == 202
    assert resume_all.waiting_names(state) == frozenset()
    refused = resume_all.start_resume_all(state, {"app": ""})
    assert refused[0] == 409 and refused[1]["wake"] is True
    await async_wait_until(lambda: turns.started == names[:-1])
    assert resume_all.waiting_names(state) == frozenset(), "a wake's chats are not cut turns"
    for name in names:
        await async_wait_until(lambda: name in turns.started)
        turns.end(name)
    await _drain(state)

    ((_event, outcome),) = [c.args for c in frames.call_args_list]
    assert outcome["wake"] is True
    assert all(meta[START_BACKGROUND_META_KEY] is True for meta in turns.metas)


@pytest.mark.asyncio
async def test_the_wake_entry_keeps_the_bound_and_the_one_run_409(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    count, bound = resume_all.RESUME_ALL_MAX_RUNNING + 2, resume_all.RESUME_ALL_MAX_RUNNING
    for i in range(count):
        # A notice of its own each: one shared notice would meet its own cap first.
        _tab(state, f"s{i}", notices=(f"{NOTICE} ({i})",))
    _frames(state)
    parents = frozenset(f"dashboard:s{i}" for i in range(count))

    sems: list[asyncio.Semaphore] = []

    class _Recorded(asyncio.Semaphore):
        def __init__(self, value: int = 1) -> None:
            super().__init__(value)
            if value == bound:  # the run's permits, not another caller's semaphore
                sems.append(self)

    monkeypatch.setattr(resume_all.asyncio, "Semaphore", _Recorded)
    status, _body = resume_all.start_resume_all(state, {"app": ""}, wakes=parents)
    assert status == 202
    assert resume_all.start_resume_all(state, {"app": ""}, wakes=parents)[0] == 409
    await async_wait_until(lambda: len(turns.started) == bound)
    # Every candidate past the bound is parked on the run's permits, none spare.
    await async_wait_until(
        lambda: len(sems) == 1 and len(sems[0]._waiters or ()) == count - bound,
        describe=lambda: [len(s._waiters or ()) for s in sems],
    )
    assert sems[0].locked()
    assert turns.running() == bound, "no more than the bound at once"
    for i in range(count):
        turns.end(f"s{i}")
        await async_wait_until(lambda: len(turns.started) == min(count, bound + i + 1))
        assert turns.running() <= bound
    await _drain(state)
    assert turns.started == [f"s{i}" for i in range(count)]


@pytest.mark.asyncio
async def test_a_shared_crew_under_admission_wakes_nothing(tmp_path, monkeypatch):
    from kiro_crew.shared_crew import admission_entry

    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    _tab(state)
    started = MagicMock()
    monkeypatch.setattr(admission_entry, "admission_enforced", lambda: True)
    monkeypatch.setattr(resume_all, "start_resume_all", started)

    await cw.wake_after_crash(state, frozenset({"dashboard:chat-7"}))

    started.assert_not_called()
    assert turns.started == []


@pytest.mark.asyncio
async def test_the_crash_wake_goes_through_the_resume_all_entry(tmp_path, monkeypatch):
    turns = _Turns(monkeypatch)
    state = _make_state(tmp_path)
    _tab(state)
    _frames(state)
    entry = AsyncMock()
    real = resume_all.start_resume_all

    def _spy(*args, **kwargs):  # type: ignore[no-untyped-def]
        entry(*args, **kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(resume_all, "start_resume_all", _spy)
    cw.schedule_crash_wakes(state, {"dashboard:chat-7"})
    await async_wait_until(lambda: turns.started == ["chat-7"])
    turns.end("chat-7")
    await _drain(state)

    assert entry.call_args.kwargs["wakes"] == frozenset({"dashboard:chat-7"})
    assert entry.call_args.kwargs["user_origin"] is False


def test_the_completion_prefix_the_notice_fixture_uses_is_the_real_one():
    assert NOTICE.startswith(SUBAGENT_COMPLETION_PREFIX)
