"""The wake-ups of a chat whose transcript has a file name of an older build.

Such a file has ``dashboard_`` once or twice more in its name. Its chat is there as long as
the file is, so closing the tab must not cost the chat its schedules.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew import session_storage
from kiro_crew.channel_host import chat_gone, inbox_worker, wake_rights
from kiro_crew.channel_host.wake_receiver import build
from kiro_crew.dashboard.chat_utils import slot_history_key
from kiro_crew.execution_context import ExecutionContext, MemoryStoreRef, bind_session_execution
from kiro_crew.portable_events.worker import Message, NotNow
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import ChatWakes, Conversation

NAME = "chat-7-1700000000"
PLAIN = f"dashboard_{NAME}"
OLD = f"dashboard_{PLAIN}"
OLDER = f"dashboard_{OLD}"
BORN = "2026-01-01T00:00:00Z"
CHAT = Conversation(NAME, PLAIN, BORN)
SOON, DAY_LATER = 1.0, chat_gone.GONE_SECS + 3600.0


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.token_secret.get_persisted_secret", lambda: b"k" * 32)
    made = _make_state(tmp_path)
    # With no other transcript, a missing one may mean a missing disk.
    made.conversation_log.append("dashboard_other", "user", "hello")
    return made


@pytest_asyncio.fixture
async def wakes(state: Any, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[ChatWakes]:
    async def closed(*_a: Any, **_k: Any) -> NotNow:
        return NotNow(inbox_worker.NOT_OPEN)

    monkeypatch.setattr(inbox_worker, "_receive", closed)
    state.sessions.channel_key_for_stem = lambda _stem: ""
    made = build(SimpleNamespace(dashboard_state=state), {"path": "wakes.db", "account": "a"})
    await made.start()
    yield made
    await made.stop()


def _save(state: Any, stem: str, born: str = BORN) -> Path:
    log = state.conversation_log
    log.append(stem, "user", "blue door")
    log.update_metadata(stem, {"title": "Doors", "created_at": born})
    path: Path = log._path(stem)
    return path


async def _due(wakes: ChatWakes, chat: Conversation, late: float) -> tuple[bool, bool]:
    """A repeating wake-up of the closed *chat* is due: is its event kept, and its schedule?"""
    made = await wakes.schedule(chat, "check", {"every_secs": 3600}, follows=True)
    event = wake_rights.wake_event(chat.inbox, "sch_x_1", time.time() - late, "check", follows=True)
    left = await wakes.reader._receive(chat, Message("d", "s", event), audited={})
    return left is not None, wakes.cron.get_job(made["id"]) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [SOON, DAY_LATER])
@pytest.mark.parametrize("turn", [True, False], ids=["turn", "no-turn"])
@pytest.mark.parametrize("stem", [PLAIN, OLD, OLDER])
async def test_a_closed_chat_keeps_its_schedule_under_any_file_name(
    state: Any,
    wakes: ChatWakes,
    monkeypatch: pytest.MonkeyPatch,
    stem: str,
    turn: bool,
    late: float,
) -> None:
    """Opened from History, with or without a turn, then closed: through the real routes."""
    await asyncio.to_thread(_save, state, stem)
    async with TestClient(TestServer(_make_app(state))) as client:
        opened = await client.post(f"/api/chat/slots/{stem}/resume", json={"key": stem})
        assert opened.status == 200
        (slot,) = state._slots.values()
        if turn:  # The first turn saves what the chat runs as under the tab's own file name.
            ran_as = ExecutionContext(
                None, MemoryStoreRef("default"), "template", "kirocrew", slot.memory_mode, "", "x"
            )
            monkeypatch.setattr("kiro_crew.history.ConversationLog", lambda: state.conversation_log)
            await asyncio.to_thread(bind_session_execution, slot_history_key(slot), ran_as)
        chat = chat_wakes.conversation_of(slot)
        assert chat == CHAT
        assert (await client.delete(f"/api/chat/slots/{slot.key}")).status == 200
    assert not state._slots
    assert await _due(wakes, chat, late) == (True, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("stem", [PLAIN, OLD, OLDER])
async def test_a_deleted_chat_loses_its_schedule_a_day_later(
    state: Any, wakes: ChatWakes, stem: str
) -> None:
    await asyncio.to_thread(lambda: _save(state, stem).unlink())
    assert await _due(wakes, CHAT, SOON) == (True, True)
    assert await _due(wakes, CHAT, DAY_LATER) == (False, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("stem", [PLAIN, OLD])
async def test_a_new_chat_under_a_deleted_ones_name_ends_its_schedule(
    state: Any, wakes: ChatWakes, stem: str
) -> None:
    def replace() -> None:
        _save(state, stem).unlink()
        _save(state, PLAIN, "2026-02-02T00:00:00Z")

    await asyncio.to_thread(replace)
    assert await _due(wakes, CHAT, SOON) == (False, False)


@pytest.mark.parametrize("size", [220, 230])
def test_an_older_name_too_long_for_a_file_is_not_looked_for(state: Any, size: int) -> None:
    """At 220 only the longer one is, at 230 both are. Asking for such a file raises."""
    name = "x" * size
    chat = Conversation(name, f"dashboard_{name}", BORN)
    (session_storage.trash_root() / "batch").mkdir(parents=True)
    assert chat_gone.is_gone(state, chat, SOON) is False
    assert chat_gone.is_gone(state, chat, DAY_LATER) is True
    assert chat_gone.is_trashed(chat) is False


@pytest.mark.asyncio
async def test_another_chats_old_file_does_not_decide(state: Any, wakes: ChatWakes) -> None:
    """It neither ends the schedule at once nor keeps that of a deleted chat for ever."""
    await asyncio.to_thread(_save, state, OLD, "2025-05-05T00:00:00Z")
    assert await _due(wakes, CHAT, SOON) == (True, True)
    assert await _due(wakes, CHAT, DAY_LATER) == (False, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [SOON, DAY_LATER])
async def test_an_old_file_that_cannot_be_read_keeps_the_schedule(
    state: Any, wakes: ChatWakes, late: float
) -> None:
    def damage() -> None:
        _save(state, PLAIN, "2026-02-02T00:00:00Z")
        _save(state, OLD).write_text("{not json\n", encoding="utf-8")

    await asyncio.to_thread(damage)
    assert await _due(wakes, CHAT, late) == (True, True)


@pytest.mark.asyncio
async def test_an_old_file_in_trash_keeps_the_schedule(state: Any, wakes: ChatWakes) -> None:
    def trash() -> None:
        path = _save(state, OLD)
        batch = session_storage.trash_root() / "batch" / session_storage.STAGE_CREW_LEAF
        batch.mkdir(parents=True)
        (batch / path.name).write_bytes(path.read_bytes())
        path.unlink()

    await asyncio.to_thread(trash)
    assert await _due(wakes, CHAT, DAY_LATER) == (False, True)
