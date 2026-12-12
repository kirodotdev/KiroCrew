"""How a chat's pending resume reads the transcript, settles, and takes its turn.

Class 1: one row predicate (``_turn_row``) decides whether a row opens or answers a
turn; the streak, the "moved on" test and the restart scan read nothing else, so a
row that only shows something never resets, moves or hides a wait. Class 2: every
exit of the fire that neither dispatches nor looks again settles the wait. Class 3:
only a chat a person started goes first, unpaced and unstamped.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import work_ledger_helpers
from test_transient_resume import PERSON, _die, _died_slot, _rows, _state

from kiro_crew.dashboard import transient_resume as tr
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_utils import (
    TRANSIENT_NOTICE_META_KEY,
    TRANSIENT_NOTICE_THROTTLE_GIVE_UP,
    TRANSIENT_NOTICE_THROTTLE_RETRYING,
)
from kiro_crew.dashboard.state import _ChatSlot

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

GIVE_UP = TRANSIENT_NOTICE_THROTTLE_GIVE_UP
_isolated_home = work_ledger_helpers._isolated_home


@pytest.fixture
def rung(monkeypatch) -> list[str]:
    """The dead-turn bell's notes, as ``test_transient_resume`` records them."""
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    notes: list[str] = []
    for mod in (seams, chat_runner):
        monkeypatch.setattr(mod, "_ring_turn_died", lambda _t, note: notes.append(note))
    return notes


@pytest.fixture
def started():
    """Neutralize SEL and the real turn dispatch behind ``continue_slot_turn``."""
    go = AsyncMock(return_value=True)
    with (
        patch("kiro_crew.dashboard.chat_handlers.sel", return_value=MagicMock()),
        patch("kiro_crew.dashboard.chat_handlers._start_next_queued_turn", go),
    ):
        yield go


def _fire(state: Any, slot: _ChatSlot) -> None:
    asyncio.run(tr.fire(wr.recovery(state), slot.key))


def _last_notice(slot: _ChatSlot) -> Any:
    return (slot.messages[-1].get("meta") or {}).get(TRANSIENT_NOTICE_META_KEY)


def _in_probe(monkeypatch, act) -> None:
    """Run *act* inside ``continue_slot_turn``'s sub-agent probe, under the slot lock."""
    from kiro_crew.dashboard import chat_handlers

    async def probe(state, slot, key, verb):
        act(slot, state)
        await asyncio.sleep(0)
        return None

    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", probe)


def _restart(state: Any, slot: _ChatSlot) -> wr._Recovery:
    """A gateway start's reschedule, on a running loop, its timer task then cancelled."""

    async def main() -> wr._Recovery:
        await tr.reschedule_after_start(state, [(slot.key, PERSON)])
        rec = wr.recovery(state)
        if rec.task:
            rec.task.cancel()
        return rec

    return asyncio.run(main())


def _pending(n: int) -> dict:
    return {"role": "error", "content": "⟳", "meta": {tr.TRY_META_KEY: n}}


# ── Class 1: one row predicate ────────────────────────────────────────────


def test_a_display_inject_keeps_the_streak() -> None:
    user = {"role": "user", "content": "go"}
    err = {"role": "error", "content": "Error"}
    resumed = {"role": "inject", "content": "resume", "meta": {"injectKind": "recovery"}}
    half = {"role": "assistant", "content": "half"}
    shown = {"role": "inject", "content": "policy notice"}  # no turn injectKind
    rows = [user, err, _pending(1), resumed, half, shown, err]
    assert tr.tries_in(rows) == 1
    for n in range(2, 7):
        rows += [_pending(n), resumed, half, shown, err]
    assert tr.tries_in(rows) == 6  # the cap bites: six spent


def _anchor(slot: _ChatSlot) -> None:
    from kiro_crew.dashboard import chat_runner

    chat_runner._attach_file_changes(
        slot, {"file_changes": [{"path": "a.py", "kind": "edit"}]}, 0, 0, 0, None
    )


