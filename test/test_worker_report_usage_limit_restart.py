"""Worker reports a spent usage limit refused, and the record that outlasts a restart.

``mate_pending_writer`` removes a batch from the record before its wake starts. When a limit
refuses that wake, ``mate_limited_reports`` puts the batch back, on disk too, and nothing that
happens while a removal is being written loses a report or sends it twice.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from test_worker_report_usage_limit import (  # noqa: F401  (``dispatched`` is a fixture)
    _capture_timers,
    _limit_row,
    _record_written,
    _refuse,
    _reopened,
    _settle_all,
    _Slot,
    _State,
    dispatched,
)

from kiro_crew import members as members_mod
from kiro_crew.dashboard import limit_continue
from kiro_crew.dashboard import mate_pending_reports as store
from kiro_crew.dashboard import mate_pending_writer as writer
from kiro_crew.dashboard import mate_thread_wakes as wakes

PAST = "2020-01-01T00:00:00+00:00"
AHEAD = "2999-01-01T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _bot_on_the_roster(_floor_monkeypatch):
    """The Bot these tests hold reports for is on the roster, so a start keeps them."""
    _floor_monkeypatch.setattr(
        "kiro_crew.member_roster.roster_slugs", lambda: ({"atlas": ["atlas"]}, True)
    )


def _kept() -> dict:
    return store.load(store.record_path())


def _bot_and_worker() -> tuple[_Slot, _Slot, _State]:
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    return mate, worker, _State(mate, worker)


async def _after_a_restart(*rows: dict) -> tuple[_Slot, _State]:
    """The next process: its Bot thread shows *rows*, and the record is read back."""
    mate, _worker, state = _bot_and_worker()
    mate.messages = list(rows)
    await wakes.restore_pending_reports(state)
    await _settle_all(state)
    return mate, state


@pytest.mark.asyncio
async def test_a_refused_report_is_kept_over_a_restart_and_sent_once(dispatched):  # noqa: F811
    mate, worker, state = _bot_and_worker()
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert (len(dispatched), _kept()) == (1, {})
    _refuse(state, mate, _limit_row(AHEAD))
    await _settle_all(state)
    assert list(_kept()[mate.key]) == [worker.key]

    # The reset has passed, and the thread went on since: the kept report goes out at start.
    answered = {"role": "assistant", "content": "Hi."}
    _mate, after = await _after_a_restart(_limit_row(PAST), answered)
    assert len(dispatched) == 2 and "WORKER-RESULT-1." in dispatched[1]
    assert _kept() == {}
    await _after_a_restart(_limit_row(PAST), answered)
    assert len(dispatched) == 2


@pytest.mark.asyncio
async def test_after_a_restart_a_refused_report_waits_for_the_chats_next_turn(
    dispatched,  # noqa: F811
):
    """The chat still ends on the refused turn's card, which reads as a cut turn."""
    mate, worker, state = _bot_and_worker()
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, _limit_row(PAST))
    await _settle_all(state)
    earlier = {"role": "assistant", "content": "Earlier."}
    mate, after = await _after_a_restart(earlier, _limit_row(PAST))
    assert (len(dispatched), list(_kept()[mate.key])) == (1, [worker.key])

    mate.messages += [{"role": "user", "content": "Hi."}, {"role": "assistant", "content": "Hi."}]
    wakes.note_turn_end(after, mate, "Hi.")
    await _settle_all(after)
    assert len(dispatched) == 2 and "WORKER-RESULT-1." in dispatched[1]


