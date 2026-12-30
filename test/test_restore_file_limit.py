"""What one saved chat's file may cost the start: its own chat, and the others five seconds.

The restore waits for each file for a bounded time and goes on without it. When three
files do not answer, the folder itself is not answering, and the restore has failed.
"""

from __future__ import annotations

import asyncio
import math
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest
from chat_test_helpers import _make_state
from restore_window_helpers import (
    FILED,
    A,
    B,
    C,
    LimitClock,
    next_start,
    no_pause_between_tries,
    open_also,
    registry_keys,
)
from restore_window_helpers import restore as run_restore
from restore_window_helpers import (
    saved_home,
    write_chat,
)

from kiro_crew import history_patience, history_state_places, session_surface
from kiro_crew.dashboard import boot_tabs, chat_persistence, owed_tabs, restore_files
from kiro_crew.testing.wait import (
    FALLBACK_TIMEOUT_SECS,
    async_wait_until,
    await_until,
    finished,
    wait_until,
)


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = saved_home(tmp_path, monkeypatch)
    # As a start does in a thread: no write below is the first to need it, on the loop.
    history_state_places.load(home / "sessions")
    return home


@pytest.fixture
def clock(monkeypatch):
    """The limits run out as soon as the read waited for is stuck."""
    found = LimitClock(monkeypatch)
    yield found
    found.end()


@pytest.fixture
def stuck(monkeypatch, clock):
    """Name chats whose file never answers."""
    names: set[str] = set()

    def _holds(name: str):
        real = getattr(chat_persistence, name)

        def _read(log, history_key, *args, **kwargs):
            if any(key in history_key for key in names):
                clock.hold()
            return real(log, history_key, *args, **kwargs)

        monkeypatch.setattr(chat_persistence, name, _read)

    _holds("_prefetch_open_slot_inputs")
    _holds("_prefetch_recent_session")
    return names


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
    monkeypatch.setattr(history_patience, "ANSWER_LIMIT_S", 0)
    go = threading.Event()
    files = restore_files.RestoreFiles()
    try:
        with pytest.raises(restore_files.NoAnswer):
            await finished(files.read(go.wait), "the wait for a stuck file")
        monkeypatch.setattr(history_patience, "ANSWER_LIMIT_S", FALLBACK_TIMEOUT_SECS)
        # A free worker takes the next file while the first one is still stuck.
        answer = asyncio.create_task(files.read(threading.current_thread))
        assert await await_until(answer, what="the next file") is not threading.main_thread()
    finally:
        go.set()
        files.close()


# ── How long ──

#: The first stage: the other chats on screen, a click and the passes wait behind the file.
SCREEN = {"limit_s": history_patience.OTHERS_WAIT_S}


def _transcript(tmp_path) -> str:
    path = tmp_path / "chat.jsonl"
    path.write_text("a line\n", encoding="utf-8")
    return str(path)


def _reads(path: str, *, heard: bool, hold) -> str:
    """Open *path* and read it to its end. *hold* comes before its first bytes, or after."""
    with history_patience.asked(path) as ask:
        if not heard:
            hold()
        with open(path, encoding="utf-8") as handle:
            ask.heard_from(handle)
            if heard:
                hold()
            return handle.read()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("limits", "heard", "over_at"),
    [({}, False, 15.0), ({}, True, 60.0), (SCREEN, False, 5.0), (SCREEN, True, 5.0)],
    ids=["silent", "half-way", "silent on screen", "half-way on screen"],
)
async def test_how_long_a_file_is_waited_for(tmp_path, clock, limits, heard, over_at):
    path = _transcript(tmp_path)
    files = restore_files.RestoreFiles(**limits)
    try:
        read = files.read(_reads, path, heard=heard, hold=clock.hold)
        with pytest.raises(restore_files.NoAnswer) as gone:
            await finished(read, "the wait for the file")
        assert (clock.now, gone.value.path, files.no_answers) == (over_at, path, 1)
        # Another read of a slow file may find it well. One of a silent file would not.
        assert history_patience.is_silent(path) is not heard
    finally:
        files.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["its chat", "a pass", "another reader"])