_WRITERS = {
    # The dying turn's own finally: the file-changes anchor, a content-less assistant row.
    "file_changes_anchor": _anchor,
    # A /note from a cron or an app (chat_api/slot_note.py): a display inject.
    "slot_note": lambda s: s.append("inject", "note from cron", "reconcile-note"),
    # The steer policy notice (chat_turn/deny_chokepoints.py): an untagged inject.
    "steer_notice": lambda s: s.append("inject", "a steer was refused", "msg"),
    # A system notice in assistant role (memory guard, session recycle, task runner).
    "system_notice": lambda s: s.append(
        "assistant", "recycled", "msg", meta={"kind": "compaction"}
    ),
    # The engine-fallback line (engine_fallback.py) and project MCP cards: notice rows.
    "notice_row": lambda s: s.append("notice", "running on the fallback engine", "msg msg-info"),
    # The Trust kept/reset row a gateway start writes (chat_trust_restart.py:668).
    "trust_row": lambda s: s.append(
        "system", "Trust kept", "msg", meta={"kind": "trust_kept_notice"}
    ),
}


@pytest.mark.parametrize("writer", sorted(_WRITERS))
def test_a_row_that_only_shows_something_does_not_strand_the_wait(started, rung, writer) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    _WRITERS[writer](slot)
    _fire(state, slot)
    assert started.await_count == 1 and rung == []


@pytest.mark.parametrize("writer", sorted(_WRITERS))
def test_a_restart_finds_the_wait_past_rows_that_only_show(monkeypatch, writer) -> None:
    slot = _died_slot()
    _die(_state(slot), slot)
    _WRITERS[writer](slot)
    state = _state(slot)  # the gateway started again: nothing in memory
    monkeypatch.setattr(wr, "is_bound", lambda _k: False)
    rec = _restart(state, slot)
    assert rec.chat_waits[slot.key].tries == 1 and rec.due[slot.key][1] == tr.REASON


def test_a_reply_after_the_wait_is_a_turn_and_moves_it(started) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    slot.append("assistant", "here is the answer", "msg msg-a")
    _fire(state, slot)
    assert started.await_count == 0 and _last_notice(slot) is None  # nothing appended


# ── Class 2: every exit settles ────────────────────────────────────────────


@pytest.mark.parametrize(
    ("act", "give_up", "bell"),
    [
        ("stop", True, False),
        ("switch_off", True, True),
        ("question", True, False),
        ("message", False, False),
    ],
)
def test_an_act_inside_the_continue_window_wins(
    monkeypatch, started, rung, act, give_up, bell
) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    on = {"v": True}
    monkeypatch.setattr(wr, "auto_resume_on", lambda: on["v"])
    seen: dict[str, Any] = {}

    def inside(s: _ChatSlot, st: Any) -> None:
        if act == "stop":
            # The idle-slot Stop route's drop (``stop_held``'s first step, synchronous).
            seen["dropped"] = bool(tr.stop(wr.recovery(st), s))
        elif act == "switch_off":
            on["v"] = False
        elif act == "question":
            st._pending_questions = {"q": {"slot": s.key, "questions": ["?"]}}
        else:
            s.append("user", "do this instead", "msg msg-u")

    _in_probe(monkeypatch, inside)
    _fire(state, slot)
    assert started.await_count == 0
    assert (_rows(slot, GIVE_UP) == 1) is give_up
    assert rung == (["chat_stopped_error"] if bell else [])
    assert seen.get("dropped", True) is True
    assert slot.key not in wr.recovery(state).chat_waits


_EXITS = [
    ("slot_running", False),
    ("slot_queue_pending", False),
    ("slot_approval_pending", False),
    ("slot_stopping", False),
    ("turn_not_failed", True),
    ("slot_empty", True),
    ("session_start_repeat", True),
    ("raise", True),
]


@pytest.mark.parametrize(("code", "bell"), _EXITS)
def test_every_exit_that_does_not_dispatch_settles(monkeypatch, rung, code, bell) -> None:
    from kiro_crew.dashboard import chat_handlers

    async def refuse(*_a: Any, **_k: Any) -> str:
        if code == "raise":
            raise RuntimeError("boom")
        raise chat_handlers.SlotContinueRefusal(code, code)

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", refuse)
    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    _fire(state, slot)
    assert _last_notice(slot) == GIVE_UP
    assert rung == (["chat_stopped_error"] if bell else [])
    assert slot.key not in rec.chat_waits  # settled: nothing left to resume it


def test_running_sub_agents_look_again_at_no_try(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers

    async def refuse(*_a: Any, **_k: Any) -> str:
        raise chat_handlers.SlotContinueRefusal("children", "slot_subagents_running")

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", refuse)
    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)

    async def main() -> None:
        await tr.fire(rec, slot.key)
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert rec.chat_waits[slot.key].tries == 1 and slot.key in rec.due
    assert _last_notice(slot) == TRANSIENT_NOTICE_THROTTLE_RETRYING


