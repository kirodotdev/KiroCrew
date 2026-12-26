"""One transcript whose ``open`` never returns costs the start that chat, and nothing else.

The file is stuck where a real one is: in ``open``, on whatever thread asks. It can belong to
an open chat, to a chat closed long ago, or to one a healthy chat is read together with. In
each case every other chat comes back and what waits for the last chat goes on.
"""

from __future__ import annotations

import asyncio
import threading

import pytest
from restore_window_helpers import (
    FILED,
    A,
    B,
    C,
    SilentTranscripts,
    next_start,
    no_pause_between_tries,
    open_also,
    registry_keys,
    restore,
    saved_home,
    write_chat,
)

from kiro_crew.dashboard import boot_tabs, chat_persistence, owed_tabs, restore_files, tab_restore
from kiro_crew.dashboard.slot_persistence import restore_inputs
from kiro_crew.testing.wait import await_until

OLD = "chat-9-1700000009"


@pytest.fixture
def home(tmp_path, monkeypatch):
    found = saved_home(tmp_path, monkeypatch)
    for number, key in enumerate((A, B, C)):
        # The tab names its chain, as every chat's line does.
        write_chat(found, key, tab_id=f"tab-{number}")
    return found


@pytest.fixture
def silent(monkeypatch):
    found = SilentTranscripts(monkeypatch)
    yield found
    found.answer()


async def _start(home, **cfg):
    """The start as the gateway makes it, to the end of its restore."""
    state = next_start(home)
    boot_tabs.kick(state)
    task = tab_restore.start(state, lambda _on_screen: restore(state, **cfg))
    tab_restore.serving(state, lambda: None)
    await await_until(task, what="the restore")
    return state


def _the_last_run_saved_its_heads(home) -> None:
    log = next_start(home).conversation_log
    log.list_sessions_indexed()
    assert log._listing_index.save()


async def _everything_goes_on(state) -> None:
    ended = await await_until(
        asyncio.create_task(tab_restore.wait_until_over(state, asyncio.Event())), what="the barrier"
    )
    assert ended == tab_restore.DONE
    assert owed_tabs.over(state)


@pytest.mark.asyncio
@pytest.mark.parametrize("which", [A, B, C])
async def test_an_open_chat_whose_file_is_silent(home, silent, which):
    silent.add(which)
    state = await _start(home)
    assert set(state._slots) == {A, B, C} - {which}
    await _everything_goes_on(state)
    # Told, and tried again by the next start.
    assert state.unrestored_slot_notice["keys"] == [which]
    await asyncio.to_thread(state._persist_open_slots)
    assert set(registry_keys(home)) == {A, B, C}


@pytest.mark.asyncio
async def test_a_chat_closed_long_ago_whose_file_is_silent(home, silent):
    write_chat(home, OLD, closed=True, closed_at=1.0, tab_id="old")
    silent.add(OLD)
    state = await _start(home)
    assert set(state._slots) == {A, B, C}
    await _everything_goes_on(state)
    assert state.unrestored_slot_notice["keys"] == []


@pytest.mark.asyncio
async def test_a_silent_file_is_asked_once_and_not_once_per_pass(home, silent):
    write_chat(home, OLD, closed=True, closed_at=1.0, tab_id="old")
    silent.add(OLD)
    state = await _start(home, restore_sessions=True)
    await _everything_goes_on(state)
    # The tab index and the listing each go over every transcript.
    assert list(silent.opens.values()) == [1]


@pytest.mark.asyncio
async def test_healthy_chats_behind_one_silent_file_are_not_the_folder(home, silent, monkeypatch):
    """Each of three chats waits for a file it is read together with. That is one silent
    file: the start goes on, and names the file."""
    no_pause_between_tries(monkeypatch)
    write_chat(home, OLD, closed=True, closed_at=1.0, tab_id="shared")
    others = [f"chat-2{at}-170000002{at}" for at in range(4)]
    for key in others:
        write_chat(home, key, tab_id="shared")
    open_also(home, *others)
    # What it saved says that they are read together.
    await asyncio.to_thread(_the_last_run_saved_its_heads, home)
    silent.add(OLD)
    state = await _start(home)
    await _everything_goes_on(state)
    assert set(state._slots) == {A, B, C}
    assert state.unrestored_slot_notice["keys"] == sorted(others)


@pytest.mark.asyncio
async def test_the_tabs_past_the_budget_are_counted_without_a_silent_file(
    home, silent, monkeypatch
):
    monkeypatch.setattr(chat_persistence, "RESTORE_SLOT_BUDGET", 2)
    silent.add(B)
    state = await _start(home)
    # B takes no place in the budget, and C has the one it would have taken.
    assert set(state._slots) == {A, C}
    await _everything_goes_on(state)


#: What makes a chat open though no registry lists it.
_OPEN = pytest.mark.parametrize("mark", [{"folder_id": "f1"}, {"pinned": True}], ids=list)


