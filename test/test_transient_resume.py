"""A chat with no work item goes on by itself after a throttle or a provider 5xx.

``dashboard/transient_resume.py`` on ``worker_recovery``'s schedule: which dead turns
it takes, the streak it counts from the transcript, the continue it runs (the Resume
button's own ``continue_slot_turn``, with no person's authority), and every act of a
person that wins over it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.dashboard import transient_resume as tr
from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.chat_utils import (
    SYNTHETIC_RECOVERY_KIND,
    TRANSIENT_NOTICE_META_KEY,
    TRANSIENT_NOTICE_RETRYING,
    TRANSIENT_NOTICE_THROTTLE_GIVE_UP,
    TRANSIENT_NOTICE_THROTTLE_RETRYING,
)
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.dashboard.state_parts.transcript_rows import is_turn_interrupted
from kiro_crew.history_schema import CHANNEL_ORIGIN_META_KEY
from kiro_crew.testing.wait import await_until

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

PERSON = "dashboard:a-person"


@pytest.fixture(autouse=True)
def saves() -> Iterator[AsyncMock]:
    """A disk that takes every strict save: these states have no transcript of their own."""
    from kiro_crew.dashboard import chat_persistence

    save = AsyncMock(return_value=True)
    with patch.object(chat_persistence, "save_slot_off_loop", save):
        yield save


def _state(*slots: _ChatSlot) -> Any:
    state = MagicMock(spec=DashboardState)
    state._slots = {s.key: s for s in slots}
    state.push_slots_update = MagicMock()
    state.broadcast_ws = MagicMock()
    state.subagents = None
    state._pending_questions = {}
    return state


def _died_slot(key: str = "chat-p") -> _ChatSlot:
    slot = _ChatSlot(key)
    slot.append("user", "summarise the logs", "msg msg-u")
    slot.append("error", "Error: throttled", "msg msg-err")
    return slot


def _turn(state: Any, slot: _ChatSlot, cause: str = tr.THROTTLE) -> SimpleNamespace:
    return SimpleNamespace(
        state=state, slot=slot, session_key=PERSON, client=object(), ended_on_transient=cause
    )


@pytest.fixture
def rung(monkeypatch) -> list[str]:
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


def _die(state: Any, slot: _ChatSlot, cause: str = tr.THROTTLE) -> wr._Recovery:
    """The dead-turn bell's choke point, as ``chat_runner`` calls it, then the schedule."""
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    async def main() -> wr._Recovery:
        seams._notify_turn_died(_turn(state, slot, cause), "chat_stopped_error")
        rec = wr.recovery(state)
        if rec.task:
            rec.task.cancel()
        return rec

    return asyncio.run(main())


async def _start_settled(state: Any) -> None:
    """A gateway start, and the waiting-chat scan it runs as its own task, both done;
    the resume timer's loop is left waiting."""
    if not isinstance(getattr(state, "_background_tasks", None), set):
        state._background_tasks = set()
    await wr.resume_after_start(state)
    timer = getattr(getattr(state, "_worker_recovery", None), "task", None)
    tasks = [t for t in list(state._background_tasks) if t is not timer]
    await await_until(asyncio.gather(*tasks, return_exceptions=True), what="the start's tasks")


def _fire(state: Any, slot: _ChatSlot) -> None:
    asyncio.run(tr.fire(wr.recovery(state), slot.key))


def _rows(slot: _ChatSlot, notice: str) -> int:
    return sum(
        1 for m in slot.messages if (m.get("meta") or {}).get(TRANSIENT_NOTICE_META_KEY) == notice
    )


@pytest.mark.parametrize(
    ("cause", "notice"),
    [
        (tr.THROTTLE, TRANSIENT_NOTICE_THROTTLE_RETRYING),
        (tr.SERVER_ERROR, TRANSIENT_NOTICE_RETRYING),
    ],
)
def test_a_persons_chat_resumes_without_a_press(rung, started, cause, notice) -> None:
    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot, cause)
    assert rung == []
    assert rec.due[slot.key][1] == tr.REASON
    assert slot.messages[-1]["meta"][tr.TRY_META_KEY] == 1
    assert _rows(slot, notice) == 1
    # The pending row last still reads as an interrupted turn, so the continue runs.
    assert is_turn_interrupted(slot.messages)
    _fire(state, slot)
    assert started.await_count == 1
    entry = slot._queue[0]
    assert entry["kind"] == SYNTHETIC_RECOVERY_KIND
    assert "nobody pressed Resume" in entry["content"]
    assert "the user has asked you to carry on" not in entry["content"]