async def test_a_file_with_its_answer_is_in_time_however_late_its_thread_runs(tmp_path, clock, who):
    """A busy host lets whoever waits for the thread look again before the read is over."""
    path = _transcript(tmp_path)
    clock.until = 0.0

    def _runs_late() -> None:
        clock.hold()
        clock.until = math.inf
        seen = clock.looks
        wait_until(lambda: clock.looks > seen)

    def _read(_item: object = None) -> str:
        return _reads(path, heard=False, hold=_runs_late)

    files = restore_files.RestoreFiles()
    try:
        if who == "its chat":
            wait, answer = files.read(_read), "a line\n"
        elif who == "a pass":
            wait = asyncio.to_thread(history_patience.read_each, _read, [path])
            answer = [(path, "a line\n")]
        else:
            first = asyncio.create_task(asyncio.to_thread(_read))
            await async_wait_until(lambda: clock.stuck, describe=lambda: first)
            wait, answer = asyncio.to_thread(history_patience.until_answered, path), True
        task = asyncio.create_task(wait)
        await async_wait_until(lambda: clock.stuck and clock.looks, describe=lambda: task)
        clock.answer()
        assert await await_until(task, what=who) == answer
        assert clock.now == 0.0
    finally:
        files.close()


@pytest.mark.asyncio
async def test_a_wait_for_no_file_takes_no_time_beside_a_pass(monkeypatch, clock):
    """However often the restore looks at it before a busy host lets the pass end."""
    passes: set[object] = {"another reader's"}
    monkeypatch.setattr(history_patience, "_passes", passes)
    at_its_end: list[float] = []

    def _the_pass_ends() -> None:
        wait_until(lambda: clock.stuck)
        seen = clock.looks
        wait_until(lambda: clock.looks > seen)
        at_its_end.append(clock.now)
        passes.clear()

    files = restore_files.RestoreFiles()
    try:
        ends = asyncio.create_task(asyncio.to_thread(_the_pass_ends))
        with pytest.raises(restore_files.NoAnswer):
            await finished(files.read(clock.hold), "the wait for the stuck read")
        await await_until(ends, what="the pass")
        assert (at_its_end, clock.now) == ([0.0], history_patience.ANSWER_LIMIT_S)
    finally:
        files.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(("heard", "takes"), [(False, 14.0), (True, 59.0)])
async def test_a_file_that_is_read_in_time_brings_its_chat_back(tmp_path, clock, heard, takes):
    files = restore_files.RestoreFiles()
    try:
        read = files.read(
            _reads, _transcript(tmp_path), heard=heard, hold=lambda: clock.hold(takes)
        )
        assert await finished(read, "the read") == "a line\n"
        assert (clock.now, files.no_answers) == (takes, 0)
    finally:
        files.close()


@pytest.mark.parametrize(("heard", "over_at"), [(False, 15.0), (True, 60.0)])
def test_the_two_files_of_a_leftover_copy_get_the_same_time(tmp_path, clock, heard, over_at):
    """And no other reader waits for them, as it does for a pass."""
    paths = [str(tmp_path / name) for name in ("well.jsonl", "stuck.jsonl")]
    for path in paths:
        Path(path).write_text("a line\n", encoding="utf-8")
    others = set(history_patience._passes)

    def _read(path: str) -> str:
        assert history_patience._passes <= others
        hold = clock.hold if path == paths[1] else lambda: None
        return _reads(path, heard=heard, hold=hold)

    assert history_patience.read_each(_read, paths, patient=True) == [(paths[0], "a line\n")]
    assert clock.now == over_at


@pytest.mark.asyncio
@pytest.mark.parametrize("limits", [{}, SCREEN], ids=["restore", "screen"])
async def test_a_long_pass_takes_nothing_from_a_files_time(tmp_path, clock, limits):
    """Every chat waits for the index of all of them. Its files answer, so it ends."""
    clock.one_read = True

    def _after_the_index(path: str) -> str:
        history_patience.read_each(lambda _file: clock.hold(2.9), range(20))
        return _reads(path, heard=False, hold=lambda: clock.hold(4.0))

    files = restore_files.RestoreFiles(**limits)
    try:
        read = files.read(_after_the_index, _transcript(tmp_path))
        assert await finished(read, "the read") == "a line\n"
        assert clock.now == pytest.approx(20 * 2.9 + 4.0)
    finally:
        files.close()


