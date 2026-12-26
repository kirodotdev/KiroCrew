"""One saved chat's file that never answers does not hold the start's restore.

The restore waits for each file for a bounded time and goes on without it. When three
files do not answer, the folder itself is not answering, and the restore has failed.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
import threading

import pytest
from restore_window_helpers import FILED, A, B, C, next_start, no_pause_between_tries, registry_keys
from restore_window_helpers import restore as run_restore
from restore_window_helpers import saved_home, write_chat

from kiro_crew.dashboard import chat_persistence, owed_tabs, restore_files
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until


@pytest.fixture
def home(tmp_path, monkeypatch):
    return saved_home(tmp_path, monkeypatch)


@pytest.fixture
def stuck(monkeypatch):
    """Name chats whose file never answers; the wait for one is over as soon as it is read."""
    never = threading.Event()
    reading = threading.Event()
    names: set[str] = set()

    def _holds(name: str):
        real = getattr(chat_persistence, name)

        def _read(log, history_key, *args, **kwargs):
            if any(key in history_key for key in names):
                reading.set()
                never.wait()
            return real(log, history_key, *args, **kwargs)

        monkeypatch.setattr(chat_persistence, name, _read)

    async def _until_stuck_or_done(answer, _seconds: float) -> None:
        await async_wait_until(lambda: answer.done() or reading.is_set())
        reading.clear()

    _holds("_prefetch_open_slot_inputs")
    _holds("_prefetch_recent_session")
    monkeypatch.setattr(restore_files, "_wait", _until_stuck_or_done)
    yield names
    never.set()


@pytest.mark.asyncio
async def test_the_restore_goes_on_without_a_file_that_does_not_answer(home, stuck):
    stuck.add(B)
    state = next_start(home)
    await run_restore(state)
    assert set(state._slots) == {A, C}
    # Everything that waits for "every chat is back" goes on.
    assert await owed_tabs.wait_for_all(state, 0) is True
    assert state.startup_tabs_rebuilt.is_set()
    # The person is told, and the next start tries again.
    assert state.unrestored_slot_notice["keys"] == [B]
    await asyncio.to_thread(state._persist_open_slots)
    assert sorted(registry_keys(home)) == [A, B, C]


@pytest.mark.asyncio
async def test_a_filed_chat_that_does_not_answer_is_told_and_kept_too(home, stuck):
    write_chat(home, FILED, folder_id="f1")
    write_chat(home, "chat-8-1700000008", folder_id="f1")
    stuck.update({B, FILED})
    state = next_start(home)
    await run_restore(state)
    assert set(state._slots) == {A, C, "chat-8-1700000008"}
    assert state.unrestored_slot_notice["keys"] == [B, FILED]
    assert state.unrestored_slot_notice["count"] == 2
    await asyncio.to_thread(state._persist_open_slots)
    assert set(registry_keys(home)) == {A, B, C, FILED, "chat-8-1700000008"}


@pytest.mark.asyncio
async def test_three_files_that_do_not_answer_are_a_failure(home, stuck, monkeypatch):
    no_pause_between_tries(monkeypatch)
    stuck.update({A, B, C})
    state = next_start(home)
    with pytest.raises(restore_files.FolderNotAnswering):
        await run_restore(state)
    assert await owed_tabs.wait_for_tab(state, B, 0) == owed_tabs.LOADING
    await asyncio.to_thread(state._persist_open_slots)
    assert sorted(registry_keys(home)) == [A, B, C]


@pytest.mark.asyncio
async def test_a_wait_ends_at_its_limit_and_the_late_answer_is_dropped(monkeypatch):
    monkeypatch.setattr(restore_files, "ANSWER_LIMIT_S", 0)
    go = threading.Event()
    files = restore_files.RestoreFiles()
    try:
        with pytest.raises(restore_files.NoAnswer):
            await files.read(go.wait)
        monkeypatch.setattr(restore_files, "ANSWER_LIMIT_S", FALLBACK_TIMEOUT_SECS)
        # A free worker takes the next file while the first one is still stuck.
        answer = asyncio.create_task(files.read(threading.current_thread))
        assert await await_until(answer, what="the next file") is not threading.main_thread()
    finally:
        go.set()
        files.close()


def test_a_stuck_file_does_not_hold_the_process_when_it_exits():
    script = textwrap.dedent("""
        import asyncio, threading
        from kiro_crew.dashboard import restore_files

        async def main():
            restore_files.ANSWER_LIMIT_S = 0.01
            files = restore_files.RestoreFiles()
            try:
                await files.read(threading.Event().wait)
            except restore_files.NoAnswer:
                print("given up")
            files.close()

        asyncio.run(main())
        """)
    done = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert (done.returncode, done.stdout.strip()) == (0, "given up"), done.stderr
