"""A chat's pending resume: one row source at a start, a Stop that holds to the
turn's start, a close that ends the wait, and who counts as a person."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import work_ledger_helpers
from test_transient_resume import saves  # noqa: F401 - an autouse fixture
from test_transient_resume import PERSON, _die, _died_slot, _rows, _start_settled, _state

from kiro_crew.dashboard import transient_resume as tr
from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_utils import (
    TRANSIENT_NOTICE_META_KEY,
    TRANSIENT_NOTICE_THROTTLE_GIVE_UP,
    TRANSIENT_NOTICE_THROTTLE_RETRYING,
)
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.testing.wait import finished

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

GIVE_UP = TRANSIENT_NOTICE_THROTTLE_GIVE_UP
_isolated_home = work_ledger_helpers._isolated_home


@pytest.fixture
def rung(monkeypatch) -> list[str]:
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    notes: list[str] = []
    for mod in (seams, chat_runner):
        monkeypatch.setattr(mod, "_ring_turn_died", lambda _t, note: notes.append(note))
    return notes


async def _maybe(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


# ── R1: the start reads the window the live path reads ─────────────────────


def test_a_lazily_restored_chat_is_rescheduled_through_the_real_restore(tmp_path, monkeypatch):
    """Past the eager windows a tab restores as a sidebar row whose tail drops the
    pending row's try; the start loads the window and reads that."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard import chat_persistence as cp
    from kiro_crew.dashboard import chat_resume_all, work_dispatch_batch
    from kiro_crew.dashboard.chat_utils import TRANSIENT_RETRY_KIND, _history_key_for

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    keys = ["chat-1-eager", "chat-2-waiting"]
    seed = _make_state(tmp_path / "sessions")
    log = seed.conversation_log
    waiting = _history_key_for(keys[1])
    log.append(waiting, "user", "summarise the logs", extra_meta={"human": True})
    log.append(waiting, "error", "Error: throttled", cls="msg msg-err")
    pending = {
        "kind": TRANSIENT_RETRY_KIND,
        TRANSIENT_NOTICE_META_KEY: TRANSIENT_NOTICE_THROTTLE_RETRYING,
    }
    pending |= {tr.TRY_META_KEY: 2, tr.PERSON_META_KEY: True}
    log.append(waiting, "error", "⟳ throttled", cls="msg msg-err", extra_meta=pending)
    log.append(_history_key_for(keys[0]), "user", "hello")  # newer: the one eager window
    log.append(_history_key_for(keys[0]), "assistant", "hi")
    import json

    (tmp_path / "open_slots.json").write_text(
        json.dumps({"keys": keys, "ts": 0.0}), encoding="utf-8"
    )
    monkeypatch.setattr(cp, "EAGER_WINDOW_RESTORES", 1)
    state = _make_state(tmp_path / "sessions")
    asyncio.run(cp.restore_open_slots_async(state))
    assert state._slots[keys[1]].window_pending  # restored lazily
    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", AsyncMock())
    monkeypatch.setattr(worker_orphans, "report_orphans", AsyncMock(return_value=0))
    monkeypatch.setattr(work_dispatch_batch, "restart_unstarted", AsyncMock())

    async def main() -> wr._Recovery:
        await _start_settled(state)
        rec = wr.recovery(state)
        if rec.task:
            rec.task.cancel()
        return rec

    rec = asyncio.run(main())
    wait = rec.chat_waits[keys[1]]
    assert (wait.tries, wait.person, rec.due[keys[1]][1]) == (2, True, tr.REASON)


# ── R2: a Stop holds up to the turn's start ─────────────────────────────────


def _queued_work_card(slot: _ChatSlot) -> None:
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY
    from kiro_crew.shared_crew.admission_entry import QUEUED_WORK_META_KEY

    slot.queue_insert(0, "a parked Shared Crew card", meta={QUEUED_WORK_META_KEY: "w-1"})
    slot._queue[0][RESTORED_QUEUE_KEY] = True