def test_the_cap_is_read_at_the_fire(monkeypatch, started, rung) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    monkeypatch.setattr(wr, "max_tries", lambda: 0)  # lowered below this try during the wait
    _fire(state, slot)
    assert started.await_count == 0 and _last_notice(slot) == GIVE_UP
    assert rung == ["chat_stopped_error"]


def test_a_settled_wait_is_not_resumed_after_a_restart(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers

    async def refuse(*_a: Any, **_k: Any) -> str:
        raise chat_handlers.SlotContinueRefusal("queued", "slot_queue_pending")

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", refuse)
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    _fire(state, slot)
    again = _state(slot)
    monkeypatch.setattr(wr, "is_bound", lambda _k: False)
    assert slot.key not in _restart(again, slot).due


def test_a_restart_skips_a_bound_session(monkeypatch) -> None:
    slot = _died_slot()
    _die(_state(slot), slot)
    state = _state(slot)
    monkeypatch.setattr(wr, "is_bound", lambda _k: True)
    assert slot.key not in _restart(state, slot).due


def test_an_agent_started_turn_is_not_taken() -> None:
    turn = SimpleNamespace(_prompt_depth=0, _agent_started=True)
    exc = Exception("throttled")
    exc.transient, exc.throttle = True, True  # type: ignore[attr-defined]
    assert tr.ended_on_transient(turn, exc, None) == ""


# ── Class 3: who goes first ─────────────────────────────────────────────────


def _person_slot() -> _ChatSlot:
    slot = _ChatSlot("chat-h")
    slot.append("user", "summarise the logs", "msg msg-u", meta={"human": True})
    slot.append("error", "Error: throttled", "msg msg-err")
    return slot


def test_only_a_chat_a_person_started_is_unstamped(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat_delivery import START_BACKGROUND_META_KEY

    calls: list[dict] = []

    async def record(*_a: Any, **kw: Any) -> str:
        calls.append(kw.get("extra_meta") or {})
        return "resumed"

    monkeypatch.setattr(chat_handlers, "continue_slot_turn", record)
    bot, person = _died_slot(), _person_slot()
    for slot in (bot, person):
        state = _state(slot)
        rec = _die(state, slot)
        assert rec.chat_waits[slot.key].person is (slot is person)
        _fire(state, slot)
    assert [START_BACKGROUND_META_KEY in meta for meta in calls] == [True, False]


def test_only_a_chat_a_person_started_skips_the_pacing(monkeypatch) -> None:
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    rec = wr._Recovery(SimpleNamespace())
    order: list[tuple[str, bool]] = []

    async def fake_paced(self: Any, coro: Any, *, paced: bool = True) -> None:
        frame = coro.cr_frame.f_locals  # a due entry goes through ``_send_due``
        order.append((frame.get("target", frame.get("name")), paced))
        coro.close()
        rec.due.pop(order[-1][0], None)  # what the closed resume would have taken

    monkeypatch.setattr(wr._Recovery, "_paced", fake_paced)
    now = wr.time.monotonic()
    for i in range(3):
        rec.due[f"bot{i}"] = (now - 10 + i, tr.REASON, "")
        rec.chat_waits[f"bot{i}"] = tr.Wait(lambda: None, 1, 0, 0, True, False)
    rec.due["person"] = (now - 1, tr.REASON, "")
    rec.chat_waits["person"] = tr.Wait(lambda: None, 1, 0, 0, True, True)
    asyncio.run(rec._run())
    assert order[0] == ("person", False)
    assert sorted(order[1:]) == [("bot0", True), ("bot1", True), ("bot2", True)]


def test_a_due_transient_entry_reaches_the_fire(monkeypatch) -> None:
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    fired: list[str] = []

    async def fake_fire(rec: Any, name: str) -> None:
        fired.append(name)

    monkeypatch.setattr(tr, "fire", fake_fire)
    rec = wr._Recovery(SimpleNamespace(_slots={}))

    async def main() -> None:
        rec.due["chat-x"] = (wr.time.monotonic() - 1, tr.REASON, "")
        await rec._run()
        await asyncio.gather(*list(rec.inflight))

    asyncio.run(main())
    assert fired == ["chat-x"]


# ── F7, F8: a worker under the setting ──────────────────────────────────────


@pytest.fixture
def _worker(monkeypatch):
    from work_ledger_helpers import CONDUCTOR, WORKER, _new_item

    from kiro_crew import work_ledger as wl
    from kiro_crew.dashboard import memory_guard_report as mgr

    item_id = _new_item()
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item_id, worker_session_key=WORKER)
    calls: list[str] = []

    async def fake_record(state, worker_key, conductor_key, item, summary, *, apply, operation):
        calls.append(summary)
        return item

    monkeypatch.setattr(mgr, "record_gateway_report", fake_record)
    slot = SimpleNamespace(key="chat-w", running=False, _queue=[], messages=[])
    state = SimpleNamespace(
        _slots={"chat-w": slot, "c": SimpleNamespace(key=CONDUCTOR.split(":")[-1])}
    )
    monkeypatch.setattr(wr, "_session_key", lambda s: WORKER if s is slot else CONDUCTOR)
    return SimpleNamespace(wl=wl, item=item_id, conductor=CONDUCTOR, state=state, calls=calls)


def test_a_worker_gives_up_naming_the_tries_it_ran(monkeypatch, _worker) -> None:
    _worker.wl.apply_recovery_report(
        _worker.conductor, _worker.item, summary=f"{wr.TRACE_PREFIX} 5/6: x", wake_at=wr._iso_in(60)
    )
    monkeypatch.setattr(wr, "max_tries", lambda: 3)  # lowered during the streak
    asyncio.run(wr._Recovery(_worker.state)._resume("chat-w", "error", ""))
    assert len(_worker.calls) == 1 and "gave up after 5 tries" in _worker.calls[0]


def test_a_worker_obeys_a_cap_of_two(monkeypatch, _worker) -> None:
    from kiro_crew.config import live

    _worker.wl.apply_recovery_report(
        _worker.conductor, _worker.item, summary=f"{wr.TRACE_PREFIX} 2/2: x", wake_at=wr._iso_in(60)
    )
    monkeypatch.setattr(
        live,
        "adopted",
        lambda: SimpleNamespace(work_ledger=SimpleNamespace(auto_resume_tries=2, auto_resume=True)),
    )
    asyncio.run(wr._Recovery(_worker.state)._resume("chat-w", "error", ""))
    assert len(_worker.calls) == 1 and "gave up after 2 tries" in _worker.calls[0]


def test_a_gateway_stopping_leaves_the_wait_to_the_next_start(monkeypatch, started) -> None:
    from kiro_crew.dashboard import goal_reminder

    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    monkeypatch.setattr(goal_reminder, "gateway_stopping", lambda: True)
    _fire(state, slot)
    assert started.await_count == 0
    assert _last_notice(slot) == TRANSIENT_NOTICE_THROTTLE_RETRYING  # the start reschedules it


def test_an_unreadable_question_store_holds_the_resume(monkeypatch, started) -> None:
    from kiro_crew.dashboard.handlers import ask_question

    def broken(*_a: Any) -> list:
        raise OSError("unreadable")

    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    monkeypatch.setattr(ask_question, "pending_question_cards", broken)
    _fire(state, slot)
    assert started.await_count == 0 and _last_notice(slot) == GIVE_UP


_OPENERS = {
    "nudge": {"role": "nudge", "content": "cycle 4"},
    "turn_inject": {"role": "inject", "content": "cron ran", "meta": {"injectKind": "cron"}},
    "subagent": {"role": "subagent", "content": "child done"},
}


@pytest.mark.parametrize("opener", sorted(_OPENERS))
@pytest.mark.parametrize("before", ["person_turn_died", "completed_reply"])
def test_a_turn_automation_opened_is_never_a_persons(opener, before) -> None:
    """(a) a person's message whose turn ended on an error card with no pending row, or
    (b) a completed reply, then a turn a nudge, a turn inject or a sub-agent opened,
    which dies: a new streak, not a person's."""
    person = {"role": "user", "content": "go", "meta": {"human": True}}
    err = {"role": "error", "content": "Error"}
    if before == "person_turn_died":
        rows = [person, err]
    else:
        rows = [person, {"role": "assistant", "content": "done"}]
    assert tr.streak(rows + [_OPENERS[opener], err]) == (0, False)


def test_a_resume_press_continues_the_persons_turn() -> None:
    person = {"role": "user", "content": "go", "meta": {"human": True}}
    err = {"role": "error", "content": "Error"}
    press = {"role": "inject", "content": "carry on", "meta": {"injectKind": "recovery"}}
    assert tr.streak([person, err, press, err]) == (0, True)
    pending = {
        "role": "error",
        "content": "⟳",
        "meta": {tr.TRY_META_KEY: 1, tr.PERSON_META_KEY: True},
    }
    assert tr.streak([person, err, pending, press, err]) == (1, True)
