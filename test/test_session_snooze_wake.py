"""Session snooze: the wake on the flush tick, and the snooze pair on disk.

Each test drives a real ``DashboardState`` over a real ``ConversationLog`` and the
real save, with the clock replaced on ``snooze_values``: the wake is woken by
moving that clock, never by sleeping.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import (
    chat_folders,
    chat_persistence,
    session_snooze,
    snooze_siblings,
    snooze_values,
)
from kiro_crew.dashboard.chat_persistence import (
    _save_slot_to_history,
    restore_open_slots,
    restore_recent_sessions,
)
from kiro_crew.dashboard.chat_utils import (
    _history_key_for,
    slot_history_key,
    transcripts_share_file,
)
from kiro_crew.dashboard.dashboard_persistence import DashboardPersistenceCoordinator
from kiro_crew.dashboard.recent_candidates import recent_session_wanted
from kiro_crew.dashboard.slot_persistence import metadata_codec as codec
from kiro_crew.dashboard.state import MAX_LIVE_SLOTS
from kiro_crew.history import (
    ROWS_ONLY_DEFERRED_META_KEYS,
    SLOT_OWNED_META_KEYS,
    carry_unowned_metadata,
)
from kiro_crew.testing.wait import async_wait_until, await_until

NOW = 1_800_000_000.0
DUE = NOW + 3600
HOUR = 3600.0


class _Clock:
    """The one clock the route and the wake read; a test moves it by hand."""

    def __init__(self, at: float) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock(NOW)
    monkeypatch.setattr(snooze_values, "clock", fake)
    return fake


def _state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    return _make_state(tmp_path)


def _snooze_tab(state, name: str, until: float):
    """A tab with one message, snoozed until *until* in memory only."""
    slot = state.get_or_create_slot(name)
    slot.append("user", "hello", ts="2026-01-01T00:00:00+00:00")
    slot.drain()
    slot.snoozed_until = until
    return slot


def _stage_snooze(state, slot, until: float) -> None:
    # The save gives the tab its line; a save never writes the live copy of the pair.
    # Then the pair goes on the line alone, as the route writes it.
    assert _save_slot_to_history(state, slot, force=True)
    state.conversation_log.update_metadata(slot_history_key(slot), {"snoozed_until": until})


def _snoozed(state, name: str, *, until: float = DUE):
    """A saved tab with one message, snoozed until *until* on disk and in memory."""
    slot = _snooze_tab(state, name, until)
    _stage_snooze(state, slot, until)
    return slot


async def _snoozed_off_loop(state, name: str, *, until: float = DUE):
    """``_snoozed`` for a coroutine: the tab is built on the loop and saved off it.

    On the loop thread the save makes one rename attempt, so the save runs in a
    worker thread, where it keeps its retry (K20 in testing-conventions.md).
    """
    slot = _snooze_tab(state, name, until)
    await asyncio.to_thread(_stage_snooze, state, slot, until)
    return slot


def _line(state, slot) -> dict[str, Any]:
    return state.conversation_log.get_metadata(slot_history_key(slot))


class TestWake:
    @pytest.mark.asyncio
    async def test_a_due_slot_wakes_once_saved_then_published(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = await _snoozed_off_loop(state, "chat-1-100")
        order: list[str] = []
        real_push = state.push_slot_patch

        def _push(key: str, fields: tuple[str, ...]) -> None:
            line = _line(state, slot)
            # Persist before publish: the line is already cleared when the patch goes out.
            # The pair write stores the cleared key as JSON null, which reads as unset.
            assert line.get("snoozed_until") is None and line.get("snooze_woke_at") == DUE
            assert snooze_values.line_pair(line) == (None, DUE)
            order.append(f"patch:{key}:{','.join(fields)}")
            real_push(key, fields)

        monkeypatch.setattr(state, "push_slot_patch", _push)

        clock.at = DUE - 1
        assert await session_snooze.wake_due_sessions(state) == []
        assert slot.snoozed_until == DUE and order == []

        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        assert (slot.snoozed_until, slot.snooze_woke_at) == (None, DUE)
        assert order == ["patch:chat-1-100:snoozed_until,snooze_woke_at"]

        # Woken once: the next tick finds nothing due, saves nothing and publishes nothing.
        clock.at = DUE + 5
        assert await session_snooze.wake_due_sessions(state) == []
        assert order == ["patch:chat-1-100:snoozed_until,snooze_woke_at"]
        assert slot.snooze_woke_at == DUE and _line(state, slot)["snooze_woke_at"] == DUE

    @pytest.mark.asyncio
    async def test_wake_skips_a_closing_tab(self, tmp_path, monkeypatch, clock) -> None:
        """A close holds the fence while it waits for guarded writes; the wake starts none.

        The due time stays on the line and on the tab, so a close that is called off
        leaves the tab for the next tick to wake.
        """
        state = _state(tmp_path, monkeypatch)
        slot = await _snoozed_off_loop(state, "chat-1-100")
        log = state.conversation_log
        dispatched = MagicMock(wraps=log.update_metadata_if)
        monkeypatch.setattr(log, "update_metadata_if", dispatched)
        clock.at = DUE
        slot.begin_close()
        try:
            assert await session_snooze.wake_due_sessions(state) == []
        finally:
            slot.cancel_close()
        dispatched.assert_not_called()
        assert (slot.snoozed_until, slot.snooze_woke_at) == (DUE, None)
        line = await asyncio.to_thread(_line, state, slot)
        assert snooze_values.line_pair(line) == (DUE, None)

        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        assert (slot.snoozed_until, slot.snooze_woke_at) == (None, DUE)

    @pytest.mark.asyncio
    async def test_no_tick_publishes_while_the_save_fails_and_the_first_good_save_publishes_once(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = await _snoozed_off_loop(state, "chat-1-100")
        log = state.conversation_log
        real_write = log.update_metadata_if
        push = MagicMock(wraps=state.push_slot_patch)
        monkeypatch.setattr(state, "push_slot_patch", push)

        def _unreadable(*args: object, **kwargs: object) -> bool:
            return False  # the line could not be read, so the guard never ran

        def _uncommitted(key: str, fields: dict, guard: Any, **kwargs: object) -> bool:
            return guard(log.get_metadata(key))  # reported written, but the hook never ran

        clock.at = DUE
        for failing in (MagicMock(side_effect=OSError("disk full")), _unreadable, _uncommitted):
            monkeypatch.setattr(log, "update_metadata_if", failing)
            assert await session_snooze.wake_due_sessions(state) == []
            assert slot.snoozed_until == DUE
            assert _line(state, slot)["snoozed_until"] == DUE
            push.assert_not_called()
            clock.at += 5

        monkeypatch.setattr(log, "update_metadata_if", real_write)
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        assert await session_snooze.wake_due_sessions(state) == []
        assert slot.snooze_woke_at == DUE + 15
        push.assert_called_once()

    @pytest.mark.asyncio
    async def test_one_slots_failure_does_not_stop_the_others(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        broken = await _snoozed_off_loop(state, "chat-1-100")
        fine = await _snoozed_off_loop(state, "chat-2-200")
        log = state.conversation_log
        real_write = log.update_metadata_if
        broken_key = slot_history_key(broken)

        def _write(key: str, *args: Any, **kwargs: Any) -> bool:
            if key == broken_key:
                raise OSError("this transcript is unwritable")
            return real_write(key, *args, **kwargs)

        monkeypatch.setattr(log, "update_metadata_if", _write)
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-2-200"]
        assert broken.snoozed_until == DUE and fine.snoozed_until is None

    @pytest.mark.asyncio
    async def test_nothing_wakes_while_the_restore_runs_or_a_slot_is_under_construction(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = await _snoozed_off_loop(state, "chat-1-100")
        clock.at = DUE
        state.restoring_open_slots = True
        assert await session_snooze.wake_due_sessions(state) == []
        state.restoring_open_slots = False
        state._slots_under_construction.add(slot.key)
        assert await session_snooze.wake_due_sessions(state) == []
        assert slot.snoozed_until == DUE and slot.snooze_woke_at is None
        assert _line(state, slot)["snoozed_until"] == DUE
        state._slots_under_construction.discard(slot.key)
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]

    @pytest.mark.asyncio
    async def test_the_wake_runs_when_open_slots_json_cannot_be_read(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        # A directory where the file belongs: the read fails, so the set is unknowable.
        (tmp_path / "open_slots.json").mkdir()
        state = _make_state(tmp_path / "sessions")
        restore_open_slots(state)
        assert not state.open_slots_restored
        slot = await _snoozed_off_loop(state, "chat-1-100")
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        assert slot.snoozed_until is None


class TestFlushTick:
    @pytest.mark.asyncio
    async def test_the_tick_wakes_after_its_flush_and_a_failing_wake_never_stops_it(
        self, monkeypatch
    ) -> None:
        events: list[str] = []
        shutdown = asyncio.Event()

        async def _wake(owner: object) -> list[str]:
            events.append("wake")
            raise RuntimeError("wake broke")

        monkeypatch.setattr(session_snooze, "wake_due_sessions", _wake)
        owner = MagicMock()
        owner._FLUSH_INTERVAL = 0.001
        owner._slots = {}
        owner._flush_dirty_slots = lambda: events.append("flush")
        coordinator = DashboardPersistenceCoordinator(
            config_dir_provider=MagicMock(),
            atomic_write_provider=MagicMock(),
            logger_provider=MagicMock(),
            json_codec_provider=MagicMock(),
            wall_time_provider=lambda: NOW,
            shutdown_event_provider=lambda: shutdown,
        )
        task = asyncio.ensure_future(coordinator._flush_loop(owner))
        try:
            await async_wait_until(lambda: events.count("wake") >= 3, describe=lambda: events)
        finally:
            shutdown.set()
            await await_until(task, what="the flush loop to stop after shutdown")
        # Every tick flushed first and woke after, and the raising wake ended no tick.
        assert events[:6] == ["flush", "wake"] * 3
        assert task.done() and task.exception() is None


class TestSharedTranscript:
    """Two live tabs on one transcript: the one that did not snooze keeps its hands off."""

    @staticmethod
    def _pair(state):
        """A sibling tab minted before the snooze, then the snoozed tab on the same transcript."""
        sibling = state.get_or_create_slot("workflow-run1")
        sibling.linked_session_key = "dashboard:chat-1-100"
        snoozed = _snoozed(state, "chat-1-100")
        assert slot_history_key(sibling) == slot_history_key(snoozed)
        assert sibling.snoozed_until is None
        return snoozed, sibling

    @staticmethod
    async def _pair_off_loop(state):
        """``_pair`` for a coroutine, with the snoozed tab saved off the loop."""
        sibling = state.get_or_create_slot("workflow-run1")
        sibling.linked_session_key = "dashboard:chat-1-100"
        snoozed = await _snoozed_off_loop(state, "chat-1-100")
        assert slot_history_key(sibling) == slot_history_key(snoozed)
        assert sibling.snoozed_until is None
        return snoozed, sibling

    @pytest.mark.parametrize("window", ["rows", "empty"])
    def test_a_sibling_save_keeps_the_stored_snooze(self, tmp_path, monkeypatch, window) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = self._pair(state)
        sibling.pinned = True
        if window == "rows":
            sibling.append("user", "from the sibling", ts="2026-01-01T00:02:00+00:00")
            sibling.drain()
        assert _save_slot_to_history(state, sibling, force=True)
        assert _line(state, snoozed)["snoozed_until"] == DUE
        assert _line(state, snoozed).get("pinned") is True

    def test_an_unsnooze_stays_cleared_through_a_sibling_save(self, tmp_path, monkeypatch) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = self._pair(state)
        # The unsnooze, written as the route writes it: the pair alone, as nulls.
        state.conversation_log.update_metadata(
            slot_history_key(snoozed), {"snoozed_until": None, "snooze_woke_at": None}
        )
        sibling.pinned = True
        assert _save_slot_to_history(state, sibling, force=True)
        # The message-less sibling saves by merge, which writes a cleared key as null.
        assert _line(state, snoozed).get("snoozed_until") is None

    @pytest.mark.asyncio
    async def test_a_wake_stays_recorded_through_a_sibling_save(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = await self._pair_off_loop(state)
        clock.at = DUE
        # Both tabs are unstamped and in slot order, so the sibling reads the line first
        # and wakes the pair. Either tab ends the snooze for both.
        woken = await session_snooze.wake_due_sessions(state)
        assert len(woken) == 1 and woken[0] in {"chat-1-100", "workflow-run1"}
        assert snoozed.snoozed_until is None and sibling.snoozed_until is None
        sibling.pinned = True
        assert await asyncio.to_thread(_save_slot_to_history, state, sibling, force=True)
        line = _line(state, snoozed)
        assert line.get("snoozed_until") is None and line["snooze_woke_at"] == DUE

    def test_the_snooze_survives_a_sibling_save_and_a_restart(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        state = _make_state(tmp_path / "sessions")
        snoozed, sibling = self._pair(state)
        sibling.pinned = True
        assert _save_slot_to_history(state, sibling, force=True)
        (tmp_path / "open_slots.json").write_text(
            json.dumps({"keys": ["chat-1-100"], "ts": 0.0}), encoding="utf-8"
        )
        reloaded = _make_state(tmp_path / "sessions")
        assert restore_open_slots(reloaded) == 1
        assert reloaded._slots["chat-1-100"].snoozed_until == DUE


async def _snooze_through_the_route(
    state, name: str, until: float | None, *, status: int = 200
) -> dict[str, Any]:
    """PATCH the snooze route as the dashboard user; assert *status*, return the reply body."""

    @web.middleware
    async def _as_the_dashboard_user(request: web.Request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        request["internal_auth"] = False
        request["is_dashboard_user"] = True
        return await handler(request)

    app = web.Application(middlewares=[_as_the_dashboard_user])
    app["state"] = state
    app.router.add_patch("/api/chat/slots/{slot}/snooze", chat_folders.api_chat_slot_snooze)
    fences = [
        patch("kiro_crew.dashboard.chat_folders.member_slot_write_refused", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.deny_app_slot_access", return_value=None),
        patch("kiro_crew.dashboard.chat_folders.app_owns_transcript", return_value=True),
        patch("kiro_crew.dashboard.chat_folders._effective_request_app", return_value=""),
        patch("kiro_crew.dashboard.chat_folders.refuse_unattributable_caller", return_value=None),
    ]
    for fence in fences:
        fence.start()
    try:
        async with TestClient(TestServer(app)) as client:
            resp = await client.patch(f"/api/chat/slots/{name}/snooze", json={"until": until})
            assert resp.status == status
            return await resp.json()
    finally:
        for fence in reversed(fences):
            fence.stop()


class TestSnoozeChangedOnAnotherTab:
    """Two live tabs on one transcript, both holding ``DUE``; one tab changes the snooze."""

    LATER = DUE + HOUR

    @staticmethod
    async def _tabs(state):
        """The snoozed tab and a sibling seeded with the same due time."""
        sibling = state.get_or_create_slot("workflow-run1")
        sibling.linked_session_key = "dashboard:chat-1-100"
        snoozed = await _snoozed_off_loop(state, "chat-1-100")
        sibling.snoozed_until = DUE
        assert slot_history_key(sibling) == slot_history_key(snoozed)
        return snoozed, sibling

    @pytest.mark.asyncio
    async def test_a_snooze_reaches_a_tab_on_the_same_file_under_another_spelling(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        session_key = "slack:1785370133.085469"
        await asyncio.to_thread(_put_line, state.conversation_log, session_key, {"title": "t"})
        channel = state.get_or_create_slot("slack_1785370133.085469")
        channel.channel_origin = True
        assert not channel.linked_session_key
        workflow = state.get_or_create_slot("workflow-run1")
        workflow.linked_session_key = session_key
        channel_key = slot_history_key(channel)
        workflow_key = slot_history_key(workflow)
        assert channel_key != workflow_key
        assert transcripts_share_file(channel_key, workflow_key)

        assert await session_snooze.wake_due_sessions(state) == []
        assert channel._snooze_key == channel_key
        assert workflow._snooze_key == workflow_key
        patches: list[tuple[str, tuple[str, ...]]] = []
        monkeypatch.setattr(state, "push_slot_patch", lambda k, f: patches.append((k, tuple(f))))

        reply = await _snooze_through_the_route(state, channel.key, DUE)
        assert reply["snoozed_until"] == DUE
        assert workflow.snoozed_until == DUE
        assert workflow._snooze_key is None
        assert (workflow.key, ("snoozed_until", "snooze_woke_at")) in patches

        assert await session_snooze.wake_due_sessions(state) == []
        assert workflow._snooze_key == workflow_key

    @pytest.mark.asyncio
    async def test_a_snooze_skips_a_tab_whose_spelling_resolves_to_another_file(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        stamp = "1785370133.085469"
        canonical_key = f"slack:{stamp}"
        await asyncio.to_thread(_put_line, log, canonical_key, {"title": "canonical"})
        await asyncio.to_thread(
            _put_line,
            log,
            stamp,
            {"title": "legacy", "snoozed_until": DUE + HOUR, "snooze_woke_at": WOKE},
        )
        changed = state.get_or_create_slot("workflow-a")
        changed.linked_session_key = canonical_key
        other = state.get_or_create_slot("workflow-b")
        other.linked_session_key = stamp
        other.snoozed_until = DUE + HOUR
        other.snooze_woke_at = WOKE
        other._snooze_key = stamp
        assert transcripts_share_file(slot_history_key(changed), slot_history_key(other))
        assert log._path(canonical_key) != log._path(stamp)
        patches: list[tuple[str, tuple[str, ...]]] = []
        monkeypatch.setattr(state, "push_slot_patch", lambda k, f: patches.append((k, tuple(f))))

        reply = await _snooze_through_the_route(state, changed.key, DUE)

        assert reply["snoozed_until"] == DUE
        assert (other.snoozed_until, other.snooze_woke_at) == (DUE + HOUR, WOKE)
        assert not any(key == other.key for key, _fields in patches)
        other_line = await asyncio.to_thread(log.get_metadata, stamp)
        assert snooze_values.line_pair(other_line) == (DUE + HOUR, WOKE)

    @pytest.mark.asyncio
    async def test_extending_one_tab_moves_the_other_live_tab(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = await self._tabs(state)
        patches: list[tuple[str, tuple[str, ...]]] = []
        monkeypatch.setattr(state, "push_slot_patch", lambda k, f: patches.append((k, tuple(f))))
        reply = await _snooze_through_the_route(state, "chat-1-100", self.LATER)
        assert reply["snoozed_until"] == self.LATER
        assert sibling.snoozed_until == self.LATER
        assert _line(state, snoozed)["snoozed_until"] == self.LATER
        assert ("workflow-run1", ("snoozed_until", "snooze_woke_at")) in patches
        assert snoozed.snooze_woke_at is None and sibling.snooze_woke_at is None

    @pytest.mark.asyncio
    async def test_a_stale_tab_does_not_wake_over_an_extension(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = await self._tabs(state)
        await _snooze_through_the_route(state, "chat-1-100", self.LATER)
        sibling.snoozed_until = DUE  # a tab that missed the sync
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        assert not _line(state, snoozed).get("snooze_woke_at")
        assert _line(state, snoozed)["snoozed_until"] == self.LATER
        assert sibling.snoozed_until == self.LATER

    @pytest.mark.asyncio
    async def test_a_stale_tab_does_not_wake_after_an_unsnooze(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = await self._tabs(state)
        await _snooze_through_the_route(state, "chat-1-100", None)
        assert sibling.snoozed_until is None
        sibling.snoozed_until = DUE  # a tab that missed the sync
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        assert _line(state, snoozed).get("snoozed_until") is None
        assert not _line(state, snoozed).get("snooze_woke_at")
        assert sibling.snoozed_until is None

    @pytest.mark.asyncio
    async def test_the_extended_pair_wakes_once_and_both_tabs_end_together(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = await self._tabs(state)
        await _snooze_through_the_route(state, "chat-1-100", self.LATER)
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        clock.at = self.LATER
        assert len(await session_snooze.wake_due_sessions(state)) == 1
        assert await session_snooze.wake_due_sessions(state) == []
        assert snoozed.snoozed_until is None and sibling.snoozed_until is None
        assert snoozed.snooze_woke_at == sibling.snooze_woke_at == self.LATER

    @pytest.mark.asyncio
    async def test_an_extension_survives_a_stale_tab_and_a_restart(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        state = _make_state(tmp_path / "sessions")
        snoozed, sibling = await self._tabs(state)
        await _snooze_through_the_route(state, "chat-1-100", self.LATER)
        sibling.snoozed_until = DUE
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        (tmp_path / "open_slots.json").write_text(
            json.dumps({"keys": ["chat-1-100"], "ts": 0.0}), encoding="utf-8"
        )
        booted = _make_state(tmp_path / "sessions")
        assert restore_open_slots(booted) == 1
        assert booted._slots["chat-1-100"].snoozed_until == self.LATER

    @staticmethod
    def _result_tab(state: Any, window: str) -> Any:
        """An unpinned result tab on ``chat-1-100``'s transcript, with rows or none.

        With rows, a full save of this tab rebuilds the line; with none, a forced
        save of it is the empty-window merge.
        """
        tab = state.get_or_create_slot("workflow-run1")
        tab.linked_session_key = _history_key_for("chat-1-100")
        if window == "rows":
            tab.append("user", "from the result tab", ts="2026-01-01T00:02:00+00:00")
            tab.drain()
        assert not tab.pinned
        return tab

    @pytest.mark.asyncio
    @pytest.mark.parametrize("window", ["rows", "empty"])
    async def test_a_snooze_keeps_a_pin_another_tab_saved(
        self, tmp_path, monkeypatch, clock, window: str
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        history_key = _history_key_for("chat-1-100")
        await asyncio.to_thread(_put_line, log, history_key, {"title": "t"})
        origin = state.get_or_create_slot("chat-1-100")
        result = self._result_tab(state, window)
        assert slot_history_key(result) == slot_history_key(origin) == history_key
        origin.pinned = True
        assert await asyncio.to_thread(_save_slot_to_history, state, origin, force=True)
        assert (await asyncio.to_thread(log.get_metadata, history_key))["pinned"] is True

        reply = await _snooze_through_the_route(state, result.key, DUE)

        assert reply["snoozed_until"] == DUE
        meta = await asyncio.to_thread(log.get_metadata, history_key)
        assert meta.get("pinned") is True, meta
        assert meta["snoozed_until"] == DUE

    @pytest.mark.asyncio
    @pytest.mark.parametrize("window", ["rows", "empty"])
    async def test_a_wake_keeps_a_pin_another_tab_saved(
        self, tmp_path, monkeypatch, clock, window: str
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        history_key = _history_key_for("chat-1-100")
        await asyncio.to_thread(_put_line, log, history_key, {"pinned": True, "snoozed_until": DUE})
        # The unpinned result tab comes first in slot order, so it wakes the pair.
        result = self._result_tab(state, window)
        origin = state.get_or_create_slot("chat-1-100")
        origin.pinned = True
        assert list(state._slots) == ["workflow-run1", "chat-1-100"]
        assert await session_snooze.wake_due_sessions(state) == []
        assert result._snooze_key == origin._snooze_key == history_key

        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["workflow-run1"]

        meta = await asyncio.to_thread(log.get_metadata, history_key)
        assert meta.get("pinned") is True, meta
        assert meta.get("snoozed_until") is None and meta["snooze_woke_at"] == DUE
        assert (origin.snoozed_until, origin.snooze_woke_at) == (None, DUE)


class TestPairWrite:
    """``snooze_siblings.write_snooze_pair`` changes the pair's two keys and nothing else."""

    @pytest.mark.asyncio
    async def test_the_pair_write_is_synced_before_it_commits(self, tmp_path, monkeypatch) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        history_key = _history_key_for("chat-1-100")
        await asyncio.to_thread(_put_line, log, history_key, {"title": "t"})
        tab = state.get_or_create_slot("chat-1-100")
        projection = log._metadata_projection
        real_write = projection._update_metadata_locked
        events: list[tuple[str, bool | None]] = []

        def _record_write(key: str, fields: dict, **kwargs: Any) -> bool:
            events.append(("write", kwargs.get("durable")))
            return real_write(key, fields, **kwargs)

        spied = MagicMock(side_effect=_record_write)
        monkeypatch.setattr(projection, "_update_metadata_locked", spied)

        reason = await snooze_siblings.write_snooze_pair(
            state,
            tab,
            history_key,
            (DUE, None),
            apply=lambda: events.append(("commit", True)),
        )

        assert reason is None
        assert events == [("write", True), ("commit", True)]
        spied.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_directory_sync_eio_fails_the_pair_write_and_unstamps_the_tabs(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        session_key = "slack:1785370133.085469"
        await asyncio.to_thread(_put_line, log, session_key, {"title": "t"})
        tab = state.get_or_create_slot("slack_1785370133.085469")
        tab.channel_origin = True
        sibling = state.get_or_create_slot("workflow-run1")
        sibling.linked_session_key = session_key
        assert await session_snooze.wake_due_sessions(state) == []
        assert tab._snooze_key == slot_history_key(tab)
        assert sibling._snooze_key == slot_history_key(sibling)
        patches: list[tuple[str, tuple[str, ...]]] = []
        monkeypatch.setattr(state, "push_slot_patch", lambda k, f: patches.append((k, tuple(f))))

        def _sync(_path, *, best_effort: bool = False) -> None:
            if not best_effort:
                raise OSError(errno.EIO, "directory sync failed")

        monkeypatch.setattr("kiro_crew.history_projection.fsync_dir", _sync)
        reply = await _snooze_through_the_route(state, tab.key, DUE, status=503)

        assert reply["code"] == "snooze_save_failed"
        assert snooze_values.line_pair(await asyncio.to_thread(log.get_metadata, session_key)) == (
            DUE,
            None,
        )
        assert (tab.snoozed_until, tab.snooze_woke_at, tab._snooze_key) == (None, None, None)
        assert (sibling.snoozed_until, sibling.snooze_woke_at, sibling._snooze_key) == (
            None,
            None,
            None,
        )
        assert patches == []

        assert await session_snooze.wake_due_sessions(state) == []
        assert (tab.snoozed_until, tab.snooze_woke_at) == (DUE, None)
        assert (sibling.snoozed_until, sibling.snooze_woke_at) == (DUE, None)

    @pytest.mark.asyncio
    async def test_a_pair_write_keeps_every_other_key(self, tmp_path, monkeypatch) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        history_key = _history_key_for("chat-1-100")
        kept = {"pinned": True, "muted": True, "folder_id": "folder-1", "title": "kept"}
        await asyncio.to_thread(_put_line, log, history_key, kept)
        tab = state.get_or_create_slot("chat-1-100")
        applied: list[bool] = []

        reason = await snooze_siblings.write_snooze_pair(
            state, tab, history_key, (DUE, None), apply=lambda: applied.append(True)
        )

        assert reason is None and applied == [True]
        meta = await asyncio.to_thread(log.get_metadata, history_key)
        assert {k: meta.get(k) for k in kept} == kept
        assert meta["snoozed_until"] == DUE and meta.get("snooze_woke_at") is None

    @pytest.mark.asyncio
    async def test_a_pair_write_on_a_transcript_with_no_line_creates_no_file(
        self, tmp_path, monkeypatch
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        tab = state.get_or_create_slot("chat-1-100")
        history_key = slot_history_key(tab)
        path = state.conversation_log._path(history_key)
        assert not path.exists()
        applied: list[bool] = []

        reason = await snooze_siblings.write_snooze_pair(
            state, tab, history_key, (DUE, None), apply=lambda: applied.append(True)
        )

        assert reason == "no line" and applied == []
        assert not path.exists()

    @pytest.mark.asyncio
    async def test_an_unreadable_line_raises(self, tmp_path, monkeypatch, clock) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        history_key = _history_key_for("chat-1-100")
        await asyncio.to_thread(_put_line, log, history_key, {"title": "t"})
        tab = state.get_or_create_slot("chat-1-100")
        applied: list[bool] = []
        with pytest.MonkeyPatch.context() as unreadable:
            # A transient read failure: ``update_metadata_if`` runs no guard.
            unreadable.setattr(log, "_read_metadata_status", lambda _key: ({}, False))
            with pytest.raises(OSError):
                await snooze_siblings.write_snooze_pair(
                    state, tab, history_key, (DUE, None), apply=lambda: applied.append(True)
                )
        assert applied == []

        # The route answers 503, changes nothing and leaves the slot clean.
        tab._dirty = False
        push = MagicMock(wraps=state.push_slot_patch)
        monkeypatch.setattr(state, "push_slot_patch", push)
        monkeypatch.setattr(log, "update_metadata_if", lambda *_args, **_kwargs: False)
        reply = await _snooze_through_the_route(state, tab.key, DUE, status=503)
        assert reply["code"] == "snooze_save_failed"
        assert tab.snoozed_until is None and not tab._dirty
        push.assert_not_called()
        meta = await asyncio.to_thread(log.get_metadata, history_key)
        assert "snoozed_until" not in meta


class TestWakeCompareAndSet:
    @pytest.mark.asyncio
    async def test_a_snooze_refuses_a_line_a_peer_woke_after_its_read(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = await _snoozed_off_loop(state, "chat-1-100")
        log = state.conversation_log
        history_key = slot_history_key(slot)
        real_hydrate = chat_folders.hydrate_snooze

        async def _peer_wakes_after_read(*args: Any, **kwargs: Any) -> bool | None:
            result = await real_hydrate(*args, **kwargs)
            await asyncio.to_thread(
                log.update_metadata,
                history_key,
                {"snoozed_until": None, "snooze_woke_at": DUE},
            )
            return result

        push = MagicMock(wraps=state.push_slot_patch)
        monkeypatch.setattr(chat_folders, "hydrate_snooze", _peer_wakes_after_read)
        monkeypatch.setattr(state, "push_slot_patch", push)

        reply = await _snooze_through_the_route(state, slot.key, DUE + HOUR, status=409)

        assert reply["code"] == "session_gone"
        line = await asyncio.to_thread(log.get_metadata, history_key)
        assert snooze_values.line_pair(line) == (None, DUE)
        push.assert_not_called()

    @staticmethod
    async def _slot(state: Any, window: str) -> Any:
        if window == "rows":
            return await _snoozed_off_loop(state, "chat-1-100")
        history_key = _history_key_for("chat-1-100")
        await asyncio.to_thread(
            _put_line, state.conversation_log, history_key, {"snoozed_until": DUE}
        )
        slot = state.get_or_create_slot("workflow-run1")
        slot.linked_session_key = history_key
        return slot

    @pytest.mark.asyncio
    @pytest.mark.parametrize("window", ["rows", "empty"])
    async def test_a_wake_leaves_an_extension_committed_after_its_read(
        self, tmp_path, monkeypatch, clock, window: str
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = await self._slot(state, window)
        log = state.conversation_log
        real_hydrate = session_snooze.hydrate_snooze
        extended = False

        async def _extend_after_read(*args: Any, **kwargs: Any) -> bool | None:
            nonlocal extended
            result = await real_hydrate(*args, **kwargs)
            if not extended:
                extended = True
                await asyncio.to_thread(
                    log.update_metadata,
                    args[2],
                    {"snoozed_until": DUE + HOUR},
                )
            return result

        published: list[tuple[float | None, float | None]] = []
        monkeypatch.setattr(session_snooze, "hydrate_snooze", _extend_after_read)
        monkeypatch.setattr(
            state,
            "push_slot_patch",
            lambda _key, _fields: published.append((slot.snoozed_until, slot.snooze_woke_at)),
        )

        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        line = await asyncio.to_thread(log.get_metadata, slot_history_key(slot))
        assert line["snoozed_until"] == DUE + HOUR
        assert not any(until is None for until, _woke_at in published)

        assert await session_snooze.wake_due_sessions(state) == []
        assert slot.snoozed_until == DUE + HOUR
        clock.at = DUE + HOUR
        assert await session_snooze.wake_due_sessions(state) == [slot.key]

    @pytest.mark.parametrize("window", ["rows", "empty"])
    @pytest.mark.asyncio
    async def test_a_write_whose_expected_pair_is_not_on_the_line_writes_nothing(
        self, tmp_path, monkeypatch, window: str
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = await self._slot(state, window)
        applied: list[bool] = []
        reason = await snooze_siblings.write_snooze_pair(
            state,
            slot,
            slot_history_key(slot),
            (None, NOW),
            expected=(DUE + 1, None),
            apply=lambda: applied.append(True),
        )
        assert reason == "moved" and applied == []
        line = await asyncio.to_thread(state.conversation_log.get_metadata, slot_history_key(slot))
        assert line["snoozed_until"] == DUE
        assert "snooze_woke_at" not in line


class TestPersistence:
    def test_the_pair_is_slot_owned_so_a_cleared_snooze_is_not_carried_back(
        self, tmp_path, monkeypatch
    ) -> None:
        assert {"snoozed_until", "snooze_woke_at"} <= SLOT_OWNED_META_KEYS
        assert {"snoozed_until", "snooze_woke_at"} <= ROWS_ONLY_DEFERRED_META_KEYS
        state = _state(tmp_path, monkeypatch)
        slot = _snoozed(state, "chat-1-100")
        on_disk = _line(state, slot)
        assert on_disk["snoozed_until"] == DUE
        # The rebuild of a cleared slot carries every unowned key, but not the snooze.
        slot.snoozed_until = None
        rebuilt = codec.encode(slot, folds=codec.SaveFolds(memory_mode="persistent"))
        assert "snoozed_until" not in rebuilt
        carried = carry_unowned_metadata(dict(rebuilt), on_disk, SLOT_OWNED_META_KEYS)
        assert "snoozed_until" not in carried
        # A save carries the pair on the line, whatever the slot's copy holds.
        slot.append("user", "again", ts="2026-01-01T00:01:00+00:00")
        slot.drain()
        assert _save_slot_to_history(state, slot)
        assert _line(state, slot)["snoozed_until"] == DUE
        # Once the pair write clears it (the unsnooze and the wake do), the next
        # full save drops the key from the line on disk.
        state.conversation_log.update_metadata(slot_history_key(slot), {"snoozed_until": None})
        slot.append("user", "once more", ts="2026-01-01T00:02:00+00:00")
        slot.drain()
        assert _save_slot_to_history(state, slot)
        assert "snoozed_until" not in _line(state, slot)

    @pytest.mark.asyncio
    async def test_a_woken_slot_saved_and_reloaded_stays_awake_and_never_wakes_again(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        state = _make_state(tmp_path / "sessions")
        slot = await _snoozed_off_loop(state, "chat-1-100")
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        (tmp_path / "open_slots.json").write_text(
            json.dumps({"keys": ["chat-1-100"], "ts": 0.0}), encoding="utf-8"
        )
        reloaded = _make_state(tmp_path / "sessions")
        assert restore_open_slots(reloaded) == 1
        again = reloaded._slots["chat-1-100"]
        assert (again.snoozed_until, again.snooze_woke_at) == (None, DUE)
        assert slot.snooze_woke_at == DUE
        # The reloaded tab never wakes a second time: its wake time stays the first one.
        clock.at = DUE + HOUR
        assert await session_snooze.wake_due_sessions(reloaded) == []
        assert again.snooze_woke_at == DUE and _line(reloaded, again)["snooze_woke_at"] == DUE

    @pytest.mark.asyncio
    async def test_a_snooze_survives_a_restart_and_a_due_time_passed_while_down_wakes_once(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        seed = _make_state(tmp_path / "sessions")
        await _snoozed_off_loop(seed, "chat-1-100")
        (tmp_path / "open_slots.json").write_text(
            json.dumps({"keys": ["chat-1-100"], "ts": 0.0}), encoding="utf-8"
        )
        booted = _make_state(tmp_path / "sessions")
        assert restore_open_slots(booted) == 1
        assert booted._slots["chat-1-100"].snoozed_until == DUE
        # The gateway was down past the due time; the first tick after boot wakes it.
        clock.at = DUE + 6 * HOUR
        assert await session_snooze.wake_due_sessions(booted) == ["chat-1-100"]
        assert await session_snooze.wake_due_sessions(booted) == []
        woken = booted._slots["chat-1-100"]
        assert woken.snooze_woke_at == DUE + 6 * HOUR
        assert _line(booted, woken)["snooze_woke_at"] == DUE + 6 * HOUR


# ── Restores keep a snoozed tab as they keep a pinned one ──


def _seed_tabs(tmp_path, monkeypatch, keys: list[str], snoozed: str) -> Any:
    """Tabs newest first by mtime, all listed open; *snoozed* carries a due time."""
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return _write_tabs(_make_state(tmp_path / "sessions").conversation_log, keys, snoozed)


def _write_tabs(log: Any, keys: list[str], snoozed: str) -> Any:
    """The disk half of :func:`_seed_tabs`; an async test runs it off the loop."""
    for key in keys:
        log.append(_history_key_for(key), "user", "hello")
    log.update_metadata(_history_key_for(snoozed), {"snoozed_until": DUE})
    for i, key in enumerate(keys):
        mtime = 1_700_000_000 - i
        os.utime(log._path(_history_key_for(key)), (mtime, mtime))
    return log


async def _seed_tabs_off_loop(tmp_path, monkeypatch, keys: list[str], snoozed: str) -> Any:
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    log = _make_state(tmp_path / "sessions").conversation_log
    return await asyncio.to_thread(_write_tabs, log, keys, snoozed)


class TestRestoreKeeps:
    def test_a_woken_tab_ranks_and_counts_as_recent_from_its_wake_time(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        a = "chat-1-a"
        b = "chat-2-b"
        for key in (a, b):
            log.append(_history_key_for(key), "user", "hello")
        log.update_metadata(_history_key_for(a), {"snooze_woke_at": NOW - 60})
        os.utime(log._path(_history_key_for(a)), (NOW - 7200, NOW - 7200))
        os.utime(log._path(_history_key_for(b)), (NOW - 600, NOW - 600))
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_persistence._read_open_slot_focus", lambda: ("", [])
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_persistence._loop_slot_keys", lambda: set())

        ordered, _looped = chat_persistence._open_slot_restore_plan(log, [a, b], budget_room=1)
        meta = log.get_metadata(_history_key_for(a))
        assert ordered[0] == a
        assert recent_session_wanted(
            meta,
            {"modified": NOW - 7200},
            folders_only=False,
            cutoff=NOW - 1800,
        )

        log.update_metadata(_history_key_for(a), {"snooze_woke_at": NOW + 3600})
        ordered, _looped = chat_persistence._open_slot_restore_plan(log, [a, b], budget_room=1)
        meta = log.get_metadata(_history_key_for(a))
        assert ordered[-1] == a
        assert not recent_session_wanted(
            meta,
            {"modified": NOW - 7200},
            folders_only=False,
            cutoff=NOW - 1800,
        )

    def test_a_wake_reads_no_line_when_every_tab_fits_the_budget(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        a = "chat-1-a"
        b = "chat-2-b"
        for key in (a, b):
            log.append(_history_key_for(key), "user", "hello")
        log.update_metadata(_history_key_for(a), {"snooze_woke_at": NOW - 60})
        os.utime(log._path(_history_key_for(a)), (NOW - 7200, NOW - 7200))
        os.utime(log._path(_history_key_for(b)), (NOW - 600, NOW - 600))
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_persistence._read_open_slot_focus", lambda: ("", [])
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_persistence._loop_slot_keys", lambda: set())
        real_status = log.get_metadata_status
        reads: list[str] = []

        def _counted(key: str) -> tuple[dict, bool]:
            reads.append(key)
            return real_status(key)

        monkeypatch.setattr(log, "get_metadata_status", _counted)

        ordered, _looped = chat_persistence._open_slot_restore_plan(log, [a, b], budget_room=2)

        assert ordered == [b, a]
        assert reads == []

    def test_a_background_line_past_the_decoder_limit_ranks_by_its_mtime(
        self, tmp_path, monkeypatch
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        a = "chat-1-a"
        b = "chat-2-b"
        for key in (a, b):
            log.append(_history_key_for(key), "user", "hello")
        log._path(_history_key_for(b)).write_bytes(b"[" * 1_000_000 + b"]" * 1_000_000 + b"\n")
        os.utime(log._path(_history_key_for(a)), (NOW - 2, NOW - 2))
        os.utime(log._path(_history_key_for(b)), (NOW - 1, NOW - 1))
        monkeypatch.setattr(
            "kiro_crew.dashboard.chat_persistence._read_open_slot_focus", lambda: ("", [])
        )
        monkeypatch.setattr("kiro_crew.dashboard.chat_persistence._loop_slot_keys", lambda: set())

        ordered, _looped = chat_persistence._open_slot_restore_plan(log, [a, b], budget_room=1)

        assert ordered == [b, a]

    @pytest.mark.asyncio
    async def test_a_snoozed_tab_past_the_budget_is_built_and_its_wake_fires(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 1)
        keys = ["chat-1-new", "chat-2-snoozed", "chat-3-old"]
        await _seed_tabs_off_loop(tmp_path, monkeypatch, keys, "chat-2-snoozed")
        (tmp_path / "open_slots.json").write_text(json.dumps({"keys": keys, "ts": 0.0}))
        state = _make_state(tmp_path / "sessions")
        assert restore_open_slots(state) == 2
        assert set(state._slots) == {"chat-1-new", "chat-2-snoozed"}
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-2-snoozed"]

    def test_snoozed_tabs_past_the_budget_are_bounded_by_the_live_slot_cap(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 1)
        monkeypatch.setattr("kiro_crew.dashboard.channel_slot_eligibility.MAX_LIVE_SLOTS", 1)
        keys = ["chat-1-new", "chat-2-snoozed", "chat-3-old"]
        log = _seed_tabs(tmp_path, monkeypatch, keys, "chat-2-snoozed")
        (tmp_path / "open_slots.json").write_text(json.dumps({"keys": keys, "ts": 0.0}))
        state = _make_state(tmp_path / "sessions")
        assert restore_open_slots(state) == 1
        assert set(state._slots) == {"chat-1-new"}
        # Left in History with its due time, and the recent-sessions restore keeps
        # the same bound.
        assert log.get_metadata(_history_key_for("chat-2-snoozed"))["snoozed_until"] == DUE
        assert restore_recent_sessions(state, 30) == 0
        assert "chat-2-snoozed" not in state._slots

    @pytest.mark.asyncio
    @pytest.mark.parametrize("folders_only", [False, True])
    async def test_the_recent_sessions_restore_builds_an_old_snoozed_tab_and_its_wake_fires(
        self, tmp_path, monkeypatch, clock, folders_only: bool
    ) -> None:
        """Not in the open-tab seed and older than the restore window, like a pinned tab."""
        await _seed_tabs_off_loop(
            tmp_path, monkeypatch, ["chat-1-plain", "chat-2-snoozed"], "chat-2-snoozed"
        )
        state = _make_state(tmp_path / "sessions")
        assert restore_recent_sessions(state, 30, folders_only=folders_only) == 1
        assert set(state._slots) == {"chat-2-snoozed"}
        assert state._slots["chat-2-snoozed"].snoozed_until == DUE
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-2-snoozed"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("folders_only", [False, True])
    async def test_the_async_recent_sessions_restore_builds_an_old_snoozed_tab(
        self, tmp_path, monkeypatch, folders_only: bool
    ) -> None:
        """Its one-hop judge (``recent_candidates``) keeps the tab as the per-chat read does."""
        await _seed_tabs_off_loop(
            tmp_path, monkeypatch, ["chat-1-plain", "chat-2-snoozed"], "chat-2-snoozed"
        )
        state = _make_state(tmp_path / "sessions")
        restored = await chat_persistence.restore_recent_sessions_async(
            state, 30, folders_only=folders_only
        )
        assert restored == 1
        assert set(state._slots) == {"chat-2-snoozed"}
        assert state._slots["chat-2-snoozed"].snoozed_until == DUE

    def test_the_recent_judge_keeps_a_snoozed_chat_only_while_there_is_room(self) -> None:
        old = {"modified": 1.0}
        snoozed = {"snoozed_until": DUE}
        assert recent_session_wanted(snoozed, old, folders_only=True, cutoff=NOW)
        assert not recent_session_wanted(
            snoozed, old, folders_only=True, cutoff=NOW, snooze_room=False
        )
        assert not recent_session_wanted(
            snoozed, old, folders_only=False, cutoff=NOW, snooze_room=False
        )
        pinned = {**snoozed, "pinned": True}
        assert recent_session_wanted(pinned, old, folders_only=True, cutoff=NOW, snooze_room=False)
        closed = {**snoozed, "closed": True}
        assert not recent_session_wanted(closed, old, folders_only=False, cutoff=None)


class TestRoomTakenDuringTheAsyncRestore:
    """The room is read before an awaited prefetch; a session created in it takes the last place."""

    @staticmethod
    def _fill_the_room_after(state, monkeypatch, name: str, reader: str, key_at: int) -> None:
        """Wrap the prefetch *reader* so that, once it has read *name*, the live count is full."""
        real = getattr(chat_persistence, reader)

        def _read(*args, **kwargs):
            out = real(*args, **kwargs)
            if args[key_at].endswith(name):
                state.live_slot_count = lambda: MAX_LIVE_SLOTS
            return out

        monkeypatch.setattr(chat_persistence, reader, _read)

    @pytest.mark.asyncio
    async def test_the_open_tab_restore_leaves_a_snoozed_tab_past_the_budget_in_history(
        self, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.setattr("kiro_crew.dashboard.chat_persistence.RESTORE_SLOT_BUDGET", 1)
        keys = ["chat-1-new", "chat-2-snoozed"]
        log = await _seed_tabs_off_loop(tmp_path, monkeypatch, keys, "chat-2-snoozed")
        (tmp_path / "open_slots.json").write_text(json.dumps({"keys": keys, "ts": 0.0}))
        state = _make_state(tmp_path / "sessions")
        self._fill_the_room_after(
            state, monkeypatch, "chat-2-snoozed", "_prefetch_open_slot_inputs", 1
        )
        assert await chat_persistence.restore_open_slots_async(state) == 1
        assert set(state._slots) == {"chat-1-new"}
        # Left in History with its due time, so the wake fires once it is reopened.
        assert log.get_metadata(_history_key_for("chat-2-snoozed"))["snoozed_until"] == DUE

    @pytest.mark.asyncio
    async def test_the_recent_sessions_restore_skips_a_snoozed_tab_when_the_room_goes(
        self, tmp_path, monkeypatch
    ) -> None:
        await _seed_tabs_off_loop(
            tmp_path, monkeypatch, ["chat-1-plain", "chat-2-snoozed"], "chat-2-snoozed"
        )
        state = _make_state(tmp_path / "sessions")
        self._fill_the_room_after(
            state, monkeypatch, "chat-2-snoozed", "_prefetch_recent_session", 1
        )
        assert await chat_persistence.restore_recent_sessions_async(state, 30) == 0
        assert "chat-2-snoozed" not in state._slots


CRON_KEY = "cron:j1"


async def _rebind_tabs(state, monkeypatch):
    """Three tabs: the one that wakes, a sibling on its transcript, a cron tab.

    The cron tab holds its own later snooze on the ``cron:j1`` transcript.
    Returns ``(slot, sibling, cron_tab)``.
    """
    sibling = state.get_or_create_slot("workflow-run1")
    sibling.linked_session_key = "dashboard:chat-1-100"
    slot = await _snoozed_off_loop(state, "chat-1-100")
    sibling.snoozed_until = DUE
    cron_tab = state.get_or_create_slot("cron-j1")
    cron_tab.linked_session_key = CRON_KEY
    cron_tab.append("user", "hello", ts="2026-01-01T00:00:00+00:00")
    cron_tab.drain()
    cron_tab.snoozed_until = DUE + HOUR
    assert await asyncio.to_thread(_save_slot_to_history, state, cron_tab, force=True)
    await asyncio.to_thread(
        state.conversation_log.update_metadata, CRON_KEY, {"snoozed_until": DUE + HOUR}
    )
    return slot, sibling, cron_tab


class TestRebindWindow:
    """``_bind_cron_slot`` links a live tab by name and seeds the cron line's pair.

    These tests run both effects from a wrapper around the synchronization
    after the awaited save, which is the window the wake and route must tolerate.
    """

    @pytest.mark.asyncio
    async def test_a_rebind_between_the_route_guard_and_its_commit_keeps_the_rebound_tabs_pair(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        from kiro_crew.dashboard.cron_inject import seed_adopted_cron_tab

        state = _state(tmp_path, monkeypatch)
        slot, sibling, _cron_tab = await _rebind_tabs(state, monkeypatch)
        log = state.conversation_log
        real_write = log.update_metadata_if

        def _rebind_before_commit(key: str, fields: dict, guard: Any, **kwargs: Any) -> bool:
            commit = kwargs["after_commit_under_lock"]

            def _commit_after_rebind() -> None:
                slot.linked_session_key = CRON_KEY
                seed_adopted_cron_tab(state, slot, log.get_metadata(CRON_KEY))
                commit()

            kwargs["after_commit_under_lock"] = _commit_after_rebind
            return real_write(key, fields, guard, **kwargs)

        patches: list[tuple[str, tuple[str, ...]]] = []
        monkeypatch.setattr(log, "update_metadata_if", _rebind_before_commit)
        monkeypatch.setattr(state, "push_slot_patch", lambda k, f: patches.append((k, tuple(f))))
        later = DUE + 2 * HOUR

        reply = await _snooze_through_the_route(state, slot.key, later)

        assert reply["snoozed_until"] == later
        assert (slot.snoozed_until, slot.snooze_woke_at) == (DUE + HOUR, None)
        assert (sibling.snoozed_until, sibling.snooze_woke_at) == (later, None)
        assert not any(key == "chat-1-100" for key, _fields in patches)

    @pytest.mark.asyncio
    async def test_a_rebind_between_the_wake_guard_and_its_commit_keeps_the_rebound_tabs_pair(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        from kiro_crew.dashboard.cron_inject import seed_adopted_cron_tab

        state = _state(tmp_path, monkeypatch)
        slot, sibling, _cron_tab = await _rebind_tabs(state, monkeypatch)
        log = state.conversation_log
        real_write = log.update_metadata_if

        def _rebind_before_commit(key: str, fields: dict, guard: Any, **kwargs: Any) -> bool:
            commit = kwargs["after_commit_under_lock"]

            def _commit_after_rebind() -> None:
                slot.linked_session_key = CRON_KEY
                seed_adopted_cron_tab(state, slot, log.get_metadata(CRON_KEY))
                commit()

            kwargs["after_commit_under_lock"] = _commit_after_rebind
            return real_write(key, fields, guard, **kwargs)

        patches: list[tuple[str, tuple[str, ...]]] = []
        monkeypatch.setattr(log, "update_metadata_if", _rebind_before_commit)
        monkeypatch.setattr(state, "push_slot_patch", lambda k, f: patches.append((k, tuple(f))))
        clock.at = DUE

        assert await session_snooze._wake(state, slot, clock.at) is True
        assert (slot.snoozed_until, slot.snooze_woke_at) == (DUE + HOUR, None)
        assert (sibling.snoozed_until, sibling.snooze_woke_at) == (None, DUE)
        assert not any(key == "chat-1-100" for key, _fields in patches)

    @pytest.mark.asyncio
    async def test_a_rebind_during_the_line_read_writes_and_publishes_nothing(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot, sibling, cron_tab = await _rebind_tabs(state, monkeypatch)
        log = state.conversation_log
        real_read = log.get_metadata_status

        def _rebinding_read(key: str):
            result = real_read(key)
            slot.linked_session_key = CRON_KEY  # lands while the read is awaited
            return result

        monkeypatch.setattr(log, "get_metadata_status", _rebinding_read)
        save = MagicMock(wraps=log.update_metadata_if)
        monkeypatch.setattr(log, "update_metadata_if", save)
        push = MagicMock(wraps=state.push_slot_patch)
        monkeypatch.setattr(state, "push_slot_patch", push)
        dashboard_line = dict(log.get_metadata(_history_key_for("chat-1-100")))
        cron_line = dict(log.get_metadata(CRON_KEY))

        clock.at = DUE
        assert await session_snooze._wake(state, slot, clock.at) is False

        save.assert_not_called()
        push.assert_not_called()
        assert log.get_metadata(_history_key_for("chat-1-100")) == dashboard_line
        assert dashboard_line["snoozed_until"] == DUE
        assert log.get_metadata(CRON_KEY) == cron_line
        assert cron_line["snoozed_until"] == DUE + HOUR
        assert slot.snoozed_until == DUE and sibling.snoozed_until == DUE
        assert cron_tab.snoozed_until == DUE + HOUR

    @pytest.mark.asyncio
    async def test_a_pair_read_from_the_old_transcript_is_not_adopted_after_a_rebind(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot, _sibling, _cron_tab = await _rebind_tabs(state, monkeypatch)
        log = state.conversation_log
        real_read = log.get_metadata_status

        def _rebinding_read(key: str):
            meta, readable = real_read(key)
            # The old transcript holds a later snooze than the slot's copy.
            slot.linked_session_key = CRON_KEY
            return {**(meta or {}), "snoozed_until": DUE + 5 * HOUR}, readable

        monkeypatch.setattr(log, "get_metadata_status", _rebinding_read)
        clock.at = DUE
        assert await session_snooze._wake(state, slot, clock.at) is False
        assert slot.snoozed_until == DUE
        assert slot.snooze_woke_at is None

    @pytest.mark.asyncio
    async def test_a_rebind_after_the_commit_moves_only_tabs_on_the_written_transcript(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot, sibling, cron_tab = await _rebind_tabs(state, monkeypatch)
        real_sync = session_snooze.sync_snooze_siblings

        def _rebinding_sync(st, sl, *key):
            # As the cron binder does, between the commit and the sync.
            sl.linked_session_key = CRON_KEY
            return real_sync(st, sl, *key)

        monkeypatch.setattr(session_snooze, "sync_snooze_siblings", _rebinding_sync)
        clock.at = DUE
        assert await session_snooze._wake(state, slot, clock.at) is True
        assert (sibling.snoozed_until, sibling.snooze_woke_at) == (None, DUE)
        assert cron_tab.snoozed_until == DUE + HOUR
        assert cron_tab.snooze_woke_at is None

    @pytest.mark.asyncio
    async def test_a_cron_adopt_after_the_wake_commit_leaves_siblings_the_woken_pair(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        from kiro_crew.dashboard.cron_inject import seed_adopted_cron_tab

        state = _state(tmp_path, monkeypatch)
        slot, sibling, _cron_tab = await _rebind_tabs(state, monkeypatch)
        real_sync = session_snooze.sync_snooze_siblings

        def _rebinding_sync(st, sl, *key):
            sl.linked_session_key = CRON_KEY
            seed_adopted_cron_tab(st, sl, st.conversation_log.get_metadata(CRON_KEY))
            return real_sync(st, sl, *key)

        monkeypatch.setattr(session_snooze, "sync_snooze_siblings", _rebinding_sync)
        clock.at = DUE
        assert await session_snooze._wake(state, slot, clock.at) is True
        assert (sibling.snoozed_until, sibling.snooze_woke_at) == (None, DUE)
        assert sibling._snooze_key == _history_key_for("chat-1-100")

    @pytest.mark.asyncio
    async def test_a_rebind_during_the_route_body_read_is_refused_and_writes_nothing(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot, sibling, cron_tab = await _rebind_tabs(state, monkeypatch)
        real_read = chat_folders.read_bounded_json

        async def _rebinding_read(request):
            slot.linked_session_key = CRON_KEY  # lands while the body is awaited
            return await real_read(request)

        monkeypatch.setattr(chat_folders, "read_bounded_json", _rebinding_read)
        log = state.conversation_log
        before = dict(log.get_metadata(CRON_KEY))
        reply = await _snooze_through_the_route(state, "chat-1-100", DUE + 2 * HOUR, status=409)
        assert reply.get("code") == "session_gone", reply
        assert log.get_metadata(CRON_KEY) == before
        assert log.get_metadata(_history_key_for("chat-1-100"))["snoozed_until"] == DUE
        assert sibling.snoozed_until == DUE and cron_tab.snoozed_until == DUE + HOUR

    @pytest.mark.asyncio
    async def test_a_rebind_after_the_route_commit_moves_only_tabs_on_the_written_transcript(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot, sibling, cron_tab = await _rebind_tabs(state, monkeypatch)
        real_sync = chat_folders.sync_snooze_siblings

        def _rebinding_sync(st, sl, *key):
            sl.linked_session_key = CRON_KEY  # between the commit and the sync
            return real_sync(st, sl, *key)

        monkeypatch.setattr(chat_folders, "sync_snooze_siblings", _rebinding_sync)
        later = DUE + 2 * HOUR
        reply = await _snooze_through_the_route(state, "chat-1-100", later)
        assert reply["snoozed_until"] == later
        assert sibling.snoozed_until == later
        assert cron_tab.snoozed_until == DUE + HOUR
        assert (
            state.conversation_log.get_metadata(_history_key_for("chat-1-100"))["snoozed_until"]
            == later
        )

    @pytest.mark.asyncio
    async def test_a_cron_adopt_after_the_route_commit_leaves_siblings_and_the_answer_the_committed_pair(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        from kiro_crew.dashboard.cron_inject import seed_adopted_cron_tab

        state = _state(tmp_path, monkeypatch)
        slot, sibling, _cron_tab = await _rebind_tabs(state, monkeypatch)
        real_sync = chat_folders.sync_snooze_siblings

        def _rebinding_sync(st, sl, *key):
            sl.linked_session_key = CRON_KEY
            seed_adopted_cron_tab(st, sl, st.conversation_log.get_metadata(CRON_KEY))
            return real_sync(st, sl, *key)

        monkeypatch.setattr(chat_folders, "sync_snooze_siblings", _rebinding_sync)
        later = DUE + 2 * HOUR
        reply = await _snooze_through_the_route(state, "chat-1-100", later)
        assert reply["snoozed_until"] == later
        assert sibling.snoozed_until == later
        assert (
            state.conversation_log.get_metadata(_history_key_for("chat-1-100"))["snoozed_until"]
            == later
        )


# ── A copy of the pair decides only after its line was read for the slot's transcript ──

WOKE = NOW - 86400
ORIGIN_KEY = "dashboard:chat-9-origin"


def _put_line(log: Any, key: str, meta: dict[str, Any]) -> None:
    """A saved transcript with one row and *meta* on its line, and no live tab."""
    log.append(key, "user", "hello")
    log.update_metadata(key, meta)


def _adopt_the_cron_tab(state: Any) -> Any:
    """An unlinked ``cron-j1`` tab with an unset copy, bound by the real cron binder."""
    from kiro_crew.cron import CronJob
    from kiro_crew.dashboard.cron_inject import _bind_cron_slot

    slot = state.get_or_create_slot("cron-j1")
    assert slot.linked_session_key == "" and slot.snoozed_until is None
    job = CronJob(id="j1", name="nightly", message="m")
    assert _bind_cron_slot(state, job, [], workspace="research") is slot
    assert slot.linked_session_key == CRON_KEY
    return slot


class TestACopyIsTrustedOnlyWhenStamped:
    """Binders leave a copy of the pair that can differ from the line; consumers read the line."""

    @pytest.mark.asyncio
    async def test_a_cron_adopt_with_no_line_drops_the_old_pair(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.cron import CronJob
        from kiro_crew.dashboard.cron_inject import _bind_cron_slot, stored_cron_line

        state = _state(tmp_path, monkeypatch)
        slot = state.get_or_create_slot("cron-j1")
        slot.snoozed_until = DUE
        slot.snooze_woke_at = WOKE
        slot._snooze_key = ORIGIN_KEY
        line = await stored_cron_line(state, "j1")
        assert line == {}
        job = CronJob(id="j1", name="nightly", message="m")

        assert _bind_cron_slot(state, job, [], workspace="research", stored_line=line) is slot
        assert (slot.snoozed_until, slot.snooze_woke_at) == (None, None)
        assert slot._snooze_key is None

    @pytest.mark.asyncio
    async def test_a_cron_tab_adopted_with_an_unset_copy_wakes_from_its_line(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        await asyncio.to_thread(
            _put_line, log, CRON_KEY, {"snoozed_until": DUE, "snooze_woke_at": WOKE}
        )
        slot = _adopt_the_cron_tab(state)
        assert slot.snoozed_until is None and slot._snooze_key is None

        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["cron-j1"]
        line = log.get_metadata(CRON_KEY)
        assert line.get("snoozed_until") is None and line["snooze_woke_at"] == DUE
        assert slot._snooze_key == CRON_KEY
        clock.at = DUE + 5
        assert await session_snooze.wake_due_sessions(state) == []
        assert log.get_metadata(CRON_KEY)["snooze_woke_at"] == DUE

    @pytest.mark.asyncio
    async def test_clean_up_keeps_a_tab_adopted_onto_a_snoozed_line_before_its_read(
        self, tmp_path, monkeypatch
    ) -> None:
        """The binder gives the adopted tab its new line's pair, and the idle keep reads it."""
        from kiro_crew.cron import CronJob
        from kiro_crew.dashboard.cron_inject import _bind_cron_slot, stored_cron_line
        from kiro_crew.dashboard.slot_retention import select_idle_slot_keys

        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        made = "2025-01-01T00:00:00+00:00"
        meta = {"snoozed_until": DUE + HOUR, "created_at": made}
        await asyncio.to_thread(_put_line, log, CRON_KEY, meta)
        slot = state.get_or_create_slot("cron-j1")
        own_created_at = slot.created_at
        line = await stored_cron_line(state, "j1")
        assert line["snoozed_until"] == DUE + HOUR
        job = CronJob(id="j1", name="nightly", message="m")
        assert _bind_cron_slot(state, job, [], workspace="research", stored_line=line) is slot
        assert slot.snoozed_until == DUE + HOUR and slot._snooze_key is None
        # Only a minted tab takes the line's creation time; an adopted one keeps its own.
        assert slot.created_at == own_created_at != made
        # A linked tab is never read again for the bind.
        assert await stored_cron_line(state, "j1") == {}
        slot.append("user", "last run", ts="2026-01-01T00:00:00+00:00")
        slot.drain()
        stale, _ = select_idle_slot_keys(state, looped=set(), cutoff=NOW, subscribed=set())
        assert "cron-j1" not in stale

    @pytest.mark.asyncio
    async def test_a_snoozed_tab_the_cron_bind_adopts_leaves_its_snooze_on_its_old_line(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        """No save writes the adopted tab's old pair into the new cron transcript."""
        from kiro_crew.cron import CronJob
        from kiro_crew.dashboard.cron_inject import _bind_cron_slot
        from kiro_crew.shared_crew import host_hooks

        monkeypatch.setattr(host_hooks, "_RECORDED", set())
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        tab = await asyncio.to_thread(_snoozed, state, "cron-j1")
        old_key = slot_history_key(tab)
        job = CronJob(id="j1", name="nightly", message="m")
        assert _bind_cron_slot(state, job, [], workspace="research") is tab
        assert slot_history_key(tab) == CRON_KEY
        assert (tab.snoozed_until, tab.snooze_woke_at) == (None, None)
        assert tab._snooze_key is None
        assert await asyncio.to_thread(log.get_metadata_status, CRON_KEY) == ({}, True)
        # The birth writer, then the pin route's save, both before a tick reads the cron line.
        assert await host_hooks.ensure_slot_recorded(state, tab)
        assert "snoozed_until" not in await asyncio.to_thread(log.get_metadata, CRON_KEY)
        tab.pinned = True
        assert await asyncio.to_thread(_save_slot_to_history, state, tab, force=True)
        line = await asyncio.to_thread(log.get_metadata, CRON_KEY)
        assert line.get("pinned") is True
        assert "snoozed_until" not in line and "snooze_woke_at" not in line
        old_line = await asyncio.to_thread(log.get_metadata, old_key)
        assert old_line["snoozed_until"] == DUE
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        assert tab.snooze_woke_at is None

    @pytest.mark.asyncio
    async def test_an_early_unsnooze_on_the_adopted_tab_clears_the_line(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        await asyncio.to_thread(
            _put_line, log, CRON_KEY, {"snoozed_until": DUE, "snooze_woke_at": WOKE}
        )
        slot = _adopt_the_cron_tab(state)
        reply = await _snooze_through_the_route(state, "cron-j1", None)
        assert reply == {"ok": True, "snoozed_until": None, "changed": True}
        line = log.get_metadata(CRON_KEY)
        assert line.get("snoozed_until") is None and line["snooze_woke_at"] == WOKE
        assert (slot.snoozed_until, slot.snooze_woke_at) == (None, WOKE)
        clock.at = DUE + HOUR
        assert await session_snooze.wake_due_sessions(state) == []
        assert log.get_metadata(CRON_KEY)["snooze_woke_at"] == WOKE

    @pytest.mark.asyncio
    async def test_a_new_snooze_on_the_adopted_tab_keeps_the_lines_last_wake_time(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        await asyncio.to_thread(
            _put_line, log, CRON_KEY, {"snoozed_until": DUE, "snooze_woke_at": WOKE}
        )
        _adopt_the_cron_tab(state)
        later = DUE + 2 * HOUR
        reply = await _snooze_through_the_route(state, "cron-j1", later)
        assert reply["snoozed_until"] == later and reply["changed"] is True
        line = log.get_metadata(CRON_KEY)
        assert (line["snoozed_until"], line["snooze_woke_at"]) == (later, WOKE)

    @pytest.mark.asyncio
    async def test_the_legacy_workflow_fallback_on_a_due_origin_line_wakes_once(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        from kiro_crew.dashboard import workflow_inject

        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        await asyncio.to_thread(_put_line, log, ORIGIN_KEY, {"snoozed_until": DUE})
        snapshot = {
            "run_id": "wf-1",
            "name": "w",
            "status": "finished",
            "result": {},
            "session_key": ORIGIN_KEY,
        }
        assert workflow_inject.inject_workflow_result(state, "wf-1", snapshot)
        slot = state._slots["workflow-wf-1"]
        assert slot.linked_session_key == ORIGIN_KEY
        assert slot.snoozed_until is None and slot._snooze_key is None

        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["workflow-wf-1"]
        assert log.get_metadata(ORIGIN_KEY).get("snoozed_until") is None
        clock.at = DUE + 5
        assert await session_snooze.wake_due_sessions(state) == []
        assert log.get_metadata(ORIGIN_KEY)["snooze_woke_at"] == DUE

    @pytest.mark.asyncio
    async def test_a_reopen_by_name_shows_the_due_time_after_one_tick_and_wakes_once_at_it(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        await asyncio.to_thread(
            _put_line, log, _history_key_for("chat-1-100"), {"snoozed_until": DUE}
        )
        slot = state.get_or_create_slot("chat-1-100")
        assert slot.snoozed_until is None

        assert await session_snooze.wake_due_sessions(state) == []
        assert slot.snoozed_until == DUE and slot._snooze_key == slot_history_key(slot)
        assert slot.snooze_woke_at is None
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        assert await session_snooze.wake_due_sessions(state) == []
        assert slot.snooze_woke_at == DUE

    @pytest.mark.asyncio
    async def test_a_tick_reads_at_most_the_bound_in_slot_order(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        bound = session_snooze.SNOOZE_HYDRATE_PER_TICK
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        slots = [state.get_or_create_slot(f"chat-{i}-100") for i in range(bound + 1)]
        # The last tab in slot order holds a due copy. It has no priority.
        due_slot = slots[-1]
        due_key = slot_history_key(due_slot)
        await asyncio.to_thread(_put_line, log, due_key, {"snoozed_until": DUE})
        due_slot.snoozed_until = DUE
        reads: list[str] = []
        real_read = log.get_metadata_status

        def _counting_read(key: str):
            reads.append(key)
            return real_read(key)

        monkeypatch.setattr(log, "get_metadata_status", _counting_read)
        clock.at = DUE
        # Tick 1 reads the first tabs in slot order and wakes nothing.
        assert await session_snooze.wake_due_sessions(state) == []
        assert len(reads) == bound and len(set(reads)) == bound
        assert due_key not in reads
        assert sum(s._snooze_key is not None for s in slots) == bound
        # Tick 2 reads the one tab left over and wakes it.
        assert await session_snooze.wake_due_sessions(state) == [due_slot.key]
        assert all(s._snooze_key == slot_history_key(s) for s in slots)

    @pytest.mark.asyncio
    async def test_unreadable_due_copies_do_not_starve_an_undated_slot(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        """A full bound of unreadable due copies must not take every place of every tick."""
        bound = session_snooze.SNOOZE_HYDRATE_PER_TICK
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        bad = [state.get_or_create_slot(f"chat-{i}-100") for i in range(bound)]
        for slot in bad:
            slot.snoozed_until = DUE
        last = state.get_or_create_slot("chat-last-100")
        # No copy on the tab, and a due line on disk.
        await asyncio.to_thread(_put_line, log, slot_history_key(last), {"snoozed_until": DUE})
        bad_keys = {slot_history_key(s) for s in bad}
        real_read = log.get_metadata_status

        def _read(key: str):
            return ({}, False) if key in bad_keys else real_read(key)

        monkeypatch.setattr(log, "get_metadata_status", _read)
        clock.at = DUE
        woken: list[str] = []
        for _ in range(-(-len(state._slots) // bound) + 1):
            woken += await session_snooze.wake_due_sessions(state)
        assert woken == [last.key]

    @pytest.mark.asyncio
    async def test_a_line_that_cannot_be_read_stays_unstamped_and_blocks_no_other_tab(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        unreadable = state.get_or_create_slot("chat-1-100")
        unreadable.snoozed_until = DUE
        good = state.get_or_create_slot("chat-2-100")
        await asyncio.to_thread(_put_line, log, slot_history_key(good), {"snoozed_until": DUE})
        bad_key = slot_history_key(unreadable)
        real_read = log.get_metadata_status

        def _read(key: str):
            return ({}, False) if key == bad_key else real_read(key)

        monkeypatch.setattr(log, "get_metadata_status", _read)
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-2-100"]
        assert unreadable._snooze_key is None and unreadable.snoozed_until == DUE
        assert good.snooze_woke_at == DUE and unreadable.snooze_woke_at is None

    @pytest.mark.asyncio
    async def test_the_cursor_holds_after_a_good_read_so_unreadable_heads_starve_no_slot(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        bound = session_snooze.SNOOZE_HYDRATE_PER_TICK
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        bad = [state.get_or_create_slot(f"chat-{i}-100") for i in range(bound - 1)]
        good = [state.get_or_create_slot(f"chat-{i}-100") for i in range(bound - 1, 4 * bound)]
        bad_keys = {slot_history_key(s) for s in bad}
        real_read = log.get_metadata_status

        def _read(key: str):
            return ({}, False) if key in bad_keys else real_read(key)

        monkeypatch.setattr(log, "get_metadata_status", _read)
        ticks = -(-len(state._slots) // bound) + 1
        for _ in range(ticks):
            await session_snooze.wake_due_sessions(state)
        assert all(s._snooze_key == slot_history_key(s) for s in good)
        assert all(s._snooze_key is None for s in bad)

    @pytest.mark.asyncio
    async def test_due_slots_whose_lines_cannot_be_read_do_not_block_a_due_slot_behind_them(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        bound = session_snooze.SNOOZE_HYDRATE_PER_TICK
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        bad = [state.get_or_create_slot(f"chat-{i}-100") for i in range(bound + 1)]
        for slot in bad:
            slot.snoozed_until = DUE
        last = state.get_or_create_slot("chat-last-100")
        last.snoozed_until = DUE
        await asyncio.to_thread(_put_line, log, slot_history_key(last), {"snoozed_until": DUE})
        bad_keys = {slot_history_key(s) for s in bad}
        real_read = log.get_metadata_status

        def _read(key: str):
            return ({}, False) if key in bad_keys else real_read(key)

        monkeypatch.setattr(log, "get_metadata_status", _read)
        clock.at = DUE
        woken = await session_snooze.wake_due_sessions(state)
        woken += await session_snooze.wake_due_sessions(state)
        assert woken == [last.key]

    @pytest.mark.asyncio
    async def test_a_stamped_due_copy_whose_read_fails_is_unstamped_and_wakes_after_a_good_read(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        log = state.conversation_log
        slot = await _snoozed_off_loop(state, "chat-1-100")
        key = slot_history_key(slot)
        slot._snooze_key = key
        real_read = log.get_metadata_status
        monkeypatch.setattr(log, "get_metadata_status", lambda _key: ({}, False))
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        assert slot._snooze_key is None and slot.snoozed_until == DUE
        assert slot.snooze_woke_at is None

        monkeypatch.setattr(log, "get_metadata_status", real_read)
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        assert slot._snooze_key == key
        assert slot.snooze_woke_at == DUE

    @pytest.mark.asyncio
    async def test_a_route_commit_stamps_every_tab_on_the_transcript(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = await TestSnoozeChangedOnAnotherTab._tabs(state)
        assert snoozed._snooze_key is None and sibling._snooze_key is None
        await _snooze_through_the_route(state, "chat-1-100", DUE + HOUR)
        key = slot_history_key(snoozed)
        assert snoozed._snooze_key == key and sibling._snooze_key == key

    def test_a_seed_or_a_restore_leaves_the_copy_unstamped(self, tmp_path, monkeypatch) -> None:
        from kiro_crew.dashboard.tab_marks import CHANNEL_MARK_READERS, seed_tab_marks

        state = _state(tmp_path, monkeypatch)
        slot = state.get_or_create_slot("chat-1-100")
        for readers in (None, CHANNEL_MARK_READERS):
            slot._snooze_key = slot_history_key(slot)
            if readers is None:
                seed_tab_marks(state, slot, {"snoozed_until": DUE})
            else:
                seed_tab_marks(state, slot, {"snoozed_until": DUE}, readers)
            assert slot.snoozed_until == DUE and slot._snooze_key is None

    def test_only_lock_holders_stamp_the_snooze_copy(self) -> None:
        """A non-None ``_snooze_key`` is written only by a function that holds the lock."""
        import ast
        from pathlib import Path

        import kiro_crew

        lock_holders = {
            "hydrate_snooze",
            "_apply",
            "_commit_live_snooze",
            "sync_snooze_siblings",
        }
        stamped_none = set()
        offenders: list[str] = []
        root = Path(kiro_crew.__file__).parent
        for path in sorted(root.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            if "_snooze_key" not in text:
                continue

            class _Scan(ast.NodeVisitor):
                """Attribute each assignment to its innermost enclosing function."""

                def __init__(self) -> None:
                    self.stack: list[str] = []

                def _enter(self, node: Any) -> None:
                    self.stack.append(node.name)
                    self.generic_visit(node)
                    self.stack.pop()

                visit_FunctionDef = visit_AsyncFunctionDef = _enter

                def visit_Assign(self, node: ast.Assign) -> None:
                    inside = self.stack[-1] if self.stack else "<module>"
                    for target in node.targets:
                        if not (isinstance(target, ast.Attribute) and target.attr == "_snooze_key"):
                            continue
                        is_none = isinstance(node.value, ast.Constant) and node.value.value is None
                        if is_none:
                            stamped_none.add(inside)
                        elif inside not in lock_holders:
                            offenders.append(f"{path.name}:{node.lineno} in {inside}")
                    self.generic_visit(node)

            _Scan().visit(ast.parse(text))
        assert not offenders, offenders
        # The seeders and the constructor leave it unset.
        assert {"_read_snoozed_until", "_read_snooze_woke_at"} <= stamped_none
