"""A person's Stop on an idle bound worker that finds no wait to drop.

The Stop lands while the gateway still reads a dead turn, before its resume is
scheduled. It is told at once, on disk, so a gateway restart before the resume runs
starts nothing, and a person's later Resume of the same turn is not taken for the
Stop. An ordinary Stop on a worker that did not die tells nothing.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import work_ledger_helpers
from compaction_stop_declined_helpers import _dashboard_state
from work_ledger_helpers import CONDUCTOR, WORKER, _new_item

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.ledger_wake_fabric import is_death_report
from kiro_crew.testing.wait import finished

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home


def _world(tmp_path, monkeypatch, *, dead: bool = True):
    """A real dashboard state with a bound, idle worker; the engine is a stand-in that
    records each dispatch, and the bell and the item's reports are recorded."""
    import kiro_crew.dashboard.memory_guard_report as mgr
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard import chat_resume_all as cra
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard import state as dstate
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    item = _new_item()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key=WORKER)
    state = _dashboard_state(tmp_path)
    state.sessions.stop_generation = MagicMock(return_value=0)
    state.sessions.stop_turn = AsyncMock(return_value="soft")
    monkeypatch.setattr(ch, "sel", lambda: MagicMock())
    worker = state.get_or_create_slot(WORKER)
    state.get_or_create_slot(CONDUCTOR)
    worker.append("user", "do the thing")
    dispatched: list[str] = []
    rung: list[str] = []
    filed: list[str] = []

    async def fake_continue(_st, slot, *, prepare_dispatch=None, before_dispatch=None, **_kw):
        if prepare_dispatch is not None:
            await prepare_dispatch()
        if before_dispatch is not None:
            before_dispatch()
        dispatched.append(slot.key)

    async def nothing(*_a):
        return None

    async def record(_state, _wk, conductor_key, item_id, summary, *, apply, operation, **_kw):
        got = apply(conductor_key, item_id, summary=summary)
        filed.append(summary)
        return item_id if got is not None else ""

    monkeypatch.setattr(mgr, "record_gateway_report", record)
    monkeypatch.setattr(cra, "_memory_preparation_settled", nothing)
    monkeypatch.setattr(dstate, "load_window_off_loop", nothing)
    monkeypatch.setattr(ch, "continue_slot_turn", fake_continue)
    monkeypatch.setattr(ch, "_is_interrupted", lambda _s: dead)
    monkeypatch.setattr(ch, "_has_conversation", lambda _s: True)
    for mod in (seams, chat_runner):
        monkeypatch.setattr(mod, "_ring_turn_died", lambda _t, n: rung.append(n), raising=False)
    turn = SimpleNamespace(state=state, slot=worker, session_key=WORKER, client=object())
    return SimpleNamespace(
        state=state,
        worker=worker,
        turn=turn,
        item=item,
        dispatched=dispatched,
        rung=rung,
        filed=filed,
    )


def _first_item_read_before_the_stop(monkeypatch) -> None:
    """The dead turn's item read answers what the item said before the Stop: it was in
    flight when the Stop landed, and the tell wrote after."""
    real, before, dead = wr.open_item, wr.open_item(WORKER), wr._Recovery.on_dead_turn

    async def died(self, *args):
        monkeypatch.setattr(wr, "open_item", lambda key, strict=False: before)
        try:
            await dead(self, *args)
        finally:
            monkeypatch.setattr(wr, "open_item", real)

    monkeypatch.setattr(wr._Recovery, "on_dead_turn", died)


async def _settled(rec) -> None:
    """Every task but this one and the scheduler's own loop has ended."""
    skip = {asyncio.current_task(), rec.task}
    await finished(asyncio.gather(*[t for t in asyncio.all_tasks() if t not in skip]), "tells")


async def _resume_now(rec, name: str, reason: str) -> None:
    """Send a scheduled resume now, as the scheduler's loop picks it once it is due."""
    if name not in rec.due:
        rec.due[name] = (0.0, reason, "")
    picked = rec.due[name] = (float("inf"), *rec.due[name][1:])
    await rec._send_due(name, picked)
    await _settled(rec)


