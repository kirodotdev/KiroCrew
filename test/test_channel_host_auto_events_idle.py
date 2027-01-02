"""The channel host's delivery of a message to an idle session: the admit check, the queue, the turn."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.channel_host import deliver


def _idle_slot(monkeypatch: Any, queue: list[dict[str, Any]]) -> tuple[Any, list[Any]]:
    """An idle open slot holding *queue*, and the origins each delivery was sent with."""
    import kiro_crew.dashboard.session_deliver as session_deliver

    slot = SimpleNamespace(
        key="bot", running=False, is_closing=False, _queue=queue, _lock=asyncio.Lock()
    )
    sent: list[Any] = []

    async def resolve(st: Any, key: str) -> Any:
        return slot

    async def start(state: Any, slot: Any, text: str, origin: Any, **k: Any) -> str:
        sent.append(origin)
        return session_deliver.DELIVERED_TURN

    monkeypatch.setattr(deliver, "_resolve_slot", resolve)
    monkeypatch.setattr(deliver, "_slot_trusted", lambda s: False)
    monkeypatch.setattr(deliver, "_idle_slot_admits_drain", lambda st, s: True)
    monkeypatch.setattr(session_deliver, "deliver", start)
    return slot, sent


# No live session under any key: no chat's session has the workflow tools.
_NO_SESSIONS = SimpleNamespace(get_provider=lambda key: None)
_IDLE_STATE = SimpleNamespace(
    is_yolo_active=lambda: False, flush_slot_now=lambda s: True, sessions=_NO_SESSIONS
)


async def _admitted(key: str = "k") -> bool:
    return await deliver.deliver_to_session(lambda: _IDLE_STATE, key, "x", admit=lambda s: True)


@pytest.mark.asyncio
async def test_an_admitted_message_never_queues_behind_waiting_work(monkeypatch: Any) -> None:
    _, sent = _idle_slot(monkeypatch, [{"id": "q1"}])
    assert await _admitted() is False and sent == []


@pytest.mark.asyncio
async def test_a_parked_send_the_startup_drain_accepted_holds_an_admitted_message(
    monkeypatch: Any,
) -> None:
    from kiro_crew.dashboard.slot_queue_repository import (
        RESTORED_BOOT_ACCEPTED_KEY,
        RESTORED_QUEUE_KEY,
    )

    entry = {"id": "r1", RESTORED_QUEUE_KEY: True, RESTORED_BOOT_ACCEPTED_KEY: True}
    _, sent = _idle_slot(monkeypatch, [entry])
    assert await _admitted() is False and sent == []


@pytest.mark.asyncio
async def test_an_admitted_message_starts_its_turn_or_waits(monkeypatch: Any) -> None:
    from kiro_crew.dashboard.slot_queue_repository import RESTORED_QUEUE_KEY

    slot, sent = _idle_slot(monkeypatch, [{"id": "r1", RESTORED_QUEUE_KEY: True}])
    # An unsent restored card waits for its person and holds nothing.
    assert await _admitted() is True
    assert sent[0].start_only is True and sent[0].untrusted is True
    await slot._lock.acquire()  # an agent switch holds the slot
    assert await _admitted() is False and len(sent) == 1
    slot._lock.release()
    monkeypatch.setattr(deliver, "_idle_slot_admits_drain", lambda st, s: False)
    assert await _admitted() is False and len(sent) == 1  # a sign-in or Stop hold


def test_startup_memory_preparation_holds_an_admitted_message(monkeypatch: Any) -> None:
    import kiro_crew.dashboard.chat_runner as chat_runner

    monkeypatch.setattr(chat_runner, "idle_slot_admits_drain", lambda st, s: True)
    preparing = SimpleNamespace(done=lambda: False)
    assert not deliver._idle_slot_admits_drain(SimpleNamespace(memory_startup_task=preparing), None)
    ready = SimpleNamespace(done=lambda: True)
    assert deliver._idle_slot_admits_drain(SimpleNamespace(memory_startup_task=ready), None)


@pytest.mark.asyncio
async def test_a_start_only_peer_never_queues(monkeypatch: Any) -> None:
    import kiro_crew.dashboard.session_deliver as session_deliver
    from kiro_crew import crew_pause

    asked: list[bool] = []

    def enqueue_or_run_prompt(text: str, run: Any, state: Any, **k: Any) -> bool:
        asked.append(k["behind_waiting"])
        return True

    slot = SimpleNamespace(
        key="bot", running=False, _queue=[{"id": "r1"}], enqueue_or_run_prompt=enqueue_or_run_prompt
    )
    monkeypatch.setattr(crew_pause, "holds_slot", lambda s: False)
    origin = session_deliver.peer(steer=False, untrusted=True, start_only=True)
    assert await session_deliver.deliver(None, slot, "x", origin) == session_deliver.DELIVERED_TURN
    assert asked == [False]
    slot.running = True
    assert await session_deliver.deliver(None, slot, "x", origin) == session_deliver.NOT_DELIVERED
    assert asked == [False]


@pytest.mark.asyncio
async def test_the_resolved_slot_is_asked_right_before_the_turn(monkeypatch: Any) -> None:
    import kiro_crew.dashboard.session_deliver as session_deliver

    started: list[str] = []

    async def start(*a: Any, **k: Any) -> str:
        started.append("turn")
        return session_deliver.DELIVERED_TURN

    slot = SimpleNamespace(
        key="bot", running=False, is_closing=False, project="/p", _queue=[], _lock=asyncio.Lock()
    )
    monkeypatch.setattr(deliver, "_idle_slot_admits_drain", lambda st, s: True)
    state = SimpleNamespace(is_yolo_active=lambda: False, sessions=_NO_SESSIONS)

    async def resolve(st: Any, key: str) -> Any:
        slot.project = "/other"  # switched while the slot was being resolved
        return slot

    monkeypatch.setattr(deliver, "_resolve_slot", resolve)
    monkeypatch.setattr(deliver, "_slot_trusted", lambda s: False)
    monkeypatch.setattr(session_deliver, "deliver", start)
    held = await deliver.deliver_to_session(
        lambda: state, "dashboard:bot", "x", admit=lambda s: s.project == "/p"
    )
    assert held is False and started == []