def test_the_resume_carries_no_persons_authority(started) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    _fire(state, slot)
    entry = slot._queue[0]
    # The queue stamps only a True origin: absent is the automation's False.
    assert not entry.get("_directive_user_origin")
    assert not entry.get("_directive_owner_origin")
    assert not entry.get("_directive_channel_origin")
    assert slot._turn_owner_sent is not True  # an owner's override is never re-granted


def test_an_approval_waiting_still_asks_and_blocks_the_resume(started) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)

    async def main() -> None:
        slot._approval_futures["tool-1"] = asyncio.get_running_loop().create_future()
        await tr.fire(wr.recovery(state), slot.key)

    asyncio.run(main())
    assert started.await_count == 0
    assert not slot._queue
    assert _rows(slot, TRANSIENT_NOTICE_THROTTLE_GIVE_UP) == 1


def test_stop_during_the_wait_drops_the_resume(started) -> None:
    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    with patch.object(wr, "save_now", AsyncMock(return_value=True)):  # the row lands
        assert asyncio.run(wr.stop_held(state, slot)) is True
    assert slot.key not in rec.due and slot.key not in rec.chat_waits
    assert _rows(slot, TRANSIENT_NOTICE_THROTTLE_GIVE_UP) == 1
    _fire(state, slot)
    assert started.await_count == 0


def test_a_stop_from_any_surface_drops_it_at_the_fire(started) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    slot._stop_generation += 1  # a Stop the linked channel or the API counted
    _fire(state, slot)
    assert started.await_count == 0
    assert _rows(slot, TRANSIENT_NOTICE_THROTTLE_GIVE_UP) == 1


@pytest.mark.parametrize("act", ["message", "resume_press"])
def test_a_persons_turn_during_the_wait_replaces_it(started, act) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    # The person's own turn starts: a typed message, or Resume on the error card.
    if act == "message":
        slot.append("user", "never mind, do this instead", "msg msg-u")
    else:
        slot.append("inject", "[Continue — requested by the user]", "msg", meta={"injectKind": "x"})
    slot._turns_started += 1
    _fire(state, slot)
    assert started.await_count == 0  # one turn ran, the person's; never two
    assert not slot._queue


def test_a_new_death_replaces_the_older_wait(rung) -> None:
    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    first = rec.due[slot.key][0]
    slot.append("inject", "resumed", "msg", meta={"injectKind": "x"})
    slot.append("error", "Error: throttled", "msg msg-err")
    rec = _die(state, slot)
    assert rec.chat_waits[slot.key].tries == 2 and rec.due[slot.key][0] != first


@pytest.mark.parametrize("held", ["pause", "archive", "question"])
def test_a_pause_archive_or_question_drops_it(monkeypatch, started, held) -> None:
    from kiro_crew import crew_pause
    from kiro_crew.dashboard import relay_archive

    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    if held == "pause":
        monkeypatch.setattr(crew_pause, "holds_slot", lambda _s: True)
    elif held == "archive":
        monkeypatch.setattr(relay_archive, "is_relay_archive", lambda _s: True)
    else:
        state._pending_questions = {"q1": {"slot": slot.key, "questions": ["?"]}}
    _fire(state, slot)
    assert started.await_count == 0
    assert _rows(slot, TRANSIENT_NOTICE_THROTTLE_GIVE_UP) == 1


@pytest.mark.parametrize("how", ["closed", "replaced"])
def test_a_closed_or_replaced_chat_is_not_resumed(started, how) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    if how == "closed":
        del state._slots[slot.key]
    else:
        state._slots[slot.key] = _ChatSlot(slot.key)
    _fire(state, slot)
    assert started.await_count == 0


def test_the_switch_off_during_the_wait_rings_instead(monkeypatch, rung, started) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    _fire(state, slot)
    assert started.await_count == 0
    assert rung == ["chat_stopped_error"]
    assert _rows(slot, TRANSIENT_NOTICE_THROTTLE_GIVE_UP) == 1


def test_the_cap_is_the_setting_and_past_it_the_bell_rings(monkeypatch, rung) -> None:
    from kiro_crew.config import live

    monkeypatch.setattr(
        live, "adopted", lambda: SimpleNamespace(work_ledger=SimpleNamespace(auto_resume_tries=2))
    )
    assert wr.max_tries() == 2
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    for _ in range(2):
        slot.append("inject", "resumed", "msg", meta={"injectKind": "x"})
        slot.append("error", "Error: throttled", "msg msg-err")
        rec = _die(state, slot)
    assert rung == ["chat_stopped_error"]  # the third death: 2 tries spent
    assert tr.streak(slot.messages)[0] == 2 and slot.key in rec.due  # the 2nd wait stands


