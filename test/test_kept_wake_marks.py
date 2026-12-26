"""Who wrote in a chat is kept across a restart, whoever its mode comes from.

A background job's wake takes its chat's Trust or YOLO unless someone other than the
owner and the chat's verified creator wrote there. A worker follows its creator's mode
and a chat a gateway-wide YOLO reaches holds none, so nothing in the chats record
(``chat_trust_restart``) keeps that for them: ``kept_wake_marks`` does, on disk only
while no gateway runs.
"""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path

import pytest
from test_chat_trust_restart_notice import KEY  # noqa: F401
from test_chat_trust_restart_notice import _boot as _boot_at
from test_chat_trust_restart_notice import _settle, _wake_follows, home  # noqa: F401

from kiro_crew import kept_grants
from kiro_crew.config.loader import config_dir
from kiro_crew.dashboard import chat_persistence, chat_trust_restart, crash_dump_store
from kiro_crew.dashboard.deny_override import mark_wake_foreign
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

#: One open chat with a transcript, and its own signing key.
pytestmark = pytest.mark.usefixtures("home")


@pytest.fixture
def kept_wake_marks():
    """Imported here, so a tree without the module fails these tests and no others."""
    from kiro_crew.dashboard import kept_wake_marks as module

    return module


@pytest.fixture(autouse=True)
def _no_deadline(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """A slow runner never makes the exit give up on its write; a test that wants that says so."""
    _floor_monkeypatch.setattr(crash_dump_store, "MARKER_STEP_BOUND_SECS", FALLBACK_TIMEOUT_SECS)


def _record() -> Path:
    return kept_grants.kept_dir() / kept_grants.WAKE_MARKS_RECORD


async def _boot():
    return await _boot_at(config_dir())


def _follows_its_creator(slot) -> None:
    slot._posture_inherited = slot._trust = True


def _seeded_by_its_profile(slot) -> None:
    slot._member_approval_seeded = slot._trust = True


def _holds_no_mode(slot) -> None:
    """A chat a gateway-wide YOLO reaches holds nothing of its own."""


async def _clean(mode=_follows_its_creator):
    """A booted chat only its owner and its verified creator wrote in."""
    state = await _boot()
    slot = state.get_slot(KEY)
    slot._wake_foreign_wrote = False
    mode(slot)
    return state


async def _stop(state, kept_wake_marks) -> None:
    """The saves every planned exit runs, the marks last."""
    await asyncio.to_thread(chat_persistence.save_all_slots_to_history, state)
    await kept_wake_marks.save_at_exit(state)


def _refuse_on_record(patch: pytest.MonkeyPatch, *steps: str) -> None:
    """The disk refuses to *empty* or *delete* the record, and takes every other step."""
    real_open, real_unlink = os.open, Path.unlink

    def _open(path, flags, *a, **k):
        if "empty" in steps and Path(path) == _record() and flags & os.O_TRUNC:
            raise OSError("refused")
        return real_open(path, flags, *a, **k)

    def _unlink(self, *a, **k):
        if "delete" in steps and self == _record():
            raise OSError("refused")
        return real_unlink(self, *a, **k)

    patch.setattr(os, "open", _open)
    patch.setattr(Path, "unlink", _unlink)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [_follows_its_creator, _seeded_by_its_profile, _holds_no_mode])
@pytest.mark.parametrize("marked", [False, True], ids=["clean", "someone-else-wrote"])
async def test_a_restart_keeps_who_wrote_and_gives_no_mode_back(
    kept_wake_marks, monkeypatch: pytest.MonkeyPatch, mode, marked: bool
) -> None:
    before = await _clean(mode)
    if marked:
        mark_wake_foreign(before.get_slot(KEY))
    await _stop(before, kept_wake_marks)

    after = await _boot()
    try:
        slot = after.get_slot(KEY)
        assert slot._trust is False and slot._mode_own_pick is False
        assert slot._wake_foreign_wrote is marked
        # Whoever hands the mode on again, the chat's job wakes take it.
        slot._trust = True
        assert _wake_follows(slot, monkeypatch) is (not marked)
    finally:
        await _settle(after)


@pytest.mark.asyncio
async def test_a_running_gateway_holds_the_marks_only_in_memory(kept_wake_marks) -> None:
    """So a foreign write has nothing on disk to end, and a crash after it asks."""
    before = await _clean()
    await _stop(before, kept_wake_marks)
    assert _record().exists()

    running = await _boot()
    assert running.get_slot(KEY)._wake_foreign_wrote is False
    await asyncio.to_thread(chat_trust_restart.record, running)
    assert not _record().exists()
    # The process dies here, with none of the exit's saves.
    after_crash = await _boot()
    assert after_crash.get_slot(KEY)._wake_foreign_wrote is True


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", ["empty", "delete"])
async def test_one_refused_step_never_brings_a_used_record_back(
    kept_wake_marks, monkeypatch: pytest.MonkeyPatch, refused: str
) -> None:
    """Someone writes in the chat, the gateway crashes, and the disk works again."""
    before = await _clean()
    await _stop(before, kept_wake_marks)
    with monkeypatch.context() as patch:
        _refuse_on_record(patch, refused)
        running = await _boot()
        mark_wake_foreign(running.get_slot(KEY))
    after_crash = await _boot()
    assert after_crash.get_slot(KEY)._wake_foreign_wrote is True


