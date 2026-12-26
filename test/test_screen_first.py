"""The chats on screen are back before the start's own passes and before every other chat."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading

import pytest
from restore_window_helpers import (
    FILED,
    A,
    B,
    C,
    HeldPasses,
    HeldRestore,
    next_start,
    open_bot_thread,
    restore,
    saved_home,
    write_chat,
)

from kiro_crew.dashboard import (
    boot_tabs,
    chat_persistence,
    owed_tabs,
    restore_files,
    screen_restore,
)
from kiro_crew.dashboard import server as srv
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    until_parked,
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    return saved_home(tmp_path, monkeypatch)


@contextlib.asynccontextmanager
async def _in_the_passes(state, **steps):
    """A start whose passes run: what was on screen is back, nothing else is."""
    passes = HeldPasses()
    boot_tabs.kick(state)
    task = asyncio.create_task(restore(state, passes=passes, **steps))
    await await_until(asyncio.create_task(passes.began.wait()), what="the passes")
    try:
        yield passes, task
        passes.end()
        if not task.cancelled():
            await await_until(task, what="the restore")
    finally:
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
        for other in list(state._background_tasks):
            other.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await other


def _reads(monkeypatch) -> list[str]:
    """The transcripts the open-tab restore reads, in order."""
    read: list[str] = []
    real = chat_persistence._prefetch_open_slot_inputs

    def _noted(log, history_key, **kwargs):
        read.append(history_key.removeprefix("dashboard:"))
        return real(log, history_key, **kwargs)

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _noted)
    return read


def _on_screen(home, *visible: str, focus: str = A) -> None:
    path = home / "open_slots.json"
    registry = json.loads(path.read_text(encoding="utf-8"))
    registry.update(focus=focus, visible=[focus, *visible])
    path.write_text(json.dumps(registry), encoding="utf-8")


# ── The order ──


@pytest.mark.asyncio
async def test_only_the_chats_on_screen_are_read_before_the_passes(home, monkeypatch):
    _on_screen(home, C)
    state = next_start(home)
    read = _reads(monkeypatch)
    at_screen: list[list[str]] = []
    async with _in_the_passes(state, on_screen=lambda: at_screen.append(list(read))) as (passes, _):
        # Told, and not one file more, before the first pass began.
        assert at_screen == [[A, C]]
        assert set(state._slots) == {A, C}
        assert passes.steps == ["passes"]
        # A person gets the chat with its whole window, not a sidebar row.
        assert not state._slots[A].window_pending
    assert set(state._slots) == {A, B, C}
    assert read == [A, C, B]


@pytest.mark.asyncio
async def test_no_more_than_a_screenful_waits_before_the_passes(home, monkeypatch):
    monkeypatch.setattr(screen_restore, "SCREEN_TABS", 1)
    _on_screen(home, B, C)
    state = next_start(home)
    async with _in_the_passes(state):
        assert set(state._slots) == {A}


@pytest.mark.asyncio
async def test_what_a_page_shows_now_comes_before_what_the_last_one_showed(home, monkeypatch):
    monkeypatch.setattr(screen_restore, "SCREEN_TABS", 1)
    state = next_start(home)
    state._foreground_slots[7] = C
    async with _in_the_passes(state):
        assert set(state._slots) == {C}


@pytest.mark.asyncio
async def test_a_bots_chat_on_screen_waits_for_the_passes(home, monkeypatch):
    thread = open_bot_thread(home, "helper")
    _on_screen(home, B, focus=thread)
    state = next_start(home)
    read = _reads(monkeypatch)
    async with _in_the_passes(state):
        assert set(state._slots) == {B}
        asked = asyncio.create_task(owed_tabs.wait_for_tab(state, thread, FALLBACK_TIMEOUT_SECS))
        await async_wait_until(lambda: owed_tabs.asked_for(state, thread))
        assert thread not in read
    assert await asked == owed_tabs.BUILT
    # And is the first chat after them.
    assert read[:2] == [B, thread]


@pytest.mark.asyncio
async def test_the_chats_after_the_passes_are_built_with_the_config_they_left(home, monkeypatch):
    state = next_start(home)
    loads: list[str] = []
    real = chat_persistence._load_restore_cfg
    monkeypatch.setattr(
        chat_persistence, "_load_restore_cfg", lambda: (loads.append("config"), real())[1]
    )
    async with _in_the_passes(state):
        assert loads == ["config"]
    assert loads == ["config", "config"]


# ── The answers first ──


@pytest.mark.asyncio
async def test_the_passes_wait_for_the_answer_that_shows_a_chat(home, monkeypatch):
    # flake-ok: the wait does not end on its own clock
    monkeypatch.setattr(screen_restore, "ANSWERS_WAIT_S", FALLBACK_TIMEOUT_SECS)
    state = next_start(home)
    boot_tabs.kick(state)
    passes, told = HeldPasses(), asyncio.Event()
    passes.end()
    with screen_restore.reading(state, A):
        task = asyncio.create_task(restore(state, passes=passes, on_screen=told.set))
        await await_until(told, what="the screen")
        await until_parked(screen_restore._READERS[state].answered, describe=lambda: task)
        # The start is told, so the page opens; only the passes hold back.
        assert passes.steps == []
    await await_until(task, what="the restore")
    assert passes.steps == ["passes", "passes over"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("key", "limit"), [(A, 0), (B, FALLBACK_TIMEOUT_SECS)])
async def test_no_answer_holds_the_passes_for_long(home, monkeypatch, key, limit):
    """One that does not come, or one that waits for a chat which is not back."""
    monkeypatch.setattr(screen_restore, "ANSWERS_WAIT_S", limit)
    state = next_start(home)
    boot_tabs.kick(state)
    passes = HeldPasses()
    with screen_restore.reading(state, key):
        task = asyncio.create_task(restore(state, passes=passes))
        await await_until(passes.began, what="the passes")
        assert set(state._slots) == {A}
        passes.end()
        await await_until(task, what="the restore")


# ── Asked for while the passes run ──


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [B, FILED])
async def test_a_chat_asked_for_during_the_passes_does_not_wait_for_them(home, key):
    write_chat(home, FILED, folder_id="f1")
    state = next_start(home)
    async with _in_the_passes(state) as (passes, _task):
        asked = asyncio.create_task(owed_tabs.wait_for_tab(state, key, FALLBACK_TIMEOUT_SECS))
        assert await await_until(asked, what="the chat") == owed_tabs.BUILT
        assert set(state._slots) == {A, key}
        assert passes.steps == ["passes"]
    assert set(state._slots) == {A, B, C, FILED}


@pytest.mark.asyncio
async def test_a_chat_found_closed_is_answered_during_the_passes(home):
    write_chat(home, B, closed=True)
    state = next_start(home)
    async with _in_the_passes(state):
        asked = asyncio.create_task(owed_tabs.wait_for_tab(state, B, FALLBACK_TIMEOUT_SECS))
        assert await await_until(asked, what="the answer") == owed_tabs.ABSENT


# ── What goes wrong ──


@pytest.mark.asyncio
async def test_a_stuck_file_on_screen_does_not_hold_the_passes(home, monkeypatch):
    _on_screen(home, B)
    state = next_start(home)
    monkeypatch.setattr(screen_restore, "FILE_LIMIT_S", 0)
    go, in_passes = threading.Event(), threading.Event()
    real = chat_persistence._prefetch_open_slot_inputs

    def _stuck(log, history_key, **kwargs):
        if A in history_key and not in_passes.is_set():
            go.wait()
        return real(log, history_key, **kwargs)

    monkeypatch.setattr(chat_persistence, "_prefetch_open_slot_inputs", _stuck)
    try:
        async with _in_the_passes(state):
            # One file away is enough: the passes do not wait for the next one either.
            assert not state._slots
            assert not state.unrestored_slot_keys
            in_passes.set()
        assert set(state._slots) == {A, B, C}
        assert state.unrestored_slot_notice["count"] == 0
    finally:
        go.set()


@pytest.mark.asyncio
async def test_the_folds_of_every_log_are_not_one_chats_file(monkeypatch):
    """The first worker's chat waits for the session tree, which can take a minute to fold."""
    monkeypatch.setattr(restore_files, "ANSWER_LIMIT_S", 0)
    folding, folded = threading.Event(), threading.Event()
    asked = 0

    def _busy() -> bool:
        nonlocal asked
        asked += 1
        if asked == 3:
            folded.set()
        return not folded.is_set()

    def _read() -> str:
        folding.set()
        folded.wait()
        return "the chat"

    files = restore_files.RestoreFiles(meanwhile=_busy)
    try:
        with contextlib.suppress(restore_files.NoAnswer):
            assert await files.read(_read) == "the chat"
        assert asked >= 3
    finally:
        folded.set()
        files.close()


