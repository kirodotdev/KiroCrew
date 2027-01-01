"""The slot signals that start or relay speculation: the loop-safe resumable-hint probe, the
slot-focused intent frame, and the cross-window slot-read relay.
"""

from __future__ import annotations

import asyncio
import json
import threading
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from eager_spawn_helpers import (  # noqa: F401 -- fixtures are used by name
    _cfg,
    _fresh_eager_spawn_sem,
    _isolate_armed_registry,
    _mock_state,
    _native_resume_cfg,
    _pin_prewarm_allowance,
    _prime,
)
from test_chat_send_echo_scope import _SLOT as _ECHO_SLOT
from test_chat_send_echo_scope import echo_state  # noqa: F401 -- fixture, used by name

from kiro_crew.dashboard import chat_runner
from kiro_crew.dashboard import slot_read_state as srs
from kiro_crew.dashboard.state import DashboardState, _ChatSlot
from kiro_crew.dashboard.ws import _handle_slot_read
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until


class TestResumableHint:
    """SessionMap.has_hint: the loop-safe membership probe."""

    @pytest.fixture
    def smap(self, tmp_path, monkeypatch):
        from kiro_crew.session_map import SessionMap

        sessions_dir = tmp_path / "kiro-sessions"
        sessions_dir.mkdir()
        monkeypatch.setattr("kiro_crew.session_map.config_dir", lambda: tmp_path)
        monkeypatch.setattr("kiro_crew.session_map._kiro_sessions_dir", lambda: sessions_dir)
        return SessionMap(), sessions_dir

    def test_hint_true_for_entry_even_without_files(self, smap):
        """The hint is membership only — a stale entry (files gone) still
        hints True. Callers tolerate the false positive: the pruning get()
        inside the resume path is the authority."""
        m, _ = smap
        m.set("dashboard:a", "sid-a")
        assert m.has_hint("dashboard:a") is True

    def test_hint_false_for_absent_key(self, smap):
        m, _ = smap
        assert m.has_hint("dashboard:missing") is False

    def test_hint_never_mutates_the_map(self, smap):
        """Unlike get(), has_hint must not prune or save — it runs on the
        event loop, and SessionMap is unlocked and loop-owned."""
        m, _ = smap
        m.set("dashboard:stale", "gone-sid")  # no session files exist
        assert m.has_hint("dashboard:stale") is True
        assert m.has_hint("dashboard:stale") is True  # still there — no prune
        assert m.get("dashboard:stale") is None  # get() DOES prune it
        assert m.has_hint("dashboard:stale") is False