@pytest.mark.asyncio
@_OPEN
async def test_a_filed_or_pinned_chat_whose_file_is_silent_is_told_and_kept(home, silent, mark):
    write_chat(home, FILED, tab_id="filed", **mark)
    # So the listing knows the chat without asking its file.
    await asyncio.to_thread(_the_last_run_saved_its_heads, home)
    silent.add(FILED)
    state = await _start(home)
    assert set(state._slots) == {A, B, C}
    await _everything_goes_on(state)
    assert state.unrestored_slot_notice["keys"] == [FILED]
    await asyncio.to_thread(state._persist_open_slots)
    assert FILED in registry_keys(home)


def _cannot_be_read(state, monkeypatch, name: str) -> None:
    log = state.conversation_log
    real = log.get_metadata_status
    monkeypatch.setattr(
        log, "get_metadata_status", lambda key: ({}, False) if name in key else real(key)
    )


@pytest.mark.asyncio
@_OPEN
async def test_a_filed_or_pinned_chat_that_cannot_be_read_is_not_closed(home, monkeypatch, mark):
    write_chat(home, FILED, **mark)
    state = next_start(home)
    _cannot_be_read(state, monkeypatch, FILED)
    await restore(state)
    assert FILED not in state._slots
    assert state.unrestored_slot_notice["keys"] == [FILED]
    assert await owed_tabs.wait_for_tab(state, FILED, 0) == owed_tabs.LOADING


@pytest.mark.asyncio
async def test_an_older_session_that_cannot_be_read_stays_an_older_session(home, monkeypatch):
    """Nobody had it open, so it is not missing and must not open at the next start."""
    write_chat(home, OLD)
    state = next_start(home)
    _cannot_be_read(state, monkeypatch, OLD)
    await restore(state)
    assert (state.unrestored_slot_notice or {}).get("keys", []) == []
    assert await owed_tabs.wait_for_tab(state, OLD, 0) == owed_tabs.ABSENT
    await asyncio.to_thread(state._persist_open_slots)
    assert OLD not in registry_keys(home)


@pytest.mark.asyncio
async def test_a_folder_that_cannot_be_listed_is_an_error(home, monkeypatch):
    """No session listed is not "every filed chat is closed"."""
    no_pause_between_tries(monkeypatch)
    state = next_start(home)
    monkeypatch.setattr(state.conversation_log, "list_sessions_indexed", lambda: [])
    monkeypatch.setattr(state.conversation_log, "listing_identities", lambda: None)
    with pytest.raises(restore_files.FolderNotAnswering):
        await restore(state)
    assert not owed_tabs.over(state)


@pytest.mark.asyncio
async def test_a_silent_registry_ends_the_start_and_does_not_hold_it(home, monkeypatch):
    no_pause_between_tries(monkeypatch)
    go, reading = threading.Event(), threading.Event()

    def _never() -> None:
        reading.set()
        go.wait()

    async def _wait(answer, _seconds) -> None:
        while not answer.done() and not reading.is_set():
            await asyncio.sleep(0)
        reading.clear()

    monkeypatch.setattr(boot_tabs, "_read_registry", _never)
    monkeypatch.setattr(restore_files, "_wait", _wait)
    try:
        state = next_start(home)
        with pytest.raises(OSError):
            await restore(state)
        assert await owed_tabs.wait_for_tab(state, A, 0) == owed_tabs.LOADING
    finally:
        go.set()


# ── What is no transcript ──


@pytest.mark.asyncio
async def test_a_pass_that_never_ends_does_not_hold_the_chats(home, monkeypatch, caplog):
    # flake-ok: a pass that never ends, so any limit is over before it
    monkeypatch.setattr(tab_restore, "PASS_LIMIT_S", 0)
    state = next_start(home)
    never = asyncio.Event()

    async def _passes() -> None:
        await tab_restore.run_pass(state, "a pass that hangs", never.wait())

    await restore(state, passes=_passes)
    assert set(state._slots) == {A, B, C}
    assert "a pass that hangs" in caplog.text
    never.set()


@pytest.mark.asyncio
async def test_a_pass_that_fails_is_the_starts_failure(home):
    state = next_start(home)

    async def _fails() -> None:
        raise LookupError("broken")

    with pytest.raises(LookupError):
        await tab_restore.run_pass(state, "a pass", _fails())


def test_a_session_log_that_never_answers_leaves_the_creator_unknown(home, monkeypatch, caplog):
    go = threading.Event()
    folds: list[dict] = []

    def _fold(meta) -> None:
        folds.append(meta)
        go.wait()

    monkeypatch.setattr(chat_persistence, "_seed_session_tree", _fold)
    # flake-ok: the fold never ends, so any limit is over before it
    monkeypatch.setattr(restore_inputs, "FOLD_LIMIT_S", 0)
    reads = restore_inputs.RestoreReads()
    try:
        reads.session_tree({"created_by": A})
        assert not reads.folding()
        assert "without their creator" in caplog.text
        # The next worker does not wait for it again.
        reads.session_tree({"created_by": A})
        assert len(folds) == 1
    finally:
        go.set()


def test_a_chat_with_no_creator_folds_nothing(monkeypatch):
    monkeypatch.setattr(chat_persistence, "_seed_session_tree", lambda _meta: pytest.fail("folded"))
    restore_inputs.RestoreReads().session_tree({})
