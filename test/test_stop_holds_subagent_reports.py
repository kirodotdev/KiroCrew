"""After a person's Stop, a dashboard tab's sub-agent reports wait for its next turn.

``docs/system-specs/modules/subagent.md``, "Dashboard Stop and subagent UI". Stop ends
the parent's turn and leaves its sub-agents running. A report that reaches the stopped
tab afterwards starts no turn of its own, so a finishing child cannot wake the stopped
parent into another wave. The next turn that starts there, or a Continue, delivers what
waited; a discarded conversation drops it.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_runner_coverage_helpers import _slot, _state
from test_gateway_subagent_wiring import harness, make_info

from kiro_crew.constants import SUBAGENT_COMPLETION_META_KEY
from kiro_crew.dashboard import chat_handlers, chat_runner
from kiro_crew.dashboard.chat_utils import (
    COMPOSER_SEND_META,
    SUBAGENT_COMPLETION_KIND,
    SYNTHETIC_RECOVERY_KIND,
    TEXT_INJECTED_META_KEY,
)
from kiro_crew.dashboard.session_activity import session_activity
from kiro_crew.slack import gateway as gw_mod
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

REPORT = "[Subagent completion event] a1 finished"


def _queue_report(slot: Any) -> str:
    """Queue a report as the gateway's tab route does."""
    return slot.queue_append(
        REPORT,
        kind=SUBAGENT_COMPLETION_KIND,
        meta={
            SUBAGENT_COMPLETION_META_KEY: {"kind": "single", "agentId": "a1"},
            TEXT_INJECTED_META_KEY: True,
        },
    )


def _children() -> MagicMock:
    """A sub-agent registry with no child left, every probe the drain and fire gate read set."""
    return MagicMock(
        running_agents_for=MagicMock(return_value=[]),
        queued_count_for_async=AsyncMock(return_value=0),
        queued_count_or_none_async=AsyncMock(return_value=0),
        has_in_memory_pending_work_for=MagicMock(return_value=False),
        published_queued_depths=MagicMock(return_value={}),
    )


def _turns() -> Any:
    """Record each turn the drain starts, by the text it runs, instead of running it."""
    started: list[str] = []

    def _run_chat(_state: Any, _slot: Any, text: str, **_kw: Any) -> MagicMock:
        started.append(text)
        return MagicMock()

    def _spawn(_state: Any, _slot: Any, _coro: Any) -> Any:
        finished = asyncio.get_running_loop().create_future()
        finished.set_result(None)
        return finished

    spawn = patch.object(chat_runner, "spawn_guarded_turn", new=MagicMock(side_effect=_spawn))
    run_chat = patch.object(chat_runner, "_run_chat", new=MagicMock(side_effect=_run_chat))
    return started, spawn, run_chat


async def _press_stop(state: Any, slot_key: str, app: str = "") -> tuple[int, dict]:
    """``POST /api/chat/slots/{slot}/stop`` as the dashboard (no app) or an app sends it."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    @web.middleware
    async def _caller(request: Any, handler: Any) -> Any:
        request["app"] = app
        return await handler(request)

    application = web.Application(middlewares=[_caller])
    application["state"] = state
    application.router.add_post("/api/chat/slots/{slot}/stop", chat_handlers.api_chat_slot_stop)
    async with TestClient(TestServer(application)) as client:
        resp = await client.post(f"/api/chat/slots/{slot_key}/stop")
        body = await resp.json() if resp.content_type == "application/json" else {}
        return resp.status, body


def _stopped_chat(tmp_path: Any, *, app: str = "") -> tuple[Any, Any]:
    state, slot = _state(tmp_path), _slot()
    slot._app = app
    state._slots[slot.key] = slot
    state.subagents = _children()
    state.sessions.stop_turn = AsyncMock(return_value="idle")
    return state, slot


async def _hold_one_report(tmp_path: Any) -> tuple[Any, Any, list[str], Any, Any]:
    """A person's Stop on an idle tab, then a report the drain was asked to start."""
    state, slot = _stopped_chat(tmp_path)
    await _press_stop(state, slot.key)
    _queue_report(slot)
    started, spawn, run_chat = _turns()
    with spawn, run_chat:
        await chat_runner._start_next_queued_turn(state, slot)
    return state, slot, started, spawn, run_chat