@pytest.mark.asyncio
async def test_a_kept_report_a_limit_refused_goes_out_at_the_turn_end_after_the_hold(
    monkeypatch, dispatched  # noqa: F811
):
    """The refused turn's card reads as a turn the stop cut; that wait is not this report's,
    and nothing sends the report again by itself."""
    store.save(
        store.record_path(),
        {
            "member-atlas": {
                "chat-worker-1": {
                    "key": "chat-worker-1",
                    "title": "t",
                    "reply": "WORKER-RESULT-1.",
                    "cut": False,
                    "turns": 1,
                    "unusable": {},
                }
            }
        },
    )
    now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    clock = SimpleNamespace(time=now.timestamp)
    monkeypatch.setattr(limit_continue, "time", clock)
    timers = _capture_timers(monkeypatch)
    mate, state = await _after_a_restart({"role": "assistant", "content": "Earlier."})
    assert len(dispatched) == 1
    _refuse(state, mate, _limit_row(PAST))
    await _settle_all(state)
    assert (len(dispatched), timers) == (1, [])
    clock.time = (now + timedelta(minutes=21)).timestamp
    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)

    assert len(dispatched) == 2 and "WORKER-RESULT-1." in dispatched[1]


@pytest.fixture
def disk(monkeypatch):
    """``disk["broken"] = True`` makes every write of the kept record fail until it is reset."""
    real_save, state = writer._save, {"broken": False}

    def save(snapshot, *fenced):
        if state["broken"]:
            raise OSError("disk full")
        return real_save(snapshot, *fenced)

    monkeypatch.setattr(writer, "_save", save)
    return state


def _new_report(state: _State, mate: _Slot, text: str) -> None:
    worker = _Slot("chat-worker-2", agent="kirocrew-mate-worker", created_by=mate.key)
    wakes.note_turn_end(state, worker, text)


def _frozen(monkeypatch) -> tuple[datetime, SimpleNamespace]:
    now = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
    clock = SimpleNamespace(time=now.timestamp)
    monkeypatch.setattr(limit_continue, "time", clock)
    return now, clock


async def _flush_nobody_asked_for(state: _State, key: str, source: str, disk: dict) -> None:
    if source == "disk-recovers":
        disk["broken"] = False
        assert await asyncio.wait_for(writer.written(state, writer.changed(state)), 30)
    else:
        wakes.schedule_flush(state, key)  # as a chat rebuilt from its history does
    await _settle_all(state)


@pytest.mark.parametrize("source", ["disk-recovers", "chat-rebuilt"])
@pytest.mark.parametrize("during", ["nothing", "bot-turn-end", "new-report"])
@pytest.mark.parametrize("reset_at", [PAST, ""], ids=["past", "none"])
@pytest.mark.asyncio
async def test_a_refused_batch_starts_no_turn_by_itself_when_the_hold_is_over(
    monkeypatch, dispatched, disk, reset_at, during, source  # noqa: F811
):
    """After the hold, a flush nobody's turn asked for (the record's writer once a failed
    write lands, or a chat rebuilt after a close) sends no refused batch, also when a turn
    end or a report came during the hold; the next turn end delivers it."""
    now, clock = _frozen(monkeypatch)
    mate, worker, state = _bot_and_worker()
    mate.messages = [{"role": "assistant", "content": "Earlier."}]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    disk["broken"] = source == "disk-recovers"
    _refuse(state, mate, _limit_row(reset_at))
    await _settle_all(state)
    clock.time = (now + timedelta(minutes=5)).timestamp
    if during == "bot-turn-end":
        wakes.note_turn_end(state, mate, None)  # a turn the same limit ended
    elif during == "new-report":
        _new_report(state, mate, "RESULT-2.")
    await _settle_all(state)
    assert len(dispatched) == 1

    clock.time = (now + timedelta(minutes=21)).timestamp
    await _flush_nobody_asked_for(state, mate.key, source, disk)
    assert (len(dispatched), worker.key in _kept().get(mate.key, {})) == (1, True)

    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 2 and "WORKER-RESULT-1." in dispatched[1]


@pytest.mark.asyncio
async def test_a_batch_whose_removal_write_fails_after_the_reset_goes_out_once_it_lands(
    monkeypatch, dispatched, disk  # noqa: F811
):
    """The turn end after the hold flushes the refused batch and its removal write fails: the
    record's writer sends it once a write lands, as for any batch."""
    now, clock = _frozen(monkeypatch)
    mate, worker, state = _bot_and_worker()
    mate.messages = [{"role": "assistant", "content": "Earlier."}]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, _limit_row((now + timedelta(seconds=600)).isoformat()))
    await _settle_all(state)

    disk["broken"] = True
    clock.time = (now + timedelta(seconds=601)).timestamp
    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 1
    disk["broken"] = False
    assert await asyncio.wait_for(writer.written(state, writer.changed(state)), 30)
    await _settle_all(state)
    assert len(dispatched) == 2 and "WORKER-RESULT-1." in dispatched[1]


