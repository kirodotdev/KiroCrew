"""A queued message taken off the queue does not start by itself after a crash.

With fair admission on, the startup drain starts the cards that the saved queue still
holds. The periodic save runs seconds later, so a crash could read back a card that was
already removed. Each case queues a message through the real send route, saves it, removes
it through the real surface, then restarts from the files alone. Only the turn's engine is
a stand-in.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import sys
import threading
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_shared_crew_queued_admission import BOB, _actor_middleware, _service
from test_shared_crew_queued_admission import clock as _clock
from test_shared_crew_queued_admission import dash_state as _dash_state
from test_shared_crew_queued_admission import installed as _installed

from kiro_crew.dashboard import chat_handlers, chat_runner, session_control
from kiro_crew.dashboard.chat_api.prompt_queue import api_chat_slot_queue_cancel
from kiro_crew.dashboard.chat_api.turn_stop import stop_slot_turn
from kiro_crew.dashboard.chat_persistence import (
    _rehydrate_slot_from_history,
    _save_slot_to_history,
)
from kiro_crew.dashboard.chat_rewind import api_chat_slot_rewind
from kiro_crew.dashboard.chat_turn.steer_queue import _drop_stale_admissions
from kiro_crew.dashboard.slot_queue_repository import drain_restored_parked_sends
from kiro_crew.shared_crew import admission_gate as ag
from kiro_crew.shared_crew import turn_gate
from kiro_crew.shared_crew.host_hooks import mark_sessions_restored
from kiro_crew.testing.wait import async_wait_until

clock = _clock
dash_state = _dash_state
installed = _installed

TEXT = "queued words"
BOUND = 30.0


@pytest.fixture(autouse=True)
def _no_engine(_floor_monkeypatch):
    _floor_monkeypatch.setattr(chat_handlers, "_maybe_auto_title", AsyncMock())
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.chat_rewind._run_chat", AsyncMock(return_value=None)
    )
    # A slow runner must not reach the save's deadline; ``no_pause`` is for the tests of it.
    # Without the module these tests must fail on what they assert, not here in the setup.
    if importlib.util.find_spec("kiro_crew.dashboard.queue_removal"):
        _floor_monkeypatch.setattr("kiro_crew.dashboard.queue_removal.SAVE_WAIT_SECONDS", BOUND)


def _client(state) -> TestClient:
    app = web.Application(middlewares=[_actor_middleware(BOB)])
    app["state"] = state
    app.router.add_post("/api/chat", chat_handlers.api_chat)
    app.router.add_delete("/api/chat/slots/{slot}/queue/{queue_id}", api_chat_slot_queue_cancel)
    app.router.add_post("/api/chat/slots/{slot}/rewind", api_chat_slot_rewind)
    return TestClient(TestServer(app))


async def _queue_and_save(state, client, texts=(TEXT,)):
    """Queue *texts* behind a running turn and put the queue on disk."""
    slot = state.get_or_create_slot("s1")
    for role, text in (("user", "q1"), ("assistant", "a1"), ("user", "q2"), ("assistant", "a2")):
        slot.append(role, text, f"msg msg-{role[0]}")
    slot.drain()
    busy = MagicMock()
    busy.done.return_value = False
    slot.task = busy
    for number, text in enumerate(texts):
        response = await client.post(
            "/api/chat?ws=1",
            json={"slot": "s1", "message": text},
            headers={"Idempotency-Key": f"removed-card-restart-{number}"},
        )
        answer = await response.json()
        assert answer.get("queued") is True, answer
    # Accepting a message starts a save of its own; let it end, so only a removal saves.
    await async_wait_until(
        lambda: not slot._queue_persist_inflight,
        describe=lambda: "the save that accepting a message starts never ended",
    )
    await async_wait_until(
        lambda: _save_slot_to_history(state, slot), describe=lambda: "the queue was never saved"
    )
    return slot


async def _cancel(client, slot, index=0) -> dict:
    queue_id = slot._queue[index]["id"]
    response = await client.delete(f"/api/chat/slots/s1/queue/{queue_id}")
    assert response.status == 200, await response.text()
    assert queue_id not in [item["id"] for item in slot._queue]
    return await response.json()


async def _hard_stop(state, slot) -> dict:
    state.sessions.stop_turn = AsyncMock()
    slot._stop_state = "soft_pending"
    answer = await stop_slot_turn(state, slot, force=True)
    assert answer["ok"] is True
    assert slot._queue == []
    return answer


async def _rewind(state, client, slot) -> dict:
    state.sessions._session_map.get = MagicMock(return_value="")
    slot.task = None
    response = await client.post(
        "/api/chat/slots/s1/rewind", json={"at_message_index": 2, "content": "q2 again"}
    )
    assert response.status == 200, await response.text()
    assert slot._queue == []
    if slot.task:  # the replacement turn's dispatch; its run is stubbed
        slot.task.cancel()
    return await response.json()


def _sweep(state, slot, monkeypatch) -> None:
    with monkeypatch.context() as patched:
        patched.setattr(session_control, "newly_held_constraints", lambda *a, **k: ["linked"])
        _drop_stale_admissions(state, slot)
    assert slot._queue == []


async def _background() -> None:
    removals = sys.modules.get("kiro_crew.dashboard.queue_removal")
    while removals is not None and removals._tasks:
        await asyncio.wait_for(asyncio.wait(set(removals._tasks)), BOUND)


async def _remove(removal, state, client, slot, monkeypatch) -> dict:
    if removal == "cancel":
        return await _cancel(client, slot)
    if removal == "hard stop":
        return await _hard_stop(state, slot)
    if removal == "rewind":
        return await _rewind(state, client, slot)
    _sweep(state, slot, monkeypatch)
    await _background()
    return {}


def _notices(slot, words) -> list[str]:
    rows = [row for row in slot.messages if row["role"] == "notice"]
    assert all(row["meta"]["notice"] for row in rows), "the dashboard translates a row by its token"
    return [row["content"] for row in rows if words in row["content"]]


class _Saves:
    """Counts the chat's saves through the real writer; can refuse, break or hold them."""

    def __init__(self, state, monkeypatch) -> None:
        self.count = 0
        self.refuse = self.broken = False
        self.go = threading.Event()
        self.go.set()
        real = state.flush_slot_now

        def flush(slot, **kwargs):
            self.count += 1
            assert self.go.wait(BOUND)
            if self.broken:
                raise OSError("no space left")
            return False if self.refuse else real(slot, **kwargs)

        monkeypatch.setattr(state, "flush_slot_now", flush, raising=False)