@pytest.fixture
def done(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A gateway whose completion consumer delivers into the test's tab through the
    real queue drain."""
    for gateway in harness(monkeypatch):
        # The harness stands in for the drain; this file is about the drain.
        monkeypatch.setattr(gw_mod, "_start_next_queued_turn", chat_runner._start_next_queued_turn)
        yield gateway


def _settles(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """Record the delivery settlement a discard of held reports asks for."""
    from kiro_crew.dashboard import stop_report_hold

    settled = MagicMock()
    monkeypatch.setattr(stop_report_hold, "settle_drained_subagent_notices", settled)
    return settled


def _deliver_into(done: Any, state: Any, slot: Any) -> None:
    done.orch.dashboard_state = state
    done.bound_slot = slot
    done.tabs = {"dashboard:main": slot.key}


# ── the report a finishing child sends ───────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("app, held", [("", True), ("mail-bot", False)], ids=["person", "app"])
async def test_after_a_persons_stop_a_report_starts_no_turn(tmp_path, done, app, held):
    """The parent was idle, waiting for its children, when the Stop came: the stop
    changes nothing then, and the report that arrives later must still not wake it.
    An app token's Stop is not held, as a Bot thread's hold takes none either."""
    state, slot = _stopped_chat(tmp_path, app=app)
    started, spawn, run_chat = _turns()
    _deliver_into(done, state, slot)

    status, body = await _press_stop(state, slot.key, app=app)
    assert (status, body.get("info")) == (200, "not running")
    with spawn, run_chat:
        await done.done(make_info("a1"))

    assert len(started) == (0 if held else 1)
    # Set aside, it is no queued work: no reader shows the tab as busy.
    assert slot.to_dict()["queue_depth"] == 0


@pytest.mark.asyncio
async def test_without_a_stop_a_report_starts_its_turn(tmp_path, done):
    state, slot = _stopped_chat(tmp_path)
    started, spawn, run_chat = _turns()
    _deliver_into(done, state, slot)

    with spawn, run_chat:
        await done.done(make_info("a1"))

    assert len(started) == 1 and started[0].startswith("[Subagent completion event]")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "drain",
    [
        lambda state, slot: chat_runner._start_next_queued_turn(state, slot),
        # The stopped turn's own end hands its queue on.
        lambda state, slot: chat_runner._start_next_queued_turn(
            state, slot, predecessor_actor="user", predecessor_turn_id="t1"
        ),
        # A stalled child kicks the idle parent's queue.
        lambda state, slot: chat_runner.drain_idle_parent_queue_for_stall(
            state, "dashboard:" + slot.key
        ),
    ],
    ids=["idle", "turn-end", "stall"],
)
async def test_no_drain_starts_a_held_report(tmp_path, drain):
    state, slot = _stopped_chat(tmp_path)
    await _press_stop(state, slot.key)
    _queue_report(slot)
    started, spawn, run_chat = _turns()

    with spawn, run_chat:
        await drain(state, slot)

    assert started == []


@pytest.mark.asyncio
@pytest.mark.parametrize("composer", [True, False], ids=["person-send", "app-send"])
async def test_a_held_report_holds_no_message_back(tmp_path, composer):
    state, slot, started, spawn, run_chat = await _hold_one_report(tmp_path)
    slot.queue_append("next task", meta={COMPOSER_SEND_META: True} if composer else None)

    with spawn, run_chat:
        assert await chat_runner._start_next_queued_turn(state, slot) is True

    assert started == ["next task"]


@pytest.mark.asyncio
async def test_a_tab_bound_to_another_session_is_not_held(tmp_path):
    """A cron or channel tab's next turn can start on that session's own path, past
    the gate that ends a hold, so its reports are delivered as before."""
    state, slot = _stopped_chat(tmp_path)
    slot.linked_session_key = "cron:job1"
    await _press_stop(state, slot.key)
    _queue_report(slot)
    started, spawn, run_chat = _turns()

    with spawn, run_chat:
        assert await chat_runner._start_next_queued_turn(state, slot) is True

    assert started == [REPORT]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome, held",
    [("declined", False), ("raised-before", False), ("raised-after", True)],
)
async def test_a_stop_that_never_took_effect_holds_nothing_and_keeps_the_order(
    tmp_path, monkeypatch, outcome, held
):
    """A compaction declined the Stop, or it raised before it moved the slot's stop
    state: nothing was stopped, so the queue is as it was. After that the hold stays."""
    state, slot = _stopped_chat(tmp_path)
    slot.queue_append("a note queued first")
    _queue_report(slot)
    order = [item["id"] for item in slot._queue]

    async def _stop(_state: Any, the_slot: Any, **_kw: Any) -> dict:
        if outcome == "declined":
            return {"ok": True, "info": "compacting", "compacting": True}
        if outcome == "raised-after":
            the_slot._stop_state = "soft_pending"
        raise RuntimeError("the stop failed")

    monkeypatch.setattr(chat_handlers, "stop_slot_turn", _stop)
    status, _body = await _press_stop(state, slot.key)

    assert status == (200 if outcome == "declined" else 500)
    assert slot._reports_held is held
    queued = [item["id"] for item in slot._queue]
    assert (queued, [item["id"] for item in slot._held_reports]) == (
        (order[:1], order[1:]) if held else (order, [])
    )


@pytest.mark.asyncio
async def test_a_replay_the_ledger_tracks_is_left_for_the_stop_to_revoke(tmp_path):
    """The replay ledger already cancels a recovery a Stop revoked: set aside, the
    drain would forget its record and the retry would run after the hold ends."""
    from kiro_crew.dashboard import stop_report_hold
    from kiro_crew.dashboard.chat_turn.queue_drain import _REPLAYS_COMPLETION_KEY
    from kiro_crew.dashboard.chat_utils import effective_session_key
    from kiro_crew.dashboard.recovery_replays import ReplayFamily, replays_of

    state, slot = _stopped_chat(tmp_path)
    queue_id = slot.queue_append(REPORT, kind=SYNTHETIC_RECOVERY_KIND)
    slot._queue[-1][_REPLAYS_COMPLETION_KEY] = True
    replays_of(slot).arm(
        ReplayFamily.SESSION_NOT_FOUND,
        entry_id=queue_id,
        session_key=effective_session_key(slot),
        stop_gen=slot._stop_generation,
        session_stop_gen=0,
    )
    # A person's Stop on the running turn: its stop count moves, then the hold.
    slot._stop_state = "soft_pending"
    slot._stop_state = "idle"
    stop_report_hold.hold(state, slot)
    started, spawn, run_chat = _turns()

    with spawn, run_chat:
        await chat_runner._start_next_queued_turn(state, slot)
        stop_report_hold.release(state, slot)
        await chat_runner._start_next_queued_turn(state, slot)

    assert started == []
    assert (slot._queue, slot._held_reports) == ([], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("past", ["entries", "content", "meta"])
async def test_past_the_cap_the_hold_ends_and_the_reports_queue_as_before(tmp_path, past):
    """The live queue's entry count, or the held reports' byte cap over whole held
    entries (``agent.completion_keep_chars`` 0 keeps a whole result; the meta counts)."""
    from kiro_crew.dashboard import stop_report_hold
    from kiro_crew.dashboard.slot_queue_repository import MAX_LIVE_QUEUE_ENTRIES
    from kiro_crew.dashboard.stop_report_hold import HELD_REPORTS_MAX_BYTES

    state, slot = _stopped_chat(tmp_path)
    await _press_stop(state, slot.key)
    held = MAX_LIVE_QUEUE_ENTRIES if past == "entries" else 1
    for _ in range(held):
        _queue_report(slot)
        stop_report_hold.set_aside(state, slot)
    assert len(slot._held_reports) == held

    if past == "entries":
        _queue_report(slot)
    elif past == "content":
        slot.queue_append("x" * HELD_REPORTS_MAX_BYTES, kind=SUBAGENT_COMPLETION_KIND)
    else:
        big = {"resolvedModel": "m" * HELD_REPORTS_MAX_BYTES}
        slot.queue_append(REPORT, kind=SUBAGENT_COMPLETION_KIND, meta=big)
    stop_report_hold.set_aside(state, slot)

    assert slot._reports_held is False
    assert (len(slot._queue), slot._held_reports) == (held + 1, [])


@pytest.mark.asyncio
async def test_a_report_past_the_saved_queue_budget_stays_held(tmp_path):
    """The hold's byte cap is its own, wider than the saved queue's budget."""
    from kiro_crew.dashboard import stop_report_hold
    from kiro_crew.dashboard.slot_queue_repository import MAX_DURABLE_QUEUE_BYTES
    from kiro_crew.dashboard.stop_report_hold import HELD_REPORTS_MAX_BYTES

    state, slot = _stopped_chat(tmp_path)
    await _press_stop(state, slot.key)
    content = "x" * (MAX_DURABLE_QUEUE_BYTES + 10_000)
    assert len(content) < HELD_REPORTS_MAX_BYTES
    queue_id = slot.queue_append(content, kind=SUBAGENT_COMPLETION_KIND)
    stop_report_hold.set_aside(state, slot)

    assert slot._reports_held is True
    assert ([r["id"] for r in slot._held_reports], slot._queue) == ([queue_id], [])


@pytest.mark.asyncio
async def test_a_report_with_an_unpaired_surrogate_is_held_and_the_stop_goes_on(tmp_path):
    """The size is measured as escaped JSON, so text no codec can encode does not make
    the Stop raise before it stops anything."""
    state, slot = _stopped_chat(tmp_path)
    slot.queue_append("[Subagent completion event] \ud800 broken", kind=SUBAGENT_COMPLETION_KIND)

    status, _ = await _press_stop(state, slot.key)

    assert status == 200
    assert (len(slot._held_reports), slot._queue) == (1, [])


@pytest.mark.asyncio
async def test_the_idle_sweep_keeps_a_tab_whose_stop_holds_reports(tmp_path):
    """An expired folder's sweep archives a tab with nothing attached; held reports are
    owed to its next turn, as queued ones are."""
    from kiro_crew.dashboard.slot_retention import subagents_attached_now

    state, slot, *_ = await _hold_one_report(tmp_path)
    assert subagents_attached_now(state, slot) is True

    slot._held_reports = []
    assert subagents_attached_now(state, slot) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("what", ["report", "synthesis"])
async def test_what_a_stop_holds_keeps_a_restart_waiting_as_a_queued_report_does(tmp_path, what):
    """A restart would lose it, and it waits for a person, as a paused crew's send does."""
    from kiro_crew import quiescence

    state, slot, *_ = await _hold_one_report(tmp_path)
    if what == "synthesis":
        # The reports were delivered; the synthesis they armed is still held.
        slot._held_reports = []
        slot._pending_synthesis = True
    assert slot._queue == []

    holders = quiescence.queued_message_holders(
        SimpleNamespace(sessions=None, dashboard_state=state)
    )

    assert [holder.count for holder in holders] == [1]


@pytest.mark.asyncio
async def test_an_apps_discard_drops_the_reports_held_on_its_slot(tmp_path):
    from kiro_crew.apps.chat_slot_sdk import ChatSlotSDK

    state, slot = _stopped_chat(tmp_path)
    del state._slots[slot.key]
    slot = _slot("mail-bot-1")
    slot._app = "mail-bot"
    state._slots[slot.key] = slot
    await _press_stop(state, slot.key)
    _queue_report(slot)
    started, spawn, run_chat = _turns()
    with spawn, run_chat:
        await chat_runner._start_next_queued_turn(state, slot)
    assert len(slot._held_reports) == 1

    ChatSlotSDK("mail-bot").discard_queued(slot)

    assert slot._held_reports == []


@pytest.mark.asyncio
async def test_a_report_already_queued_when_the_stop_lands_is_held(tmp_path):
    """A report queued behind the running turn is set aside by the Stop itself, so
    neither the stopped turn's end nor any later drain starts it."""
    state, slot = _stopped_chat(tmp_path)
    _queue_report(slot)
    state.push_slots_update = MagicMock()

    await _press_stop(state, slot.key)
    # The open dashboard is told the queue changed.
    state.push_slots_update.assert_called()
    started, spawn, run_chat = _turns()
    with spawn, run_chat:
        await chat_runner._start_next_queued_turn(state, slot)

    assert started == []
    assert slot.to_dict()["queue_depth"] == 0


@pytest.mark.asyncio
async def test_a_recovery_that_replays_a_report_is_held_like_the_report(tmp_path):
    from kiro_crew.dashboard.chat_turn.queue_drain import _REPLAYS_COMPLETION_KEY

    state, slot = _stopped_chat(tmp_path)
    slot.queue_append(REPORT, kind=SYNTHETIC_RECOVERY_KIND)
    slot._queue[-1][_REPLAYS_COMPLETION_KEY] = True

    await _press_stop(state, slot.key)
    started, spawn, run_chat = _turns()
    with spawn, run_chat:
        await chat_runner._start_next_queued_turn(state, slot)

    assert started == []


@pytest.mark.asyncio
async def test_an_inline_collected_held_report_is_settled_not_replayed(tmp_path):
    """The blocking spawn tool already returned the child's result: its held report is
    settled where it waits, as a queued one is, and no later turn replays it."""
    from kiro_crew.dashboard.messaging_api.run_control import _settle_collected_on_slot

    state, slot, *_ = await _hold_one_report(tmp_path)
    from kiro_crew.subagent_parts.run_output import SubagentDelivery

    debt = SubagentDelivery("a1", 1.0, 0.1)
    slot.note_pending_subagent_delivery(REPORT, [debt])

    owed = _settle_collected_on_slot(slot, {"a1"})

    assert owed == [debt]
    slot.queue_append("next task")
    started, spawn, run_chat = _turns()
    with spawn, run_chat:
        from kiro_crew.dashboard import stop_report_hold

        stop_report_hold.release(state, slot)
        while await chat_runner._start_next_queued_turn(state, slot):
            pass
    assert REPORT not in started


@pytest.mark.asyncio
async def test_a_report_for_a_busy_held_tab_is_set_aside_on_arrival(tmp_path, done, monkeypatch):
    """The stopped turn is still winding down when the report comes: it is set aside
    as it is queued, so nothing reads it as queued work in the meantime."""
    state, slot = _stopped_chat(tmp_path)
    _deliver_into(done, state, slot)
    await _press_stop(state, slot.key)
    slot.task = asyncio.get_running_loop().create_future()
    monkeypatch.setattr(gw_mod, "INJECTION_TIMEOUT", 0)

    await done.done(make_info("a1"))

    assert slot.to_dict()["queue_depth"] == 0
    slot.task.cancel()


@pytest.mark.asyncio
async def test_a_report_the_drain_refuses_is_set_aside_on_arrival(tmp_path, done, monkeypatch):
    """The idle tab's drain refuses for now (a sign-in, a Stop still resolving): the
    report is set aside as it is queued, so no reader counts it meanwhile."""
    state, slot = _stopped_chat(tmp_path)
    _deliver_into(done, state, slot)
    await _press_stop(state, slot.key)
    monkeypatch.setattr(gw_mod, "idle_slot_admits_drain", lambda *_a: False)

    await done.done(make_info("a1"))

    assert (slot.to_dict()["queue_depth"], len(slot._held_reports)) == (0, 1)


@pytest.mark.asyncio
async def test_a_held_report_is_not_taken_for_the_turn_another_entry_starts(tmp_path, done):
    """A held report starts no drain of its own, so a turn some other entry starts is
    never read as this report's, and its failure is not reported as this report's."""
    state, slot = _stopped_chat(tmp_path)
    _deliver_into(done, state, slot)
    await _press_stop(state, slot.key)
    slot.queue_append("carry on", kind=SYNTHETIC_RECOVERY_KIND)

    failed = asyncio.get_running_loop().create_future()
    failed.set_exception(RuntimeError("that turn failed"))
    with (
        patch.object(chat_runner, "spawn_guarded_turn", new=MagicMock(return_value=failed)),
        patch.object(chat_runner, "_run_chat", new=MagicMock(return_value=MagicMock())),
    ):
        await done.done(make_info("a1"))
        # The delivery's own drain starts the entry queued ahead of the report.
        await asyncio.gather(*state._background_tasks)
    # Done callbacks run in the order they were added: once this one has run, so has
    # any the delivery added.
    after = asyncio.Event()
    failed.add_done_callback(lambda _f: after.set())
    await after.wait()

    assert slot.task is failed
    done.mgr.notify_injection_failed.assert_not_called()


@pytest.mark.asyncio
async def test_a_stop_during_the_drains_awaits_still_holds_the_report(tmp_path, monkeypatch):
    """The drain awaits the parked-work store before it dequeues; a person's Stop that
    lands then holds the report the drain was about to start."""
    from kiro_crew.dashboard import stop_report_hold
    from kiro_crew.shared_crew import admission_entry, admission_gate

    state, slot = _stopped_chat(tmp_path)
    _queue_report(slot)

    async def _stop_meanwhile(_work_ids: Any) -> None:
        stop_report_hold.hold(state, slot)
        return None

    service = SimpleNamespace(_cancelled_parked=_stop_meanwhile)
    monkeypatch.setattr(admission_gate, "installed_service", lambda: service)
    monkeypatch.setattr(admission_entry, "queued_work_ids", lambda _entries: ["w1"])
    started, spawn, run_chat = _turns()

    with spawn, run_chat:
        await chat_runner._start_next_queued_turn(state, slot)

    assert started == []


# ── what ends the hold ───────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_next_turn_ends_the_hold_and_its_end_delivers_the_report():
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent
    from kiro_crew.dashboard import stop_report_hold

    events = [
        AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok"),
        AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
    ]

    def _stopped_with_a_held_report(ctx: Any) -> None:
        stop_report_hold.hold(ctx.state, ctx.slot)
        _queue_report(ctx.slot)
        stop_report_hold.set_aside(ctx.state, ctx.slot)

    def _handed_on(record: Any) -> str:
        return repr([(call.args, call.kwargs) for call in record.successors])

    # A recovery re-run of a turn already counted: still held, nothing handed on.
    record = await run_turn(
        TurnScript(
            message="carry on",
            run_kwargs={"_synthetic_recovery_turn": True},
            setup=_stopped_with_a_held_report,
            events=events,
        )
    )
    assert REPORT not in _handed_on(record)

    # A person's message ends the hold, and its end hands the report on.
    record = await run_turn(
        TurnScript(message="next task", setup=_stopped_with_a_held_report, events=events)
    )
    assert REPORT in _handed_on(record)


@pytest.mark.asyncio
async def test_a_turn_the_stop_lands_on_before_its_dispatch_keeps_the_hold():
    """The person sent, then pressed Stop while that turn still prepared: the stop gate
    ends the turn before the gate that ends the hold, so the hold is the Stop's."""
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_TEXT_CHUNK, STOP_REASON_END_TURN, AcpEvent

    seen: dict[str, Any] = {}

    def _stop_while_it_prepares(ctx: Any) -> None:
        acquire = ctx.state.sessions.get_or_create.side_effect
        ctx.state.sessions.stop_turn = AsyncMock(return_value="idle")
        ctx.state.sessions.is_compacting = MagicMock(return_value=False)

        async def _acquire(*args: Any, **kwargs: Any) -> Any:
            # The route itself, off the network: the harness runs on a virtual clock.
            from aiohttp import web
            from aiohttp.test_utils import make_mocked_request

            application = web.Application()
            application["state"] = ctx.state
            request = make_mocked_request(
                "POST",
                f"/api/chat/slots/{ctx.slot.key}/stop",
                match_info={"slot": ctx.slot.key},
                app=application,
            )
            request["app"] = ""
            seen["stop"] = (await chat_handlers.api_chat_slot_stop(request)).status
            return await acquire(*args, **kwargs)

        ctx.state.sessions.get_or_create.side_effect = _acquire
        seen["slot"] = ctx.slot

    record = await run_turn(
        TurnScript(
            message="next task",
            setup=_stop_while_it_prepares,
            events=[
                AcpEvent(kind=EVENT_TEXT_CHUNK, text="ok"),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ],
        )
    )

    assert seen["stop"] == 200
    assert not record.provider_calls, "the stop gate ended the turn before its prompt"
    assert seen["slot"]._reports_held is True


@pytest.mark.asyncio
async def test_a_continue_ends_the_hold_and_the_reports_follow_its_turn(tmp_path, monkeypatch):
    state, slot, started, spawn, run_chat = await _hold_one_report(tmp_path)
    slot.append("user", "hi", "msg msg-u")
    slot.append("assistant", "working…", "msg msg-a")
    drained = AsyncMock(return_value=True)
    monkeypatch.setattr(chat_handlers, "_start_next_queued_turn", drained)
    monkeypatch.setattr(chat_handlers, "sel", MagicMock())
    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", AsyncMock(return_value=None))

    await chat_handlers.continue_slot_turn(state, slot, directive_user_origin=True, via="dashboard")

    drained.assert_awaited_once()
    assert [item.get("kind") for item in slot._queue] == [
        SYNTHETIC_RECOVERY_KIND,
        SUBAGENT_COMPLETION_KIND,
    ]


@pytest.mark.asyncio
async def test_once_the_hold_ends_a_later_report_starts_its_turn_as_before(tmp_path, monkeypatch):
    """The hold covers the Stop and the next turn, as a Bot thread's does: a child still
    running after that turn reports as it would without a Stop."""
    state, slot, started, spawn, run_chat = await _hold_one_report(tmp_path)
    slot.append("user", "hi", "msg msg-u")
    slot.append("assistant", "working…", "msg msg-a")
    monkeypatch.setattr(chat_handlers, "_start_next_queued_turn", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_handlers, "sel", MagicMock())
    monkeypatch.setattr(chat_handlers, "_subagents_attached_response", AsyncMock(return_value=None))
    await chat_handlers.continue_slot_turn(state, slot, directive_user_origin=True, via="dashboard")
    slot._queue.clear()

    later = slot.queue_append(
        "[Subagent completion event] a2 finished",
        kind=SUBAGENT_COMPLETION_KIND,
        meta={
            SUBAGENT_COMPLETION_META_KEY: {"kind": "single", "agentId": "a2"},
            TEXT_INJECTED_META_KEY: True,
        },
    )
    with spawn, run_chat:
        assert await chat_runner._start_next_queued_turn(state, slot) is True

    assert started == ["[Subagent completion event] a2 finished"]
    assert later not in [item.get("id") for item in slot._queue]


@pytest.mark.asyncio
async def test_a_clear_turn_is_not_handed_the_held_reports_and_its_clear_drops_them():
    """kiro-cli runs /clear natively, as a turn: the hold outlives its dispatch, and the
    clear it confirms drops what was held, so nothing reaches the fresh conversation."""
    from turn_harness import TurnScript, run_turn

    from kiro_crew.acp.types import (
        EVENT_CLEAR_STATUS,
        EVENT_COMPLETE,
        STOP_REASON_END_TURN,
        AcpEvent,
    )
    from kiro_crew.dashboard import stop_report_hold

    seen: dict[str, Any] = {}

    def _stopped_with_a_held_report(ctx: Any) -> None:
        stop_report_hold.hold(ctx.state, ctx.slot)
        _queue_report(ctx.slot)
        stop_report_hold.set_aside(ctx.state, ctx.slot)
        # The batch's last report armed its synthesis.
        ctx.slot._pending_synthesis = True
        ctx.slot._synthesis_completion_turns = 2
        seen["slot"] = ctx.slot

    record = await run_turn(
        TurnScript(
            message="/clear",
            setup=_stopped_with_a_held_report,
            events=[
                AcpEvent(kind=EVENT_CLEAR_STATUS),
                AcpEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_END_TURN),
            ],
        ),
        config={"agent": {"acp_backend": "kiro"}},
    )

    assert REPORT not in repr([(c.args, c.kwargs) for c in record.successors])
    # The synthesis they armed goes with them: the fresh conversation must not run it.
    # The hold stays for the next turn: a child of the cleared conversation may still
    # report, and must not wake the fresh one.
    slot = seen["slot"]
    assert (slot._held_reports, slot._reports_held, slot._pending_synthesis) == ([], True, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("replay, dropped", [(False, True), (True, False)])
async def test_a_conversation_reset_without_replay_drops_the_held_reports(
    tmp_path, monkeypatch, replay, dropped
):
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    state, slot, *_ = await _hold_one_report(tmp_path)
    state.sessions.discard_conversation = AsyncMock(return_value=True)
    settled = _settles(monkeypatch)

    @web.middleware
    async def _owner(request: Any, handler: Any) -> Any:
        request["app"] = ""
        return await handler(request)

    application = web.Application(middlewares=[_owner])
    application["state"] = state
    application.router.add_post(
        "/api/chat/slots/{slot}/reset-conversation",
        chat_handlers.api_chat_slot_reset_conversation,
    )
    async with TestClient(TestServer(application)) as client:
        resp = await client.post(
            f"/api/chat/slots/{slot.key}/reset-conversation", json={"replay": replay}
        )
        assert resp.status == 200, await resp.text()
    await asyncio.gather(*state._background_tasks)

    assert settled.call_count == (1 if dropped else 0)
    assert len(slot._held_reports) == (0 if dropped else 1)


# ── a discarded conversation ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_clear_drops_the_reports_held_for_the_conversation_it_discards(
    tmp_path, monkeypatch
):
    """On main a /clear waits for a queued report to run in the old conversation. A
    held report is not run: the discard lands at once and takes the report with it."""
    state, slot, started, spawn, run_chat = await _hold_one_report(tmp_path)
    slot._pending_discard_conversation_key = slot.key
    discarded: list[str] = []

    async def _discard(*_a: Any, **_k: Any) -> bool:
        discarded.append("discard")
        return True

    state.sessions.discard_conversation = _discard
    settled = _settles(monkeypatch)
    monkeypatch.setattr(chat_runner, "subagents_attached_async", AsyncMock(return_value=False))
    monkeypatch.setattr(chat_runner, "_PENDING_RESET_RETRY_DELAY_SECS", FALLBACK_TIMEOUT_SECS)

    try:
        await chat_runner._consume_pending_reset(state, slot, allow_discard=True, own_turn=True)
    finally:
        retry = state._pending_reset_retries.pop(slot.key, None)
        if retry is not None:
            retry[1].cancel()

    await asyncio.gather(*state._background_tasks)
    assert discarded == ["discard"]
    settled.assert_called_once()
    assert settled.call_args.args[2] == [REPORT]
    slot.queue_append("next task")
    with spawn, run_chat:
        await chat_runner._start_next_queued_turn(state, slot)
    assert REPORT not in started