@pytest.fixture
def removal(monkeypatch):
    """Run ``removal.during`` once, while a batch's removal is being written."""

    class _Removal:
        during = None

    real_take = writer.take_for_delivery

    def take(state, key, reports):
        generation = real_take(state, key, reports)
        during, _Removal.during = _Removal.during, None
        if during is not None:
            asyncio.get_running_loop().call_soon(during)
        return generation

    monkeypatch.setattr(writer, "take_for_delivery", take)
    return _Removal


@pytest.mark.asyncio
async def test_a_limit_that_lands_while_the_removal_is_written_holds_the_report(
    dispatched, removal  # noqa: F811
):
    mate, worker, state = _bot_and_worker()
    removal.during = lambda: mate.messages.append(_limit_row(AHEAD))
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)

    assert removal.during is None and dispatched == []
    assert list(wakes._pending(state)[mate.key]) == [worker.key]
    assert list(_kept()[mate.key]) == [worker.key]


@pytest.mark.asyncio
async def test_a_closed_chats_refusal_during_the_removal_joins_the_wake_going_out(
    dispatched, removal  # noqa: F811
):
    """Put back on its own, the older report would reach the Bot after the newer one."""
    state = _State()
    old, new = await _reopened(state, dispatched)
    new.messages.append({"role": "assistant", "content": "Noted."})
    wakes.note_turn_end(state, new, "Noted.")
    removal.during = lambda: _refuse(state, old, _limit_row(PAST))
    wakes._record_report(state, new.key, "chat-worker-1", "t", "WORKER-RESULT-3.")
    await _settle_all(state)

    assert removal.during is None and len(dispatched) == 3
    assert "WORKER-RESULT-3." in dispatched[2] and "WORKER-RESULT-1." not in dispatched[2]
    assert not wakes._pending(state).get(new.key) and _kept() == {}


@pytest.mark.asyncio
async def test_a_refused_report_the_full_record_has_no_room_for_leaves_the_rest_saved(
    monkeypatch, dispatched  # noqa: F811
):
    """Its room went to other reports while its turn ran: it waits in memory."""
    mate, worker, state = _bot_and_worker()
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    other = wakes._record_report(state, "member-other", "chat-worker-2", "t", "WORKER-RESULT-2.")
    assert await wakes._written(state, other)
    monkeypatch.setattr(store, "_MAX_BYTES", len(store._serialized(_kept())) + 10)
    _refuse(state, mate, _limit_row(AHEAD))
    await _record_written()

    assert list(wakes._pending(state)[mate.key]) == [worker.key]
    assert await wakes._written(state, wakes._pending_generation(state))
    assert list(_kept()) == ["member-other"]


@pytest.mark.parametrize("reset_at", [PAST, AHEAD], ids=["past", "ahead"])
@pytest.mark.asyncio
async def test_a_bot_deleted_while_its_report_wake_runs_is_owed_nothing_the_limit_refuses(
    monkeypatch, dispatched, reset_at  # noqa: F811
):
    """Its reports went with it: the refusal keeps none, on disk or not, and wakes no chat."""
    timers = _capture_timers(monkeypatch)
    mate, worker, state = _bot_and_worker()
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert len(dispatched) == 1

    wakes.forget_reports_of(state, "atlas")
    _refuse(state, mate, _limit_row(reset_at))
    await _settle_all(state)

    assert not wakes._pending(state).get(mate.key)
    assert _kept() == {} and timers == []
    wakes.schedule_flush(state, mate.key)
    await _settle_all(state)
    assert len(dispatched) == 1


