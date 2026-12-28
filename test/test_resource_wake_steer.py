"""Opt-in ``steer`` resource subscriptions.

A subscription made with ``steer=True`` steers its wake into the session's running
turn as an automation wake, charging no loop cycle. An idle session starts a turn
as before, and a subscription without the flag is unchanged. A steer that does not
land, a Stop's included, is queued as an unflagged wake is while the turn runs, and
refunded and owed once the turn has ended; and a resubscribe that omits the flag
keeps the saved choice.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from typing import Any, Iterator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from chat_test_helpers import _make_state
from steer_requeue_helpers import _running_slot

from kiro_crew.agent_sdk.steer_origin import STEER_ORIGIN_AUTOMATION
from kiro_crew.config.integration_sections import McpResourceSubscriptionsConfig
from kiro_crew.context_assembly.replay import is_steered_wake
from kiro_crew.dashboard import chat_delivery, chat_runner
from kiro_crew.dashboard import resource_wakes as rw
from kiro_crew.dashboard import session_deliver
from kiro_crew.dashboard.chat_regenerate import opens_turn_without_person
from kiro_crew.dashboard.chat_runner import _requeue_unconsumed_steers
from kiro_crew.dashboard.chat_turn.queue_drain import _RECOVERED_WAKE_KEY
from kiro_crew.dashboard.chat_turn.steer_queue import (
    _actor_for_queue_items,
    _drop_stale_resource_wakes,
    _steered_wake,
)
from kiro_crew.dashboard.chat_utils_injected_rows import (
    AUTOMATION_STEER_META,
    RESOURCE_WAKE_KIND,
    instruction_revision,
)
from kiro_crew.dashboard.deny_override import turn_follows_chat_mode
from kiro_crew.dashboard.state import WEBHOOK_WAKE_PREFIX
from kiro_crew.history import HUMAN_TURN_META_KEY
from kiro_crew.mcp_gateway import resource_subscriptions as rs
from kiro_crew.mcp_gateway.resource_subscription_store import (
    HolderRecord,
    ResourceSubscriptionStore,
    SubscriptionMeta,
)
from kiro_crew.mcp_gateway.resource_subscriptions import (
    EVENT_MAY_HAVE_CHANGED,
    EVENT_UPDATED,
    ResourceEvent,
    ResourceSubscriptionService,
)
from kiro_crew.testing.wait import async_wait_until

SESSION = "dashboard:steer-tab"
SLOT = "steer-tab"
SERVER = "fake"
URI = "crux://reviews/CR-11"
SUB_ID = "rsub_00000000000000a1"
DAY = "2026-12-20"
WAKE_TEXT = f"{WEBHOOK_WAKE_PREFIX} resource {URI} changed"


@pytest.fixture(autouse=True)
def _no_active_service() -> Iterator[None]:
    rs._UNRETIRED.clear()
    yield
    rs.set_active_service(None)
    rs._UNRETIRED.clear()


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.notify = MagicMock()
    return st


@pytest.fixture
def turns() -> Iterator[list[str]]:
    texts: list[str] = []

    def _run_chat(_state: Any, _slot: Any, text: str, **_kw: Any) -> MagicMock:
        texts.append(text)
        return MagicMock(name="turn-coro")

    with (
        patch("kiro_crew.dashboard.chat_runner._run_chat", _run_chat),
        patch("kiro_crew.dashboard.turn_dispatch.spawn_guarded_turn", return_value=MagicMock()),
    ):
        yield texts


async def _service(tmp_path: Path, *, steer: bool) -> ResourceSubscriptionService:
    store = ResourceSubscriptionStore(tmp_path / "subs.json")
    store.put(
        HolderRecord(
            session_key=SESSION,
            channel_id="",
            server=SERVER,
            register={"server_name": SERVER},
            initialize={},
            uris=[URI],
            subscriptions={
                URI: SubscriptionMeta(id=SUB_ID, instruction="Read it.", wake_day=DAY, steer=steer)
            },
        )
    )
    off = McpResourceSubscriptionsConfig(enabled=False)
    service = ResourceSubscriptionService(
        store=store, socket_path=lambda: None, sink=rs.RecordingSink(), settings=lambda: off
    )
    await service.start()
    rs.set_active_service(service)
    return service


async def _one_window(service: ResourceSubscriptionService, state: Any) -> None:
    async def _no_wait(_secs: float) -> None:
        return None

    dispatcher = rw.ResourceWakeDispatcher(
        service, lambda: state, today=lambda: DAY, sleep=_no_wait
    )
    dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
    tasks = dispatcher.window_tasks()
    assert tasks
    await asyncio.wait_for(asyncio.gather(*tasks), 30)
    await dispatcher.close()


def test_steer_round_trips_through_the_store_and_defaults_off() -> None:
    assert SubscriptionMeta.from_json(SubscriptionMeta(id=SUB_ID, steer=True).to_json()).steer
    assert SubscriptionMeta.from_json({"id": SUB_ID}).steer is False
    assert SubscriptionMeta.from_json({"id": SUB_ID, "steer": "yes"}) is None


@pytest.mark.asyncio
async def test_flag_off_a_busy_session_still_queues_the_wake(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=False)
    slot = _running_slot(state, SLOT)
    steer = MagicMock()
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state)
    steer.assert_not_called()
    (entry,) = slot._queue
    assert entry["kind"] == RESOURCE_WAKE_KIND


@pytest.mark.asyncio
async def test_steer_when_busy_steers_the_wake_into_the_running_turn(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=True)
    slot = _running_slot(state, SLOT)
    seen: list[str] = []

    async def _steer(_state: Any, _slot: Any, text: str, **kw: Any) -> str:
        assert kw["user_origin"] is False
        seen.append(text)
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        await _one_window(service, state)
    (text,) = seen
    assert text.startswith(WEBHOOK_WAKE_PREFIX)
    assert slot._queue == []
    assert turns == []
    meta = service.subscription(SESSION, SERVER, URI)
    assert meta is not None and meta.wakes == 1


@pytest.mark.asyncio
async def test_steer_when_idle_starts_a_turn_as_before(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=True)
    state.get_or_create_slot(SLOT)
    steer = MagicMock()
    with patch.object(chat_delivery, "steer_into_running_turn", steer):
        await _one_window(service, state)
    steer.assert_not_called()
    assert [t for t in turns if t.startswith(WEBHOOK_WAKE_PREFIX)]


def _steer_client(on_steer: Any = None) -> MagicMock:
    client = MagicMock()
    client.supports_steer = True
    client.steer = on_steer or AsyncMock(return_value=True)
    return client


async def _deliver_steered(state: Any, slot: Any, *, delta: bool = False) -> str:
    return await session_deliver.deliver(
        state,
        slot,
        WAKE_TEXT,
        session_deliver.resource(SERVER, SUB_ID, steer=True, delta=delta),
        admission={},
    )


def _dispatcher(service: ResourceSubscriptionService, state: Any) -> rw.ResourceWakeDispatcher:
    async def _no_wait(_secs: float) -> None:
        return None

    return rw.ResourceWakeDispatcher(service, lambda: state, today=lambda: DAY, sleep=_no_wait)


async def _settle(dispatcher: rw.ResourceWakeDispatcher) -> None:
    for _ in range(5):
        tasks = dispatcher.window_tasks() + list(dispatcher._tasks)
        if not tasks:
            return
        await asyncio.wait_for(asyncio.gather(*tasks), 30)


class TestSteeredAsAnAutomationWake:
    """A steered resource wake rides the automation steer arm and charges no loop."""

    @pytest.mark.asyncio
    async def test_the_steered_row_is_a_steered_nudge_naming_no_loop(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()

        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED

        (row,) = [m for m in slot.messages if m.get("content") == WAKE_TEXT]
        assert row["role"] == "nudge"
        assert row["meta"]["nudge"] == {"cycle": 0, "loop_id": f"resource:{SUB_ID}"}
        assert row["meta"]["steer"] is True
        assert HUMAN_TURN_META_KEY not in row["meta"]
        events = [c.args[0] for c in state.broadcast_ws.call_args_list]
        assert "steer_push" not in events, "a steer_push is drawn as the person's bubble"
        assert slot._acp_client.steer.await_args.kwargs == {"origin": STEER_ORIGIN_AUTOMATION}
        # The turn that takes it charges no loop cycle: no config generation rides it.
        assert _steered_wake(slot._steer_automation[WAKE_TEXT]) is None

    @pytest.mark.asyncio
    async def test_the_steered_row_opens_no_turn_for_regenerate(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED

        (row,) = [m for m in slot.messages if m.get("content") == WAKE_TEXT]
        assert is_steered_wake(row)
        assert not opens_turn_without_person(row)

    @pytest.mark.asyncio
    async def test_a_requeued_steer_queues_as_the_resource_wake_it_was(
        self, tmp_path: Path, state: Any
    ) -> None:
        service = await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED
        state.broadcast_ws.reset_mock()

        _requeue_unconsumed_steers(state, slot)

        (entry,) = slot._queue
        assert entry["content"] == WAKE_TEXT
        assert entry["kind"] == RESOURCE_WAKE_KIND
        assert entry["meta"]["resourceSubscription"] == SUB_ID
        assert entry["meta"]["resourceServer"] == SERVER
        assert AUTOMATION_STEER_META not in entry["meta"]
        assert _RECOVERED_WAKE_KEY not in entry
        assert entry.get("_directive_user_origin") is not True
        assert _actor_for_queue_items([entry]) == "resource"
        assert rw.queued_wake(slot, SUB_ID)
        (push,) = [
            c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "queue_push"
        ]
        assert push["meta"]["kind"] == RESOURCE_WAKE_KIND

        _drop_stale_resource_wakes(state, slot)
        assert slot._queue == [entry], "a live subscription keeps its wake"
        assert await service.unsubscribe(SESSION, SERVER, URI)
        _drop_stale_resource_wakes(state, slot)
        assert slot._queue == []


class TestRequeuedSteeredWakeShowsOnce:
    """A requeued steered wake's ``nudge`` row is retired when its entry leaves the queue."""

    @staticmethod
    async def _steer_then_requeue(tmp_path: Path, state: Any) -> tuple[Any, Any, dict]:
        service = await _service(tmp_path, steer=True)
        state.subagents = None
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED
        _requeue_unconsumed_steers(state, slot)
        slot.append("stop_event", "Stopped", "msg msg-stop", meta={"kind": "stop_event"})
        slot.task = None
        (old,) = [m for m in slot.messages if m.get("role") == "nudge"]
        assert old["meta"]["steerState"] == "requeued"
        assert slot._queue[0]["meta"]["requeued_steer_row_mid"] == old["meta"]["mid"]
        return service, slot, old

    @pytest.mark.asyncio
    async def test_the_drain_supersedes_the_requeued_nudge_row(
        self, tmp_path: Path, state: Any
    ) -> None:
        _service, slot, old = await self._steer_then_requeue(tmp_path, state)

        with (
            patch.object(chat_runner, "spawn_guarded_turn", return_value=MagicMock()),
            patch.object(chat_runner, "_run_chat", MagicMock()),
        ):
            assert await chat_runner._start_next_queued_turn(state, slot) is True

        (fresh,) = [
            m for m in slot.messages if m.get("role") == "inject" and m.get("content") == WAKE_TEXT
        ]
        assert fresh["meta"]["injectKind"] == "resource"
        assert old["meta"]["steerState"] == "superseded", "the wake is drawn twice"
        assert old["meta"]["supersededBy"] == fresh["meta"]["mid"]

    @pytest.mark.asyncio
    async def test_an_unsubscribe_retires_the_requeued_nudge_row(
        self, tmp_path: Path, state: Any
    ) -> None:
        service, slot, old = await self._steer_then_requeue(tmp_path, state)
        assert await service.unsubscribe(SESSION, SERVER, URI)

        _drop_stale_resource_wakes(state, slot)

        assert slot._queue == []
        assert old["meta"]["steerState"] == "superseded", "a dropped wake stays drawn"
        assert "supersededBy" not in old["meta"]