@pytest.mark.asyncio
async def test_a_tab_bound_to_another_session_since_the_stop_drops_what_it_held(
    tmp_path, monkeypatch
):
    """A channel, cron or workflow binding took the tab over: what was held was the
    dashboard session's children's, so it is settled, not handed on, and the bound
    session's own reports are not held."""
    state, slot, *_ = await _hold_one_report(tmp_path)
    slot.linked_session_key = "slack:C1:1700000000.000100"
    settled = _settles(monkeypatch)
    own = "[Subagent completion event] the channel's child finished"
    slot.queue_append(own, kind=SUBAGENT_COMPLETION_KIND)
    started, spawn, run_chat = _turns()

    with spawn, run_chat:
        await chat_runner._start_next_queued_turn(state, slot)

    assert started == [own]
    assert (slot._held_reports, slot._reports_held) == ([], False)
    assert settled.call_args.args[2] == [REPORT]


@pytest.mark.asyncio
async def test_the_bound_sessions_report_keeps_the_synthesis_it_arms(tmp_path, done, monkeypatch):
    """Its report is the first thing to reach the tab after the binding: the hold ends
    before that report arms its batch's synthesis, so the drop does not undo the arm."""
    state, slot, *_ = await _hold_one_report(tmp_path)
    slot.linked_session_key = "slack:C1:1700000000.000100"
    settled = _settles(monkeypatch)
    started, spawn, run_chat = _turns()
    _deliver_into(done, state, slot)

    with spawn, run_chat:
        await done.done(make_info("b1"))

    assert [text.splitlines()[1] for text in started] == ["Agent `b1` completed"]
    assert (slot._held_reports, slot._reports_held) == ([], False)
    assert (slot._pending_synthesis, slot._synthesis_armers) == (True, {"b1"})
    assert settled.call_args.args[2] == [REPORT]