@pytest.mark.asyncio
async def test_the_reads_of_one_chat_on_screen_share_its_time(tmp_path, clock):
    """Every open of the file takes four seconds, and a chat opens it more than once."""
    path = _transcript(tmp_path)
    files = restore_files.RestoreFiles(**SCREEN)

    async def _build() -> None:
        for _read in range(3):
            await files.read(_reads, path, heard=False, hold=lambda: clock.hold(4.0))

    try:
        with pytest.raises(restore_files.NoAnswer):
            await finished(files.in_turn(A, _build()), "the chat's turn")
        assert clock.now == 5.0
    finally:
        files.close()


@pytest.mark.asyncio
async def test_many_tabs_on_a_slow_disk_are_no_silent_file(home, monkeypatch, clock):
    """Each tab's file answers. To look at all of them takes longer than one file may."""
    others = [f"chat-3{at}-170000003{at}" for at in range(5)]
    for key in others:
        write_chat(home, key)
    open_also(home, *others)
    state = next_start(home)
    log = state.conversation_log
    real = log.file_identity
    monkeypatch.setattr(log, "file_identity", lambda key: (clock.hold(2.9), real(key))[1])
    tabs = await finished(boot_tabs.tabs_for_restore(state), "the saved tabs")
    assert set(tabs.keys) == {A, B, C, *others} and None not in tabs.stamps.values()
    assert clock.now > history_patience.ANSWER_LIMIT_S


# ── The others go on ──


#: Filed like :data:`FILED`.
FILED_TOO = "chat-8-1700000008"


async def _go_on_beside(clock, task: asyncio.Task, *waits: float) -> None:
    """Stuck reads keep the others waiting one after the other, each for as long as *waits*
    says."""
    for number, seconds in enumerate(waits, start=1):
        await async_wait_until(lambda: task.done() or clock.stuck == number)
        assert not task.done(), task
        clock.until = clock.now + seconds


async def _back(state, task: asyncio.Task, *keys: str) -> None:
    await async_wait_until(
        lambda: task.done() or set(state._slots) == set(keys), describe=lambda: list(state._slots)
    )
    assert not task.done(), task


@pytest.mark.asyncio
@pytest.mark.parametrize("answers", [True, False])
async def test_the_other_chats_do_not_wait_for_a_slow_file(home, stuck, clock, answers):
    """Nor do the filed ones, which no registry lists, wait for an open tab that is slow."""
    for key in (FILED, FILED_TOO):
        write_chat(home, key, folder_id="f1")
    stuck.update({B, FILED_TOO})
    clock.until = 0.0
    state = next_start(home)
    task = asyncio.create_task(run_restore(state))
    await _go_on_beside(clock, task, *(2 * [history_patience.OTHERS_WAIT_S]))
    # Nobody asked for a chat.
    await _back(state, task, A, C, FILED)
    # Nobody is told that B is gone, and a write of the registry keeps it.
    assert owed_tabs.owes(state, B)
    if answers:
        clock.answer()
    else:
        clock.until = math.inf
    await await_until(task, what="the restore")
    missing = set() if answers else {B, FILED_TOO}
    assert set(state._slots) == {A, B, C, FILED, FILED_TOO} - missing
    assert set(state.unrestored_slot_notice["keys"]) == missing
    await asyncio.to_thread(state._persist_open_slots)
    assert set(registry_keys(home)) == {A, B, C, FILED, FILED_TOO}


@pytest.mark.asyncio
async def test_a_slow_tab_on_another_session_is_published_under_that_session_alone(
    home, stuck, clock, monkeypatch
):
    """The full sync of the open tabs comes before it. A cron tab runs on its job's session."""
    saved = _make_state(home / "sessions")
    tab = saved.get_or_create_slot("cron-1a2b3c4d", linked_session_key="cron:1a2b3c4d")
    tab.append("user", "tick")
    saved.flush_slot_now(tab)
    open_also(home, tab.key)
    monkeypatch.setattr(session_surface, "_dashboard_surfaced", frozenset())
    monkeypatch.setattr(session_surface, "_dashboard_tabs", frozenset())
    stuck.add("1a2b3c4d")
    clock.until = history_patience.OTHERS_WAIT_S
    state = next_start(home)
    refreshes: list[set[str]] = []
    monkeypatch.setattr(state, "push_listing_refresh", lambda: refreshes.append(set(state._slots)))
    task = asyncio.create_task(run_restore(state))
    # The full sync has an open page read Older Sessions again.
    await async_wait_until(lambda: task.done() or refreshes)
    assert not task.done(), task
    clock.answer()
    await await_until(task, what="the restore")
    assert session_surface.dashboard_tab_name("cron:1a2b3c4d") == tab.key
    others = {f"dashboard:{key}" for key in (A, B, C)}
    assert session_surface.dashboard_surfaced_keys() == {*others, "cron:1a2b3c4d"}
    assert refreshes == [{A, B, C}, {A, B, C, tab.key}]