@pytest.mark.parametrize("tries", [2, 0])
def test_a_job_turn_that_resumes_later_is_not_called_given_up(monkeypatch, rung, tries) -> None:
    """The row that says Kiro Crew does not try again is for a turn nothing resumes."""
    from kiro_crew.config import live
    from kiro_crew.dashboard import background_tasks as dash_bt
    from kiro_crew.dashboard import chat_runner, failed_job_turns
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    ledger = SimpleNamespace(auto_resume=True, auto_resume_tries=tries)
    monkeypatch.setattr(live, "adopted", lambda: SimpleNamespace(work_ledger=ledger))
    monkeypatch.setattr(chat_runner, "_stop_pressed", lambda _turn: False)
    told: list[str] = []
    monkeypatch.setattr(dash_bt, "_notice", lambda _s, key, _text, _meta=None: told.append(key))
    slot = _died_slot()
    state = _state(slot)
    turn = _turn(state, slot)
    turn._prompt_depth, turn._job_wake, turn.died_notice = 0, True, "chat_stopped_error"

    async def main() -> None:
        seams._notify_turn_died(turn, turn.died_notice)
        if timer := wr.recovery(state).task:
            timer.cancel()
        failed_job_turns.note_turn_end(state, slot, turn)

    asyncio.run(main())
    assert (told, rung) == (([], []) if tries else ([slot.key], ["chat_stopped_error"]))


def test_the_setting_is_clamped() -> None:
    from kiro_crew.config.section_builders import _build_work_ledger_config

    def tries(raw: Any) -> int:
        return _build_work_ledger_config({"auto_resume_tries": raw}).auto_resume_tries

    assert (tries(99), tries(0), tries("x"), tries(True), tries(3)) == (20, 1, 6, 6, 3)
    assert _build_work_ledger_config({}).auto_resume_tries == 6


def _pending(n: int) -> dict:
    return {"role": "error", "content": "⟳", "meta": {tr.TRY_META_KEY: n}}


def test_the_count_is_a_streak() -> None:
    user = {"role": "user", "content": "go"}
    err = {"role": "error", "content": "Error"}
    resumed = {"role": "inject", "content": "resume", "meta": {"injectKind": "recovery"}}
    done = {"role": "assistant", "content": "all done"}
    partial = {"role": "assistant", "content": "half"}
    assert tr.streak([user, err, _pending(1), resumed, err, _pending(2)])[0] == 2
    # A post-token death: the partial reply is not a completed turn.
    assert tr.streak([user, err, _pending(1), resumed, partial, err])[0] == 1
    # A completed turn, then a cron turn that died: a new streak.
    assert tr.streak([user, err, _pending(1), resumed, done, resumed, err])[0] == 0
    # Openers between two waits (an inject, a nudge, a sub-agent completion) that no
    # reply completed keep the streak: 2.
    nudge = {"role": "nudge", "content": "cycle 3"}
    child = {"role": "subagent", "content": "child done"}
    assert tr.streak([user, err, _pending(1), resumed, nudge, child, err, _pending(2)])[0] == 2
    # A person's message starts one too.
    assert tr.streak([user, err, _pending(1), resumed, err, user, err])[0] == 0


@pytest.mark.parametrize("odd", [["recovery"], {"recovery": 1}], ids=["a-list", "a-dict"])
def test_a_kind_that_is_no_string_reads_as_no_kind(odd) -> None:
    """A hand-edited transcript may hold any type there, and these two have no hash."""
    user = {"role": "user", "content": "go", "meta": {CHANNEL_ORIGIN_META_KEY: True}}
    notice = {"role": "error", "content": "Error", "meta": {TRANSIENT_NOTICE_META_KEY: odd}}
    inject = {"role": "inject", "content": "a note", "meta": {"injectKind": odd}}
    answer = {"role": "assistant", "content": "done", "meta": {"kind": odd}}
    assert tr.streak([user, _pending(2), inject, notice]) == (2, False)
    assert tr._pending_row([user, _pending(2), inject, notice]) == _pending(2)
    assert tr._pending_row([user, _pending(2), answer]) is None
    assert tr.channel_opened(SimpleNamespace(messages=[user, answer, notice, inject])) is True