@pytest.mark.asyncio
async def test_before_anything_reaches_a_rebound_tab_its_hold_fires_nothing_and_holds_a_restart(
    tmp_path,
):
    """What the hold kept was the dashboard session's: until a drain, a report or a turn
    drops it and settles its delivery, the armed synthesis fires in neither session, and
    a restart waits, since one now would leave the delivery unsettled."""
    from kiro_crew import quiescence

    state, slot, *_ = await _hold_one_report(tmp_path)
    slot._pending_synthesis = True
    slot._synthesis_completion_turns = 2
    slot.linked_session_key = "slack:C1:1700000000.000100"

    holders = quiescence.queued_message_holders(
        SimpleNamespace(sessions=None, dashboard_state=state)
    )
    with patch.object(chat_runner, "_launch_synthesis") as launch:
        await chat_runner._finish_queue_cycle(state, slot)

    assert [holder.count for holder in holders] == [2]
    launch.assert_not_called()


# ── the fan-out synthesis ────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_an_armed_synthesis_starts_no_turn_and_reads_as_idle(tmp_path):
    state, slot = _stopped_chat(tmp_path)
    await _press_stop(state, slot.key)
    slot._pending_synthesis = True
    slot._synthesis_completion_turns = 2

    with patch.object(chat_runner, "_launch_synthesis") as launch:
        await chat_runner._finish_queue_cycle(state, slot)

    launch.assert_not_called()
    assert "synthesis" not in session_activity(state, slot)


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["synthesis", "children"])
async def test_what_a_stop_holds_is_no_wake_of_its_own(tmp_path, monkeypatch, owner):
    """Neither an armed synthesis nor a running child starts a turn before the person's
    next one, so the stopped turn's end does not read as one the session continues
    from by itself (``chat_done``'s ``continuing``)."""
    from kiro_crew.dashboard import chat_utils_completion

    state, slot = _stopped_chat(tmp_path)
    state.workflow_service = None
    monkeypatch.setattr(
        chat_utils_completion,
        "subagents_attached_async",
        AsyncMock(return_value=owner == "children"),
    )
    slot._pending_synthesis = owner == "synthesis"
    assert await chat_utils_completion.background_wake_pending(state, slot, "check") is True

    await _press_stop(state, slot.key)

    assert await chat_utils_completion.background_wake_pending(state, slot, "check") is False