@pytest.mark.parametrize("reset_at", [PAST, AHEAD], ids=["past", "ahead"])
@pytest.mark.asyncio
async def test_a_bot_deleted_while_its_reports_removal_is_written_is_sent_and_owed_nothing(
    monkeypatch, dispatched, reset_at  # noqa: F811
):
    """The batch was on its way out: it starts no wake, and a later limit makes nothing owed."""
    timers = _capture_timers(monkeypatch)
    mate, worker, state = _bot_and_worker()
    written = wakes._written_then_bound_elsewhere

    async def deleted_during_the_write(state_, generation, *bound):
        wakes.forget_reports_of(state_, "atlas")
        return await written(state_, generation, *bound)

    monkeypatch.setattr(wakes, "_written_then_bound_elsewhere", deleted_during_the_write)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, _limit_row(reset_at))
    await _settle_all(state)

    assert dispatched == []
    assert not wakes._pending(state).get(mate.key) and not wakes._delivering(state)
    assert _kept() == {} and timers == []


@pytest.mark.parametrize("source", ["disk-recovers", "chat-rebuilt"])
@pytest.mark.asyncio
async def test_a_report_a_limit_held_starts_no_turn_by_itself_when_the_hold_is_over(
    monkeypatch, dispatched, disk, source  # noqa: F811
):
    """A person's own turn met the limit, and no report wake did: the report that came during
    the hold waits for the next turn end after it, as a refused one does."""
    now, clock = _frozen(monkeypatch)
    mate, worker, state = _bot_and_worker()
    mate.messages = [{"role": "user", "content": "Go."}, {"ts": now.isoformat(), **_limit_row("")}]
    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    disk["broken"] = source == "disk-recovers"
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert dispatched == []

    clock.time = (now + timedelta(minutes=21)).timestamp
    await _flush_nobody_asked_for(state, mate.key, source, disk)
    assert (len(dispatched), worker.key in _kept().get(mate.key, {})) == (0, True)

    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 1 and "WORKER-RESULT-1." in dispatched[0]


@pytest.mark.parametrize("source", ["disk-recovers", "chat-rebuilt"])
@pytest.mark.asyncio
async def test_a_report_a_limit_declined_during_its_removal_starts_no_turn_by_itself(
    monkeypatch, dispatched, disk, removal, source  # noqa: F811
):
    """The limit landed while the batch's removal was written: it goes back held, and only a
    turn end after the hold sends it."""
    now, clock = _frozen(monkeypatch)
    mate, worker, state = _bot_and_worker()
    mate.messages = [{"role": "assistant", "content": "Earlier."}]

    def limit_lands():
        mate.messages.append({"ts": now.isoformat(), **_limit_row("")})
        disk["broken"] = source == "disk-recovers"

    removal.during = limit_lands
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert (removal.during, dispatched) == (None, [])
    assert list(wakes._pending(state)[mate.key]) == [worker.key]

    clock.time = (now + timedelta(minutes=21)).timestamp
    await _flush_nobody_asked_for(state, mate.key, source, disk)
    assert dispatched == []

    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 1 and "WORKER-RESULT-1." in dispatched[0]


@pytest.mark.asyncio
async def test_a_turn_end_a_paused_flush_met_still_sends_the_refused_batch_at_resume(
    monkeypatch, dispatched  # noqa: F811
):
    """The turn end after the hold asked for the batch while the Bot was paused: the flush that
    Resume runs sends it, the ask not used up by the flush the pause stopped."""
    now, clock = _frozen(monkeypatch)
    paused = {"on": False}
    real_held = wakes.wake_held
    monkeypatch.setattr(
        wakes, "wake_held", lambda st, key, slot: paused["on"] or real_held(st, key, slot)
    )
    mate, worker, state = _bot_and_worker()
    mate.messages = [{"role": "assistant", "content": "Earlier."}]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, _limit_row(PAST))
    await _settle_all(state)
    assert len(dispatched) == 1

    clock.time = (now + timedelta(minutes=21)).timestamp
    paused["on"] = True
    mate.messages += [{"role": "user", "content": "Hi."}, {"role": "assistant", "content": "Hi."}]
    wakes.note_turn_end(state, mate, "Hi.")
    await _settle_all(state)
    assert len(dispatched) == 1

    paused["on"] = False
    wakes.schedule_flush(state, mate.key)  # as Resume's flush of the Bot's threads does
    await _settle_all(state)
    assert len(dispatched) == 2 and "WORKER-RESULT-1." in dispatched[1]