def test_a_restart_keeps_the_count(rung) -> None:
    """The count lives in the rows: a gateway that starts again (a fresh schedule)
    grants no new tries."""
    slot = _died_slot()
    for n in (1, 2):
        slot.append("error", "⟳", "msg msg-err", meta={tr.TRY_META_KEY: n})
        slot.append("inject", "resumed", "msg", meta={"injectKind": "x"})
        slot.append("error", "Error: throttled", "msg msg-err")
    rec = _die(_state(slot), slot)  # a new state: nothing in memory survived
    assert rec.chat_waits[slot.key].tries == 3


def test_a_gateway_start_reschedules_a_chat_still_waiting(monkeypatch) -> None:
    """A restart during the wait leaves the pending row: the start schedules it again,
    its try read from the row, so the row never says "retrying" over no wait."""
    from kiro_crew.dashboard import chat_resume_all, work_dispatch_batch

    slot = _died_slot()
    meta = {tr.TRY_META_KEY: 2, TRANSIENT_NOTICE_META_KEY: TRANSIENT_NOTICE_THROTTLE_RETRYING}
    slot.append("error", "⟳", "msg msg-err", meta=meta)
    state = _state(slot)
    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", AsyncMock())
    monkeypatch.setattr(
        chat_resume_all, "collect_interrupted_idle", lambda *_a, **_k: [(slot.key, slot)]
    )
    monkeypatch.setattr(wr, "_session_key", lambda _s: PERSON)
    monkeypatch.setattr(worker_orphans, "report_orphans", AsyncMock(return_value=0))
    monkeypatch.setattr(work_dispatch_batch, "restart_unstarted", AsyncMock())

    async def main() -> wr._Recovery:
        await _start_settled(state)
        rec = wr.recovery(state)
        if rec.task:
            rec.task.cancel()
        return rec

    rec = asyncio.run(main())
    wait = rec.chat_waits[slot.key]
    assert (wait.tries, wait.throttled, rec.due[slot.key][1]) == (2, True, tr.REASON)


@pytest.mark.parametrize("note", ["chat_stopped_signed_out", "chat_stopped_refused"])
def test_signed_out_and_refused_keep_their_bell(rung, note) -> None:
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    slot = _died_slot()
    state = _state(slot)
    seams._notify_turn_died(_turn(state, slot), note)
    assert rung == [note]


def test_an_apps_chat_keeps_its_bell_path(rung) -> None:
    slot = _died_slot()
    slot._app = "some-app"
    state = _state(slot)
    _die(state, slot)
    assert slot.key not in wr.recovery(state).due


def _acp_error(**flags: Any) -> Exception:
    from kiro_crew.agent_sdk.drivers.acp_turn_vocab import AcpError

    exc = AcpError("provider said no")
    for key, value in flags.items():
        setattr(exc, key, value)
    return exc


def test_which_errors_count() -> None:
    turn = SimpleNamespace(_prompt_depth=0, _agent_started=False)
    base = {
        "transient": True,
        "connection_failure": False,
        "throttle": False,
        "server_error": False,
    }
    assert tr.ended_on_transient(turn, _acp_error(**base | {"throttle": True}), None) == tr.THROTTLE
    assert (
        tr.ended_on_transient(turn, _acp_error(**base | {"server_error": True}), None)
        == tr.SERVER_ERROR
    )
    assert (
        tr.ended_on_transient(turn, _acp_error(**base | {"connection_failure": True}), None) == ""
    )
    limit = _acp_error(**base | {"throttle": True, "usage_limit": True})
    assert tr.ended_on_transient(turn, limit, None) == ""
    typed = _acp_error(**base | {"throttle": True})
    assert tr.ended_on_transient(turn, typed, {"kind": "usage_limit"}) == ""
    named = {"error_kind": "throttle"}  # the throttle's name on the plain card
    assert tr.ended_on_transient(turn, typed, named) == tr.THROTTLE
    assert tr.ended_on_transient(turn, typed, named | {"kind": "usage_limit"}) == ""
    assert tr.ended_on_transient(turn, _acp_error(transient=False), None) == ""
    nested = SimpleNamespace(_prompt_depth=1, _agent_started=False)
    assert tr.ended_on_transient(nested, _acp_error(**base | {"throttle": True}), None) == ""


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("capped", [False, True])
def test_a_capped_requests_own_turn_is_not_carried_on(monkeypatch, rung, bound, capped) -> None:
    """``crew.max_credits``: its first error ends the request, so nothing sends it again."""
    handed: list[str] = []

    async def on_dead_turn(_self: Any, _turn: Any, reason: str, *_rest: Any) -> None:
        handed.append(reason)

    monkeypatch.setattr(wr._Recovery, "on_dead_turn", on_dead_turn)
    slot = _died_slot()
    turn = _turn(_state(slot), slot)
    turn.worker_bound, turn._counts_to_cap, turn.died_notice = bound, capped, "chat_stopped_error"

    async def main() -> tuple[bool, bool, int]:
        took = wr.takes_dead_turn(turn, "chat_stopped_error")
        start = wr.retries_start(turn, "MCP timeout")
        rec = wr.recovery(turn.state)
        waits = len(rec.chat_waits)
        if rec.task:
            rec.task.cancel()
        await asyncio.sleep(0)
        return took, start, waits

    took, start, waits = asyncio.run(main())
    if capped:
        assert (took, start, waits, handed) == (False, False, 0, [])
    else:
        assert took is True and start is bound
        assert (waits, handed) == ((0, ["error", "start_failed"]) if bound else (1, []))