@pytest.mark.asyncio
async def test_the_page_gets_the_chats_that_are_back_before_the_wait_for_a_slow_one(
    home, stuck, clock, monkeypatch
):
    """The paced list goes out only when a chat comes back, and none does for a minute."""
    # B is open and filed: the pass over the filed ones leaves it to the one that reads it.
    for key in (FILED, B):
        write_chat(home, key, folder_id="f1")
    stuck.add(B)
    clock.until = history_patience.OTHERS_WAIT_S
    state = next_start(home)
    sent: list[tuple[set[str], tuple[int, int] | None]] = []
    monkeypatch.setattr(
        state,
        "_do_slots_broadcast",
        lambda: sent.append((set(state._slots), state.restore_progress)),
    )
    task = asyncio.create_task(run_restore(state))
    # With no number to count up to: B is not the only chat that can still come.
    await async_wait_until(
        lambda: task.done() or ({A, C, FILED}, (0, 0)) in sent, describe=lambda: sent
    )
    assert not task.done(), task
    clock.answer()
    await await_until(task, what="the restore")
    late = sent[sent.index(({A, C, FILED}, (0, 0))) :]
    assert ({A, B, C, FILED}, (0, 0)) in late
    assert {count for _chats, count in late} <= {(0, 0), None}


@pytest.mark.asyncio
async def test_a_filed_chat_somebody_waits_for_is_not_called_closed_while_it_is_read(
    home, stuck, clock
):
    """It has its turn among the open tabs, so the pass over the filed ones leaves it out."""
    for key in (FILED, FILED_TOO):
        write_chat(home, key, folder_id="f1")
    stuck.add(FILED)
    clock.until = history_patience.OTHERS_WAIT_S
    state = next_start(home)
    boot_tabs.kick(state)
    # The limits stand still while a pass over the files runs, so it is over first.
    assert await boot_tabs.boot_tabs_of(state, FALLBACK_TIMEOUT_SECS) is not None
    asked = asyncio.create_task(owed_tabs.wait_for_tab(state, FILED, FALLBACK_TIMEOUT_SECS))
    await async_wait_until(lambda: owed_tabs.asked_for(state, FILED))
    task = asyncio.create_task(run_restore(state))
    await _back(state, task, A, B, C, FILED_TOO)
    assert not asked.done(), asked
    clock.answer()
    assert await await_until(asked, what="the filed chat") == owed_tabs.BUILT
    await await_until(task, what="the restore")


@pytest.mark.asyncio
async def test_a_tab_left_to_the_budget_is_an_older_session_beside_a_slow_file(
    home, stuck, clock, monkeypatch
):
    monkeypatch.setattr(chat_persistence, "RESTORE_SLOT_BUDGET", 2)
    stuck.add(B)
    clock.until = history_patience.OTHERS_WAIT_S
    state = next_start(home)
    task = asyncio.create_task(run_restore(state))
    await _back(state, task, A)
    await async_wait_until(lambda: task.done() or not owed_tabs.owes(state, C))
    assert await owed_tabs.wait_for_tab(state, C, 0) == owed_tabs.ABSENT
    assert not task.done(), task
    clock.answer()
    await await_until(task, what="the restore")
    assert set(state._slots) == {A, B}


@pytest.mark.asyncio
@pytest.mark.parametrize("slow", [B, FILED])
async def test_a_stop_beside_a_slow_file_keeps_its_chat(home, stuck, clock, monkeypatch, slow):
    write_chat(home, FILED, folder_id="f1")
    stuck.add(slow)
    clock.until = 0.0
    state = next_start(home)
    lists: list[set[str]] = []
    monkeypatch.setattr(state, "_do_slots_broadcast", lambda: lists.append(set(state._slots)))
    task = asyncio.create_task(run_restore(state))
    await _go_on_beside(clock, task, history_patience.OTHERS_WAIT_S)
    # The list that goes out before the wait for it.
    await async_wait_until(lambda: task.done() or {A, B, C, FILED} - {slow} in lists)
    assert not task.done(), task
    task.cancel()
    await finished(asyncio.wait({task}), "the stop")
    # Nothing builds it later, over what the stop has saved.
    assert not [left for left in asyncio.all_tasks() if left.get_name() == f"saved-chat: {slow}"]
    clock.answer()
    assert await owed_tabs.wait_for_tab(state, slow, 0) == owed_tabs.LOADING
    await asyncio.to_thread(state._persist_open_slots)
    assert sorted(registry_keys(home)) == [A, B, C, FILED]
    assert slow not in state._slots