@pytest.mark.asyncio
async def test_a_report_during_the_hold_starts_no_turn_when_its_flush_crosses_the_reset(
    monkeypatch, dispatched  # noqa: F811
):
    """The flush a report asked for during the hold reads past the reset: the turn it would
    start then is one nothing after the reset asked for."""
    now, clock = _frozen(monkeypatch)
    mate = _Slot("member-atlas", mode=members_mod.DM_SLOT_MODE, agent="atlas")
    worker = _Slot("chat-worker-1", agent="kirocrew-mate-worker", created_by=mate.key)
    state = _State(mate, worker)
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    reset = {**_limit_row((now + timedelta(seconds=10)).isoformat()), "ts": now.isoformat()}
    _refuse(state, mate, reset)
    await _settle_all(state)
    assert len(dispatched) == 1

    def language_read_across_the_reset(*_args):
        clock.time = (now + timedelta(seconds=11)).timestamp
        return ""

    monkeypatch.setattr(
        "kiro_crew.dashboard.mate_welcome.hidden_turn_language", language_read_across_the_reset
    )
    _new_report(state, mate, "WORKER-RESULT-2.")
    await _settle_all(state)
    assert len(dispatched) == 1

    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 2 and "WORKER-RESULT-2." in dispatched[1]


@pytest.mark.asyncio
async def test_a_closed_chats_late_turn_end_does_not_send_the_new_chats_refused_report(
    monkeypatch, dispatched  # noqa: F811
):
    """The turn end after the hold came from the chat closed under the same key: nothing in the
    chat opened again asked for its refused report, which waits for that chat's own turn end."""
    now, clock = _frozen(monkeypatch)
    state = _State()
    old, new = await _reopened(state, dispatched)
    _refuse(state, new, {**_limit_row(""), "ts": now.isoformat()})
    await _settle_all(state)
    assert len(dispatched) == 2

    clock.time = (now + timedelta(minutes=21)).timestamp
    wakes.note_turn_end(state, old, "")
    await _settle_all(state)
    assert len(dispatched) == 2

    wakes.note_turn_end(state, new, None)
    await _settle_all(state)
    assert len(dispatched) == 3 and "WORKER-RESULT-2." in dispatched[2]


@pytest.mark.asyncio
async def test_a_report_that_comes_during_the_hold_starts_no_turn_when_its_flush_crosses_it(
    monkeypatch, dispatched  # noqa: F811
):
    """No wake of its own met the limit, so nothing marked the report yet: the flush it asked
    for during the hold reads past the reset, and sends nothing then either."""
    now, clock = _frozen(monkeypatch)
    mate, worker, state = _bot_and_worker()
    reset = (now + timedelta(seconds=10)).isoformat()
    mate.messages = [
        {"role": "user", "content": "Go."},
        {"ts": now.isoformat(), **_limit_row(reset)},
    ]

    def language_read_across_the_reset(*_args):
        clock.time = (now + timedelta(seconds=11)).timestamp
        return ""

    monkeypatch.setattr(
        "kiro_crew.dashboard.mate_welcome.hidden_turn_language", language_read_across_the_reset
    )
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert dispatched == []

    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 1 and "WORKER-RESULT-1." in dispatched[0]