@pytest.mark.asyncio
async def test_a_held_synthesis_does_not_refuse_an_idle_compaction(tmp_path):
    from kiro_crew.dashboard.chat_utils_completion import idle_compaction_blocker

    state, slot = _stopped_chat(tmp_path)
    slot._pending_synthesis = True
    key = "dashboard:" + slot.key
    assert idle_compaction_blocker(state, key) == "slot_activity"

    await _press_stop(state, slot.key)

    assert idle_compaction_blocker(state, key) != "slot_activity"


@pytest.mark.asyncio
@pytest.mark.parametrize("queued", [[], ["a cron note"]], ids=["empty", "cron-note"])
async def test_a_synthesis_launched_before_the_stop_starts_no_turn(tmp_path, queued):
    """The fire site launched it, then a Stop landed before its task ran: it stays
    armed, and a message queued meanwhile still runs."""
    state, slot = _stopped_chat(tmp_path)
    slot._pending_synthesis = True
    slot._synthesis_inflight = True
    await _press_stop(state, slot.key)
    for text in queued:
        slot.queue_append(text)
    started, spawn, run_chat = _turns()

    with spawn, run_chat:
        await chat_runner._run_pending_synthesis(state, slot)

    assert started == queued
    # A queued message takes the batch over, as it does on main.
    assert slot._pending_synthesis is not bool(queued)