@pytest.fixture
def saves(dash_state, monkeypatch):
    return _Saves(dash_state, monkeypatch)


@pytest.fixture
def no_pause(monkeypatch):
    """Give up on a refused save at once."""
    monkeypatch.setattr("kiro_crew.dashboard.queue_removal.SAVE_WAIT_SECONDS", 0.0)


class _Process:
    """One gateway process read back from the files the one before it left."""

    def __init__(self, tmp_path, clock, monkeypatch) -> None:
        before = ag.installed_service()
        assert before is not None and before._store is not None
        before._store.tasks.close()
        self.service = _service(tmp_path / "svc", clock)
        monkeypatch.setattr(ag, "_SERVICE", self.service)
        monkeypatch.setattr(ag, "current_service", AsyncMock(return_value=self.service))
        self.state = _make_state(tmp_path)
        self.state.broadcast_ws = MagicMock()
        self.state.push_slots_update = MagicMock()
        self.state._dynamic_cards = None
        self.state.memory_startup_task = None
        slot = _rehydrate_slot_from_history(self.state, "s1")
        assert slot is not None
        self.slot = slot
        mark_sessions_restored(self.state)
        monkeypatch.setattr(chat_runner, "subagents_hold_user_messages", lambda *_: False)
        monkeypatch.setattr(chat_runner, "_parked_queue_drain_admitted", lambda: True)
        monkeypatch.setattr("kiro_crew.dashboard.chat_slack.slot_is_live", lambda *_: True)
        self.ran: list[str] = []

        async def run(state, slot, message, **kwargs):
            async def body():
                self.ran.append(message)

            await turn_gate.gate_turn(state, slot, message, kwargs, body)

        monkeypatch.setattr(chat_runner, "_run_chat", run)

    def cards(self) -> list[str]:
        return [item["content"] for item in self.slot._queue]

    async def boot_drain(self) -> None:
        await asyncio.wait_for(drain_restored_parked_sends(self.state), BOUND)
        if self.slot.task is not None:
            await asyncio.wait_for(self.slot.task, BOUND)
        await asyncio.wait_for(
            asyncio.gather(*self.state._background_tasks, return_exceptions=True), BOUND
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("removal", ["none", "missed", "cancel", "hard stop", "rewind", "drop"])
async def test_only_a_card_nobody_removed_starts_after_a_crash(
    tmp_path, dash_state, installed, clock, monkeypatch, removal
):
    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client)
        if removal == "missed":
            # The sweep of parked work did not find the card, but nobody removed it.
            installed.set_parked_probe(lambda _work_id: False)
            assert (await installed.tick())["parked"] == 1
        elif removal != "none":
            assert "warning" not in await _remove(removal, dash_state, client, slot, monkeypatch)

    after = _Process(tmp_path, clock, monkeypatch)
    kept = removal in ("none", "missed")
    assert after.cards() == ([TEXT] if kept else [])
    await after.boot_drain()
    assert after.ran == ([TEXT] if kept else [])
    assert after.cards() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("restarted", [False, True], ids=["queued-here", "restored"])