class TestSlotFocusedFrame:
    """ws._handle_slot_focused: the slot-focused intent signal."""

    def _state(self, slot, *, has_session=False, resumable="prior-sid"):
        state = MagicMock(spec=DashboardState)
        state.get_slot = MagicMock(return_value=slot)
        state.sessions = MagicMock()
        state.sessions.has_session = MagicMock(return_value=has_session)
        state.sessions.resumable_hint = MagicMock(return_value=bool(resumable))
        return state

    @pytest.mark.asyncio
    async def test_resumable_focus_schedules_resume_prefetch(self):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        _prime(True)
        task = _handle_slot_focused(state, "t1", None, owner=True)
        assert task is not None
        assert slot._eager_spawn_task is task
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    def test_the_focus_prefetch_is_the_owners_return_to_the_chat(self):
        """It is the one eager start that says a person is about to wait on a re-open."""
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        with patch.object(chat_runner, "schedule_eager_spawn") as schedule:
            _handle_slot_focused(state, "t1", None, owner=True)
        schedule.assert_called_once_with(state, slot, allow_resume=True, focus_resume=True)

    def test_a_focus_frame_from_anyone_else_arms_nothing(self):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        with patch.object(chat_runner, "schedule_eager_spawn") as schedule:
            assert _handle_slot_focused(state, "t1", None, owner=False) is None
        schedule.assert_not_called()

    @pytest.mark.parametrize("agent,starts", [("kirocrew-guest", False), ("shop-helper", True)])
    def test_a_channel_guests_session_is_left_to_the_channel(self, agent, starts):
        """The channel refuses a guest whose session the tab started on another agent."""
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        slot.linked_session_key = f"whatsapp:{agent}:direct:447700900000@s.whatsapp.net"
        state = self._state(slot)
        with patch.object(chat_runner, "schedule_eager_spawn") as schedule:
            _handle_slot_focused(state, "t1", None, owner=True)
        assert schedule.called is starts

    @pytest.mark.asyncio
    async def test_focus_change_cancels_previous_prefetch(self):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slots = {"t1": _ChatSlot("t1"), "t2": _ChatSlot("t2")}
        state = self._state(slots["t1"])
        state.get_slot = MagicMock(side_effect=slots.get)
        _prime(True)
        first = _handle_slot_focused(state, "t1", None, owner=True)
        second = _handle_slot_focused(state, "t2", first, owner=True)
        assert first is not None and second is not None
        with pytest.raises(asyncio.CancelledError):
            await first
        second.cancel()
        with pytest.raises(asyncio.CancelledError):
            await second

    @pytest.mark.asyncio
    async def test_same_slot_reannounce_keeps_pending_prefetch(self):
        """A repeat frame (compose intent, window focus) must not restart the load."""
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        _prime(True)
        first = _handle_slot_focused(state, "t1", None, owner=True)
        again = _handle_slot_focused(state, "t1", first, owner=True)
        assert again is first
        assert slot._eager_spawn_task is first
        assert not first.cancelled()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first

    def test_a_chat_a_message_is_about_to_come_in_starts_without_the_wait(self):
        """The wait absorbs tab flipping; the chat a page opens on, or one a person
        types in, is no flip."""
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        with patch.object(chat_runner, "schedule_eager_spawn") as schedule:
            _handle_slot_focused(state, "t1", None, owner=True, at_once=True)
        schedule.assert_called_once_with(
            state, slot, allow_resume=True, focus_resume=True, debounce=0.0
        )

    def test_a_staggered_start_keeps_the_wait(self, monkeypatch):
        """After a wedge the gateway spreads its start out, so no chat's start comes sooner."""
        from kiro_crew.dashboard import cautious_boot, start_debounce
        from kiro_crew.dashboard.ws import _handle_slot_focused

        monkeypatch.setattr(
            cautious_boot, "_decision", cautious_boot.CautiousBootDecision(True, 2.0, "wedged")
        )
        slot = _ChatSlot("t1")
        state = self._state(slot)
        pending = MagicMock(done=lambda: False)
        with (
            patch.object(chat_runner, "schedule_eager_spawn", return_value=pending) as schedule,
            patch.object(start_debounce, "start_now") as start_now,
        ):
            _handle_slot_focused(state, "t1", None, owner=True, at_once=True)
            slot._eager_spawn_task = pending
            assert _handle_slot_focused(state, "t1", pending, owner=True, at_once=True) is pending
        schedule.assert_called_once_with(state, slot, allow_resume=True, focus_resume=True)
        start_now.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_typed_key_ends_the_wait_of_the_pending_prefetch(self, monkeypatch):
        """The load that is already pending goes on at once; it is not armed again."""
        from kiro_crew.dashboard import start_debounce
        from kiro_crew.dashboard.ws import _handle_slot_focused
        from kiro_crew.mcp_gateway import live_manager

        # The start stops at the boot's MCP hold, so it is seen past its wait and no further.
        monkeypatch.setattr(live_manager, "_BOOT_APPLY", asyncio.Event())
        monkeypatch.setattr(live_manager, "_BOOT_APPLY_DEADLINE", float("inf"))
        # Longer than the limit of the wait below, so only the key can end it.
        far = 10 * FALLBACK_TIMEOUT_SECS
        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", far)  # flake-ok: never slept
        slot = _ChatSlot("t1")
        state = self._state(slot)
        _prime(True)
        first = _handle_slot_focused(state, "t1", None, owner=True)
        await async_wait_until(lambda: first in start_debounce._waiting)
        assert _handle_slot_focused(state, "t1", first, owner=True) is first
        await asyncio.sleep(0)
        assert first in start_debounce._waiting, "a repeated look keeps the wait"

        assert _handle_slot_focused(state, "t1", first, owner=True, at_once=True) is first
        await async_wait_until(lambda: first not in start_debounce._waiting)
        # Past its wait there is nothing left to end, and the load is kept.
        assert _handle_slot_focused(state, "t1", first, owner=True, at_once=True) is first
        assert not first.done() and not first.cancelling()
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first

    @pytest.mark.asyncio
    async def test_a_key_read_before_the_start_took_a_step_ends_its_wait(self):
        """Both frames can lie in the socket's buffer, so the key comes before the wait."""
        from kiro_crew.dashboard import start_debounce

        async def _start() -> str:
            await start_debounce.wait_before_start(10 * FALLBACK_TIMEOUT_SECS)
            return "started"

        start = asyncio.create_task(_start())
        start_debounce.start_now(start)
        assert await await_until(start, what="the start") == "started"

    @pytest.mark.asyncio
    async def test_same_slot_reannounce_after_prefetch_done_rearms(self):
        """Reaped while focused: the earlier prefetch finished, a repeat frame re-arms."""
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        _prime(True)
        first = _handle_slot_focused(state, "t1", None, owner=True)
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        again = _handle_slot_focused(state, "t1", first, owner=True)
        assert again is not None and again is not first
        assert slot._eager_spawn_task is again
        again.cancel()
        with pytest.raises(asyncio.CancelledError):
            await again

    @pytest.mark.asyncio
    async def test_blur_cancels_and_schedules_nothing(self):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        _prime(True)
        pending = _handle_slot_focused(state, "t1", None, owner=True)
        result = _handle_slot_focused(state, None, pending, owner=True)
        assert result is None
        assert pending is not None
        with pytest.raises(asyncio.CancelledError):
            await pending

    @staticmethod
    async def _focus_until_starting(monkeypatch, slots):
        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
        state = _mock_state(slots["t1"])
        state.get_slot = MagicMock(side_effect=slots.get)
        state.sessions.has_session = MagicMock(return_value=False)
        started = asyncio.Event()
        finish = asyncio.Event()

        async def load(*_args, **_kwargs):
            started.set()
            await finish.wait()
            return MagicMock(), True, True

        state.sessions.get_or_create = AsyncMock(side_effect=load)
        _prime(True)
        from kiro_crew.dashboard.ws import _handle_slot_focused

        task = _handle_slot_focused(state, "t1", None, owner=True)
        assert task is not None
        await asyncio.wait_for(started.wait(), timeout=30.0)
        return state, task, finish

    @staticmethod
    async def _finish_load(slot, task, finish):
        finish.set()
        await asyncio.wait_for(task, timeout=30.0)
        assert not task.cancelled()
        assert not chat_runner.eager_spawn_is_starting(task)
        ttl = slot._prefetch_ttl_task
        assert ttl is not None and not ttl.done()
        ttl.cancel()
        with pytest.raises(asyncio.CancelledError):
            await ttl

    @pytest.mark.asyncio
    @pytest.mark.parametrize("next_focus", ["t2", None])
    async def test_focus_change_after_start_keeps_the_load(self, monkeypatch, next_focus):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slots = {"t1": _ChatSlot("t1"), "t2": _ChatSlot("t2")}
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            state, task, finish = await self._focus_until_starting(monkeypatch, slots)
            state.sessions.resumable_hint = MagicMock(return_value=False)
            _handle_slot_focused(state, next_focus, task, owner=True)
            assert not task.cancelling()
            await self._finish_load(slots["t1"], task, finish)

    @pytest.mark.asyncio
    async def test_refocus_while_starting_keeps_the_load(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slots = {"t1": _ChatSlot("t1"), "t2": _ChatSlot("t2")}
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            state, task, finish = await self._focus_until_starting(monkeypatch, slots)
            state.sessions.resumable_hint = MagicMock(side_effect=lambda key: key.endswith("t1"))
            assert _handle_slot_focused(state, "t2", task, owner=True) is None
            again = _handle_slot_focused(state, "t1", None, owner=True)
            assert again is task
            assert slots["t1"]._eager_spawn_task is task
            assert not task.cancelling()
            await self._finish_load(slots["t1"], task, finish)
            assert state.sessions.get_or_create.await_count == 1

    @pytest.mark.asyncio
    async def test_a_kept_start_stays_protected_while_another_window_focuses_it(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slots = {"t1": _ChatSlot("t1"), "t2": _ChatSlot("t2")}
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            state, task, finish = await self._focus_until_starting(monkeypatch, slots)
            state.sessions.resumable_hint = MagicMock(side_effect=lambda key: key.endswith("t1"))
            first_window = task
            second_window = _handle_slot_focused(state, "t1", None, owner=True)
            assert second_window is task
            first_window = _handle_slot_focused(state, "t2", first_window, owner=True)
            assert first_window is None
            assert task not in chat_runner._superseded_starts
            second_window = _handle_slot_focused(state, "t1", second_window, owner=True)
            assert second_window is task
            assert task not in chat_runner._superseded_starts
            assert _handle_slot_focused(state, None, second_window, owner=True) is None
            assert task in chat_runner._superseded_starts
            await self._finish_load(slots["t1"], task, finish)
        key = chat_runner.effective_session_key(slots["t1"])
        assert chat_runner._armed_prefetches[key] == 0

    @pytest.mark.asyncio
    async def test_a_kept_start_does_not_demote_a_newer_registration_of_its_key(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slots = {"t1": _ChatSlot("t1"), "t2": _ChatSlot("t2")}
        key = chat_runner.effective_session_key(slots["t1"])
        cap = chat_runner._cap_armed_prefetches
        replaced: list[object] = []

        async def cap_then_replace(sessions, new_key, *args, **kwargs):
            await cap(sessions, new_key, *args, **kwargs)
            if new_key == key and not replaced:
                await asyncio.create_task(cap(sessions, new_key))
                replaced.append(chat_runner._armed_prefetches[new_key])

        monkeypatch.setattr(chat_runner, "_cap_armed_prefetches", cap_then_replace)
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            state, task, finish = await self._focus_until_starting(monkeypatch, slots)
            state.sessions.resumable_hint = MagicMock(return_value=False)
            assert _handle_slot_focused(state, "t2", task, owner=True) is None
            assert task in chat_runner._superseded_starts
            await self._finish_load(slots["t1"], task, finish)
        assert len(replaced) == 1
        assert chat_runner._armed_prefetches[key] is replaced[0]
        assert task not in chat_runner._superseded_starts
        assert task not in chat_runner._start_registrations

    @pytest.mark.asyncio
    async def test_a_failed_start_is_not_kept_by_the_next_focus(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
        slot = _ChatSlot("t1")
        state = _mock_state(slot)
        state.get_slot = MagicMock(return_value=slot)
        state.sessions.has_session = MagicMock(return_value=False)
        started = asyncio.Event()
        fail = asyncio.Event()

        async def load(*_args, **_kwargs):
            started.set()
            await fail.wait()
            raise RuntimeError("spawn failed")

        state.sessions.get_or_create = AsyncMock(side_effect=load)
        _prime(True)
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            task = _handle_slot_focused(state, "t1", None, owner=True)
            assert task is not None
            await asyncio.wait_for(started.wait(), timeout=30.0)
            assert chat_runner.eager_spawn_is_starting(task)
            fail.set()
            await asyncio.wait_for(task, timeout=30.0)
            assert not chat_runner.eager_spawn_is_starting(task)
            again = _handle_slot_focused(state, "t1", task, owner=True)
            assert again is not task
            if again is not None:
                again.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await again

    @staticmethod
    async def _hold_every_permit(monkeypatch, slots):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
        monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: 3)
        state = _mock_state(slots["t1"])
        state.get_slot = MagicMock(side_effect=slots.get)
        state.sessions.has_session = MagicMock(return_value=False)
        starts: asyncio.Queue[str] = asyncio.Queue()
        finish = asyncio.Event()

        async def load(session_key, *_args, **_kwargs):
            starts.put_nowait(session_key)
            await finish.wait()
            return MagicMock(), True, True

        state.sessions.get_or_create = AsyncMock(side_effect=load)
        sem = chat_runner._eager_spawn_sem
        waiting: list[asyncio.Task] = []
        acquire = sem.acquire

        async def recording_acquire():
            if sem.locked():
                waiting.append(asyncio.current_task())
            return await acquire()

        monkeypatch.setattr(sem, "acquire", recording_acquire)
        _prime(True)
        first = _handle_slot_focused(state, "t1", None, owner=True)
        await asyncio.wait_for(starts.get(), timeout=30.0)
        second = _handle_slot_focused(state, "t2", first, owner=True)
        await asyncio.wait_for(starts.get(), timeout=30.0)
        assert chat_runner.eager_spawn_is_starting(first)
        assert chat_runner.eager_spawn_is_starting(second)
        assert sem.locked()
        return state, (first, second), second, starts, finish, waiting

    @staticmethod
    async def _settle(slots, tasks, finish):
        finish.set()
        for task in tasks:
            if task.cancelling():
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, timeout=30.0)
            else:
                await asyncio.wait_for(task, timeout=30.0)
        for slot in slots.values():
            ttl = getattr(slot, "_prefetch_ttl_task", None)
            if ttl is not None and not ttl.done():
                ttl.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(ttl, timeout=30.0)

    @pytest.mark.asyncio
    async def test_kept_starts_holding_every_permit_do_not_skip_the_focused_chat(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused
        from kiro_crew.start_priority import StartPriority

        slots = {key: _ChatSlot(key) for key in ("t1", "t2", "t3", "n")}
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            state, kept, prev, starts, finish, waiting = await self._hold_every_permit(
                monkeypatch, slots
            )
            third = _handle_slot_focused(state, "t3", prev, owner=True)
            new_chat = chat_runner.schedule_eager_spawn(
                state, slots["n"], start_priority=StartPriority.FOREGROUND, debounce=0.0
            )
            assert third is not None and new_chat is not None
            try:
                await async_wait_until(lambda: len(waiting) == 2 or third.done() or new_chat.done())
                assert not third.done()
                assert not new_chat.done()
                assert set(waiting) == {third, new_chat}
            finally:
                await self._settle(slots, (*kept, third, new_chat), finish)
            assert chat_runner._eager_spawn_sem._value == chat_runner._EAGER_SPAWN_MAX_CONCURRENT
            started = {
                await asyncio.wait_for(starts.get(), timeout=30.0),
                await asyncio.wait_for(starts.get(), timeout=30.0),
            }
            assert started == {
                chat_runner.effective_session_key(slots["t3"]),
                chat_runner.effective_session_key(slots["n"]),
            }

    @pytest.mark.asyncio
    async def test_a_kept_start_gives_its_allowance_back_to_the_focused_chat(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
        monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: 1)
        slots = {key: _ChatSlot(key) for key in ("t1", "t2")}
        keys = {name: chat_runner.effective_session_key(slot) for name, slot in slots.items()}
        state = _mock_state(slots["t1"])
        state.get_slot = MagicMock(side_effect=slots.get)
        state.sessions.has_session = MagicMock(return_value=False)
        starts: asyncio.Queue[str] = asyncio.Queue()
        finish = asyncio.Event()

        async def load(session_key, *_args, **_kwargs):
            starts.put_nowait(session_key)
            await finish.wait()
            return MagicMock(), True, True

        state.sessions.get_or_create = AsyncMock(side_effect=load)
        evict = chat_runner._evict_prefetches_beyond
        no_room: list[str | None] = []

        async def recording_evict(*args, **kwargs):
            made = await evict(*args, **kwargs)
            if not made:
                no_room.append(kwargs.get("keep"))
            return made

        monkeypatch.setattr(chat_runner, "_evict_prefetches_beyond", recording_evict)
        _prime(True)
        tasks: list[asyncio.Task] = []
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            try:
                first = _handle_slot_focused(state, "t1", None, owner=True)
                assert first is not None
                tasks.append(first)
                assert await asyncio.wait_for(starts.get(), timeout=30.0) == keys["t1"]
                second = _handle_slot_focused(state, "t2", first, owner=True)
                assert second is not None and second is not first
                tasks.append(second)
                assert not first.cancelling()
                await async_wait_until(lambda: keys["t2"] in no_room or second.done())
                assert not second.done()
                assert not chat_runner.eager_spawn_is_starting(second)
                finish.set()
                assert await asyncio.wait_for(starts.get(), timeout=30.0) == keys["t2"]
            finally:
                finish.set()
                await self._settle(slots, tasks, finish)
        state.sessions.remove_if_unclaimed.assert_awaited_once_with(keys["t1"])
        assert list(chat_runner._armed_prefetches) == [keys["t2"]]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "change", ["allowance", "fit", "hold", "running", "running_during_probe"]
    )
    async def test_a_focus_that_waited_rechecks_before_it_is_admitted(self, monkeypatch, change):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        allowance = [1]
        fit = [1]
        started: list[asyncio.Task] = []
        slots = {key: _ChatSlot(key) for key in ("t1", "t2")}

        def probe():
            if change == "running_during_probe" and started and started[0].done():
                slots["t2"].task = turn
            return allowance[0]

        monkeypatch.setattr(chat_runner, "_prewarm_allowance", probe)
        monkeypatch.setattr(chat_runner, "_prewarm_start_allowance", lambda: fit[0])
        keys = {name: chat_runner.effective_session_key(slot) for name, slot in slots.items()}
        evict = chat_runner._evict_prefetches_beyond
        no_room: list[str | None] = []

        async def recording_evict(*args, **kwargs):
            made = await evict(*args, **kwargs)
            if not made:
                no_room.append(kwargs.get("keep"))
            return made

        monkeypatch.setattr(chat_runner, "_evict_prefetches_beyond", recording_evict)
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            turn = asyncio.get_running_loop().create_future()
            state, first, finish = await self._focus_until_starting(monkeypatch, slots)
            started.append(first)
            second = _handle_slot_focused(state, "t2", first, owner=True)
            assert second is not None
            try:
                await async_wait_until(lambda: keys["t2"] in no_room or second.done())
                assert not second.done()
                if change == "allowance":
                    allowance[0] = 0
                elif change == "fit":
                    fit[0] = 0
                elif change == "hold":
                    monkeypatch.setattr(
                        chat_runner, "_pressure_hold_blocks_prewarm", lambda _state: True
                    )
                elif change == "running":
                    slots["t2"].task = turn
                    assert slots["t2"].running
                finish.set()
                await asyncio.wait_for(asyncio.gather(first, second), timeout=30.0)
            finally:
                finish.set()
                if not turn.done():
                    turn.set_result(None)
                await self._settle(slots, (first, second), finish)
        assert state.sessions.get_or_create.await_count == 1
        assert keys["t2"] not in chat_runner._armed_prefetches
        if change == "running_during_probe":
            assert slots["t2"].task is turn
            state.sessions.remove_if_unclaimed.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_background_start_does_not_wait_for_a_kept_start(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        monkeypatch.setattr(chat_runner, "_prewarm_allowance", lambda: 1)
        slots = {key: _ChatSlot(key) for key in ("t1", "t2", "n")}
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            state, task, finish = await self._focus_until_starting(monkeypatch, slots)
            state.sessions.resumable_hint = MagicMock(return_value=False)
            try:
                assert _handle_slot_focused(state, "t2", task, owner=True) is None
                assert task in chat_runner._superseded_starts
                background = chat_runner.schedule_eager_spawn(state, slots["n"], debounce=0.0)
                assert background is not None
                await asyncio.wait_for(background, timeout=30.0)
                assert not task.done()
            finally:
                await self._finish_load(slots["t1"], task, finish)
        assert state.sessions.get_or_create.await_count == 1

    @pytest.mark.asyncio
    async def test_a_focus_waiting_for_a_permit_is_cancelled_by_the_next_focus(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slots = {key: _ChatSlot(key) for key in ("t1", "t2", "t3")}
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            state, kept, prev, starts, finish, waiting = await self._hold_every_permit(
                monkeypatch, slots
            )
            third = _handle_slot_focused(state, "t3", prev, owner=True)
            assert third is not None
            try:
                await async_wait_until(lambda: third in waiting or third.done())
                assert not chat_runner.eager_spawn_is_starting(third)
                assert _handle_slot_focused(state, None, third, owner=True) is None
                assert third.cancelling()
            finally:
                await self._settle(slots, (*kept, third), finish)
            assert third.cancelled()
            assert starts.empty()
            assert chat_runner._eager_spawn_sem._value == chat_runner._EAGER_SPAWN_MAX_CONCURRENT

    @pytest.mark.asyncio
    async def test_a_focus_after_a_cancelled_waiter_gets_a_permit_and_runs(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slots = {key: _ChatSlot(key) for key in ("t1", "t2", "t3", "t4")}
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            state, kept, prev, starts, finish, waiting = await self._hold_every_permit(
                monkeypatch, slots
            )
            third = _handle_slot_focused(state, "t3", prev, owner=True)
            assert third is not None
            fourth = None
            try:
                await async_wait_until(lambda: third in waiting or third.done())
                assert not third.done()
                fourth = _handle_slot_focused(state, "t4", third, owner=True)
                assert fourth is not None and fourth is not third
                assert third.cancelling()
                await async_wait_until(lambda: fourth in waiting or fourth.done())
                assert not fourth.done()
            finally:
                await self._settle(slots, (*kept, third, *([fourth] if fourth else [])), finish)
            assert third.cancelled()
            assert not fourth.cancelled()
            assert await asyncio.wait_for(starts.get(), timeout=30.0) == (
                chat_runner.effective_session_key(slots["t4"])
            )
            assert starts.empty()
            assert chat_runner._eager_spawn_sem._value == chat_runner._EAGER_SPAWN_MAX_CONCURRENT

    @pytest.mark.asyncio
    async def test_live_session_schedules_nothing(self):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot, has_session=True)
        assert _handle_slot_focused(state, "t1", None, owner=True) is None

    @pytest.mark.asyncio
    async def test_non_resumable_slot_spawns_nothing(self, monkeypatch):
        """A non-resumable key never creates a session from the focus path.
        The probe is the loop-safe in-memory HINT (no disk, no pruning — the
        pruning ``resumable_sid`` lookup must not run off-loop against the
        unlocked, loop-owned SessionMap); the spawn task re-checks it after
        the debounce, and fresh eager spawn stays owned by the
        create/project/agent signals."""
        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
        slot = _ChatSlot("t1")
        state = _mock_state(slot)
        state.sessions.resumable_hint = MagicMock(return_value=False)
        with patch.object(chat_runner.KiroCrewConfig, "load", _cfg(True)):
            await chat_runner._eager_spawn(state, slot, allow_resume=True)
        assert chat_runner._armed_prefetches == {}
        state.sessions.get_or_create.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_non_resumable_focus_preserves_pending_fresh_spawn(self):
        """Creating a slot focuses it, so the focus frame lands right behind
        the create signal. schedule_eager_spawn keeps ONE task per slot —
        routing a non-resumable focus through it would cancel the
        create-armed FRESH spawn and then no-op, silently gutting fresh eager
        spawn for every new slot. The handler must check the hint itself and
        leave the pending task untouched."""
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot, resumable=None)
        fresh = asyncio.get_running_loop().create_future()
        pending = asyncio.ensure_future(fresh)
        slot._eager_spawn_task = pending
        try:
            result = _handle_slot_focused(state, "t1", None, owner=True)
            assert result is None
            assert slot._eager_spawn_task is pending
            assert not pending.cancelled()
        finally:
            fresh.set_result(None)
            # The set_result() above releases the task. The ceiling only names a hang.
            _done, still_pending = await asyncio.wait({pending}, timeout=30.0)
            assert not still_pending, "pending fresh spawn task did not finish"
            pending.result()

    @pytest.mark.asyncio
    async def test_resumable_focus_keeps_a_pending_reload_respawn(self):
        """The composer sends this frame when the person clicks into it or
        types, which after a reload is the moment before they send. Re-arming
        would cancel the reload's respawn (mid-load, possibly) and restart it at
        the debounce as a BACKGROUND prefetch with no outcome row."""
        from kiro_crew.dashboard.ws import _handle_slot_focused
        from kiro_crew.start_priority import StartPriority

        slot = _ChatSlot("t1")
        state = self._state(slot)
        _prime(True)
        # Reload-shaped: a resume start whose reload waits on its end.
        respawn = chat_runner.schedule_eager_spawn(
            state,
            slot,
            allow_resume=True,
            start_priority=StartPriority.FOREGROUND,
            on_ended=lambda _failure: None,
        )
        assert respawn is not None
        try:
            # A frame from a socket with no prefetch of its own, then a repeat.
            first = _handle_slot_focused(state, "t1", None, owner=True)
            again = _handle_slot_focused(state, "t1", first, owner=True)
            assert (first, again) == (None, None)
            assert slot._eager_spawn_task is respawn
            assert not respawn.cancelled()
            # Not this socket's: its blur leaves the respawn alone too.
            assert _handle_slot_focused(state, None, again, owner=True) is None
            assert not respawn.cancelled()
        finally:
            respawn.cancel()
            with pytest.raises(asyncio.CancelledError):
                await respawn

    @pytest.mark.asyncio
    async def test_a_starting_reload_respawn_is_not_adopted_by_a_focus(self, monkeypatch):
        from kiro_crew.dashboard.ws import _handle_slot_focused
        from kiro_crew.start_priority import StartPriority

        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
        slot = _ChatSlot("t1")
        state = _mock_state(slot)
        state.sessions.has_session = MagicMock(return_value=False)
        started = asyncio.Event()
        finish = asyncio.Event()

        async def load(*_args, **_kwargs):
            started.set()
            await finish.wait()
            return MagicMock(), True, True

        state.sessions.get_or_create = AsyncMock(side_effect=load)
        _prime(True)
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            respawn = chat_runner.schedule_eager_spawn(
                state,
                slot,
                allow_resume=True,
                start_priority=StartPriority.FOREGROUND,
                on_ended=lambda _failure: None,
            )
            assert respawn is not None
            try:
                await asyncio.wait_for(started.wait(), timeout=30.0)
                assert chat_runner.eager_spawn_is_starting(respawn)
                assert _handle_slot_focused(state, "t1", None, owner=True) is None
                assert slot._eager_spawn_task is respawn
                assert not respawn.cancelling()
            finally:
                finish.set()
                await asyncio.wait_for(respawn, timeout=30.0)
                ttl = getattr(slot, "_prefetch_ttl_task", None)
                if ttl is not None and not ttl.done():
                    ttl.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await ttl

    @pytest.mark.asyncio
    async def test_a_second_windows_focus_rearms_the_first_windows_prefetch(self):
        """Two windows on one slot. Window B's focus re-arms the prefetch window
        A's focus armed, and B tracks it. A's blur then cancels only the task A
        armed, so the slot B shows keeps one pending load. Keeping A's prefetch
        instead would leave B tracking nothing, and A's blur would cancel the
        slot's only load with none re-armed."""
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        _prime(True)
        window_a = _handle_slot_focused(state, "t1", None, owner=True)
        assert window_a is not None
        window_b = _handle_slot_focused(state, "t1", None, owner=True)
        try:
            assert window_b is not None and window_b is not window_a
            assert slot._eager_spawn_task is window_b
            assert _handle_slot_focused(state, None, window_a, owner=True) is None
            with pytest.raises(asyncio.CancelledError):
                await window_a
            assert slot._eager_spawn_task is window_b
            assert not window_b.done()
        finally:
            if window_b is not None:
                window_b.cancel()
                await asyncio.gather(window_b, return_exceptions=True)

    @pytest.mark.asyncio
    async def test_resumable_focus_replaces_a_pending_fresh_spawn(self):
        """Only a pending RESUME start is kept: an agent switch arms a fresh
        start, which a resumable key refuses, so the focus still re-arms it as
        the resume prefetch."""
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        _prime(True)
        fresh = chat_runner.schedule_eager_spawn(state, slot)
        assert fresh is not None
        prefetch = _handle_slot_focused(state, "t1", None, owner=True)
        assert prefetch is not None and prefetch is not fresh
        assert slot._eager_spawn_task is prefetch
        with pytest.raises(asyncio.CancelledError):
            await fresh
        prefetch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await prefetch

    @pytest.mark.asyncio
    async def test_running_turn_schedules_nothing(self):
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        # slot.running derives from slot.task being a live task.
        _turn = asyncio.get_running_loop().create_future()
        _task = asyncio.ensure_future(_turn)
        slot.task = _task
        state = self._state(slot)
        try:
            assert _handle_slot_focused(state, "t1", None, owner=True) is None
        finally:
            _turn.set_result(None)
            # The set_result() above releases the task. The ceiling only names a hang.
            _done, still_pending = await asyncio.wait({_task}, timeout=30.0)
            assert not still_pending, "running turn task did not finish"
            _task.result()

    @pytest.mark.asyncio
    async def test_non_owner_socket_schedules_nothing_and_cancels_nothing(self):
        """An app-scoped socket must not start owner-session processes or
        cancel another arm's prefetch — the frame is ignored entirely."""
        from kiro_crew.dashboard.ws import _handle_slot_focused

        slot = _ChatSlot("t1")
        state = self._state(slot)
        _prime(True)
        pending = _handle_slot_focused(state, "t1", None, owner=True)
        result = _handle_slot_focused(state, "t1", pending, owner=False)
        assert result is pending  # passed through untouched
        assert pending is not None and not pending.cancelled()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending

    @pytest.mark.asyncio
    async def test_failed_speculative_load_leaves_nothing_behind(self):
        """A speculative resume whose load fell back is rejected BEFORE
        registration (SpeculativeResumeRefused): no claimable fallback session
        ever exists, so there is nothing to remove, no TTL to arm, and no
        semaphore to release — the first real message creates and maps the
        fallback itself with the normal F2 recovery."""
        slot = _ChatSlot("t1")
        state = _mock_state(slot)
        state.sessions.get_or_create = AsyncMock(
            side_effect=chat_runner.SpeculativeResumeRefused("dashboard:t1")
        )
        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            await chat_runner._eager_spawn(state, slot, allow_resume=True)
        state.sessions.remove_if_unclaimed.assert_not_awaited()
        state.sessions.remove.assert_not_awaited()
        state.sessions.release.assert_not_called()
        assert getattr(slot, "_prefetch_ttl_task", None) is None


class TestSocketCloseKeepsStartingPrefetch:
    @staticmethod
    async def _serve_one_focus(state, slot, monkeypatch, *, close_when, frames=({},)):
        """One socket that sends *frames*, each on top of a focus on *slot*."""
        from aiohttp import WSMessage, WSMsgType

        from kiro_crew.dashboard import ws as dashboard_ws
        from kiro_crew.dashboard.handlers import source_providers

        class Request(dict):
            def __init__(self) -> None:
                super().__init__({"user": "socket-owner", "app": "", "is_dashboard_user": True})
                self.app = {"state": state}

        monkeypatch.setattr(state, "owner_id", "socket-owner")
        sent = [json.dumps({"type": "slot_focused", "slot": slot.key, **f}) for f in frames]

        class FakeWebSocket(dict):
            closed = False
            __hash__ = object.__hash__

            def __init__(self) -> None:
                super().__init__()
                self.frames = [WSMessage(WSMsgType.TEXT, text, None) for text in sent]

            async def prepare(self, request) -> None:
                return None

            async def send_str(self, payload: str) -> None:
                return None

            async def send_json(self, payload: dict) -> None:
                return None

            def __aiter__(self):
                return self

            async def __anext__(self):
                if self.frames:
                    return self.frames.pop(0)
                await close_when()
                raise StopAsyncIteration

        monkeypatch.setattr(dashboard_ws, "_check_ws_origin", lambda request: None)
        monkeypatch.setattr(
            dashboard_ws, "LagTolerantWebSocketResponse", lambda **kwargs: FakeWebSocket()
        )
        monkeypatch.setattr(source_providers, "schedule_check_refresh", MagicMock())
        monkeypatch.setattr(source_providers, "schedule_visibility_refresh", MagicMock())
        await asyncio.wait_for(dashboard_ws.api_ws(Request()), timeout=30.0)

    @staticmethod
    def _resumable(state, monkeypatch, load):
        monkeypatch.setattr(state.sessions, "has_session", MagicMock(return_value=False))
        monkeypatch.setattr(state.sessions, "resumable_hint", MagicMock(return_value=True))
        monkeypatch.setattr(state.sessions, "get_or_create", AsyncMock(side_effect=load))
        monkeypatch.setattr(state.sessions, "release", MagicMock())
        _prime(True)

    @pytest.mark.asyncio
    async def test_socket_close_after_start_keeps_the_load(
        self, echo_state, monkeypatch  # noqa: F811
    ):
        state = echo_state
        slot = state.get_slot(_ECHO_SLOT)
        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", 0)
        started = asyncio.Event()
        finish = asyncio.Event()

        async def load(*_args, **_kwargs):
            started.set()
            await finish.wait()
            return MagicMock(), True, True

        self._resumable(state, monkeypatch, load)

        async def close_when_started():
            await asyncio.wait_for(started.wait(), timeout=30.0)

        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            await self._serve_one_focus(state, slot, monkeypatch, close_when=close_when_started)
            task = slot._eager_spawn_task
            assert task is not None
            assert not task.cancelling()
            await TestSlotFocusedFrame._finish_load(slot, task, finish)

    @pytest.mark.asyncio
    async def test_socket_close_during_the_debounce_cancels_the_load(
        self, echo_state, monkeypatch  # noqa: F811
    ):
        state = echo_state
        slot = state.get_slot(_ECHO_SLOT)
        monkeypatch.setattr(chat_runner, "_EAGER_SPAWN_DEBOUNCE_SECS", FALLBACK_TIMEOUT_SECS)
        load = AsyncMock(return_value=(MagicMock(), True, True))
        self._resumable(state, monkeypatch, load)

        async def close_when_armed():
            await async_wait_until(lambda: getattr(slot, "_eager_spawn_task", None) is not None)

        with patch.object(chat_runner.KiroCrewConfig, "load", _native_resume_cfg()):
            await self._serve_one_focus(state, slot, monkeypatch, close_when=close_when_armed)
            task = slot._eager_spawn_task
            assert task is not None
            assert not chat_runner.eager_spawn_is_starting(task)
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, timeout=30.0)
            assert task.cancelled()
            load.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "frames,at_once",
        [
            # A page connects before it knows its chat, then names it.
            ([{"slot": None, "announce": True}, {}], [True]),
            # A look at another chat, or back at this one, waits.
            ([{}, {}], [True, False]),
            ([{}, {"announce": True}], [True, True]),
            ([{}, {"typing": True}], [True, True]),
            # Only a JSON true counts, as for every other mark on a frame.
            ([{}, {"typing": 1}], [True, False]),
        ],
    )
    async def test_which_frames_start_the_session_without_the_wait(
        self, echo_state, monkeypatch, frames, at_once  # noqa: F811
    ):
        state = echo_state
        slot = state.get_slot(_ECHO_SLOT)
        self._resumable(state, monkeypatch, AsyncMock())
        schedule = MagicMock(return_value=None)
        monkeypatch.setattr(chat_runner, "schedule_eager_spawn", schedule)

        async def close_when_armed():
            await async_wait_until(lambda: schedule.call_count == len(at_once))

        await self._serve_one_focus(
            state, slot, monkeypatch, close_when=close_when_armed, frames=frames
        )
        waits = [c.kwargs.get("debounce") for c in schedule.call_args_list]
        assert waits == [0.0 if now else None for now in at_once]


class TestSlotReadFrame:
    """ws._handle_slot_read: relay the read to every owner window at once, as
    before the store, then send a ``stored`` echo once the disk holds it.
    """

    def _state(self):
        return MagicMock(spec=DashboardState)

    _relay = staticmethod(lambda ts, **kw: call("slot_read", {"slot": "t1", "read_ts": ts, **kw}))

    def test_owner_read_broadcasts_to_owner_clients(self):
        from kiro_crew.dashboard.ws import _handle_slot_read

        state = self._state()
        assert _handle_slot_read(state, "t1", owner=True) is True
        state.broadcast_ws_owners.assert_called_once_with("slot_read", {"slot": "t1"})

    def _loaded_state(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
        monkeypatch.setattr(srs, "SAVE_DELAY_SECONDS", 0)
        state = self._state()
        reads = srs.read_state_of(state)
        reads.adopt("2026-09-01T00:00:00Z", {})
        return state, reads

    @pytest.mark.asyncio
    async def test_the_relay_goes_out_at_once_and_the_stored_echo_after_the_write(
        self, tmp_path, monkeypatch
    ):
        state, reads = self._loaded_state(tmp_path, monkeypatch)
        assert _handle_slot_read(state, "t1", "2026-09-10T00:00:00Z", owner=True) is True
        assert state.broadcast_ws_owners.call_args_list == [self._relay("2026-09-10T00:00:00Z")]
        assert reads.row_read_ts("t1") is None
        await await_until(reads._save_task)
        assert srs.load_stored(srs.store_path(tmp_path))[1] == {"t1": "2026-09-10T00:00:00Z"}
        assert state.broadcast_ws_owners.call_args_list == [
            self._relay("2026-09-10T00:00:00Z"),
            self._relay("2026-09-10T00:00:00Z", stored=True),
        ]
        assert reads.row_read_ts("t1") == "2026-09-10T00:00:00Z"

    @pytest.mark.asyncio
    async def test_an_older_read_relays_as_sent_and_echoes_the_newer_stored_time(
        self, tmp_path, monkeypatch
    ):
        state, reads = self._loaded_state(tmp_path, monkeypatch)
        _handle_slot_read(state, "t1", "2026-09-10T00:00:05+00:00", owner=True)
        await await_until(reads._save_task)
        state.broadcast_ws_owners.reset_mock()
        _handle_slot_read(state, "t1", "2026-09-10T00:00:01+00:00", owner=True)
        assert state.broadcast_ws_owners.call_args_list == [
            self._relay("2026-09-10T00:00:01+00:00"),
            self._relay("2026-09-10T00:00:05+00:00", stored=True),
        ]

    @pytest.mark.asyncio
    async def test_a_failed_write_still_relays_but_sends_no_stored_echo_until_the_resend(
        self, tmp_path, monkeypatch
    ):
        state, reads = self._loaded_state(tmp_path, monkeypatch)
        real_save = srs.save
        monkeypatch.setattr(srs, "save", MagicMock(side_effect=OSError("disk full")))
        _handle_slot_read(state, "t1", "2026-09-10T00:00:00Z", owner=True)
        await await_until(reads._save_task)
        assert state.broadcast_ws_owners.call_args_list == [self._relay("2026-09-10T00:00:00Z")]
        assert reads.row_read_ts("t1") is None

        monkeypatch.setattr(srs, "save", real_save)
        state.broadcast_ws_owners.reset_mock()
        _handle_slot_read(state, "t1", "2026-09-10T00:00:00Z", owner=True)
        await await_until(reads._save_task)
        assert state.broadcast_ws_owners.call_args_list == [
            self._relay("2026-09-10T00:00:00Z"),
            self._relay("2026-09-10T00:00:00Z", stored=True),
        ]

    @pytest.mark.asyncio
    async def test_a_read_during_a_write_gets_its_own_write(self, tmp_path, monkeypatch):
        state, reads = self._loaded_state(tmp_path, monkeypatch)
        entered, release = threading.Event(), threading.Event()
        writes: list[dict[str, str]] = []

        def held_save(path, epoch, saved):
            writes.append(dict(saved))
            if len(writes) == 1:
                entered.set()
                assert release.wait(30)

        monkeypatch.setattr(srs, "save", held_save)
        _handle_slot_read(state, "t1", "2026-09-10T00:00:00Z", owner=True)
        await async_wait_until(entered.is_set)
        _handle_slot_read(state, "t1", "2026-09-10T00:00:09Z", owner=True)
        release.set()
        await await_until(reads._save_task)
        assert writes == [{"t1": "2026-09-10T00:00:00Z"}, {"t1": "2026-09-10T00:00:09Z"}]
        assert state.broadcast_ws_owners.call_args_list == [
            self._relay("2026-09-10T00:00:00Z"),
            self._relay("2026-09-10T00:00:09Z"),
            self._relay("2026-09-10T00:00:09Z", stored=True),
        ]

    @pytest.mark.asyncio
    async def test_a_read_before_the_load_relays_at_once_and_echoes_after_it(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: tmp_path)
        state = self._state()
        _handle_slot_read(state, "t1", "2026-09-10T00:00:00Z", owner=True)
        assert state.broadcast_ws_owners.call_args_list == [self._relay("2026-09-10T00:00:00Z")]
        await srs.load_read_state_after_listen(state)
        assert state.broadcast_ws_owners.call_args_list == [
            self._relay("2026-09-10T00:00:00Z"),
            self._relay("2026-09-10T00:00:00Z", stored=True),
        ]

    def test_junk_read_watermark_is_dropped_but_frame_relays(self):
        """A bad watermark degrades to a watermark-less relay (receivers apply
        their conservative default) rather than dropping the read gesture."""
        from kiro_crew.dashboard.ws import _handle_slot_read

        for junk in (42, "", "x" * 65, {"ts": "y"}):
            state = self._state()
            assert _handle_slot_read(state, "t1", junk, owner=True) is True
            state.broadcast_ws_owners.assert_called_once_with("slot_read", {"slot": "t1"})

    def test_an_unparseable_watermark_relays_as_sent_and_is_never_stored(self):
        state = self._state()
        assert _handle_slot_read(state, "t1", "not a time", owner=True) is True
        state.broadcast_ws_owners.assert_called_once_with(
            "slot_read", {"slot": "t1", "read_ts": "not a time"}
        )
        assert srs.read_state_of(state).reads == {}

    def test_non_owner_frame_is_ignored(self):
        """An app-scoped socket must not clear the user's badges."""
        from kiro_crew.dashboard.ws import _handle_slot_read

        state = self._state()
        assert _handle_slot_read(state, "t1", owner=False) is False
        state.broadcast_ws_owners.assert_not_called()

    def test_junk_slot_keys_are_ignored(self):
        from kiro_crew.dashboard.ws import _handle_slot_read

        state = self._state()
        for junk in (None, "", 42, {"slot": "x"}, "k" * 513):
            assert _handle_slot_read(state, junk, owner=True) is False
        state.broadcast_ws_owners.assert_not_called()

    def test_deleted_slot_key_still_relays(self):
        """No liveness check on purpose: a read of a just-deleted slot must
        still clear stale badges in other windows (their unread drain only
        prunes keys missing from a later slots snapshot)."""
        from kiro_crew.dashboard.ws import _handle_slot_read

        state = self._state()
        state.get_slot = MagicMock(return_value=None)
        assert _handle_slot_read(state, "gone", owner=True) is True
        state.broadcast_ws_owners.assert_called_once_with("slot_read", {"slot": "gone"})