@pytest.mark.parametrize("presses", [1, 2])
def test_a_stop_that_found_no_wait_is_told_before_a_gateway_restart(
    tmp_path, monkeypatch, presses
) -> None:
    """The Stop lands while the dead turn is read; the resume waits its delay and the
    gateway restarts first. The restart pass finds the item a person's: no turn starts,
    and the Stop rang once, however often it was pressed."""
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    w = _world(tmp_path, monkeypatch)
    _first_item_read_before_the_stop(monkeypatch)

    async def main() -> None:
        rec = wr.recovery(w.state)
        for _ in range(presses):
            await stop_slot_turn(w.state, w.worker)  # no wait: the resume is not scheduled
        await rec.on_dead_turn(w.turn, "runtime_died", "", None)  # schedules it, seconds away
        if rec.task:
            rec.task.cancel()  # the gateway stops before the resume is due
        assert w.worker.key in rec.due
        await _settled(rec)
        setattr(w.state, wr._ATTR, None)  # the gateway restarts: a new recovery
        if wr.open_item(WORKER) is not None:  # what the restart pass schedules from
            await _resume_now(wr.recovery(w.state), w.worker.key, "restart")

    asyncio.run(main())
    got = wl.read_work_item(CONDUCTOR, w.item)
    assert w.dispatched == []
    assert w.rung == ["chat_stopped_error"]
    assert got.status == "blocked" and got.reason == "needs_human"


def test_a_plain_stop_on_an_idle_worker_that_did_not_die_tells_nothing(
    tmp_path, monkeypatch
) -> None:
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    w = _world(tmp_path, monkeypatch, dead=False)
    before = wl.read_work_item(CONDUCTOR, w.item)

    async def main() -> None:
        rec = wr.recovery(w.state)
        await stop_slot_turn(w.state, w.worker)
        await _settled(rec)

    asyncio.run(main())
    got = wl.read_work_item(CONDUCTOR, w.item)
    assert w.rung == [] and w.filed == [] and w.dispatched == []
    assert (got.status, got.reason, got.summary) == (before.status, before.reason, before.summary)


def test_a_turn_a_person_resumed_after_a_stop_is_resumed_when_it_dies(
    tmp_path, monkeypatch
) -> None:
    """A Resume does not count as a new turn. The Stop before it is told at the Stop,
    so the death of the resumed turn is resumed, not taken for that Stop."""
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    w = _world(tmp_path, monkeypatch)

    async def main() -> None:
        rec = wr.recovery(w.state)
        await stop_slot_turn(w.state, w.worker)  # no wait: the dead turn is not scheduled
        await _settled(rec)
        # The person's Resume runs the same turn again; it reports on the item, then dies.
        wl.apply_worker_report(CONDUCTOR, w.item, status="progress", summary="going on")
        await rec.on_dead_turn(w.turn, "runtime_died", "", None)
        if rec.task:
            rec.task.cancel()
        await _resume_now(rec, w.worker.key, "runtime_died")

    asyncio.run(main())
    assert w.dispatched == [w.worker.key]
    assert w.rung == ["chat_stopped_error"]  # the Stop's own tell, once
    assert sum(wr.RECOVERY_PERSON_STOPPED in f for f in w.filed) == 1


async def _give_up_at_one_try(w, rec) -> None:
    """The dead turn is resumed once, dies again, and the one try is spent: the
    give-up report is the item's summary, and its bell was not rung."""
    await rec.on_dead_turn(w.turn, "runtime_died", "", "chat_stopped_error")
    if rec.task:
        rec.task.cancel()
    await _resume_now(rec, w.worker.key, "runtime_died")
    await rec.on_dead_turn(w.turn, "runtime_died", "", "chat_stopped_error")
    await _settled(rec)


@pytest.mark.parametrize("told", ["auto_resume_off", "tries_given_up"])
def test_a_stop_after_a_death_already_told_and_filed_is_told_again(
    tmp_path, monkeypatch, told
) -> None:
    """The death was told and filed: auto-resume off, or the give-up report. A Stop
    on the idle worker then rings its own bell and files the item as a person's
    Stop. No turn starts."""
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    w = _world(tmp_path, monkeypatch)
    if told == "auto_resume_off":
        monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    else:
        monkeypatch.setattr(wr, "max_tries", lambda: 1)

    async def main() -> object:
        rec = wr.recovery(w.state)
        if told == "auto_resume_off":
            await rec.on_dead_turn(w.turn, "runtime_died", "", "chat_stopped_error")
            await _settled(rec)
        else:
            await _give_up_at_one_try(w, rec)
        before = (wl.read_work_item(CONDUCTOR, w.item), list(w.rung), list(w.dispatched))
        await stop_slot_turn(w.state, w.worker)
        await _settled(rec)
        if rec.task:
            rec.task.cancel()
        return before

    item, rung, dispatched = asyncio.run(main())
    got = wl.read_work_item(CONDUCTOR, w.item)
    assert is_death_report(item.summary) and item.reason is None
    assert w.rung == rung + ["chat_stopped_error"]
    assert w.dispatched == dispatched
    assert (got.status, got.reason) == ("blocked", "needs_human")
    assert got.summary.startswith(wr.RECOVERY_PERSON_STOPPED)