@pytest.mark.asyncio
async def test_an_app_wake_behind_a_refused_batch_lets_no_record_write_send_it(
    monkeypatch, dispatched, disk  # noqa: F811
):
    """The write that puts the refused batch back fails, and an app's wake comes during the
    hold: the write that lands after the hold sends neither; the next turn end sends both."""
    monkeypatch.setattr("kiro_crew.dashboard.app_bot_wake.still_granted", lambda _s, w: w)
    monkeypatch.setattr("kiro_crew.dashboard.app_bot_wake.left_chat", lambda *_a: False)
    now, clock = _frozen(monkeypatch)
    mate, worker, state = _bot_and_worker()
    mate.messages = [{"role": "assistant", "content": "Earlier."}]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    disk["broken"] = True
    _refuse(state, mate, {**_limit_row(""), "ts": now.isoformat()})
    await _settle_all(state)
    clock.time = (now + timedelta(minutes=5)).timestamp
    wakes.app_wakes(state).setdefault(mate.key, {}).setdefault("mail", []).append("mail-1")
    wakes.schedule_flush(state, mate.key)
    await _settle_all(state)
    assert len(dispatched) == 1

    clock.time = (now + timedelta(minutes=21)).timestamp
    await _flush_nobody_asked_for(state, mate.key, "disk-recovers", disk)
    assert len(dispatched) == 1

    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 2 and "WORKER-RESULT-1." in dispatched[1]


@pytest.mark.parametrize("reset_at", [PAST, ""], ids=["past", "none"])
@pytest.mark.asyncio
async def test_the_owner_programs_recheck_does_not_send_a_refused_batch_again(
    monkeypatch, dispatched, reset_at  # noqa: F811
):
    """The owner's program's wake waits behind the batch, and while its chat cannot be told it
    looks again on a timer: none of those looks, during the hold or after it, starts a turn."""
    from kiro_crew.dashboard import crew_api_owner_bot_wake as owner_wake

    monkeypatch.setattr(owner_wake, "_still_wakeable", lambda *_a, **_k: None)
    monkeypatch.setattr(owner_wake, "_look_again", lambda _state: None)
    now, clock = _frozen(monkeypatch)
    mate, worker, state = _bot_and_worker()
    mate.messages = [{"role": "assistant", "content": "Earlier."}]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, _limit_row(reset_at))
    await _settle_all(state)
    entry = owner_wake._entry("atlas", "m-1")
    wakes.app_wakes(state).setdefault(mate.key, {}).setdefault(entry, []).append("ref-1")
    wakes.schedule_flush(state, mate.key)
    await _settle_all(state)
    for minutes in (21, 42):
        clock.time = (now + timedelta(minutes=minutes)).timestamp
        owner_wake.recheck(state)
        await _settle_all(state)
    assert len(dispatched) == 1

    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 2 and "WORKER-RESULT-1." in dispatched[1]


@pytest.mark.asyncio
async def test_a_report_asked_for_in_the_hold_sends_nothing_once_a_switch_row_lands(
    monkeypatch, dispatched  # noqa: F811
):
    """A report comes during the hold, then the person switches the chat's session, which
    writes a row and runs no turn: a flush nobody asked for since sends nothing, as the ask
    was made inside the hold; the chat's next turn end delivers the batch."""
    from kiro_crew.system_notice_kinds import SESSION_SWITCH_KIND

    now, clock = _frozen(monkeypatch)
    mate, worker, state = _bot_and_worker()
    mate.messages = [{"role": "assistant", "content": "Earlier."}]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, {**_limit_row(""), "ts": now.isoformat()})
    await _settle_all(state)
    clock.time = (now + timedelta(minutes=5)).timestamp
    _new_report(state, mate, "WORKER-RESULT-2.")
    await _settle_all(state)
    assert len(dispatched) == 1

    clock.time = (now + timedelta(minutes=6)).timestamp
    switched = (now + timedelta(minutes=6)).isoformat()
    mate.messages.append(
        {
            "role": "assistant",
            "content": "Switched.",
            "ts": switched,
            "meta": {"kind": SESSION_SWITCH_KIND},
        }
    )
    clock.time = (now + timedelta(minutes=7)).timestamp
    wakes.schedule_flush(state, mate.key)  # as a chat rebuilt from its history does
    await _settle_all(state)
    assert len(dispatched) == 1

    wakes.note_turn_end(state, mate, None)
    await _settle_all(state)
    assert len(dispatched) == 2 and "WORKER-RESULT-2." in dispatched[1]