async def test_a_cancel_takes_only_its_own_message(
    tmp_path, dash_state, installed, clock, monkeypatch, restarted
):
    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client, ("first", "second"))
        if not restarted:
            assert "warning" not in await _cancel(client, slot)
    if restarted:
        second = _Process(tmp_path, clock, monkeypatch)
        async with _client(second.state) as client:
            assert "warning" not in await _cancel(client, second.slot)

    after = _Process(tmp_path, clock, monkeypatch)
    assert after.cards() == ["second"]
    await after.boot_drain()
    assert after.ran == ["second"]


@pytest.mark.asyncio
async def test_a_message_that_a_hard_stop_spares_outlives_a_crash(
    dash_state, installed, tmp_path, clock, monkeypatch
) -> None:
    """The save that the stop moves forward holds the message the chat took after the press,
    and not the one that waited before it."""
    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client, ("before", "after"))
        dash_state.sessions.stop_turn = AsyncMock()
        slot._stop_state = "soft_pending"
        spare = {slot._queue[1]["id"]}
        assert (await stop_slot_turn(dash_state, slot, force=True, spare=spare))["ok"] is True
        assert [item["content"] for item in slot._queue] == ["after"]
    after = _Process(tmp_path, clock, monkeypatch)
    assert after.cards() == ["after"]
    await after.boot_drain()
    assert after.ran == ["after"]


@pytest.mark.asyncio
async def test_a_card_whose_record_is_gone_waits_for_a_person(
    tmp_path, dash_state, installed, clock, monkeypatch
):
    async with _client(dash_state) as client:
        await _queue_and_save(dash_state, client)
    after = _Process(tmp_path, clock, monkeypatch)
    monkeypatch.setattr(after.service._store, "get", AsyncMock(return_value=None))
    await after.boot_drain()
    assert after.ran == [] and after.cards() == [TEXT]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("removal", "webhooks_cleared"),
    [("cancel", True), ("hard stop", True), ("hard stop", False), ("rewind", True)],
)
async def test_a_person_is_told_when_a_removal_is_not_saved(
    dash_state, installed, monkeypatch, saves, no_pause, removal, webhooks_cleared
):
    from kiro_crew.dashboard import webhook_inbox

    if not webhooks_cleared:
        monkeypatch.setattr(webhook_inbox, "_running", webhook_inbox.UNAVAILABLE)
    saves.refuse = True
    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client)
        answer = await _remove(removal, dash_state, client, slot, monkeypatch)
        await _background()
    assert "not saved" in answer["warning"]
    assert len(_notices(slot, "not saved")) == 1
    if webhooks_cleared:
        assert answer["code"] == "queue_cancel_not_durable"
    else:
        assert "webhook" in answer["warning"]
        assert answer["code"] == "webhook_messages_not_cleared"


@pytest.mark.asyncio
async def test_a_save_that_fails_once_is_tried_again(dash_state, installed, monkeypatch):
    real, tries = dash_state.flush_slot_now, []

    def flush(slot):
        tries.append(slot)
        return False if len(tries) == 1 else real(slot)

    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client)
        monkeypatch.setattr(dash_state, "flush_slot_now", flush, raising=False)
        assert "warning" not in await _cancel(client, slot)
    assert len(tries) == 2 and not slot.queue_persist_pending


@pytest.mark.asyncio
async def test_a_slow_save_warns_and_goes_on_off_the_event_loop(
    tmp_path, dash_state, installed, clock, monkeypatch, saves, no_pause
):
    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client)
        saves.go.clear()  # the writer's thread is stuck; the loop still answers
        assert (await _cancel(client, slot))["code"] == "queue_cancel_not_durable"
        saves.go.set()
        await _background()
    after = _Process(tmp_path, clock, monkeypatch)
    assert after.cards() == []


