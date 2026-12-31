"""The chats a staged start builds before the rest of it, and the restore that goes on from them.

``screen_restore.begin`` builds the chats on screen and each one somebody asks for. The
start's own restore then takes that over: it builds none of them again and gives each what
only the whole start knows.
"""

from __future__ import annotations

import asyncio
import contextlib
import json

import pytest
from restore_window_helpers import (
    FILED,
    A,
    B,
    C,
    HeldPasses,
    next_start,
    open_bot_thread,
    restore,
    saved_home,
    write_chat,
)

from kiro_crew.dashboard import (
    boot_tabs,
    chat_persistence,
    chat_trust_restart,
    owed_tabs,
    screen_restore,
)
from kiro_crew.dashboard.state import SessionsToCome
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until


@pytest.fixture
def home(tmp_path, monkeypatch):
    return saved_home(tmp_path, monkeypatch)


@pytest.fixture
def read(monkeypatch) -> list[str]:
    """The chats whose file is read to build them, in order."""
    found: list[str] = []
    real = chat_persistence._prefetch_open_slot_inputs

    def _noted(log, history_key, **kwargs):
        found.append(history_key.removeprefix("dashboard:"))
        return real(log, history_key, **kwargs)

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _noted)
    return found


def _begun(home, building=contextlib.nullcontext):
    state = next_start(home)
    boot_tabs.kick(state)
    screen_restore.begin(state, building)
    return state


async def _asks(state, key: str) -> str:
    waits = owed_tabs.wait_for_tab(state, key, FALLBACK_TIMEOUT_SECS)
    return await await_until(asyncio.create_task(waits), what=f"chat {key}")


@pytest.mark.asyncio
async def test_the_restore_goes_on_from_what_is_built(home, read, monkeypatch) -> None:
    write_chat(home, FILED, folder_id="f1")
    given: list[str] = []

    async def _restore_chat(_state, _held, key: str) -> None:
        given.append(key)

    monkeypatch.setattr(chat_trust_restart, "restore_chat", _restore_chat)
    state = _begun(home)
    lists: list[int] = []
    monkeypatch.setattr(state, "_do_slots_broadcast", lambda: lists.append(len(state._slots)))
    assert await _asks(state, A) == await _asks(state, FILED) == owed_tabs.BUILT
    assert read == [A, FILED] and not state._slots[A].window_pending
    # Nobody is connected, and no chat has the approval mode it kept: neither is asked yet.
    assert lists == [] and given == []
    built = dict(state._slots)

    passes, shown = HeldPasses(), []
    task = asyncio.create_task(
        restore(state, passes=passes, on_screen=lambda: shown.append(list(given)))
    )
    await await_until(passes.began, what="the passes")
    # Each has its mode back before the start says that the screen is there.
    assert shown == [[A, FILED]]
    assert await _asks(state, C) == owed_tabs.BUILT
    passes.end()
    await await_until(task, what="the restore")
    assert read == [A, FILED, C, B] and sorted(given) == sorted([A, B, C, FILED])
    assert all(state._slots[key] is slot for key, slot in built.items())
    assert lists and not state.restoring_open_slots


@pytest.mark.asyncio
async def test_a_chat_asked_for_while_the_start_goes_on_is_built(home, read) -> None:
    state = _begun(home)
    assert await _asks(state, A) == owed_tabs.BUILT
    # The builder waits for the next one, however long the start takes.
    assert await _asks(state, C) == await _asks(state, B) == owed_tabs.BUILT
    assert read == [A, C, B]
    await restore(state)
    assert read == [A, C, B] and sorted(state._slots) == [A, B, C]


@pytest.mark.asyncio
async def test_a_chat_with_its_own_compaction_threshold_is_built_ahead(home, read) -> None:
    """There is no session manager yet to tell it to."""
    write_chat(home, A, autocompact_pct=71.0)
    state = next_start(home)
    whole, state.sessions = state.sessions, SessionsToCome()  # type: ignore[assignment]
    boot_tabs.kick(state)
    screen_restore.begin(state, contextlib.nullcontext)
    assert await _asks(state, A) == owed_tabs.BUILT
    assert read == [A] and state._slots[A].autocompact_pct == 71.0
    state.sessions = whole
    await restore(state)
    assert read == [A, B, C]


@pytest.mark.asyncio
async def test_a_bots_chat_is_left_to_the_whole_start(home, read) -> None:
    thread = open_bot_thread(home, "helper")
    path = home / "open_slots.json"
    registry = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**registry, "focus": thread}), encoding="utf-8")
    state = _begun(home)
    asked = asyncio.create_task(owed_tabs.wait_for_tab(state, thread, FALLBACK_TIMEOUT_SECS))
    assert await _asks(state, B) == owed_tabs.BUILT
    assert read == [B] and not asked.done()
    await restore(state)
    assert await await_until(asked, what="the Bot's chat") == owed_tabs.BUILT
    assert read[:2] == [B, thread]


@pytest.mark.asyncio
async def test_each_build_is_held_open_for_whoever_steps_aside(home) -> None:
    held: list[str] = []

    @contextlib.contextmanager
    def _building():
        held.append("building")
        yield
        held.append("built")

    state = _begun(home, _building)
    assert await _asks(state, A) == owed_tabs.BUILT
    await async_wait_until(lambda: held == ["building", "built"])
    await restore(state)


@pytest.mark.asyncio
async def test_a_chat_that_could_not_be_read_is_tried_again_by_the_start(
    home, read, monkeypatch
) -> None:
    broken = [A]
    real = chat_persistence._prefetch_open_slot_inputs

    def _reads(log, history_key, **kwargs):
        found = real(log, history_key, **kwargs)
        if history_key.removeprefix("dashboard:") in broken:
            raise OSError("the disk")
        return found

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _reads)
    state = _begun(home)
    await async_wait_until(lambda: read == [A])
    assert await _asks(state, B) == owed_tabs.BUILT
    # Nobody is told that it is gone.
    assert read == [A, B] and not state.unrestored_slot_keys
    broken.clear()
    await restore(state)
    assert sorted(state._slots) == [A, B, C] and state.unrestored_slot_notice["count"] == 0


@pytest.mark.asyncio
async def test_a_builder_that_failed_leaves_every_chat_to_the_start(
    home, read, monkeypatch, caplog
) -> None:
    real, tries = boot_tabs.saved_screen, []

    async def _once(state):
        tries.append(state)
        if len(tries) == 1:
            raise RuntimeError("anything")
        return await real(state)

    monkeypatch.setattr(boot_tabs, "saved_screen", _once)
    state = _begun(home)
    await restore(state)
    assert sorted(state._slots) == [A, B, C] and read == [A, B, C]
    assert "could not be built ahead" in caplog.text


@pytest.mark.asyncio
async def test_a_chat_closed_since_is_not_brought_back(home, read) -> None:
    from kiro_crew.dashboard.channel_slots import note_slot_closed

    state = _begun(home)
    assert await _asks(state, A) == owed_tabs.BUILT
    state._slots.pop(A)
    note_slot_closed(state, A)
    await restore(state)
    assert sorted(state._slots) == [B, C]