@pytest.mark.asyncio
async def test_a_record_the_disk_would_not_end_gives_nothing_back(
    kept_wake_marks, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = await _clean()
    await _stop(before, kept_wake_marks)
    _refuse_on_record(monkeypatch, "empty", "delete")
    after = await _boot()
    assert after.get_slot(KEY)._wake_foreign_wrote is True


@pytest.mark.asyncio
@pytest.mark.parametrize("cleared", [True, False], ids=["cleared", "first-delete-refused"])
async def test_a_stop_the_user_chose_ends_the_marks(
    kept_wake_marks, monkeypatch: pytest.MonkeyPatch, cleared: bool
) -> None:
    before = await _clean()
    await _stop(before, kept_wake_marks)
    assert kept_grants.mark_user_stop("ctrl_c")
    if not cleared:
        remove = kept_grants.remove_record
        monkeypatch.setattr(
            kept_grants,
            "remove_record",
            lambda name, **k: name != kept_grants.WAKE_MARKS_RECORD and remove(name, **k),
        )
    after = await _boot()
    assert after.get_slot(KEY)._wake_foreign_wrote is True
    assert not _record().exists()


@pytest.mark.asyncio
async def test_a_write_since_the_boot_read_keeps_the_chat_marked(
    kept_wake_marks, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = await _clean()
    await _stop(before, kept_wake_marks)
    give_back = kept_wake_marks.give_back

    def _someone_writes_first(state, clean, **which) -> None:
        mark_wake_foreign(state.get_slot(KEY))
        give_back(state, clean, **which)

    monkeypatch.setattr(kept_wake_marks, "give_back", _someone_writes_first)
    after = await _boot()
    assert after.get_slot(KEY)._wake_foreign_wrote is True


@pytest.mark.asyncio
async def test_a_chat_that_now_addresses_another_session_stays_marked(kept_wake_marks) -> None:
    state = await _boot()
    slot = state.get_slot(KEY)
    slot._wake_mark_restored = True
    kept_wake_marks.give_back(state, frozenset({(KEY, "dashboard:other")}))
    assert slot._wake_foreign_wrote is True


@pytest.mark.asyncio
async def test_a_chat_that_does_not_come_back_is_never_named_on_disk(kept_wake_marks) -> None:
    state = await _clean()
    state.get_slot(KEY).memory_mode = "incognito"
    await kept_wake_marks.save_at_exit(state)
    assert KEY not in _record().read_text(encoding="utf-8")


class _HeldWrite:
    """The exit's write, held on its thread until the test lets it go on."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started, self.go_on = threading.Event(), threading.Event()
        write = kept_grants.write_record

        def _held(*args) -> bool:
            self.started.set()
            assert self.go_on.wait(30)
            return write(*args)

        monkeypatch.setattr(kept_grants, "write_record", _held)

    async def under_way(self) -> None:
        await async_wait_until(self.started.is_set)


@pytest.mark.asyncio
async def test_the_loop_runs_while_the_exit_writes_and_a_write_then_still_counts(
    kept_wake_marks, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = await _clean()
    held = _HeldWrite(monkeypatch)
    saving = asyncio.create_task(kept_wake_marks.save_at_exit(state))
    try:
        await held.under_way()
        assert not saving.done()
        mark_wake_foreign(state.get_slot(KEY))
    finally:
        held.go_on.set()
    await asyncio.wait_for(saving, timeout=30)
    assert not _record().exists()


@pytest.mark.asyncio
async def test_a_write_the_exit_gave_up_on_is_still_taken_back(
    kept_wake_marks, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deadline passes with the write under way, and someone wrote in the chat by then."""
    state = await _clean()
    held = _HeldWrite(monkeypatch)
    steps: list[asyncio.Task] = []

    async def _deadline_passes(step, *args) -> None:
        steps.append(asyncio.create_task(asyncio.to_thread(step, *args)))
        await held.under_way()
        mark_wake_foreign(state.get_slot(KEY))

    monkeypatch.setattr(kept_wake_marks, "_off_loop_bounded", _deadline_passes)
    try:
        await asyncio.wait_for(kept_wake_marks.save_at_exit(state), timeout=30)
        assert len(steps) == 2 and not steps[0].done()
    finally:
        held.go_on.set()
    await asyncio.wait_for(asyncio.gather(*steps), timeout=30)
    assert not _record().exists()