@pytest.mark.parametrize("card", [False, True])
def test_no_stop_is_lost_between_the_insert_and_the_turn(monkeypatch, rung, card) -> None:
    """Every await the real path takes after the insert, a Stop is pressed through the
    real Stop handler. None may find the resume already queued with nothing to stop."""
    from kiro_crew.dashboard.chat_api.turn_stop import stop_slot_turn
    from kiro_crew.shared_crew import admission_gate

    reads: list[list[str]] = []

    class _Parked:
        async def _cancelled_parked(self, ids: list[str]) -> None:
            reads.append(ids)
            await asyncio.sleep(0)  # the drain's one suspending read
            return None

    monkeypatch.setattr(admission_gate, "installed_service", lambda: _Parked())
    slot = _died_slot()
    if card:
        _queued_work_card(slot)
    state = _state(slot)
    state.memory_startup_task = None  # the drain goes on to its awaits and the turn's start
    state.sessions = MagicMock(final_drain_started=False)
    rec = _die(state, slot)
    lost: list[dict] = []
    done = asyncio.Event()

    async def ticker() -> None:
        while not done.is_set():
            queued = any(
                tr.VIA in str(e.get("meta")) or "nobody pressed Resume" in str(e.get("content"))
                for e in slot._queue
            )
            if queued and not slot.running:
                lost.append(await stop_slot_turn(state, slot))
            await asyncio.sleep(0)

    async def main() -> None:
        tick = asyncio.ensure_future(ticker())
        with patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()):
            try:
                await finished(tr.fire(rec, slot.key), "the resume fire")
            finally:
                done.set()
                await tick
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert lost == []
    assert reads == []  # no suspending read with the resume queued
    if card:  # refused before the insert: no person acted, so a person must look
        assert _rows(slot, GIVE_UP) == 1 and rung == ["chat_stopped_error"]
        assert [e["content"] for e in slot._queue] == ["a parked Shared Crew card"]


# ── R4 / S5: a close settles at its point of no return ─────────────────────


def _close(monkeypatch, state: Any, slot: _ChatSlot, *, refused: bool) -> list[dict]:
    """Run the real ``close_slot`` to its point of no return; the rows at that point.

    A refused close is the history-write refusal; a completed one is stopped right
    after the point of no return, where the pop and the archive begin."""
    from kiro_crew.dashboard import (
        chat_handlers as slot_lifecycle,  # its owners run on these globals
    )
    from kiro_crew.dashboard.chat_handlers import SlotCloseError

    state._warm_task_brief_not_before, state._warm_task_brief_last_seen = {}, {}
    state.get_slot = lambda name: state._slots.get(name)
    monkeypatch.setattr(
        slot_lifecycle, "_await_guarded_history_write", AsyncMock(return_value=not refused)
    )
    seen: list[dict] = []

    class _Archive(Exception):
        pass

    def at_the_archive(*_a: Any, **_k: Any) -> None:
        seen.extend(dict(m) for m in slot.messages)
        raise _Archive

    monkeypatch.setattr(slot_lifecycle.SlotRegistry, "open_takeover_basis", at_the_archive)
    with pytest.raises(SlotCloseError if refused else _Archive):
        asyncio.run(slot_lifecycle.close_slot(state, slot, slot.key))
    return seen


def test_a_refused_close_leaves_the_wait_and_the_resume_fires(monkeypatch, rung) -> None:
    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    _close(monkeypatch, state, slot, refused=True)
    assert slot.key in rec.chat_waits and _rows(slot, GIVE_UP) == 0
    go = AsyncMock(return_value=True)
    with (
        patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()),
        patch("kiro_crew.dashboard.chat_handlers._start_next_queued_turn", go),
    ):
        asyncio.run(tr.fire(rec, slot.key))
    assert go.await_count == 1 and rung == []


@pytest.mark.parametrize("reopen", ["before_due", "after_due"])
def test_closing_the_chat_ends_its_wait(monkeypatch, rung, reopen) -> None:
    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    at_archive = _close(monkeypatch, state, slot, refused=False)
    assert (at_archive[-1].get("meta") or {}).get(TRANSIENT_NOTICE_META_KEY) == GIVE_UP
    assert slot.key not in rec.chat_waits and rung == []
    twin = _ChatSlot(slot.key)  # reopened from history: the same rows
    twin.messages.extend(dict(m) for m in slot.messages)
    state._slots[slot.key] = twin
    if reopen == "after_due":
        asyncio.run(tr.fire(rec, slot.key))
    again = _state(twin)

    async def start() -> wr._Recovery:
        await _maybe(tr.reschedule_after_start(again, [(twin.key, PERSON)]))
        r = wr.recovery(again)
        if r.task:
            r.task.cancel()
        return r

    assert twin.key not in asyncio.run(start()).due
    last = (twin.messages[-1].get("meta") or {}).get(TRANSIENT_NOTICE_META_KEY)
    assert last == GIVE_UP and rung == []