@pytest.mark.asyncio
async def test_a_cancel_during_the_messages_own_save_lasts(
    tmp_path, dash_state, installed, clock, monkeypatch
):
    """The save that accepting a message starts must not write a cancelled card back."""
    log, real_flush = dash_state.conversation_log, dash_state.flush_slot_now
    real_lock, at_lock, go = log._locked, threading.Event(), threading.Event()
    beside_accept: list[bool] = []

    def lock(*args, **kwargs):
        # The first save has copied the queue and is held here, before its write.
        if threading.current_thread() is not threading.main_thread() and not at_lock.is_set():
            at_lock.set()
            assert go.wait(BOUND)
        return real_lock(*args, **kwargs)

    def flush(slot, **kwargs):
        beside_accept.append(slot._queue_persist_inflight)
        return real_flush(slot, **kwargs)

    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client, ("first",))
        monkeypatch.setattr(log, "_locked", lock)
        sent = await client.post(
            "/api/chat?ws=1",
            json={"slot": "s1", "message": "second"},
            headers={"Idempotency-Key": "removed-card-restart-own-save"},
        )
        assert (await sent.json())["queued"] is True
        await async_wait_until(at_lock.is_set, describe=lambda: "the message's save never began")
        monkeypatch.setattr(dash_state, "flush_slot_now", flush, raising=False)
        cancel = asyncio.ensure_future(_cancel(client, slot, 1))
        await async_wait_until(
            lambda: len(slot._queue) == 1, describe=lambda: "the cancel never landed"
        )
        go.set()
        assert "warning" not in await cancel
    assert beside_accept and not any(beside_accept)
    after = _Process(tmp_path, clock, monkeypatch)
    assert after.cards() == ["first"]


@pytest.mark.asyncio
async def test_messages_cancelled_together_share_saves(
    tmp_path, dash_state, installed, clock, monkeypatch, saves
):
    scheduler = installed.scheduler
    scheduler.set_limits(dataclasses.replace(scheduler.limits, principal_queue=6))
    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client, [f"m{n}" for n in range(6)])
        saves.count = 0
        saves.go.clear()
        ids = [item["id"] for item in slot._queue[:5]]
        calls = [
            asyncio.ensure_future(client.delete(f"/api/chat/slots/s1/queue/{queue_id}"))
            for queue_id in ids
        ]
        await async_wait_until(
            lambda: len(slot._queue) == 1, describe=lambda: "the cancels never landed"
        )
        saves.go.set()
        answers = [await (await call).json() for call in calls]
        await _background()
    assert not any("warning" in answer for answer in answers)
    assert saves.count <= 2
    after = _Process(tmp_path, clock, monkeypatch)
    assert after.cards() == ["m5"]


@pytest.mark.asyncio
async def test_a_removal_moves_the_periodic_save_forward(dash_state, installed, saves):
    """Nothing is left for the periodic pass; a card with no parked work is left to it."""
    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client)
        saves.count = 0
        await _cancel(client, slot)
        assert saves.count == 1
        assert not slot.queue_persist_pending and not slot._dirty

        slot.queue_append("no parked work")
        await _cancel(client, slot)
        assert saves.count == 1 and _notices(slot, "not saved") == []


@pytest.mark.asyncio
async def test_a_chat_closed_during_the_save_gets_no_notice(dash_state, installed, monkeypatch):
    def closed(slot):
        dash_state._slots.pop("s1", None)
        raise OSError("the chat closed")

    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client)
        monkeypatch.setattr(dash_state, "flush_slot_now", closed, raising=False)
        assert (await _cancel(client, slot))["code"] == "queue_cancel_not_durable"
    assert _notices(slot, "not saved") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["saved", "failed", "closed"])
async def test_a_drop_is_announced_only_once_its_save_is_known(
    dash_state, installed, monkeypatch, saves, outcome
):
    def popped() -> list:
        sent = dash_state.broadcast_ws.call_args_list
        return [call for call in sent if call.args[0] == "queue_pop"]

    audit = MagicMock()
    monkeypatch.setattr(session_control, "audit_queued_drop", audit)
    async with _client(dash_state) as client:
        slot = await _queue_and_save(dash_state, client)
    saves.count = 0
    saves.go.clear()
    # The card is off the queue when the sweep returns, so no drain can start it.
    _sweep(dash_state, slot, monkeypatch)
    await async_wait_until(lambda: saves.count == 1, describe=lambda: "the save never began")
    assert popped() == [] and _notices(slot, "dropped") == [] and not audit.called
    if outcome == "closed":
        dash_state._slots.pop("s1")
    saves.broken = outcome != "saved"
    saves.go.set()
    await _background()

    assert len(popped()) == 1 and audit.call_count == 1
    assert len(_notices(slot, "dropped")) == (0 if outcome == "closed" else 1)
    assert len(_notices(slot, "not saved")) == (1 if outcome == "failed" else 0)