@pytest.mark.asyncio
async def test_the_open_tab_pass_alone_carries_a_slow_chat_when_it_is_stopped(home, stuck, clock):
    stuck.add(B)
    clock.until = 0.0
    state = next_start(home)
    task = asyncio.create_task(chat_persistence.restore_open_slots_async(state))
    await _go_on_beside(clock, task, history_patience.OTHERS_WAIT_S)
    # The last turn is over, so B is the only chat it has not read.
    await async_wait_until(
        lambda: task.done() or (C in state._slots and state.restore_progress == (0, 0))
    )
    assert not task.done(), task
    task.cancel()
    await finished(asyncio.wait({task}), "the stop")
    assert state.unrestored_slot_keys == {B}


@pytest.mark.asyncio
async def test_the_pass_over_the_filed_chats_waits_for_its_slow_one_when_it_runs_alone(
    home, stuck, clock, monkeypatch
):
    for key in (FILED, FILED_TOO):
        write_chat(home, key, folder_id="f1")
    stuck.add(FILED)
    clock.until = 0.0
    state = next_start(home)
    lists: list[set[str]] = []
    monkeypatch.setattr(state, "_do_slots_broadcast", lambda: lists.append(set(state._slots)))
    task = asyncio.create_task(
        chat_persistence.restore_recent_sessions_async(state, 0, folders_only=True)
    )
    await _go_on_beside(clock, task, history_patience.OTHERS_WAIT_S)
    # The list that goes out before the wait for it.
    await async_wait_until(lambda: task.done() or lists == [{FILED_TOO}])
    assert not task.done(), task
    clock.until = math.inf
    assert await await_until(task, what="the pass") == 1
    assert state.unrestored_slot_notice["keys"] == [FILED]
    assert state.unrestored_slot_keys == {FILED} and not state.restoring_open_slots


@pytest.mark.asyncio
async def test_a_filed_chat_that_is_deleted_beside_a_slow_file_is_gone(
    home, stuck, clock, monkeypatch
):
    """Its delete was under way in both passes. The open-tab pass looks at it once more at the
    end, and the pass over the filed chats has not called it unread before."""
    write_chat(home, B, folder_id="f1")
    stuck.add(C)
    clock.until = 0.0
    state = next_start(home)
    log = state.conversation_log
    lists: list[set[str]] = []
    monkeypatch.setattr(state, "_do_slots_broadcast", lambda: lists.append(set(state._slots)))
    with log.delete_in_flight_window(f"dashboard:{B}"):
        task = asyncio.create_task(run_restore(state))
        await _go_on_beside(clock, task, history_patience.OTHERS_WAIT_S)
        # The first chat's list, and the one before the wait for C.
        await async_wait_until(lambda: task.done() or lists == [{A}, {A}])
        assert not task.done(), task
        assert await asyncio.to_thread(log.delete_session, f"dashboard:{B}")
    clock.answer()
    await await_until(task, what="the restore")
    assert set(state._slots) == {A, C}
    assert await owed_tabs.wait_for_tab(state, B, 0) == owed_tabs.ABSENT
    await asyncio.to_thread(state._persist_open_slots)
    assert sorted(registry_keys(home)) == [A, C]


@pytest.mark.asyncio
async def test_a_chat_closed_beside_a_slow_file_takes_no_other_from_the_registry(
    home, stuck, clock, monkeypatch
):
    """Both could not be read. The first is let go while the start still waits for the second."""
    real = chat_persistence._apply_restored_open_slot

    def _apply(state, key, **kwargs):
        if key == A:
            raise OSError("unreadable")
        return real(state, key, **kwargs)

    monkeypatch.setattr(chat_persistence, "_apply_restored_open_slot", _apply)
    stuck.add(B)
    clock.until = history_patience.OTHERS_WAIT_S
    state = next_start(home)
    task = asyncio.create_task(run_restore(state))
    await _back(state, task, C)
    assert A in state.unrestored_slot_keys
    owed_tabs.let_go(state, A)
    clock.until = math.inf
    await await_until(task, what="the restore")
    await asyncio.to_thread(state._persist_open_slots)
    assert sorted(registry_keys(home)) == [B, C]