@pytest.mark.asyncio
async def test_a_synthesis_armed_after_the_stop_starts_no_turn_when_its_task_runs(tmp_path):
    """The tab route arms the synthesis before it sets the report aside; a synthesis
    task that runs in between starts no turn."""
    from kiro_crew.dashboard import stop_report_hold

    state, slot = _stopped_chat(tmp_path)
    await _press_stop(state, slot.key)
    slot._pending_synthesis = True
    slot._synthesis_inflight = True
    started, spawn, run_chat = _turns()

    with spawn, run_chat:
        await chat_runner._run_pending_synthesis(state, slot)

    assert started == []
    assert stop_report_hold.set_aside(state, slot) is False


@pytest.mark.asyncio
async def test_a_stop_during_the_synthesis_drain_starts_no_synthesis(tmp_path, monkeypatch):
    """The synthesis task first drains what is queued; a Stop that lands during that
    drain leaves the synthesis for the tab's next turn."""
    from kiro_crew.dashboard import stop_report_hold

    state, slot = _stopped_chat(tmp_path)
    slot._pending_synthesis = True
    slot._synthesis_inflight = True
    slot.queue_append("a queued note")

    async def _drain_during_a_stop(_state: Any, the_slot: Any, **_kw: Any) -> bool:
        stop_report_hold.hold(_state, the_slot)
        return False

    monkeypatch.setattr(chat_runner, "_start_next_queued_turn", _drain_during_a_stop)
    started, spawn, run_chat = _turns()

    with spawn, run_chat:
        await chat_runner._run_pending_synthesis(state, slot)

    assert started == []