def test_a_persons_resume_is_not_paced_behind_workers(monkeypatch) -> None:
    monkeypatch.setattr(
        wr, "RESUMES_PER_SEC", 1000.0
    )  # flake-ok: a rate, raised so the pacing does not slow the test; order is the assertion
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    rec = wr._Recovery(SimpleNamespace())
    order: list[str] = []

    async def fake_resume(name: str, reason: str, detail: str, *_picked: Any) -> None:
        order.append(name)

    monkeypatch.setattr(rec, "_resume", fake_resume)

    async def main() -> None:
        now = wr.time.monotonic()
        for i in range(3):
            rec.due[f"w{i}"] = (now - 10 + i, "error", "")
        rec.due["chat"] = (now - 1, tr.REASON, "")
        rec.chat_waits["chat"] = tr.Wait(lambda: None, 1, 0, 0, True, True)  # a person's
        await rec._run()
        await asyncio.gather(*list(rec.inflight))

    asyncio.run(main())
    assert order[0] == "chat" and sorted(order) == ["chat", "w0", "w1", "w2"]


@pytest.mark.asyncio
async def test_a_real_throttled_turn_reaches_the_resume_not_the_bell(rung) -> None:
    """The runner end to end: an exhausted throttle ladder ends at the error card,
    and the dead-turn choke point schedules the resume instead of ringing."""
    from turn_harness import Raise, TurnContext, TurnScript, run_turn

    from kiro_crew.acp.transport_errors import AcpError
    from kiro_crew.llm_helpers import TRANSIENT_RETRIES

    seen: dict[str, Any] = {}

    def _setup(ctx: TurnContext) -> None:
        seen["ctx"] = ctx
        ctx.slot._transient_5xx_retries = TRANSIENT_RETRIES

    throttled = AcpError("Too many requests", transient=True)
    throttled.throttle = True  # the raise-time verdict the transport sets from the frame
    record = await run_turn(
        TurnScript(
            events=[Raise(throttled)],
            setup=_setup,
        )
    )
    rec = wr.recovery(seen["ctx"].state)
    if rec.task:
        rec.task.cancel()
    assert rung == []
    tries = [(r.get("meta") or {}).get(tr.TRY_META_KEY) for r in record.window]
    assert 1 in tries
    assert rec.due[seen["ctx"].slot.key][1] == tr.REASON


@pytest.mark.asyncio
async def test_a_stop_before_the_card_rings_nothing_and_schedules_no_resume(rung) -> None:
    """A Stop pressed while the spent ladder ran ended the turn on purpose: the wait's
    own Stop check reads only a later one, so the card arm must not schedule it."""
    from turn_harness import Do, Raise, TurnContext, TurnScript, run_turn

    from kiro_crew.acp.transport_errors import AcpError
    from kiro_crew.llm_helpers import TRANSIENT_RETRIES

    seen: dict[str, Any] = {}

    def _setup(ctx: TurnContext) -> None:
        seen["ctx"] = ctx
        ctx.slot._transient_5xx_retries = TRANSIENT_RETRIES

    def _stop(ctx: TurnContext) -> None:
        ctx.slot._stop_generation = getattr(ctx.slot, "_stop_generation", 0) + 1

    throttled = AcpError("Too many requests", transient=True)
    throttled.throttle = True
    await run_turn(TurnScript(events=[Do(_stop), Raise(throttled)], setup=_setup))
    rec = wr.recovery(seen["ctx"].state)
    assert rung == []
    assert seen["ctx"].slot.key not in rec.due
    assert seen["ctx"].slot.key not in rec.chat_waits


