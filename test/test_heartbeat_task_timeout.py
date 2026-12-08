"""Tests for the heartbeat per-task timeout + session teardown (F3).

An unattended heartbeat turn can block on a human-approval wait with no human
present. Without a bound, a single non-allowlisted tool approval would freeze the
whole heartbeat subsystem up to the 2h approval window. ``_heartbeat_task`` wraps
``stream_and_collect`` in ``asyncio.wait_for(timeout=HEARTBEAT_TASK_TIMEOUT_SECS)``
and, on timeout, resets the heartbeat session (killing the lingering turn/process)
before releasing it, returning a graceful incomplete result instead of crashing.

Per-task ``finally`` only releases the per-key semaphore (NOT reset) — concurrent
``asyncio.gather``'d sibling tasks share ``HEARTBEAT_KEY`` and a per-task reset
would tear down a session a sibling is still using.  Cycle-end recycle is
handled separately by ``SessionManager.recycle_heartbeat`` (called once via
``HeartbeatService.on_cycle_end``).
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

import kiro_crew.slack.gateway as gw_mod
from kiro_crew.heartbeat import HEARTBEAT_TASK_TIMEOUT_SECS
from kiro_crew.session import HEARTBEAT_KEY


def _make_orchestrator():
    """GatewayOrchestrator with the minimal wiring _heartbeat_task touches."""
    orch = gw_mod.GatewayOrchestrator.__new__(gw_mod.GatewayOrchestrator)

    sessions = MagicMock()
    client = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    sessions.reset = AsyncMock()
    sessions.release = MagicMock()
    orch.sessions = sessions

    ctx_builder = MagicMock()
    ctx_builder.build_message = MagicMock(return_value=("full message", None))
    ctx_builder.hooks = MagicMock()
    ctx_builder.memory = MagicMock()
    # The heartbeat's store resolver reads the builder's conversation log, and an
    # auto-created mock attribute is not one.
    ctx_builder.conversation_log = None
    orch.ctx_builder = ctx_builder

    orch.consolidator = None
    # Heartbeat now uses ``_heartbeat_approval`` (scoped allowlist) directly,
    # but the interactive helper is still patched on the orchestrator surface
    # for any test that wants to swap it out.
    orch._interactive_approval = MagicMock(return_value=AsyncMock())
    orch._heartbeat_approval = AsyncMock(return_value=True)
    orch._deliver_result = AsyncMock()
    return orch, sessions


async def _capture_task(orch):
    """Run _init_heartbeat with HeartbeatService.start stubbed; return on_task."""
    started = {}

    async def _fake_start(self):
        started["on_task"] = self._on_task

    orig_start = gw_mod.HeartbeatService.start
    gw_mod.HeartbeatService.start = _fake_start  # type: ignore[assignment]
    try:
        await orch._init_heartbeat()
    finally:
        gw_mod.HeartbeatService.start = orig_start  # type: ignore[assignment]
    return started["on_task"]


class TestHeartbeatTaskTimeout:
    @pytest.mark.asyncio()
    async def test_timeout_resets_and_releases_session(self, monkeypatch):
        orch, sessions = _make_orchestrator()

        # stream_and_collect hangs forever — simulates blocking on an approval
        # wait with no human present.
        async def _hang(*args, **kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(gw_mod, "stream_and_collect", _hang)
        # Force the wait_for deadline to fire immediately instead of after 30 min.

        async def _fast_wait_for(awaitable, timeout):
            # Close the never-resolving coroutine to avoid "never awaited" noise
            # and raise the timeout the production code handles.
            if asyncio.iscoroutine(awaitable):
                awaitable.close()
            raise asyncio.TimeoutError

        monkeypatch.setattr(gw_mod.asyncio, "wait_for", _fast_wait_for)

        on_task = await _capture_task(orch)

        result = await on_task("do a thing", "")

        # In-flight turn torn down via reset on the heartbeat key — once, in the
        # except branch only. The finally branch must not reset: cycle-end
        # recycle belongs to SessionManager.recycle_heartbeat, invoked once after
        # asyncio.gather completes rather than per task.
        sessions.reset.assert_awaited_once_with(HEARTBEAT_KEY)
        sessions.release.assert_called_once_with(HEARTBEAT_KEY)
        # Graceful incomplete result mentions the deadline; loop not wedged.
        assert str(HEARTBEAT_TASK_TIMEOUT_SECS) in result
        assert "timed out" in result.lower()
        # No delivery suppression error — _deliver_result still invoked.
        orch._deliver_result.assert_awaited_once()

    @pytest.mark.asyncio()
    async def test_timeout_does_not_wedge_when_reset_fails(self, monkeypatch):
        """A failing reset is swallowed; release still runs so the loop continues."""
        orch, sessions = _make_orchestrator()
        sessions.reset = AsyncMock(side_effect=RuntimeError("reset boom"))

        async def _hang(*args, **kwargs):
            await asyncio.Event().wait()

        monkeypatch.setattr(gw_mod, "stream_and_collect", _hang)

        async def _fast_wait_for(awaitable, timeout):
            if asyncio.iscoroutine(awaitable):
                awaitable.close()
            raise asyncio.TimeoutError

        monkeypatch.setattr(gw_mod.asyncio, "wait_for", _fast_wait_for)

        on_task = await _capture_task(orch)
        result = await on_task("do a thing", "")

        # The except-branch reset raises; the exception is swallowed so the
        # loop continues and the graceful timeout result is still returned.
        # No second reset in finally (per-task reset removed — cycle-end
        # recycle is handled by SessionManager.recycle_heartbeat).
        sessions.reset.assert_awaited_once_with(HEARTBEAT_KEY)
        sessions.release.assert_called_once_with(HEARTBEAT_KEY)
        assert "timed out" in result.lower()

    @pytest.mark.asyncio()
    async def test_success_path_does_not_reset(self, monkeypatch):
        """A normal (non-hanging) turn never resets the session.

        Per-task reset was removed — concurrent asyncio.gather'd sibling tasks
        share HEARTBEAT_KEY and a per-task reset would tear down a session a
        sibling is still using.  Cycle-end recycle is handled by
        SessionManager.recycle_heartbeat (invoked once via
        HeartbeatService.on_cycle_end after gather completes).
        """
        orch, sessions = _make_orchestrator()

        async def _ok(*args, **kwargs):
            return "all good"

        monkeypatch.setattr(gw_mod, "stream_and_collect", _ok)

        on_task = await _capture_task(orch)
        result = await on_task("do a thing", "")

        # Success path takes neither the except-branch reset nor a finally
        # reset.  Only release runs.
        sessions.reset.assert_not_awaited()
        sessions.release.assert_called_once_with(HEARTBEAT_KEY)
        assert result == "all good"

    @pytest.mark.asyncio()
    async def test_heartbeat_turn_is_built_non_interactive(self, monkeypatch):
        """No user reads a heartbeat turn live, so it carries no [OPTIONS:] guidance."""
        orch, _sessions = _make_orchestrator()

        async def _ok(*args, **kwargs):
            return "all good"

        monkeypatch.setattr(gw_mod, "stream_and_collect", _ok)

        on_task = await _capture_task(orch)
        await on_task("do a thing", "")

        assert orch.ctx_builder.build_message.call_args.kwargs.get("interactive") is False


class TestHeartbeatTaskKeptWhenNotFinished:
    """A timed-out, refused or silent task is not finished, so it stays in HEARTBEAT.md."""

    @pytest.mark.asyncio()
    async def test_timed_out_task_is_kept_and_its_notice_says_so(self, monkeypatch):
        from kiro_crew.heartbeat import _should_keep

        orch, _sessions = _make_orchestrator()

        async def _fast_wait_for(awaitable, timeout):
            if asyncio.iscoroutine(awaitable):
                awaitable.close()
            raise asyncio.TimeoutError

        monkeypatch.setattr(gw_mod.asyncio, "wait_for", _fast_wait_for)
        on_task = await _capture_task(orch)
        result = await on_task("watch the deploy", "")

        assert _should_keep(result) is True
        orch._deliver_result.assert_awaited_once()
        delivered = orch._deliver_result.await_args.args[2]
        assert "runs again next beat" in delivered
        assert "HEARTBEAT_KEEP" not in delivered

    @pytest.mark.asyncio()
    async def test_task_refused_by_fair_admission_is_kept(self, monkeypatch):
        import kiro_crew.shared_crew.turn_gate as turn_gate
        from kiro_crew.heartbeat import _should_keep

        orch, _sessions = _make_orchestrator()

        async def _refuse(work, **kwargs):
            work.close()
            return None

        monkeypatch.setattr(turn_gate, "run_admitted", _refuse)
        on_task = await _capture_task(orch)

        assert _should_keep(await on_task("watch the deploy", "")) is True
        orch._deliver_result.assert_not_awaited()

    @pytest.mark.asyncio()
    @pytest.mark.parametrize("reply", ["", " \n\t "])
    async def test_empty_reply_is_kept_and_its_notice_says_so(self, monkeypatch, reply):
        from kiro_crew.heartbeat import _should_keep

        orch, _sessions = _make_orchestrator()

        async def _silent(*args, **kwargs):
            return reply

        monkeypatch.setattr(gw_mod, "stream_and_collect", _silent)
        on_task = await _capture_task(orch)
        result = await on_task("watch the deploy", "")

        assert _should_keep(result) is True
        orch._deliver_result.assert_awaited_once()
        delivered = orch._deliver_result.await_args.args[2]
        assert "wrote no reply" in delivered
        assert "runs again next beat" in delivered
        assert "HEARTBEAT_KEEP" not in delivered

    @pytest.mark.asyncio()
    @pytest.mark.parametrize("stop", ["max_turn_requests", "max_tokens", "refusal", "cancelled"])
    async def test_turn_cut_short_with_text_is_kept_and_delivers_the_text(self, monkeypatch, stop):
        from types import SimpleNamespace

        from kiro_crew.heartbeat import _should_keep

        orch, _sessions = _make_orchestrator()

        async def _cut(*args, on_complete=None, **kwargs):
            on_complete(SimpleNamespace(stop_reason=stop))
            return "half an answer"

        monkeypatch.setattr(gw_mod, "stream_and_collect", _cut)
        on_task = await _capture_task(orch)
        result = await on_task("watch the deploy", "")

        assert _should_keep(result) is True
        orch._deliver_result.assert_awaited_once()
        delivered = orch._deliver_result.await_args.args[2]
        assert f"stopped early ({stop})" in delivered
        assert "runs again next beat" in delivered
        assert "half an answer" in delivered
        assert "HEARTBEAT_KEEP" not in delivered

    @pytest.mark.asyncio()
    @pytest.mark.parametrize("stop", ["end_turn", "", None])
    async def test_turn_without_a_failed_stop_is_still_removed(self, monkeypatch, stop):
        from types import SimpleNamespace

        from kiro_crew.heartbeat import _should_keep

        orch, _sessions = _make_orchestrator()

        async def _finish(*args, on_complete=None, **kwargs):
            if stop is not None:
                on_complete(SimpleNamespace(stop_reason=stop))
            return "all clear"

        monkeypatch.setattr(gw_mod, "stream_and_collect", _finish)
        on_task = await _capture_task(orch)
        result = await on_task("watch the deploy", "")

        assert _should_keep(result) is False
        assert "stopped early" not in orch._deliver_result.await_args.args[2]

    @pytest.mark.asyncio()
    async def test_finished_task_is_still_removed(self, monkeypatch):
        from kiro_crew.heartbeat import _should_keep

        orch, _sessions = _make_orchestrator()

        async def _ok(*args, **kwargs):
            return "done, all clear"

        monkeypatch.setattr(gw_mod, "stream_and_collect", _ok)
        on_task = await _capture_task(orch)

        assert _should_keep(await on_task("watch the deploy", "")) is False