@pytest.mark.asyncio
async def test_an_outage_recheck_armed_before_the_stop_starts_no_turn(tmp_path):
    """The store could not answer at a turn's end, so the idle tab re-asks on a timer;
    a Stop that lands before the timer fires holds that synthesis too."""
    state, slot = _stopped_chat(tmp_path)
    slot._pending_synthesis = True
    slot._synthesis_completion_turns = 2
    answers = iter([None, 0])
    state.subagents.queued_count_or_none_async = AsyncMock(side_effect=lambda _k: next(answers))

    with (
        # The timer never fires on its own: the test fires it once the Stop is in.
        patch.object(chat_runner, "_SYNTHESIS_RECHECK_SECS", FALLBACK_TIMEOUT_SECS),
        patch.object(chat_runner, "_run_pending_synthesis", new=AsyncMock()) as synth,
    ):
        await chat_runner._finish_queue_cycle(state, slot)
        timer = slot._synthesis_recheck
        assert timer is not None, "an outage arms the re-check"
        fire, args = timer._callback, timer._args
        await _press_stop(state, slot.key)
        # As the tab route does, ahead of its own set-aside.
        slot._pending_synthesis = True
        timer.cancel()
        fire(*args)
        await async_wait_until(lambda: not state._background_tasks)
        for _ in range(20):
            await asyncio.sleep(0)

    synth.assert_not_called()


