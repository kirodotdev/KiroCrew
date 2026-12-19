"""Session snooze: the wake on the flush tick, and the snooze pair on disk.

Each test drives a real ``DashboardState`` over a real ``ConversationLog`` and the
real save, with the clock replaced on ``snooze_values``: the wake is woken by
moving that clock, never by sleeping.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import chat_folders, chat_persistence, session_snooze, snooze_values
from kiro_crew.dashboard.chat_persistence import (
    _save_slot_to_history,
    restore_open_slots,
    restore_recent_sessions,
)
from kiro_crew.dashboard.chat_utils import _history_key_for, slot_history_key
from kiro_crew.dashboard.dashboard_persistence import DashboardPersistenceCoordinator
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


def _snoozed(state, name: str, *, until: float = DUE, muted: bool = False):
    """A saved tab with one message, snoozed until *until* on disk and in memory."""
    slot = state.get_or_create_slot(name)
    slot.append("user", "hello", ts="2026-01-01T00:00:00+00:00")
    slot.drain()
    slot.snoozed_until = until
    slot.muted = muted
    assert _save_slot_to_history(state, slot, force=True)
    return slot


def _line(state, slot) -> dict[str, Any]:
    return state.conversation_log.get_metadata(slot_history_key(slot))


def _wake_notes(state) -> list[dict[str, Any]]:
    return [n for n in state._notification_log if n.get("body") == session_snooze.WAKE_BODY]


class TestWake:
    @pytest.mark.asyncio
    async def test_a_due_slot_wakes_once_saved_then_published_then_announced(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = _snoozed(state, "chat-1-100")
        order: list[str] = []
        real_push = state.push_slot_patch

        def _push(key: str, fields: tuple[str, ...]) -> None:
            line = _line(state, slot)
            # Persist before publish: the line is already cleared when the patch goes out.
            assert "snoozed_until" not in line and line.get("snooze_woke_at") == DUE
            assert not _wake_notes(state)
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
        notes = _wake_notes(state)
        assert len(notes) == 1
        assert notes[0]["url"] == "/chat?sid=chat-1-100"
        assert notes[0]["slot"] == "chat-1-100"
        assert not notes[0].get("silenced")

        # Woken once: the next tick finds nothing due.
        clock.at = DUE + 5
        assert await session_snooze.wake_due_sessions(state) == []
        assert len(_wake_notes(state)) == 1

    @pytest.mark.asyncio
    async def test_a_muted_session_still_gets_an_unsilenced_wake(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        _snoozed(state, "chat-1-100", muted=True)
        notify = MagicMock(wraps=state.notify)
        monkeypatch.setattr(state, "notify", notify)
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        notes = _wake_notes(state)
        assert len(notes) == 1 and not notes[0].get("silenced")
        assert notes[0].get("priority") != "passive"
        assert "publisher_session" not in notify.call_args.kwargs

    @pytest.mark.asyncio
    async def test_no_tick_announces_while_the_save_fails_and_the_first_good_save_announces_once(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = _snoozed(state, "chat-1-100")
        real_save = chat_folders.save_slot_off_loop
        push = MagicMock(wraps=state.push_slot_patch)
        monkeypatch.setattr(state, "push_slot_patch", push)

        async def _uncommitted(*args: object, **kwargs: object) -> bool:
            return True  # reported saved, but the commit hook never ran

        clock.at = DUE
        for failing in (
            AsyncMock(side_effect=OSError("disk full")),
            AsyncMock(return_value=False),
            _uncommitted,
        ):
            monkeypatch.setattr(chat_folders, "save_slot_off_loop", failing)
            assert await session_snooze.wake_due_sessions(state) == []
            assert slot.snoozed_until == DUE
            assert _line(state, slot)["snoozed_until"] == DUE
            push.assert_not_called()
            assert not _wake_notes(state)
            clock.at += 5

        monkeypatch.setattr(chat_folders, "save_slot_off_loop", real_save)
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        assert await session_snooze.wake_due_sessions(state) == []
        assert len(_wake_notes(state)) == 1
        push.assert_called_once()

    @pytest.mark.asyncio
    async def test_one_slots_failure_does_not_stop_the_others(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        broken = _snoozed(state, "chat-1-100")
        fine = _snoozed(state, "chat-2-200")
        real_save = chat_folders.save_slot_off_loop

        async def _save(st, slot, **kwargs):
            if slot is broken:
                raise OSError("this transcript is unwritable")
            return await real_save(st, slot, **kwargs)

        monkeypatch.setattr(chat_folders, "save_slot_off_loop", _save)
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-2-200"]
        assert broken.snoozed_until == DUE and fine.snoozed_until is None

    @pytest.mark.asyncio
    async def test_nothing_wakes_while_the_restore_runs_or_a_slot_is_under_construction(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = _snoozed(state, "chat-1-100")
        clock.at = DUE
        state.restoring_open_slots = True
        assert await session_snooze.wake_due_sessions(state) == []
        state.restoring_open_slots = False
        state._slots_under_construction.add(slot.key)
        assert await session_snooze.wake_due_sessions(state) == []
        assert slot.snoozed_until == DUE and not _wake_notes(state)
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
        slot = _snoozed(state, "chat-1-100")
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


class TestShutdownDuringWake:
    @pytest.mark.asyncio
    async def test_a_cancel_during_the_wake_save_still_announces_the_committed_wake(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        slot = _snoozed(state, "chat-1-100")
        real_save = chat_folders.save_slot_off_loop
        started, release = asyncio.Event(), asyncio.Event()
        writes: list[asyncio.Future[bool]] = []

        async def _gated_save(st: Any, saved: Any, **kwargs: Any) -> bool:
            async def _after_release() -> bool:
                await release.wait()
                return await real_save(st, saved, **kwargs)

            # The shielded executor write of the real save: it outlives a cancel.
            write = asyncio.ensure_future(_after_release())
            writes.append(write)
            started.set()
            return await asyncio.shield(write)

        monkeypatch.setattr(chat_folders, "save_slot_off_loop", _gated_save)
        clock.at = DUE
        tick = asyncio.ensure_future(session_snooze.wake_due_sessions(state))
        await async_wait_until(started.is_set, describe=lambda: "the wake save to start")
        # The shutdown path: the flush task is cancelled while the write is in flight.
        tick.cancel()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await tick
        assert await await_until(writes[0], what="the wake save to commit") is True
        assert "snoozed_until" not in _line(state, slot)
        assert len(_wake_notes(state)) == 1

    @pytest.mark.asyncio
    async def test_close_all_ws_returns_after_the_draining_wake_has_announced(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        _snoozed(state, "chat-1-100")
        real_save = chat_folders.save_slot_off_loop
        started, release = asyncio.Event(), asyncio.Event()

        async def _gated_save(st: Any, saved: Any, **kwargs: Any) -> bool:
            async def _after_release() -> bool:
                await release.wait()
                return await real_save(st, saved, **kwargs)

            started.set()
            return await asyncio.shield(asyncio.ensure_future(_after_release()))

        monkeypatch.setattr(chat_folders, "save_slot_off_loop", _gated_save)
        clock.at = DUE
        state._flush_task = asyncio.ensure_future(session_snooze.wake_due_sessions(state))
        await async_wait_until(started.is_set, describe=lambda: "the wake save to start")
        # The write finishes only once the shutdown has cancelled the flush task.
        asyncio.get_running_loop().call_soon(release.set)
        await state.close_all_ws()
        assert len(_wake_notes(state)) == 1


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
        assert _save_slot_to_history(state, snoozed, force=True, snooze_override=(None, None))
        sibling.pinned = True
        assert _save_slot_to_history(state, sibling, force=True)
        # The message-less sibling saves by merge, which writes a cleared key as null.
        assert _line(state, snoozed).get("snoozed_until") is None

    @pytest.mark.asyncio
    async def test_a_wake_stays_recorded_through_a_sibling_save(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = self._pair(state)
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == ["chat-1-100"]
        sibling.pinned = True
        assert _save_slot_to_history(state, sibling, force=True)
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


async def _snooze_through_the_route(state, name: str, until: float | None) -> dict[str, Any]:
    """PATCH the snooze route as the dashboard user; the reply body."""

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
            assert resp.status == 200
            return await resp.json()
    finally:
        for fence in reversed(fences):
            fence.stop()


class TestSnoozeChangedOnAnotherTab:
    """Two live tabs on one transcript, both holding ``DUE``; one tab changes the snooze."""

    LATER = DUE + HOUR

    @staticmethod
    def _tabs(state):
        """The snoozed tab and a sibling seeded with the same due time."""
        sibling = state.get_or_create_slot("workflow-run1")
        sibling.linked_session_key = "dashboard:chat-1-100"
        snoozed = _snoozed(state, "chat-1-100")
        sibling.snoozed_until = DUE
        assert slot_history_key(sibling) == slot_history_key(snoozed)
        return snoozed, sibling

    @pytest.mark.asyncio
    async def test_extending_one_tab_moves_the_other_live_tab(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = self._tabs(state)
        patches: list[tuple[str, tuple[str, ...]]] = []
        monkeypatch.setattr(state, "push_slot_patch", lambda k, f: patches.append((k, tuple(f))))
        reply = await _snooze_through_the_route(state, "chat-1-100", self.LATER)
        assert reply["snoozed_until"] == self.LATER
        assert sibling.snoozed_until == self.LATER
        assert _line(state, snoozed)["snoozed_until"] == self.LATER
        assert ("workflow-run1", ("snoozed_until", "snooze_woke_at")) in patches
        assert not _wake_notes(state)

    @pytest.mark.asyncio
    async def test_a_stale_tab_does_not_wake_over_an_extension(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = self._tabs(state)
        await _snooze_through_the_route(state, "chat-1-100", self.LATER)
        sibling.snoozed_until = DUE  # a tab that missed the sync
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        assert not _wake_notes(state)
        assert _line(state, snoozed)["snoozed_until"] == self.LATER
        assert sibling.snoozed_until == self.LATER

    @pytest.mark.asyncio
    async def test_a_stale_tab_does_not_wake_after_an_unsnooze(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = self._tabs(state)
        await _snooze_through_the_route(state, "chat-1-100", None)
        assert sibling.snoozed_until is None
        sibling.snoozed_until = DUE  # a tab that missed the sync
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        assert not _wake_notes(state)
        assert _line(state, snoozed).get("snoozed_until") is None
        assert not _line(state, snoozed).get("snooze_woke_at")
        assert sibling.snoozed_until is None

    @pytest.mark.asyncio
    async def test_the_extended_pair_wakes_once_and_both_tabs_end_together(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        state = _state(tmp_path, monkeypatch)
        snoozed, sibling = self._tabs(state)
        await _snooze_through_the_route(state, "chat-1-100", self.LATER)
        clock.at = DUE
        assert await session_snooze.wake_due_sessions(state) == []
        clock.at = self.LATER
        assert len(await session_snooze.wake_due_sessions(state)) == 1
        assert await session_snooze.wake_due_sessions(state) == []
        assert len(_wake_notes(state)) == 1
        assert snoozed.snoozed_until is None and sibling.snoozed_until is None
        assert snoozed.snooze_woke_at == sibling.snooze_woke_at == self.LATER

    @pytest.mark.asyncio
    async def test_an_extension_survives_a_stale_tab_and_a_restart(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        state = _make_state(tmp_path / "sessions")
        snoozed, sibling = self._tabs(state)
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
        # And the real save that stages the clear (the unsnooze and the wake do)
        # drops it from the line on disk.
        slot.append("user", "again", ts="2026-01-01T00:01:00+00:00")
        slot.drain()
        assert _save_slot_to_history(state, slot, snooze_override=(None, None))
        assert "snoozed_until" not in _line(state, slot)

    @pytest.mark.asyncio
    async def test_a_woken_slot_saved_and_reloaded_stays_awake_and_never_wakes_again(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        state = _make_state(tmp_path / "sessions")
        slot = _snoozed(state, "chat-1-100")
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
        # The bell keeps the first wake's entry across the restart; no second one joins it.
        kept = len(_wake_notes(reloaded))
        clock.at = DUE + HOUR
        assert await session_snooze.wake_due_sessions(reloaded) == []
        assert len(_wake_notes(reloaded)) == kept <= 1

    @pytest.mark.asyncio
    async def test_a_snooze_survives_a_restart_and_a_due_time_passed_while_down_wakes_once(
        self, tmp_path, monkeypatch, clock
    ) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        seed = _make_state(tmp_path / "sessions")
        _snoozed(seed, "chat-1-100")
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
        assert len(_wake_notes(booted)) == 1
        assert booted._slots["chat-1-100"].snooze_woke_at == DUE + 6 * HOUR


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