@pytest.mark.parametrize("fails", [False, True], ids=["saved", "not-saved"])
def test_a_stop_during_the_wait_answers_after_the_give_up_row_is_saved(fails) -> None:
    """An unbound chat's pending resume dropped by Stop: answered once the give-up row's
    strict save returned; a failed save answers as not saved and leaves the slot dirty."""
    from kiro_crew.dashboard import chat_persistence

    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    entered, release = asyncio.Event(), asyncio.Event()

    async def save(_state, _slot, *_a, best_effort: bool = True, **_kw) -> bool:
        assert best_effort is False  # the strict save the Stop answers after
        entered.set()
        await release.wait()
        if fails:
            raise OSError("disk full")
        return True

    async def main() -> bool | None:
        task = asyncio.ensure_future(wr.stop_held(state, slot))
        await asyncio.wait_for(entered.wait(), 30)
        await asyncio.sleep(0)
        assert not task.done(), "the Stop answered before its save returned"
        release.set()
        return await asyncio.wait_for(task, 30)

    slot._dirty = False
    with patch.object(chat_persistence, "save_slot_off_loop", save):
        answered = asyncio.run(main())
    assert answered is (not fails)
    assert _rows(slot, TRANSIENT_NOTICE_THROTTLE_GIVE_UP) == (not fails), "said once saved"
    assert (slot.key in rec.due) is fails and (slot.key in rec.chat_waits) is fails
    assert slot._dirty or not fails  # a failed save leaves it to the periodic flush


@pytest.mark.parametrize("why", ["held", "unattended"])
def test_an_end_that_is_not_saved_is_saved_again_and_never_sent(
    monkeypatch, started, rung, saves, why
) -> None:
    """The give-up row, the bell and the wait's end follow the save; a retry only saves."""
    slot = _died_slot()
    state = _state(slot)
    rec = _die(state, slot)
    monkeypatch.setattr(tr, "_why_not", lambda *_a: why)
    saves.side_effect = OSError("disk full")
    _fire(state, slot)
    assert _rows(slot, TRANSIENT_NOTICE_THROTTLE_GIVE_UP) == 0 and rung == []
    assert slot.key in rec.chat_waits and slot.key in rec.due
    monkeypatch.setattr(tr, "_why_not", lambda *_a: "")  # asked again, it would go on
    rec.due.clear()
    _fire(state, slot)
    assert saves.await_count == 2 and slot.key in rec.due
    saves.side_effect = None
    rec.due.clear()
    _fire(state, slot)
    assert _rows(slot, TRANSIENT_NOTICE_THROTTLE_GIVE_UP) == 1
    assert rung == (["chat_stopped_error"] if why == "unattended" else [])
    assert slot.key not in rec.chat_waits and slot.key not in rec.due
    assert started.await_count == 0


@pytest.mark.parametrize("why", ["held", "unattended"])
def test_a_stop_before_the_give_up_row_is_shown_sends_nothing_at_the_start(
    monkeypatch, started, rung, saves, why
) -> None:
    slot = _died_slot()
    state = _state(slot)
    _die(state, slot)
    monkeypatch.setattr(tr, "_why_not", lambda *_a: why)
    on_disk: list[dict] = []

    async def save(_state, one, *_a, **_kw) -> bool:
        on_disk[:] = [dict(m, meta=dict(m.get("meta") or {})) for m in one.messages]
        raise SystemExit  # the gateway goes with the write done and nothing said

    saves.side_effect = save
    with pytest.raises(SystemExit):
        _fire(state, slot)
    assert rung == [] and on_disk
    twin = _ChatSlot(slot.key)
    twin.messages.extend(on_disk)
    again, saves.side_effect = _state(twin), None

    async def start() -> wr._Recovery:
        await tr.reschedule_after_start(again, [(twin.key, PERSON)])
        await tr.reschedule_after_start(again, [(twin.key, PERSON)])
        return wr.recovery(again)

    assert twin.key not in asyncio.run(start()).due and started.await_count == 0
    assert _rows(twin, TRANSIENT_NOTICE_THROTTLE_GIVE_UP) == 1, "said, once"
    assert rung == (["chat_stopped_error"] if why == "unattended" else [])
