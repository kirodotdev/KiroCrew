"""The waiting-chat scan is its own task of the start, and a closing chat is not resumed."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import work_ledger_helpers
from test_transient_resume import saves  # noqa: F401 - an autouse fixture
from test_transient_resume import PERSON, _die, _died_slot, _state

from kiro_crew.dashboard import transient_resume as tr
from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.testing.wait import await_until, finished

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home


def _start_with(monkeypatch, slots: list[Any], *, orphans: Any, batch: Any) -> Any:
    """A gateway start's state with *slots* waiting; the start's other steps stubbed."""
    from kiro_crew.dashboard import chat_resume_all, work_dispatch_batch

    for slot in slots:
        _die(_state(slot), slot)
    state = _state(*slots)
    state._background_tasks = set()
    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", AsyncMock())
    monkeypatch.setattr(
        chat_resume_all, "collect_interrupted_idle", lambda *_a, **_k: [(s.key, s) for s in slots]
    )
    monkeypatch.setattr(wr, "_session_key", lambda _s: PERSON)
    monkeypatch.setattr(worker_orphans, "report_orphans", orphans)
    monkeypatch.setattr(work_dispatch_batch, "restart_unstarted", batch)
    return state


async def _settled(state: Any) -> None:
    """Every task the start left in the state's background set, finished (bounded);
    the resume timer's own loop is not one of them (it waits for the due time)."""
    timer = getattr(getattr(state, "_worker_recovery", None), "task", None)
    tasks = [t for t in list(state._background_tasks) if t is not timer]
    await await_until(asyncio.gather(*tasks, return_exceptions=True), what="the start's tasks")


@pytest.mark.parametrize("raising", ["report_orphans", "restart_unstarted"])
def test_a_raise_in_the_start_does_not_skip_the_scan(monkeypatch, raising) -> None:
    boom = AsyncMock(side_effect=RuntimeError("boom"))
    ok = AsyncMock(return_value=0)
    slots = [_died_slot(f"chat-{i}") for i in range(2)]
    state = _start_with(
        monkeypatch,
        slots,
        orphans=boom if raising == "report_orphans" else ok,
        batch=boom if raising == "restart_unstarted" else ok,
    )

    async def main() -> wr._Recovery:
        if raising == "report_orphans":  # logged: the start pass still runs after it
            await wr.resume_after_start(state)
        else:
            with pytest.raises(RuntimeError):
                await wr.resume_after_start(state)
        await _settled(state)
        rec = wr.recovery(state)
        if rec.task:
            rec.task.cancel()
        return rec

    assert sorted(asyncio.run(main()).due) == ["chat-0", "chat-1"]
    assert ok.await_count == 1  # the other step ran


def test_a_raising_scan_leaves_the_start_and_the_workers(monkeypatch) -> None:
    async def broken(*_a: Any) -> None:
        raise RuntimeError("scan failed")

    orphans, batch = AsyncMock(return_value=0), AsyncMock()
    slot = _died_slot("chat-w")
    state = _start_with(monkeypatch, [slot], orphans=orphans, batch=batch)
    monkeypatch.setattr(tr, "reschedule_after_start", broken)
    monkeypatch.setattr(wr, "is_bound", lambda _k: True)
    monkeypatch.setattr(wr, "open_item", lambda _k: ("conductor", "item", object()))

    async def main() -> wr._Recovery:
        await wr.resume_after_start(state)
        await _settled(state)
        rec = wr.recovery(state)
        if rec.task:
            rec.task.cancel()
        return rec

    rec = asyncio.run(main())
    assert orphans.await_count == 1 and batch.await_count == 1
    assert rec.due["chat-w"][1] == "restart"  # the worker resumes


def test_the_orphan_grace_does_not_delay_the_scan(monkeypatch) -> None:
    """The scan schedules the waiting chat while report_orphans is still parked."""
    scheduled, release = asyncio.Event(), asyncio.Event()

    async def parked(_state: Any) -> int:
        await release.wait()  # stands in for the 60 s orphan grace
        return 0

    real = tr._schedule

    def schedule(*args: Any) -> None:
        real(*args)
        scheduled.set()

    slot = _died_slot()
    state = _start_with(monkeypatch, [slot], orphans=parked, batch=AsyncMock())
    monkeypatch.setattr(tr, "_schedule", schedule)

    async def main() -> bool:
        start = asyncio.ensure_future(wr.resume_after_start(state))
        try:
            await await_until(scheduled, what="the resume scheduled")
            return not start.done()
        finally:
            release.set()
            await start
            await _settled(state)
            rec = wr.recovery(state)
            if rec.task:
                rec.task.cancel()

    assert asyncio.run(main()) is True