@pytest.mark.asyncio
async def test_a_turn_end_in_a_closed_chat_does_not_send_the_reopened_chats_batch(
    monkeypatch, dispatched  # noqa: F811
):
    """The chat ends a turn after the hold, and is closed and opened again before that turn
    end's flush runs: the rebuilt chat's own flush sends nothing, as no turn ended in it."""
    now, clock = _frozen(monkeypatch)
    mate, worker, state = _bot_and_worker()
    mate.messages = [{"role": "assistant", "content": "Earlier."}]
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    _refuse(state, mate, {**_limit_row(""), "ts": now.isoformat()})
    await _settle_all(state)
    assert len(dispatched) == 1

    clock.time = (now + timedelta(minutes=21)).timestamp
    real_schedule = wakes.schedule_flush
    monkeypatch.setattr(wakes, "schedule_flush", lambda *_a: None)
    mate.messages += [
        {"role": "user", "content": "Hi."},
        {"role": "assistant", "content": "Done."},
    ]
    wakes.note_turn_end(state, mate, "Done.")
    reopened = _Slot(mate.key, mode=members_mod.DM_SLOT_MODE, agent="atlas")
    reopened.messages = list(mate.messages)
    state._slots[mate.key] = reopened
    monkeypatch.setattr(wakes, "schedule_flush", real_schedule)
    wakes.schedule_flush(state, reopened.key)  # as a chat rebuilt from its history does
    await _settle_all(state)
    assert len(dispatched) == 1

    wakes.note_turn_end(state, reopened, None)
    await _settle_all(state)
    assert len(dispatched) == 2 and "WORKER-RESULT-1." in dispatched[1]


def test_an_ask_keeps_no_hold_on_a_closed_chat():
    """A Bot turn end asks for its thread's flush, with nothing owed, and the chat is then
    closed: the ask does not keep that chat alive."""
    import gc
    import weakref

    mate, _worker, state = _bot_and_worker()
    wakes.limited.ask_flush(state, mate.key, mate)
    closed = weakref.ref(mate)
    del state._slots[mate.key], mate
    gc.collect()

    assert closed() is None and "member-atlas" in wakes.limited._asked(state)


@pytest.mark.parametrize("worker_open", [True, False], ids=["worker-open", "worker-closed"])
@pytest.mark.asyncio
async def test_a_wake_refused_after_its_thread_was_handed_over_owes_the_new_bot_nothing(
    caplog, dispatched, worker_open  # noqa: F811
):
    """Another Bot adopts a deleted Bot's thread while its report wake still runs. A limit that
    then refuses the wake leaves nothing owed, and the new Bot never hears the old Bot's work."""
    mate, worker, state = _bot_and_worker()
    wakes.note_turn_end(state, worker, "WORKER-RESULT-1.")
    await _settle_all(state)
    assert len(dispatched) == 1
    del state._slots[mate.key]
    if not worker_open:
        del state._slots[worker.key]
    assert await wakes.hand_over_thread(state, mate.key)

    with caplog.at_level(logging.WARNING):
        _refuse(state, mate, _limit_row(PAST))
        await _settle_all(state)
    assert not wakes._pending(state).get(mate.key) and _kept() == {}
    assert not [r for r in caplog.records if r.name.startswith("kiro_crew.dashboard")]

    adopted = _Slot(mate.key, mode=members_mod.DM_SLOT_MODE, agent="atlas")
    state._slots[mate.key] = adopted
    wakes.note_turn_end(state, adopted, "Hi.")
    await _settle_all(state)
    assert len(dispatched) == 1


def _report(key: str) -> dict:
    return {"key": key, "title": "t", "reply": key, "cut": False, "turns": 1, "unusable": {}}


@pytest.mark.asyncio
async def test_putting_a_batch_back_skips_a_fenced_worker_and_holds_the_rest():
    mate, worker, state = _bot_and_worker()
    wakes._add_fenced_workers(state, [worker.key])
    batch = {worker.key: _report(worker.key), "chat-worker-2": _report("chat-worker-2")}
    wanted = writer.put_back(state, mate.key, batch)
    assert list(wakes._pending(state)[mate.key]) == ["chat-worker-2"]
    assert await writer.written(state, wanted)
    assert list(_kept()[mate.key]) == ["chat-worker-2"]