class TestSteeredWakeEndsTheChatMode:
    """External resource text steered into a turn is foreign text for the chat mode."""

    @staticmethod
    def _chat_mode_turn(state: Any) -> Any:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        slot._turn_mode_opener = True
        slot._turn_foreign_steered = slot._others_wrote = False
        assert turn_follows_chat_mode(slot)
        return slot

    @pytest.mark.asyncio
    async def test_a_steered_resource_wake_ends_the_turns_chat_mode(self, state: Any) -> None:
        slot = self._chat_mode_turn(state)
        with patch("kiro_crew.dashboard.deny_override._crew_is_owners_alone", return_value=True):
            outcome = await _deliver_steered(state, slot, delta=True)
            assert outcome == session_deliver.DELIVERED_STEERED
        assert slot._turn_foreign_steered is True
        assert slot._others_wrote is True
        assert not turn_follows_chat_mode(slot)

    @pytest.mark.asyncio
    async def test_a_uri_only_steered_wake_also_ends_the_turns_chat_mode(self, state: Any) -> None:
        """Its saved instruction has no grant naming who wrote it, so it is foreign too."""
        slot = self._chat_mode_turn(state)
        with patch("kiro_crew.dashboard.deny_override._crew_is_owners_alone", return_value=True):
            assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED
        assert slot._turn_foreign_steered is True
        assert not turn_follows_chat_mode(slot)

    @pytest.mark.asyncio
    async def test_a_work_ledger_wake_keeps_the_turns_chat_mode(self, state: Any) -> None:
        slot = self._chat_mode_turn(state)
        with patch("kiro_crew.dashboard.deny_override._crew_is_owners_alone", return_value=True):
            outcome = await chat_delivery.steer_into_running_turn(
                state, slot, "wake", admission={}, nudge_meta={"cycle": 1, "loop_id": "loop-1"}
            )
        assert outcome == chat_delivery.STEER_STEERED
        assert slot._others_wrote is False
        assert turn_follows_chat_mode(slot)