def test_a_gateway_stop_cancels_the_scan_cleanly(monkeypatch) -> None:
    from kiro_crew.dashboard import state as dashboard_state

    loading, never = asyncio.Event(), asyncio.Event()

    async def load(_slot: Any) -> None:
        loading.set()
        await never.wait()

    slot = _died_slot()
    state = _start_with(monkeypatch, [slot], orphans=AsyncMock(return_value=0), batch=AsyncMock())
    monkeypatch.setattr(dashboard_state, "load_window_off_loop", load)

    async def main() -> bool:
        await finished(wr.resume_after_start(state), "the gateway start")
        await await_until(loading, what="the scan loading a window")
        timer = getattr(getattr(state, "_worker_recovery", None), "task", None)
        [scan] = [t for t in list(state._background_tasks) if t is not timer]
        scan.cancel()
        await asyncio.gather(scan, return_exceptions=True)
        return scan.cancelled() and slot.key not in wr.recovery(state).due

    assert asyncio.run(main()) is True


# ── N2: no automatic resume on a chat whose close has begun ─────────────────


def test_a_fire_inside_the_close_starts_nothing_and_a_refused_close_lets_it_fire(
    monkeypatch,
) -> None:
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_handlers import SlotCloseError

    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    state._warm_task_brief_not_before, state._warm_task_brief_last_seen = {}, {}
    state.get_slot = lambda name: state._slots.get(name)
    go = AsyncMock(return_value=True)

    async def history_write_then_refuse(*_a: Any) -> bool:
        await tr.fire(rec, slot.key)  # the timer lands inside the close's await
        return False  # history_write_running: the close is refused

    monkeypatch.setattr(chat_handlers, "_await_guarded_history_write", history_write_then_refuse)

    async def main() -> tuple[int, int, int]:
        with (
            patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()),
            patch("kiro_crew.dashboard.chat_handlers._start_next_queued_turn", go),
        ):
            with pytest.raises(SlotCloseError):
                await chat_handlers.close_slot(state, slot, slot.key)
            inside = (go.await_count, len(slot._queue))
            await tr.fire(rec, slot.key)  # the next look, after the refused close
            if rec.task:
                rec.task.cancel()
            return inside[0], inside[1], go.await_count

    assert asyncio.run(main()) == (0, 0, 1)


# ── A linked channel's turn: its Stop, and its narrower limits ────────────


@pytest.fixture
def started():
    """Neutralize SEL and the real turn dispatch behind ``continue_slot_turn``."""
    go = AsyncMock(return_value=True)
    with (
        patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()),
        patch("kiro_crew.dashboard.chat_handlers._start_next_queued_turn", go),
    ):
        yield go


def _channel_turn(state, slot, **marks):
    return SimpleNamespace(
        state=state,
        slot=slot,
        session_key=PERSON,
        client=object(),
        ended_on_transient=tr.THROTTLE,
        **marks,
    )


def _dies_as(state, slot, **marks) -> None:
    async def main() -> None:
        assert tr.takes_dead_turn(_channel_turn(state, slot, **marks), "chat_stopped_error")
        wr.recovery(state).task.cancel()

    asyncio.run(main())


@pytest.mark.parametrize("restarted", [False, True])
def test_a_channels_turn_resumes_under_its_channels_agent_check(started, restarted) -> None:
    """The Slack channel the words came from judges the resumed turn too, whatever the
    slot is linked to by then, and a restart keeps that."""
    from kiro_crew.dashboard.slot_queue_repository import source_channels_of

    slot = _died_slot()
    state = _state(slot)
    _dies_as(state, slot, _directive_channel_origin=True, _directive_source_channels=("C1",))
    if restarted:
        slot.messages[:] = json.loads(json.dumps(slot.messages))
        state._worker_recovery = None

        async def start() -> None:
            await tr.reschedule_after_start(state, [(slot.key, "dashboard:x")])
            wr.recovery(state).task.cancel()

        asyncio.run(start())
    asyncio.run(tr.fire(wr.recovery(state), slot.key))
    (entry,) = slot._queue
    assert entry["_directive_channel_origin"] is True
    assert source_channels_of(entry) == ("C1",)


def test_a_dashboard_turn_resumes_with_no_channel_mark(started) -> None:
    slot = _died_slot()
    state = _state(slot)
    _dies_as(state, slot, _directive_channel_origin=False, _directive_source_channels=())
    asyncio.run(tr.fire(wr.recovery(state), slot.key))
    (entry,) = slot._queue
    assert not entry.get("_directive_channel_origin")
    assert "_directive_source_channels" not in entry