@pytest.mark.asyncio
async def test_a_rewind_drops_the_held_reports_with_the_queue_it_discards(tmp_path, monkeypatch):
    """A rewind discards what was queued for the timeline it cuts; what a Stop held
    for that timeline goes with it, settled, wherever the Stop moved it."""
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app, _make_state

    from kiro_crew.dashboard import stop_report_hold

    monkeypatch.setattr("kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock(return_value=None))
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("src")
    slot._titled = True
    slot.append("user", "first question", "msg msg-u", ts="2026-05-21T16:00:00Z")
    slot.append("assistant", "first answer", "msg msg-a", ts="2026-05-21T16:00:01Z")
    slot.drain()
    state.sessions._session_map.get = MagicMock(return_value="")
    # One report held when the rewind begins, one still queued (no drain ran yet).
    stop_report_hold.hold(state, slot)
    _queue_report(slot)
    stop_report_hold.set_aside(state, slot)
    second = "[Subagent completion event] a1b finished"
    slot.queue_append(second, kind=SUBAGENT_COMPLETION_KIND)
    settled = _settles(monkeypatch)
    later = "[Subagent completion event] a2 finished"

    async def _a_report_lands_meanwhile() -> None:
        # A drain while the rewind waits moves the queued report aside; one that
        # lands meanwhile belongs to the new timeline.
        stop_report_hold.set_aside(state, slot)
        slot.queue_append(later, kind=SUBAGENT_COMPLETION_KIND)
        stop_report_hold.set_aside(state, slot)

    state.sessions.aflush = AsyncMock(side_effect=_a_report_lands_meanwhile)

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/src/rewind",
            json={"at_message_index": 0, "content": "edited first question"},
        )
        assert resp.status == 200, await resp.text()
    await async_wait_until(lambda: settled.call_count == 1)

    state.sessions.aflush.assert_awaited()
    assert [item["content"] for item in slot._held_reports] == [later]
    assert settled.call_args.args[2] == [REPORT, second]
    if slot.task:
        slot.task.cancel()


@pytest.mark.asyncio
async def test_a_rewind_settles_a_report_still_queued_for_the_timeline_it_cuts(
    tmp_path, monkeypatch
):
    """With no Stop held, a report waits in the queue the rewind discards: its delivery
    is settled with it, so a restart does not announce the run again."""
    from aiohttp.test_utils import TestClient, TestServer
    from chat_test_helpers import _make_app, _make_state

    from kiro_crew.subagent_parts.run_output import SubagentDelivery

    monkeypatch.setattr("kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock(return_value=None))
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("src")
    slot._titled = True
    slot.append("user", "first question", "msg msg-u", ts="2026-05-21T16:00:00Z")
    slot.append("assistant", "first answer", "msg msg-a", ts="2026-05-21T16:00:01Z")
    slot.drain()
    state.sessions._session_map.get = MagicMock(return_value="")
    _queue_report(slot)
    slot.note_pending_subagent_delivery(REPORT, [SubagentDelivery("a1", 1.0, 0.1)])

    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/chat/slots/src/rewind",
            json={"at_message_index": 0, "content": "edited first question"},
        )
        assert resp.status == 200, await resp.text()

    assert slot._queue == []
    assert slot._subagent_delivery_pending == {}
    if slot.task:
        slot.task.cancel()