def test_a_stop_while_a_signed_out_death_after_a_give_up_is_read_starts_nothing(
    tmp_path, monkeypatch
) -> None:
    """After the give-up report, a person's Resume runs the turn and it dies signed
    out. A Stop lands while that death is read, and the sign-in comes back: no turn
    starts, and the item stays a person's Stop."""
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    w = _world(tmp_path, monkeypatch)
    monkeypatch.setattr(wr, "max_tries", lambda: 1)

    async def main() -> list[str]:
        rec = wr.recovery(w.state)
        await _give_up_at_one_try(w, rec)
        dispatched = list(w.dispatched)
        await stop_slot_turn(w.state, w.worker)  # no wait: the death is not read yet
        await _settled(rec)
        await rec.on_dead_turn(w.turn, "signed_out", "", "chat_stopped_signed_out")
        if rec.task:
            rec.task.cancel()
        await _settled(rec)
        if w.worker.key in rec.signed_out:  # the sign-in is back: the poll sends it
            rec.signed_out.discard(w.worker.key)
            await rec._send_signed_out(w.worker.key)
            await _settled(rec)
        return dispatched

    dispatched = asyncio.run(main())
    got = wl.read_work_item(CONDUCTOR, w.item)
    assert w.dispatched == dispatched
    assert (got.status, got.reason) == ("blocked", "needs_human")


@pytest.mark.parametrize("landed", [True, False], ids=["saved", "not saved"])
def test_a_stop_before_the_resume_is_scheduled_answers_once_it_is_saved(
    tmp_path, monkeypatch, landed
) -> None:
    """The gateway may crash right after the answer: a Stop said to hold is on disk."""
    from kiro_crew.dashboard.chat_handlers import stop_slot_turn

    w = _world(tmp_path, monkeypatch)
    saves: list[str] = []

    async def save(_state, slot) -> bool:
        saves.append(slot.key)
        return landed

    monkeypatch.setattr(wr, "save_now", save)
    w.worker.append("error", "gone", meta={"kind": "x"})

    async def main() -> dict:
        answer = await stop_slot_turn(w.state, w.worker)
        assert saves == [w.worker.key], "answered before the save returned"
        await _settled(wr.recovery(w.state))
        return answer

    answer = asyncio.run(main())
    assert answer["ok"] is landed and answer.get("code") == (None if landed else "stop_not_saved")


def test_a_stop_saved_before_a_crash_reaches_the_item_at_the_next_start(
    tmp_path, monkeypatch
) -> None:
    """The mark is on disk and the item's report is not: the start files it, sends nothing."""
    w = _world(tmp_path, monkeypatch)
    w.worker.append("error", "gone", meta={"kind": "x"})
    row = wr._dead_rows(w.worker)[0]
    row["meta"]["recovery_stop_told"] = ["stopped", w.item, None]

    async def saved(_state, _slot) -> bool:
        return True

    monkeypatch.setattr(wr, "save_now", saved)
    asyncio.run(_resume_now(wr.recovery(w.state), w.worker.key, "restart"))
    got = wl.read_work_item(CONDUCTOR, w.item)
    assert (got.status, got.reason) == ("blocked", "needs_human")
    assert w.dispatched == [] and len(w.filed) == 1 and w.rung == []


def test_a_mark_of_another_item_tells_nothing(tmp_path, monkeypatch) -> None:
    w = _world(tmp_path, monkeypatch)
    w.worker.append("error", "gone", meta={"kind": "x"})
    wr._dead_rows(w.worker)[0]["meta"]["recovery_stop_told"] = ["stopped", "it_00000bad", None]
    asyncio.run(_resume_now(wr.recovery(w.state), w.worker.key, "restart"))
    assert w.dispatched == [] and w.filed == [] and w.rung == []