def test_a_stop_from_a_linked_channel_ends_the_wait(started) -> None:
    """``!stop`` in the thread moves the session's count, never the slot's."""
    slot = _died_slot()
    state = _state(slot)
    stops = [3]
    state.sessions = SimpleNamespace(stop_generation=lambda _key: stops[0])
    _dies_as(state, slot, _session_stop_gen_at_entry=3)
    stops[0] = 4
    asyncio.run(tr.fire(wr.recovery(state), slot.key))
    assert not slot._queue
    assert wr.recovery(state).chat_waits == {}


@pytest.mark.parametrize(("moved", "sent"), [(False, True), (True, False)])
def test_a_workers_resume_reads_a_linked_channels_stop(monkeypatch, moved, sent) -> None:
    slot = _died_slot("chat-w")
    state = _state(slot)
    stops = [1]
    state.sessions = SimpleNamespace(stop_generation=lambda _key: stops[0])
    monkeypatch.setattr(wr, "auto_resume_on", lambda: True)

    async def main() -> bool:
        rec = wr.recovery(state)
        rec.schedule(slot.key, "error", "", 60.0)
        rec.task.cancel()
        monkeypatch.setattr(rec, "_resume", AsyncMock())
        stops[0] += moved
        picked = rec.due[slot.key]
        claimed = rec._claim(slot.key, picked, slot)
        await asyncio.gather(*[t for t in state._background_tasks if t is not rec.task])
        assert rec._resume.await_count == int(moved)
        return claimed

    state._background_tasks = set()
    assert asyncio.run(main()) is sent


def test_a_workers_resume_reads_the_channel_mark_of_its_opener() -> None:
    from kiro_crew.history_schema import CHANNEL_ORIGIN_META_KEY

    slot = _died_slot("chat-w")
    assert tr.channel_opened(slot) is False
    slot.messages[0]["meta"] = {CHANNEL_ORIGIN_META_KEY: True}
    slot.append("inject", "resume", "msg", meta={"injectKind": "recovery"})
    assert tr.channel_opened(slot) is True
    del slot.messages[0]  # out of the window
    assert tr.channel_opened(slot) is False


@pytest.mark.parametrize("pressed", ["before the scan", "during the window's load"])
def test_a_stop_before_the_start_scan_ends_the_restored_wait(
    monkeypatch,
    started,
    saves,  # noqa: F811
    pressed,
) -> None:
    """Pressed while no wait is registered yet, the Stop still ends it: the give-up row is
    saved, so neither this start nor the next one resumes the chat."""
    from kiro_crew.dashboard import state as state_mod

    slot = _died_slot()
    _die(_state(slot), slot)
    state = _state(slot)
    state._background_tasks = set()
    saved: list[str] = []

    async def save(_state_arg, slot_arg, **_kw) -> bool:
        saved.append(slot_arg.messages[-1]["content"])
        return True

    saves.side_effect = save  # a second patch would outlive the fixture's
    monkeypatch.setattr(wr, "is_bound", lambda _key: False)
    real = state_mod.load_window_off_loop

    async def load(target) -> None:
        if pressed == "during the window's load":
            await wr.stop_held(state, slot)
        await real(target)

    monkeypatch.setattr(state_mod, "load_window_off_loop", load)

    async def start() -> None:
        if pressed == "before the scan":
            await wr.stop_held(state, slot)
        await tr.reschedule_after_start(state, [(slot.key, PERSON)])
        rec = wr.recovery(state)
        if rec.task:
            rec.task.cancel()
        await _settled(state)

    asyncio.run(start())
    rec = wr.recovery(state)
    assert rec.chat_waits == {} and slot.key not in rec.due
    assert tr._pending_row(slot.messages) is None
    assert saved and saved[-1] == slot.messages[-1]["content"]
    asyncio.run(tr.fire(rec, slot.key))
    assert not slot._queue


def test_a_stop_of_an_earlier_turn_keeps_a_later_wait(started) -> None:
    slot = _died_slot()
    _die(_state(slot), slot)
    state = _state(slot)
    wr.notes(slot).stop_turns = slot._turns_started
    slot._turns_started += 1

    async def start() -> None:
        await tr.reschedule_after_start(state, [(slot.key, PERSON)])
        wr.recovery(state).task.cancel()

    asyncio.run(start())
    assert slot.key in wr.recovery(state).chat_waits