# ── S3: a raise in the continue fails loud ──────────────────────────────────


def test_a_raise_in_the_continue_rings_and_a_resume_press_runs_once(monkeypatch, rung) -> None:
    """A raise past the insert: the give-up row and the bell over a resume that is in
    fact queued (the named limit). A person's Resume press then starts nothing more."""
    from kiro_crew.dashboard.chat_handlers import SlotContinueRefusal, continue_slot_turn

    async def boom(*_a: Any, **_k: Any) -> bool:
        raise RuntimeError("drain failed")

    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    with (
        patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()),
        patch("kiro_crew.dashboard.chat_handlers._start_next_queued_turn", boom),
    ):
        asyncio.run(tr.fire(rec, slot.key))
        assert len(slot._queue) == 1 and _rows(slot, GIVE_UP) == 1
        assert rung == ["chat_stopped_error"] and slot.key not in rec.chat_waits
        with pytest.raises(SlotContinueRefusal) as refused:
            asyncio.run(
                continue_slot_turn(
                    state, slot, directive_user_origin=True, allow_restored_queue=True
                )
            )
    assert refused.value.code == "slot_queue_pending" and len(slot._queue) == 1


# ── S1: the scan cannot hurt the start ──────────────────────────────────────


def test_an_unreadable_window_skips_one_chat_and_the_start_goes_on(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_resume_all
    from kiro_crew.dashboard import state as dashboard_state
    from kiro_crew.dashboard import work_dispatch_batch

    slots = [_died_slot(f"chat-{i}") for i in range(3)]
    for slot in slots:
        _die(_state(slot), slot)
    state = _state(*slots)
    real_load = dashboard_state.load_window_off_loop

    async def load(slot: Any) -> None:
        if slot is slots[0]:
            raise OSError("transcript unreadable")
        await real_load(slot)

    monkeypatch.setattr(dashboard_state, "load_window_off_loop", load)
    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", AsyncMock())
    monkeypatch.setattr(
        chat_resume_all, "collect_interrupted_idle", lambda *_a, **_k: [(s.key, s) for s in slots]
    )
    monkeypatch.setattr(wr, "_session_key", lambda _s: PERSON)
    orphans = AsyncMock(return_value=0)
    batch = AsyncMock()
    monkeypatch.setattr(worker_orphans, "report_orphans", orphans)
    monkeypatch.setattr(work_dispatch_batch, "restart_unstarted", batch)

    async def main() -> wr._Recovery:
        await _start_settled(state)
        rec = wr.recovery(state)
        if rec.task:
            rec.task.cancel()
        return rec

    rec = asyncio.run(main())
    assert orphans.await_count == 1 and batch.await_count == 1
    assert sorted(rec.due) == ["chat-1", "chat-2"]


def test_a_raising_scan_never_leaves_the_start(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_resume_all, work_dispatch_batch

    async def broken(*_a: Any) -> None:
        raise RuntimeError("scan failed")

    monkeypatch.setattr(tr, "reschedule_after_start", broken)
    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", AsyncMock())
    monkeypatch.setattr(chat_resume_all, "collect_interrupted_idle", lambda *_a, **_k: [])
    orphans, batch = AsyncMock(return_value=0), AsyncMock()
    monkeypatch.setattr(worker_orphans, "report_orphans", orphans)
    monkeypatch.setattr(work_dispatch_batch, "restart_unstarted", batch)
    asyncio.run(wr.resume_after_start(_state()))
    assert orphans.await_count == 1 and batch.await_count == 1


# ── S2: one writer of the give-up row ───────────────────────────────────────


@pytest.mark.parametrize("how", ["idle_stop", "close"])
def test_a_wait_a_persons_turn_replaced_writes_no_row(monkeypatch, rung, how) -> None:
    from kiro_crew.dashboard.state_parts.transcript_rows import is_turn_interrupted

    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    slot.append("user", "never mind, do this", "msg msg-u", meta={"human": True})
    slot._turns_started += 1
    slot.append("assistant", "done, here it is", "msg msg-a")
    if how == "idle_stop":
        assert asyncio.run(wr.stop_held(state, slot)) is True
    else:
        _close(monkeypatch, state, slot, refused=False)
    assert _rows(slot, GIVE_UP) == 0 and not is_turn_interrupted(slot.messages)
    assert slot.key not in rec.chat_waits


# ── R3: a person's Continue on a finished chat is the person's ──────────────


def test_a_continue_press_on_a_finished_chat_is_the_persons() -> None:
    person = {"role": "user", "content": "go", "meta": {"human": True}}
    done = {"role": "assistant", "content": "done"}
    press = {"role": "inject", "content": "carry on", "meta": {"injectKind": "recovery"}}
    err = {"role": "error", "content": "Error"}
    pending = {
        "role": "error",
        "content": "⟳",
        "meta": {tr.TRY_META_KEY: 3, tr.PERSON_META_KEY: True},
    }
    assert tr.streak([person, done, press, err]) == (0, True)
    # The completed turn ends the old count: a new streak, still the person's.
    assert tr.streak([person, err, pending, press, done, press, err]) == (0, True)
    assert tr.streak([person, err, pending, press, err]) == (3, True)  # count kept


# ── S4: the count, as a class ────────────────────────────────────────────────

_H = {"role": "user", "content": "go", "meta": {"human": True}}
_PEER = {"role": "user", "content": "peer"}
_E = {"role": "error", "content": "Error"}
_REC = {"role": "inject", "content": "[resume]", "meta": {"injectKind": "recovery"}}
_REP = {"role": "inject", "content": "[replay]", "meta": {"injectKind": "user_replay"}}
_CRON = {"role": "inject", "content": "[cron]", "meta": {"injectKind": "cron"}}
_NUD = {"role": "nudge", "content": "cycle"}
_SUB = {"role": "subagent", "content": "child"}
_ANS = {"role": "assistant", "content": "done"}
_DISP = {"role": "inject", "content": "note"}
_SYS = {"role": "assistant", "content": "notice", "meta": {"kind": "compaction"}}
_ANCH = {"role": "assistant", "content": ""}
_GU = {"role": "error", "content": "x", "meta": {TRANSIENT_NOTICE_META_KEY: GIVE_UP}}
_KINDS = [_H, _PEER, _E, _REC, _REP, _CRON, _NUD, _SUB, _ANS, _DISP, _SYS, _ANCH, _GU]
#: What one automatic resumed turn can write before it dies again (no person, no peer).
_BODIES = [[], [_ANS, _DISP], [_ANS, _E, _REC], [_SYS, _ANCH], [_REP], [_ANS, _REP, _ANS]]
#: The window cut: 500 rows of a long turn before the enumerated ones.
_CUT = [{"role": "tool", "content": "ran"}] * 500


def _completes(body: list[dict]) -> bool:
    """Whether a resumed turn's body holds a reply that completed it: no error is the
    next row after it, rows that only show something looked through. That
    interruption's count ends there, by rule."""
    rows = body + [_E]
    for i, row in enumerate(rows):
        if row is _ANS:
            after = [r for r in rows[i + 1 :] if r not in (_DISP, _SYS, _ANCH)]
            if after[0] is not _E:
                return True
    return False


@pytest.mark.parametrize("cut", [False, True])
def test_the_count_holds_over_every_row_sequence(monkeypatch, cut) -> None:
    """Every prefix of up to two row kinds, then a first throttle, then every choice of
    resumed-turn bodies over cap+1 resumes: automation never resumes one interruption
    past the cap, and a first throttle never reads as the cap (never the bell)."""
    import itertools

    cap = 3
    monkeypatch.setattr(wr, "max_tries", lambda: cap)
    prefixes = [list(p) for n in range(3) for p in itertools.product(_KINDS, repeat=n)]
    for prefix in prefixes:
        rows = (_CUT if cut else []) + prefix + [_E]
        assert tr.streak(rows)[0] == 0, prefix  # a first throttle: try 1, never the bell
        if cut and len(prefix) > 1:
            continue  # behind the cut, the resumes' rows are the same; one row of prefix will do
        for choice in itertools.product(range(len(_BODIES)), repeat=cap + 1):
            t, run = list(rows), 0
            for c in choice:
                tries = tr.streak(t)[0]
                if tries >= cap:
                    break
                assert tries == run, (prefix, choice)  # the count is this interruption's
                t += [{"role": "error", "content": "⟳", "meta": {tr.TRY_META_KEY: tries + 1}}, _REC]
                t += _BODIES[c] + [_E]
                run = 0 if _completes(_BODIES[c]) else run + 1
                assert run <= cap, (prefix, choice)