@pytest.mark.asyncio
async def test_passes_that_fail_fail_the_start_and_close_nothing(home):
    async def _broken() -> None:
        raise OSError("the disk")

    state = next_start(home)
    boot_tabs.kick(state)
    with pytest.raises(OSError, match="the disk"):
        await restore(state, passes=_broken)
    assert await owed_tabs.wait_for_tab(state, B, FALLBACK_TIMEOUT_SECS) == owed_tabs.LOADING
    assert state.unrestored_slot_keys == {B, C}


@pytest.mark.asyncio
async def test_a_stop_during_the_passes_keeps_every_chat(home):
    state = next_start(home)
    async with _in_the_passes(state) as (passes, task):
        asked = asyncio.create_task(owed_tabs.wait_for_all(state, FALLBACK_TIMEOUT_SECS))
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.wait({task})
        assert await await_until(asked, what="the waiter") is False
        assert passes.steps == ["passes"]
        await asyncio.to_thread(state._persist_open_slots)
        keys = json.loads((home / "open_slots.json").read_text(encoding="utf-8"))["keys"]
        assert sorted(keys) == [A, B, C]


# ── The lists meanwhile ──


@pytest.mark.asyncio
async def test_a_turn_or_a_card_reaches_the_page_while_chats_come_back(home, monkeypatch):
    """Only the restore's own lists are paced. Another task's list goes out at once."""
    state = next_start(home)
    sent: list[list[str]] = []
    async with HeldRestore(state, monkeypatch, at=B):
        monkeypatch.setattr(state, "_do_slots_broadcast", lambda: sent.append(list(state._slots)))
        state._slots_broadcast_last = float("-inf")
        state.push_slots_update()
        assert sent == [[A]]