class TestSteerThatCannotLand:
    @pytest.mark.asyncio
    async def test_a_refused_steer_on_a_running_turn_queues_the_wake(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client(AsyncMock(return_value=False))

        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_QUEUED
        (entry,) = slot._queue
        assert entry["kind"] == RESOURCE_WAKE_KIND
        assert rw.queued_wake(slot, SUB_ID)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stop", ["soft_stop", "interrupt"])
    async def test_a_stop_during_the_steer_of_a_running_turn_queues_the_wake(
        self, state: Any, stop: str
    ) -> None:
        slot = _running_slot(state, SLOT)

        def _stopped(*_a: Any, **_kw: Any) -> bool:
            # Every Stop moves the generation; a soft Stop and a cooperative
            # interrupt keep the registration.
            slot._stop_generation = int(getattr(slot, "_stop_generation", 0) or 0) + 1
            return False

        slot._acp_client = _steer_client(AsyncMock(side_effect=_stopped))

        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_QUEUED
        assert rw.queued_wake(slot, SUB_ID)
        rows = [m for m in slot.messages if m.get("content") == WAKE_TEXT]
        assert [m["role"] for m in rows] == ["queued"], "a queued card, no steered row"

    @staticmethod
    def _discarding_client(slot: Any, how: str) -> MagicMock:
        def _discarded(*_a: Any, **_kw: Any) -> bool:
            # A Force Stop, or a requeue whose card the user cancelled, clears the
            # registration and its delivery id while the RPC awaits.
            if how == "force_stop":
                slot._stop_generation = int(getattr(slot, "_stop_generation", 0) or 0) + 1
            slot._pending_steers.clear()
            slot._steer_delivery_ids.clear()
            return True

        return _steer_client(AsyncMock(side_effect=_discarded))

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["force_stop", "cancelled_card"])
    async def test_a_steer_discarded_during_the_rpc_is_not_queued(
        self, state: Any, how: str
    ) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = self._discarding_client(slot, how)

        assert await _deliver_steered(state, slot) == session_deliver.DISCARDED
        assert slot._queue == [] and not rw.queued_wake(slot, SUB_ID)
        assert not [m for m in slot.messages if m.get("content") == WAKE_TEXT]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("how", ["force_stop", "cancelled_card"])
    async def test_the_dispatcher_neither_queues_nor_owes_a_discarded_steer(
        self, tmp_path: Path, state: Any, turns: list[str], how: str
    ) -> None:
        service = await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)
        slot._acp_client = self._discarding_client(slot, how)
        dispatcher = _dispatcher(service, state)
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
        assert dispatcher._pending == {}, "not owed again"
        # A person's discard and a drain drop look the same here, so the next wake
        # says the resource may have changed.
        assert dispatcher._missed == {(SESSION, SERVER, URI)}
        await dispatcher.close()
        assert slot._acp_client.steer.await_count == 1
        assert slot._queue == [] and turns == []
        meta = service.subscription(SESSION, SERVER, URI)
        assert meta is not None and meta.wakes == 0, "the discarded steer was refunded"

    @pytest.mark.asyncio
    async def test_a_steer_the_drain_drops_during_the_rpc_keeps_may_have_changed(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        service = await _service(tmp_path, steer=True)
        state.subagents = None
        slot = _running_slot(state, SLOT)

        def _requeued_then_dropped(*_a: Any, **_kw: Any) -> bool:
            # The turn ends during the RPC and requeues the steer; the drain's
            # stale-wake sweep then drops the entry while the subscription stays.
            _requeue_unconsumed_steers(state, slot)
            assert rw.queued_wake(slot, SUB_ID)
            with patch(
                "kiro_crew.dashboard.resource_wake_held.subscription_held", return_value=None
            ):
                _drop_stale_resource_wakes(state, slot)
            assert slot._queue == []
            return True

        slot._acp_client = _steer_client(AsyncMock(side_effect=_requeued_then_dropped))
        dispatcher = _dispatcher(service, state)
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
        await async_wait_until(lambda: not dispatcher._tasks and not dispatcher.window_tasks())
        assert slot._acp_client.steer.await_count == 1
        assert dispatcher._pending == {}, "not owed again"
        assert dispatcher._missed == {(SESSION, SERVER, URI)}, "the next wake says may have changed"
        await dispatcher.close()
        meta = service.subscription(SESSION, SERVER, URI)
        assert meta is not None and meta.wakes == 0, "the dropped steer was refunded"

    @pytest.mark.asyncio
    async def test_the_dispatcher_refunds_an_unavailable_steer_and_starts_a_turn_later(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        service = await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)
        steered: list[str] = []

        async def _turn_ended(_state: Any, _slot: Any, text: str, **_kw: Any) -> str:
            steered.append(text)
            slot.task = None
            return chat_delivery.STEER_UNAVAILABLE

        dispatcher = _dispatcher(service, state)
        with patch.object(chat_delivery, "steer_into_running_turn", _turn_ended):
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            await _settle(dispatcher)
        await dispatcher.close()
        assert len(steered) == 1
        assert slot._queue == []
        assert [t for t in turns if t.startswith(WEBHOOK_WAKE_PREFIX)]
        meta = service.subscription(SESSION, SERVER, URI)
        assert meta is not None and meta.wakes == 1, "the unavailable steer was refunded"

    @pytest.mark.asyncio
    async def test_a_steer_a_stop_refused_queues_the_wake_charged_once(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        service = await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)
        steered: list[str] = []

        async def _stopped(*_a: Any, **_kw: Any) -> str:
            steered.append("steer")
            # A soft Stop or an interrupt that keeps the turn's queued work.
            slot._stop_generation = int(getattr(slot, "_stop_generation", 0) or 0) + 1
            return chat_delivery.STEER_UNAVAILABLE

        dispatcher = _dispatcher(service, state)
        with patch.object(chat_delivery, "steer_into_running_turn", _stopped):
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            await _settle(dispatcher)
        await dispatcher.close()
        assert len(steered) == 1
        assert rw.queued_wake(slot, SUB_ID) and turns == []
        meta = service.subscription(SESSION, SERVER, URI)
        assert meta is not None and meta.wakes == 1, "charged once, by the queued wake"


class TestAfterAForceStop:
    """A wake whose steer finds the turn a Force Stop already ended is owed.

    The Stop ended the turn, so the steer answers ``NOT_DELIVERED``: the queue
    drain holds the owed wake while the Stop is in flight, and once the Stop has
    resolved the next window starts a turn on the stopped chat.
    """

    @staticmethod
    def _force_stop(slot: Any, stop_state: str) -> Any:
        async def _killed(*_a: Any, **_kw: Any) -> str:
            slot.task = None
            slot._stop_generation = int(getattr(slot, "_stop_generation", 0) or 0) + 1
            slot._stop_state = stop_state
            return chat_delivery.STEER_UNAVAILABLE

        return _killed

    @pytest.mark.asyncio
    async def test_the_owed_wake_waits_while_the_stop_is_in_flight(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        service = await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)
        dispatcher = _dispatcher(service, state)
        with patch.object(
            chat_delivery, "steer_into_running_turn", self._force_stop(slot, "killing")
        ):
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            await _settle(dispatcher)
        await dispatcher.close()
        assert turns == []
        assert rw.queued_wake(slot, SUB_ID), "held as a queued card for the next drain"

    @pytest.mark.asyncio
    async def test_the_owed_wake_starts_a_turn_once_the_stop_resolved(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        service = await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)
        dispatcher = _dispatcher(service, state)
        with patch.object(chat_delivery, "steer_into_running_turn", self._force_stop(slot, "idle")):
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            await _settle(dispatcher)
        await dispatcher.close()
        assert [t for t in turns if t.startswith(WEBHOOK_WAKE_PREFIX)]
        meta = service.subscription(SESSION, SERVER, URI)
        assert meta is not None and meta.wakes == 1, "refunded once, charged by the turn"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", [EVENT_UPDATED, EVENT_MAY_HAVE_CHANGED])
async def test_an_event_during_a_steer_is_folded_unless_it_may_have_changed(
    tmp_path: Path, state: Any, turns: list[str], kind: str
) -> None:
    service = await _service(tmp_path, steer=True)
    _running_slot(state, SLOT)
    steered: list[str] = []
    dispatcher = _dispatcher(service, state)

    async def _steer(_state: Any, slot: Any, text: str, **kw: Any) -> str:
        steered.append(text)
        # Accepted and not read yet, as a consumption-echoing client leaves it.
        slot._pending_steers.append(text)
        slot._steer_automation = {**getattr(slot, "_steer_automation", {}), text: kw["nudge_meta"]}
        if len(steered) == 1:
            # A reconnect (may have changed) or a plain update arrives mid-steer.
            dispatcher.handle(ResourceEvent(kind, SESSION, SERVER, URI))
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
    await dispatcher.close()
    if kind == EVENT_UPDATED:
        assert len(steered) == 1, "an ordinary update is covered by the wake in flight"
    else:
        assert len(steered) == 2, "a may-have-changed wake folded in mid-steer stays owed"
        assert rw.KIND_MAY_HAVE_CHANGED in steered[1]


@pytest.mark.asyncio
async def test_an_update_during_a_requeued_steer_that_already_ran_stays_owed(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    """The steer was requeued as a plain wake and has run (no unread wake queued).

    An update recorded during that delivery came after the wake's turn read the
    resource, so the wake does not cover it: it stays owed and wakes later.
    """
    service = await _service(tmp_path, steer=True)
    _running_slot(state, SLOT)
    steered: list[str] = []
    dispatcher = _dispatcher(service, state)

    async def _steer(_state: Any, _slot: Any, text: str, **_kw: Any) -> str:
        steered.append(text)
        if len(steered) == 1:
            # The turn ended without taking it, the requeued wake ran at once, and
            # an update arrived meanwhile: nothing unread is left in the queue.
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            return chat_delivery.STEER_REQUEUED
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
    await dispatcher.close()
    assert len(steered) == 2, "the update after the requeued wake ran is owed, not dropped"


class _Holder:
    def __init__(self) -> None:
        self._uris: list[str] = []
        self.paused_reason = ""
        self.paused_code = ""

    @property
    def uris(self) -> list[str]:
        return list(self._uris)

    async def subscribe(self, uri: str) -> dict:
        if uri not in self._uris:
            self._uris.append(uri)
        return {"jsonrpc": "2.0", "id": "x", "result": {}}

    async def unsubscribe(self, uri: str) -> None:
        self._uris.remove(uri)

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
async def test_a_resubscribe_that_omits_steer_keeps_the_saved_choice(tmp_path: Path) -> None:
    store = ResourceSubscriptionStore(tmp_path / "subs.json")
    record = HolderRecord(
        session_key=SESSION,
        channel_id="",
        server=SERVER,
        register={"server_name": SERVER},
        initialize={"method": "initialize", "params": {}},
        uris=[],
    )
    store.put(record)
    on = McpResourceSubscriptionsConfig(enabled=True)
    service = ResourceSubscriptionService(
        store=store, socket_path=lambda: None, sink=rs.RecordingSink(), settings=lambda: on
    )
    service._records[record.key] = record
    service._holders[record.key] = _Holder()  # type: ignore[assignment]

    def _steer() -> bool:
        meta = service.subscription(SESSION, SERVER, URI)
        assert meta is not None
        return meta.steer

    assert "result" in await service.subscribe(SESSION, SERVER, URI, instruction="a")
    assert _steer() is False, "a new subscription starts with steer off"
    assert "result" in await service.subscribe(SESSION, SERVER, URI, instruction="b", steer=True)
    assert _steer() is True
    assert "result" in await service.subscribe(SESSION, SERVER, URI, instruction="c")
    assert _steer() is True, "omitted keeps the saved opt-in"
    assert "result" in await service.subscribe(SESSION, SERVER, URI, instruction="d", steer=False)
    assert _steer() is False
    await service.close()


@pytest.mark.asyncio
async def test_a_resubscribe_during_a_steer_keeps_the_new_subscriptions_wake(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=True)
    _running_slot(state, SLOT)
    new_id = "rsub_00000000000000b2"
    steered: list[str] = []
    dispatcher = _dispatcher(service, state)

    async def _steer(_state: Any, _slot: Any, text: str, **_kw: Any) -> str:
        steered.append(text)
        if len(steered) == 1:
            # The session resubscribes while the first steer is in flight, and the
            # new subscription's first update arrives before that steer returns.
            record = service._records[(SESSION, SERVER)]
            record.subscriptions[URI] = SubscriptionMeta(id=new_id, wake_day=DAY, steer=True)
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
    await dispatcher.close()
    assert len(steered) == 2, "the new subscription's first wake must still be delivered"
    assert SUB_ID in steered[0] and new_id in steered[1]


@pytest.mark.asyncio
async def test_an_update_after_a_same_id_resubscribe_during_a_steer_is_delivered(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=True)
    _running_slot(state, SLOT)
    steered: list[str] = []
    dispatcher = _dispatcher(service, state)

    async def _steer(_state: Any, _slot: Any, text: str, **_kw: Any) -> str:
        steered.append(text)
        if len(steered) == 1:
            # A same-URI resubscribe keeps the id and replaces the instruction while
            # the steer is in flight, and an update arrives before it returns.
            record = service._records[(SESSION, SERVER)]
            record.subscriptions[URI] = dataclasses.replace(
                record.subscriptions[URI], instruction="Replaced instruction."
            )
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        return chat_delivery.STEER_STEERED

    with patch.object(chat_delivery, "steer_into_running_turn", _steer):
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
    await dispatcher.close()
    assert len(steered) == 2, "the update under the new instruction must still be delivered"
    assert "Read it." in steered[0] and "Replaced instruction." in steered[1]


@pytest.mark.asyncio
async def test_a_steer_turned_off_during_the_charge_queues_the_wake(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=True)
    slot = _running_slot(state, SLOT)
    charge = service.charge_wake

    async def _charge(*args: Any, **kwargs: Any) -> Any:
        # A re-subscribe with steer=False keeps the id while the charge awaits.
        record = service._records[(SESSION, SERVER)]
        record.subscriptions[URI] = dataclasses.replace(record.subscriptions[URI], steer=False)
        return await charge(*args, **kwargs)

    steer = MagicMock()
    with (
        patch.object(service, "charge_wake", _charge),
        patch.object(chat_delivery, "steer_into_running_turn", steer),
    ):
        await _one_window(service, state)
    steer.assert_not_called()
    (entry,) = slot._queue
    assert entry["kind"] == RESOURCE_WAKE_KIND


@pytest.mark.asyncio
async def test_an_instruction_replaced_during_the_charge_is_the_one_delivered(
    tmp_path: Path, state: Any, turns: list[str]
) -> None:
    service = await _service(tmp_path, steer=False)
    slot = _running_slot(state, SLOT)
    charge = service.charge_wake

    async def _charge(*args: Any, **kwargs: Any) -> Any:
        # A same-URI re-subscribe keeps the id and replaces the instruction.
        record = service._records[(SESSION, SERVER)]
        record.subscriptions[URI] = dataclasses.replace(
            record.subscriptions[URI], instruction="Replaced instruction."
        )
        return await charge(*args, **kwargs)

    with patch.object(service, "charge_wake", _charge):
        await _one_window(service, state)
    (entry,) = slot._queue
    assert "Replaced instruction." in entry["content"]
    assert "Read it." not in entry["content"]


def _replace_instruction(service: ResourceSubscriptionService, instruction: str) -> None:
    # A same-URI resubscribe keeps the subscription id and replaces the instruction.
    record = service._records[(SESSION, SERVER)]
    record.subscriptions[URI] = dataclasses.replace(
        record.subscriptions[URI], instruction=instruction
    )


class TestAQueuedWakeIsMatchedByItsInstruction:
    """A queued wake stands in for a later update only under the same instruction."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("steer", [True, False])
    @pytest.mark.parametrize(("first", "second"), [("", "New instruction."), ("Read it.", "")])
    async def test_an_entry_under_an_old_instruction_does_not_suppress_the_new_one(
        self, tmp_path: Path, state: Any, turns: list[str], steer: bool, first: str, second: str
    ) -> None:
        service = await _service(tmp_path, steer=steer)
        _replace_instruction(service, first)
        slot = _running_slot(state, SLOT)
        # A steer the client refuses falls back to the queue, as the unflagged path queues.
        slot._acp_client = _steer_client(AsyncMock(return_value=False))
        dispatcher = _dispatcher(service, state)
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
        assert len(slot._queue) == 1

        # An empty instruction is a revision too, in either direction.
        _replace_instruction(service, second)
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
        await dispatcher.close()
        assert len(slot._queue) == 2, "the update under the new instruction is delivered"
        if second:
            assert second in slot._queue[1]["content"]

    @pytest.mark.asyncio
    async def test_a_queued_entry_never_carries_the_instruction_itself(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        # Queue and row meta are not display-redacted; only an opaque revision rides them.
        service = await _service(tmp_path, steer=False)
        _replace_instruction(service, "Use token sk-live-SECRET123.")
        slot = _running_slot(state, SLOT)
        dispatcher = _dispatcher(service, state)
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
        await dispatcher.close()
        (entry,) = slot._queue
        assert "SECRET123" not in json.dumps(entry["meta"])

    @pytest.mark.asyncio
    async def test_an_update_under_the_same_instruction_still_folds_into_the_entry(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        service = await _service(tmp_path, steer=False)
        slot = _running_slot(state, SLOT)
        dispatcher = _dispatcher(service, state)
        for _ in range(2):
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            await _settle(dispatcher)
        await dispatcher.close()
        assert len(slot._queue) == 1

    @pytest.mark.asyncio
    async def test_an_instruction_with_a_lone_surrogate_still_wakes(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        # The route accepts any str, so a truncated emoji must not stop every wake.
        service = await _service(tmp_path, steer=False)
        _replace_instruction(service, "Read it \ud83d.")
        slot = _running_slot(state, SLOT)
        dispatcher = _dispatcher(service, state)
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
        await dispatcher.close()
        assert len(slot._queue) == 1

    def test_an_entry_queued_before_the_record_existed_matches_by_id(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._queue.append(
            {
                "id": "q_legacy",
                "content": WAKE_TEXT,
                "kind": RESOURCE_WAKE_KIND,
                "meta": {"resourceServer": SERVER, "resourceSubscription": SUB_ID},
            }
        )
        assert rw.queued_wake(slot, SUB_ID, "Any instruction.")

    @pytest.mark.asyncio
    async def test_a_requeued_steer_keeps_its_instruction_record(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        outcome = await session_deliver.deliver(
            state,
            slot,
            WAKE_TEXT,
            session_deliver.resource(
                SERVER, SUB_ID, steer=True, instruction_rev=instruction_revision("Read it.")
            ),
            admission={},
        )
        assert outcome == session_deliver.DELIVERED_STEERED

        _requeue_unconsumed_steers(state, slot)

        (entry,) = slot._queue
        assert rw.queued_wake(slot, SUB_ID, "Read it.")
        assert not rw.queued_wake(slot, SUB_ID, "New instruction.")
        assert entry["kind"] == RESOURCE_WAKE_KIND


class TestAnUntakenSteerCoversALaterUpdate:
    """A steered wake the turn has not taken yet stands in for the next update."""

    @pytest.mark.asyncio
    async def test_a_second_update_is_not_queued_or_charged_again(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        service = await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)
        # The client takes the steer, but the turn is in a long tool call and has
        # not read it yet, so it stays pending.
        slot._acp_client = _steer_client()
        dispatcher = _dispatcher(service, state)
        for _ in range(2):
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            await _settle(dispatcher)
        await dispatcher.close()
        assert len(slot._pending_steers) == 1
        assert slot._queue == [], "the untaken steer covers the second update"
        meta = service.subscription(SESSION, SERVER, URI)
        assert meta is not None and meta.wakes == 1

    @pytest.mark.asyncio
    async def test_an_untaken_steer_under_an_old_instruction_does_not_cover(
        self, state: Any
    ) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        outcome = await session_deliver.deliver(
            state,
            slot,
            WAKE_TEXT,
            session_deliver.resource(
                SERVER, SUB_ID, steer=True, instruction_rev=instruction_revision("Read it.")
            ),
            admission={},
        )
        assert outcome == session_deliver.DELIVERED_STEERED
        assert rw.queued_wake(slot, SUB_ID, "Read it.")
        assert not rw.queued_wake(slot, SUB_ID, "New instruction.")


class TestAnUpdateDuringAnIdleDeliveryUnderANewInstruction:
    """An update recorded while a wake is delivered stays owed after a resubscribe."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("steer", [True, False])
    async def test_it_stays_owed(
        self, tmp_path: Path, state: Any, turns: list[str], steer: bool
    ) -> None:
        service = await _service(tmp_path, steer=steer)
        state.get_or_create_slot(SLOT)
        dispatcher = _dispatcher(service, state)
        real_deliver = session_deliver.deliver
        delivered: list[str] = []

        async def _deliver(state_: Any, slot_: Any, text: str, *args: Any, **kwargs: Any) -> str:
            if not delivered:
                # While the wake waits for the slot, a same-id resubscribe replaces
                # the instruction and the resource changes again.
                _replace_instruction(service, "New instruction.")
                dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            delivered.append(text)
            return await real_deliver(state_, slot_, text, *args, **kwargs)

        with patch.object(session_deliver, "deliver", _deliver):
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            await _settle(dispatcher)
        await dispatcher.close()
        assert len(delivered) == 2, "the update under the new instruction is delivered"
        assert "New instruction." in delivered[1]


class TestAReconnectNoticeIsNotFoldedIntoAPlainSteer:
    """A "may have changed" is owed even while a plain update's steer is untaken."""

    @pytest.mark.asyncio
    async def test_the_notice_is_delivered_after_an_untaken_plain_steer(
        self, tmp_path: Path, state: Any, turns: list[str]
    ) -> None:
        service = await _service(tmp_path, steer=True)
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        dispatcher = _dispatcher(service, state)
        dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
        await _settle(dispatcher)
        dispatcher.handle(ResourceEvent(EVENT_MAY_HAVE_CHANGED, SESSION, SERVER, URI))
        await _settle(dispatcher)
        await dispatcher.close()
        texts = list(slot._pending_steers) + [str(e.get("message", e)) for e in slot._queue]
        assert any(rw.KIND_MAY_HAVE_CHANGED in t for t in texts), texts

    def test_an_untaken_notice_steer_covers_a_later_notice(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        text = rw.build_wake_text(SERVER, SUB_ID, URI, "Read it.", may_have_changed=True)
        slot._pending_steers.append(text)
        slot._steer_automation = {
            text: {session_deliver.RESOURCE_STEER_IDENTITY: {"resourceSubscription": SUB_ID}}
        }
        assert rw.queued_wake(slot, SUB_ID, "Read it.", notice=True)
        plain = rw.build_wake_text(SERVER, SUB_ID, URI, "Read it.")
        slot._pending_steers[:] = [plain]
        slot._steer_automation = {
            plain: {session_deliver.RESOURCE_STEER_IDENTITY: {"resourceSubscription": SUB_ID}}
        }
        assert rw.queued_wake(slot, SUB_ID, "Read it.")
        assert not rw.queued_wake(slot, SUB_ID, "Read it.", notice=True)

    def test_a_requeued_plain_steer_does_not_cover_an_owed_notice(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        plain = rw.build_wake_text(SERVER, SUB_ID, URI, "Read it.")
        slot._queue = [
            {
                "id": "q1",
                "content": plain,
                "kind": RESOURCE_WAKE_KIND,
                "meta": {"resourceSubscription": SUB_ID},
            }
        ]
        assert rw.queued_wake(slot, SUB_ID, "Read it.", notice=True)  # unflagged: as before
        assert not rw.queued_wake(slot, SUB_ID, "Read it.", notice=True, opted_in=True)
        assert rw.queued_wake(slot, SUB_ID, "Read it.", opted_in=True)
        slot._queue[0]["content"] = rw.build_wake_text(
            SERVER, SUB_ID, URI, "Read it.", may_have_changed=True
        )
        assert rw.queued_wake(slot, SUB_ID, "Read it.", notice=True, opted_in=True)


class TestAPendingSteerOnATurnEndConfirmingClient:
    """On a client that confirms consumption only at turn end, a pending steer may be read."""

    def test_it_does_not_cover_a_later_update(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        text = rw.build_wake_text(SERVER, SUB_ID, URI, "Read it.")
        slot._pending_steers.append(text)
        slot._steer_automation = {
            text: {session_deliver.RESOURCE_STEER_IDENTITY: {"resourceSubscription": SUB_ID}}
        }
        assert rw.queued_wake(slot, SUB_ID, "Read it."), "a consumption-echoing client: covered"
        slot._acp_client.steer_needs_loss_recovery = True
        assert not rw.queued_wake(slot, SUB_ID, "Read it."), "the later update stays owed"


class TestAnUpdateDuringAConsumedSteer:
    """An update recorded while a steer is delivered stays owed once the turn read it."""

    @pytest.mark.asyncio
    async def test_it_stays_owed(self, tmp_path: Path, state: Any, turns: list[str]) -> None:
        service = await _service(tmp_path, steer=True)
        state.get_or_create_slot(SLOT)
        dispatcher = _dispatcher(service, state)
        delivered: list[str] = []

        async def _deliver(state_: Any, slot_: Any, text: str, *args: Any, **kwargs: Any) -> str:
            if not delivered:
                # The turn already consumed the steer; the resource changes again.
                dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            delivered.append(text)
            return session_deliver.DELIVERED_STEERED

        with patch.object(session_deliver, "deliver", _deliver):
            dispatcher.handle(ResourceEvent(EVENT_UPDATED, SESSION, SERVER, URI))
            await _settle(dispatcher)
        await dispatcher.close()
        assert len(delivered) == 2, "the later update gets its own wake"


class TestASteeredDeltaWakeKeepsTheMarksOfItsQueuedTwin:
    """A server-text wake steered into a turn carries the containment marks of a queued one."""

    @pytest.mark.asyncio
    async def test_it_does_not_cover_a_later_uri_only_update(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        assert await _deliver_steered(state, slot, delta=True) == session_deliver.DELIVERED_STEERED
        assert rw.queued_wake(slot, SUB_ID)
        assert not rw.queued_wake(slot, SUB_ID, covers_read=True)

    @pytest.mark.asyncio
    async def test_a_uri_only_steered_wake_still_covers_it(self, state: Any) -> None:
        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED
        assert rw.queued_wake(slot, SUB_ID, covers_read=True)

    @pytest.mark.asyncio
    async def test_a_requeue_keeps_the_marks(self, state: Any) -> None:
        from kiro_crew.dashboard.chat_delivery import COMMANDS_OFF_META_KEY, EXPANSIONS_OFF_META_KEY
        from kiro_crew.dashboard.chat_utils_injected_rows import TEXT_INJECTED_META_KEY
        from kiro_crew.dashboard.deny_override import OUTSIDE_TEXT_META_KEY

        slot = _running_slot(state, SLOT)
        slot._acp_client = _steer_client()
        assert await _deliver_steered(state, slot, delta=True) == session_deliver.DELIVERED_STEERED
        _requeue_unconsumed_steers(state, slot)

        (entry,) = slot._queue
        for key in (
            session_deliver.RESOURCE_DELTA_META_KEY,
            OUTSIDE_TEXT_META_KEY,
            EXPANSIONS_OFF_META_KEY,
            TEXT_INJECTED_META_KEY,
            COMMANDS_OFF_META_KEY,
        ):
            assert entry["meta"][key] is True, key


@pytest.mark.asyncio
async def test_a_steered_resource_wake_is_no_person_stepping_in(state: Any) -> None:
    from kiro_crew.dashboard.steer_wire_origin import person_pending_steers

    slot = _running_slot(state, SLOT)
    slot._acp_client = _steer_client()
    assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED
    assert WAKE_TEXT in slot._pending_steers
    assert person_pending_steers(slot) == []


@pytest.mark.asyncio
async def test_a_consumed_resource_steer_keeps_a_nonblocking_question_card(state: Any) -> None:
    from kiro_crew.dashboard.chat_turn.steer_queue import _settle_consumed_steers

    slot = _running_slot(state, SLOT)
    slot._acp_client = _steer_client()
    assert await _deliver_steered(state, slot) == session_deliver.DELIVERED_STEERED
    state.clear_question_pending = MagicMock()
    _settle_consumed_steers(slot, WAKE_TEXT, state)
    assert WAKE_TEXT not in slot._pending_steers, "the echo settled the steer"
    state.clear_question_pending.assert_not_called()