@pytest.mark.asyncio
async def test_three_slow_files_at_once_hold_no_other_chat(tmp_path, clock):
    """Each keeps the thread that reads it, and the next chat finds one all the same."""
    clock.until = 0.0
    files = restore_files.RestoreFiles()
    read: list[str] = []

    async def _build(chat: str) -> None:
        (tmp_path / chat).write_text("a line\n", encoding="utf-8")
        hold = clock.hold if chat != FILED else lambda: None
        await files.read(_reads, str(tmp_path / chat), heard=True, hold=hold)
        read.append(chat)

    async def _all() -> None:
        for chat in (A, B, C, FILED):
            await files.in_turn(chat, _build(chat))

    task = asyncio.create_task(_all())
    try:
        await _go_on_beside(clock, task, *(3 * [history_patience.OTHERS_WAIT_S]))
        await finished(task, "the turns")
        assert (read, files.beside) == ([FILED], {A, B, C})
    finally:
        clock.answer()
        await files.stop()
        files.close()


@pytest.mark.asyncio
async def test_a_file_that_several_chats_need_holds_the_others_once(tmp_path, clock):
    """And costs the several their place together, as one file."""
    path = _transcript(tmp_path)
    clock.until = 0.0
    files = restore_files.RestoreFiles()
    ended: list[str] = []

    async def _build(chat: str) -> None:
        if chat != FILED:
            with pytest.raises(restore_files.NoAnswer):
                await files.read(_reads, path, heard=True, hold=clock.hold)
        ended.append(chat)

    async def _all() -> None:
        for chat in (A, B, C, FILED):
            await files.in_turn(chat, _build(chat))

    task = asyncio.create_task(_all())
    try:
        look = restore_files._LOOK_S
        await _go_on_beside(clock, task, history_patience.OTHERS_WAIT_S)
        for number in (2, 3):
            # A read that waits for the file by the first look needs no time of the clock.
            await async_wait_until(lambda: task.done() or clock.stuck >= number)
            if task.done():
                break
            clock.until = clock.now + look
        await finished(task, "the turns")
        assert ended == [FILED]
        assert clock.now <= history_patience.OTHERS_WAIT_S + 2 * look
        # The first chat gives the file up at its own limit, and the others at their next look.
        clock.until = history_patience.READ_LIMIT_S
        await finished(files.one_ends(), "the wait for the file")
        assert clock.now == history_patience.READ_LIMIT_S
        clock.until += look
        while files.beside:
            await finished(files.one_ends(), "the wait for the others")
        assert files.no_answers == 1
    finally:
        clock.answer()
        await files.stop()
        files.close()


@pytest.mark.asyncio
async def test_a_chat_that_comes_back_after_the_last_turn_is_not_counted(home, stuck, clock):
    """The page shows a number to count up to only while there is one."""
    stuck.add(B)
    clock.until = history_patience.OTHERS_WAIT_S
    state = next_start(home)
    counts: dict[str, tuple[int, int] | None] = {}

    async def _on_restored(key: str) -> None:
        counts[key] = state.restore_progress

    task = asyncio.create_task(
        chat_persistence.restore_open_slots_async(state, on_restored=_on_restored)
    )
    await async_wait_until(
        lambda: task.done() or (C in counts and state.restore_progress == (0, 0))
    )
    assert not task.done(), task
    clock.answer()
    await await_until(task, what="the restore")
    assert counts == {A: (1, 3), C: (3, 3), B: (0, 0)}


def test_a_stuck_file_does_not_hold_the_process_when_it_exits(tmp_path):
    script = textwrap.dedent("""
        import asyncio, threading
        from kiro_crew import history_patience
        from kiro_crew.dashboard import restore_files

        async def main():
            history_patience.ANSWER_LIMIT_S = 0.01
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
        cwd=tmp_path,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert (done.returncode, done.stdout.strip()) == (0, "given up"), done.stderr