@pytest.mark.asyncio
async def test_a_build_sends_no_list_and_the_restore_sends_the_last_one(home, monkeypatch):
    state = next_start(home)
    monkeypatch.setattr(state, "publish_restored_slots", lambda: False)
    monkeypatch.setattr("kiro_crew.dashboard.state._slots_broadcast_clock", lambda: 0.0)
    sent: list[int] = []
    monkeypatch.setattr(state, "_do_slots_broadcast", lambda: sent.append(len(state._slots)))
    state._slots_broadcast_last = float("-inf")
    await restore(state)
    assert sent == [3]


@pytest.mark.asyncio
async def test_a_task_a_build_started_sends_its_list_after_the_build(home, monkeypatch):
    state = next_start(home)
    sent: list[str] = []
    monkeypatch.setattr(state, "_do_slots_broadcast", lambda: sent.append("list"))
    state._slots_broadcast_last = float("-inf")
    built = asyncio.Event()

    async def _later() -> None:
        state.push_slots_update()
        await built.wait()
        state.push_slots_update()

    with state.drop_slots_push():
        task = asyncio.create_task(_later())
        await asyncio.sleep(0)
        assert sent == []
    built.set()
    await await_until(task, what="the task")
    assert sent == ["list"]


# ── What was on screen ──


@pytest.mark.asyncio
async def test_the_screen_is_known_before_the_tabs_are_ordered(home, monkeypatch):
    _on_screen(home, C, "chat-9-closed-since")
    go = threading.Event()
    real = boot_tabs._arrange
    monkeypatch.setattr(boot_tabs, "_arrange", lambda *args: (go.wait(), real(*args))[1])
    state = next_start(home)
    try:
        boot_tabs.kick(state)
        saved = await await_until(
            asyncio.create_task(boot_tabs.saved_screen(state)), what="the screen"
        )
        assert boot_tabs.landed(state) is None
        assert saved.keys == (A, C)
    finally:
        go.set()
        assert await boot_tabs.boot_tabs_of(state, FALLBACK_TIMEOUT_SECS) is not None


@pytest.mark.asyncio
async def test_a_registry_that_cannot_be_read_ahead_leaves_the_screen_empty(home, monkeypatch):
    real = chat_persistence._read_open_slots_snapshot
    answers = iter([OSError("the disk")])

    def _once():
        for error in answers:
            raise error
        return real()

    monkeypatch.setattr(chat_persistence, "_read_open_slots_snapshot", _once)
    state = next_start(home)
    boot_tabs.kick(state)
    assert (await boot_tabs.saved_screen(state)).keys == ()
    await restore(state)
    assert set(state._slots) == {A, B, C}


def test_the_server_hands_the_restore_its_passes():
    assert srv._run_start_passes.__module__ == srv.__name__
