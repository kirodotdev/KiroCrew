"""Unit tests for AcpSessionProvider — the AcpSessionHandle → LLMProvider adapter."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from kiro_crew.acp.client import AcpProcessDied
from kiro_crew.acp.runtime import AcpRuntimeDead
from kiro_crew.acp.session_handle import AcpSessionHandle, WatchdogSettings
from kiro_crew.acp.session_provider import AcpSessionProvider
from kiro_crew.acp.types import (
    METHOD_SESSION_UPDATE,
    STOP_REASON_CANCEL_UNACKED,
    STOP_REASON_CANCELLED,
    AcpEvent,
    AcpPromptStats,
    JsonRpcMessage,
)
from kiro_crew.providers.acp import AcpProvider
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, await_until


def _make_handle(
    session_id: str = "test-session-1",
    is_turn_active: bool = False,
    context_pct: float = 42.0,
    context_used: int = 5000,
    context_window: int = 200000,
) -> MagicMock:
    """Create a mock AcpSessionHandle with configurable defaults."""
    handle = MagicMock()
    handle.session_id = session_id
    handle.memory_mode = "persistent"
    handle.is_turn_active = is_turn_active
    handle.last_prompt_stats = AcpPromptStats(
        context_pct=context_pct,
        context_used_tokens=context_used,
        context_window_tokens=context_window,
    )
    handle.destroy = AsyncMock()
    handle.approve_tool = AsyncMock()
    handle.reject_tool = AsyncMock()
    handle.cancel = AsyncMock()
    handle.wait_turn_done = AsyncMock(return_value=True)
    handle.cancel_went_unacked = False
    return handle


def _make_runtime(alive: bool = True, acp_backend: str = "") -> MagicMock:
    """Create a mock AcpRuntime.

    ``acp_backend`` mirrors the real constructor's default (kiro), because the
    provider's ``backend`` delegates to it rather than returning a constant.
    """
    runtime = MagicMock()
    runtime.is_alive.return_value = alive
    runtime._process = MagicMock(returncode=None if alive else 1)
    runtime._last_activity = 0.0
    runtime.acp_backend = acp_backend
    return runtime


class TestAcpSessionProviderBasic:
    """Basic property and lifecycle tests."""

    def test_session_id(self):
        handle = _make_handle(session_id="abc-123")
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.session_id == "abc-123"

    def test_context_usage_pct(self):
        handle = _make_handle(context_pct=55.5)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.context_usage_pct() == 55.5

    def test_context_usage_unknown_is_false_while_pct_is_measured(self):
        handle = _make_handle(context_pct=55.5)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.context_usage_unknown() is False

    def test_context_usage_unknown_after_in_place_compaction(self):
        """A compaction zeroes the percentage; the adapter must pass "unknown"
        through so a threshold consumer does not read the session as brand new."""
        handle = _make_handle(context_pct=91.0)
        handle.last_prompt_stats.reset_after_compaction()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.context_usage_pct() == 0.0
        assert provider.context_usage_unknown() is True

    def test_context_window_tokens(self):
        handle = _make_handle(context_window=128000)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.context_window_tokens() == 128000

    def test_context_used_tokens(self):
        handle = _make_handle(context_used=7500)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.context_used_tokens() == 7500

    def test_is_alive_delegates_to_runtime(self):
        handle = _make_handle()
        runtime = _make_runtime(alive=True)
        provider = AcpSessionProvider(handle, runtime)
        assert provider.is_alive() is True

        runtime.is_alive.return_value = False
        assert provider.is_alive() is False

    def test_is_process_alive(self):
        handle = _make_handle()
        runtime = _make_runtime(alive=True)
        provider = AcpSessionProvider(handle, runtime)
        assert provider.is_process_alive() is True

    def test_exit_code_running(self):
        handle = _make_handle()
        runtime = _make_runtime(alive=True)
        provider = AcpSessionProvider(handle, runtime)
        assert provider.exit_code is None

    def test_exit_code_dead(self):
        handle = _make_handle()
        runtime = _make_runtime(alive=False)
        runtime._process.returncode = 137
        provider = AcpSessionProvider(handle, runtime)
        assert provider.exit_code == 137


class TestAcpSessionProviderLifecycle:
    """Start/shutdown lifecycle tests."""

    @pytest.mark.asyncio
    async def test_start_is_noop(self):
        handle = _make_handle()
        runtime = _make_runtime()
        # An owning provider, because start() is deliberately NOT where the
        # runtime lease is taken.
        provider = AcpSessionProvider(handle, runtime, owns_runtime=True)
        await provider.start()
        assert provider._runtime_lease is None
        assert handle.mock_calls == []
        assert runtime.mock_calls == []

    @pytest.mark.asyncio
    async def test_shutdown_handles_destroy_error(self):
        handle = _make_handle()
        handle.destroy = AsyncMock(side_effect=Exception("pipe broken"))
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        assert await provider.shutdown() is None
        assert handle.destroy.await_args_list == [call()]
        assert runtime.kill.call_count == 0

    @staticmethod
    def _real_handle(runtime: MagicMock, *, turn_active: bool):
        """A real handle whose cancel runs; destroy is replaced so no transcript is unlinked."""
        import asyncio

        from kiro_crew.acp.session_handle import AcpSessionHandle

        runtime.send_notification = AsyncMock()
        handle = AcpSessionHandle("sA", asyncio.Queue(), runtime)
        if turn_active:
            handle._turn_done.clear()
        cancelled_at_destroy: list[bool] = []
        handle.destroy = AsyncMock(
            side_effect=lambda: cancelled_at_destroy.append(handle._cancelled)
        )
        return handle, cancelled_at_destroy

    @pytest.mark.asyncio
    async def test_shutdown_idle_subagent_does_not_cancel(self):
        # No in-flight turn → nothing to cancel; just destroy the handle.
        runtime = _make_runtime()
        handle, cancelled_at_destroy = self._real_handle(runtime, turn_active=False)
        provider = AcpSessionProvider(handle, runtime, owns_runtime=False)

        await provider.shutdown()
        assert handle._cancelled is False
        assert cancelled_at_destroy == [False]
        assert runtime.kill.call_count == 0

    @pytest.mark.asyncio
    async def test_shutdown_active_subagent_cancels_then_destroys(self):
        # Reaping a session-sharing subagent mid-turn must CANCEL the turn (so
        # the abandoned prompt stops burning credits / wedging the shared
        # runtime) but must NOT kill the runtime (co-tenants keep running).
        runtime = _make_runtime()
        handle, cancelled_at_destroy = self._real_handle(runtime, turn_active=True)
        provider = AcpSessionProvider(handle, runtime, owns_runtime=False)

        await provider.shutdown()
        assert handle._cancelled is True
        assert handle.is_turn_active is False
        assert cancelled_at_destroy == [True]
        assert runtime.kill.call_count == 0

    @pytest.mark.asyncio
    async def test_shutdown_active_subagent_destroys_even_if_cancel_fails(self):
        # A failed/hung cancel must not block handle teardown.
        handle = _make_handle(is_turn_active=True)
        handle.cancel = AsyncMock(side_effect=Exception("runtime unresponsive"))
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime, owns_runtime=False)

        assert await provider.shutdown() is None
        assert handle.cancel.await_count == 1
        assert handle.destroy.await_args_list == [call()]
        assert runtime.kill.call_count == 0

    @pytest.mark.asyncio
    async def test_shutdown_owns_runtime_kills_runtime(self):
        # Parent session owns the runtime → kill the whole process, no per-session
        # cancel/destroy dance.
        from kiro_crew import runtime_ownership as ro

        ro._reset_for_tests()
        handle = _make_handle(is_turn_active=True)
        runtime = _make_runtime()
        runtime.kill = AsyncMock()
        provider = AcpSessionProvider(handle, runtime, owns_runtime=True)
        try:
            await provider.acquire_runtime_lease()
            assert ro.table().leases_on_runtime(runtime) == 1

            await provider.shutdown()
            # The owner gives up its lease before it kills, so the kill gate lets it through.
            assert provider._runtime_lease is None
            assert ro.table().leases_on_runtime(runtime) == 0
        finally:
            ro._reset_for_tests()
        assert runtime.kill.await_args_list == [call(expected=True, reason="provider shutdown")]
        assert handle.destroy.await_count == 0
        assert handle.cancel.await_count == 0


class TestAcpSessionProviderStream:
    """Streaming (prompt) tests."""

    @pytest.mark.asyncio
    async def test_stream_yields_events(self):
        handle = _make_handle()
        events = [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="Hello "),
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="world"),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
        ]

        async def mock_prompt(msg):
            for e in events:
                yield e

        handle.prompt = mock_prompt
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        collected = []
        async for event in provider.stream("test message"):
            collected.append(event)

        assert len(collected) == 3
        assert collected[0].kind == EVENT_TEXT_CHUNK
        assert collected[0].text == "Hello "
        assert collected[2].kind == EVENT_COMPLETE

    @pytest.mark.asyncio
    async def test_stream_forwards_explicit_transport_timeout(self):
        handle = _make_handle()
        seen: list[tuple[str, float | None]] = []

        async def mock_prompt(message, timeout=None):
            seen.append((message, timeout))
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

        handle.prompt = mock_prompt
        provider = AcpSessionProvider(handle, _make_runtime())

        events = [event async for event in provider.stream("long run", timeout=21660.0)]

        assert [event.kind for event in events] == [EVENT_COMPLETE]
        assert seen == [("long run", 21660.0)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("writes", [True, False])
    async def test_prompts_written_counts_a_turn_cancelled_after_its_write(self, writes):
        """A caller's timeout cancels the turn mid-stream; a prompt that already
        went out is still counted, and one that never left is not."""
        handle = _make_handle()
        handle.prompts_written = 3
        never = asyncio.Event()

        async def mock_prompt(message):
            if writes:
                handle.prompts_written += 1
            await never.wait()
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

        handle.prompt = mock_prompt
        provider = AcpSessionProvider(handle, _make_runtime())

        async def consume() -> None:
            async for _ in provider.stream("report"):
                pass

        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(consume(), timeout=0.05)

        assert provider.prompts_written == (1 if writes else 0)

    @pytest.mark.asyncio
    async def test_prompts_written_counts_a_turn_whose_stream_was_never_closed(self):
        """A caller cancelled while it awaits its own work (a permission answer)
        leaves the stream suspended at a ``yield``. The exception it is handling
        still references that frame, so nothing has closed the stream when it
        reads the count; a prompt already written must show anyway."""
        handle = _make_handle()
        handle.prompts_written = 0

        async def mock_prompt(message):
            handle.prompts_written += 1
            yield AcpEvent(kind="permission_request", text="run tool?")
            yield AcpEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")

        handle.prompt = mock_prompt
        provider = AcpSessionProvider(handle, _make_runtime())
        stream = provider.stream("report")
        never = asyncio.Event()

        async def consume() -> None:
            async for _ in stream:
                await never.wait()

        try:
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(consume(), timeout=0.05)

            assert provider.prompts_written == 1
        finally:
            await stream.aclose()
        assert provider.prompts_written == 1

    @pytest.mark.asyncio
    async def test_stream_command_routes_through_handle_stream_command(self):
        """Slash commands go through the handle's NATIVE commands/execute path,
        never through prompt() — a prompt round-trip would hand the command to
        the model, which summarizes kiro-cli's output instead of returning it."""
        handle = _make_handle()
        events = [
            AcpEvent(kind=EVENT_TEXT_CHUNK, text="13 tools"),
            AcpEvent(kind=EVENT_COMPLETE, stop_reason=""),
        ]
        seen_commands: list[str] = []

        async def mock_stream_command(command):
            seen_commands.append(command)
            for e in events:
                yield e

        async def mock_prompt(msg):  # pragma: no cover — must never run
            raise AssertionError("stream_command must not route through prompt()")
            yield  # make it a generator

        handle.stream_command = mock_stream_command
        handle.prompt = mock_prompt
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        collected = [e async for e in provider.stream_command("/tools")]

        assert seen_commands == ["/tools"]
        assert [e.kind for e in collected] == [EVENT_TEXT_CHUNK, EVENT_COMPLETE]
        assert collected[0].text == "13 tools"

    @pytest.mark.asyncio
    async def test_stream_command_translates_runtime_dead(self):
        """Runtime death mid-command stays inside the AcpError hierarchy
        (AcpProcessDied), mirroring stream()'s translation."""

        async def dead_stream_command(command):
            raise AcpRuntimeDead("runtime died")
            yield  # make it a generator

        handle = _make_handle()
        handle.stream_command = dead_stream_command
        runtime = _make_runtime()
        runtime.saw_not_logged_in = lambda: False
        provider = AcpSessionProvider(handle, runtime)

        with pytest.raises(AcpProcessDied):
            async for _ in provider.stream_command("/tools"):
                pass


class TestAcpSessionProviderToolApproval:
    """Tool approval/rejection tests."""

    @pytest.mark.asyncio
    async def test_approve_tool_once(self):
        handle = _make_handle()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        handle.approve_tool.return_value = True

        assert await provider.approve_tool("req-42") is True
        assert handle.approve_tool.await_args_list == [call("req-42", option_id="allow_once")]

    @pytest.mark.asyncio
    async def test_approve_tool_always(self):
        handle = _make_handle()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        handle.approve_tool.return_value = True

        assert await provider.approve_tool("req-99", always=True) is True
        assert handle.approve_tool.await_args_list == [call("req-99", option_id="allow_always")]

    @pytest.mark.asyncio
    async def test_reject_tool(self):
        import asyncio

        from kiro_crew.acp.session_handle import AcpSessionHandle

        # codex records a denial on the handle; an approve would not.
        runtime = _make_runtime(acp_backend="codex")
        runtime.send_response = AsyncMock()
        handle = AcpSessionHandle("sA", asyncio.Queue(), runtime)
        handle._permission_options["req-7"] = {"reject": "deny"}
        provider = AcpSessionProvider(handle, runtime)

        await provider.reject_tool("req-7")
        assert "req-7" not in handle._permission_options
        assert handle._turn_steering_denied is True


class TestAcpSessionProviderCancel:
    """Cancel operation tests."""

    @pytest.mark.asyncio
    async def test_cancel_no_turn(self):
        handle = _make_handle(is_turn_active=False)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        result = await provider.cancel()
        assert result == "no_turn"
        handle.cancel.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cancel_active_turn(self):
        handle = _make_handle(is_turn_active=True)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        result = await provider.cancel()
        assert result == "acked"
        handle.cancel.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_cancel_with_timeout_acked(self):
        handle = _make_handle(is_turn_active=True)
        handle.wait_turn_done = AsyncMock(return_value=True)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        result = await provider.cancel(wait_ack_timeout=5.0)
        assert result == "acked"
        handle.wait_turn_done.assert_awaited_once_with(timeout=5.0)

    @pytest.mark.asyncio
    async def test_cancel_with_timeout_expired(self):
        handle = _make_handle(is_turn_active=True)
        handle.wait_turn_done = AsyncMock(return_value=False)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        result = await provider.cancel(wait_ack_timeout=1.0)
        assert result == "timeout"

    @pytest.mark.asyncio
    async def test_cancel_runtime_dead(self):
        handle = _make_handle(is_turn_active=True)
        handle.cancel = AsyncMock(side_effect=AcpRuntimeDead("dead"))
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        result = await provider.cancel()
        assert result == "error"

    @pytest.mark.asyncio
    async def test_cancel_unexpected_error(self):
        handle = _make_handle(is_turn_active=True)
        handle.cancel = AsyncMock(side_effect=RuntimeError("oops"))
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        result = await provider.cancel()
        assert result == "error"


_PROMPT_REQ_ID = 7


def _chunk_frame() -> JsonRpcMessage:
    """One streamed text chunk of the in-flight turn, as the runtime routes it."""
    return JsonRpcMessage(
        method=METHOD_SESSION_UPDATE,
        params={
            "sessionId": "sA",
            "update": {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": "still working "},
            },
        },
    )


def _stopper(via: str, session_provider: AcpSessionProvider) -> AcpSessionProvider | AcpProvider:
    """The provider a Stop calls ``cancel`` on.

    ``session_provider`` is a shared-runtime session reached directly (a
    sub-agent run); ``acp_provider`` is the chat's ``AcpProvider``, whose client
    is that session provider once startup has finished.
    """
    if via == "session_provider":
        return session_provider
    with patch("kiro_crew.providers.acp.AcpClient"):
        wrapper = AcpProvider()
    wrapper._client = session_provider  # type: ignore[assignment]
    return wrapper


_STOP_ENTRY_POINTS = pytest.mark.parametrize("via", ["session_provider", "acp_provider"])


class TestAcpSessionProviderCancelOverRealHandle:
    """``cancel`` over a real ``AcpSessionHandle`` whose dispatch loop is running.

    The runtime is a double; the handle, its cancel and its dispatch loop are
    the shipped code, so the outcome the provider reports is the one a Stop
    reads, through either provider a Stop reaches the session by.
    """

    @staticmethod
    def _turn_in_flight() -> tuple[AcpSessionHandle, MagicMock, asyncio.Queue]:
        queue: asyncio.Queue = asyncio.Queue()
        runtime = _make_runtime()
        runtime.send_notification = AsyncMock()
        handle = AcpSessionHandle("sA", queue, runtime)
        handle._turn_done.clear()
        return handle, runtime, queue

    @staticmethod
    async def _consume(handle: AcpSessionHandle) -> list[AcpEvent]:
        return [ev async for ev in handle._dispatch_events(_PROMPT_REQ_ID, 30.0)]

    @_STOP_ENTRY_POINTS
    @pytest.mark.asyncio
    async def test_turn_ended_on_the_unacked_cancel_terminal_is_a_timeout(self, via):
        """The agent streams on and never answers the cancel; the dispatch loop
        ends the turn on its own unacked terminal before the provider's wait
        starts. That wait then finds the turn done, and the provider must still
        answer ``timeout``: nothing ended the turn on the agent."""
        handle, runtime, queue = self._turn_in_flight()

        async def frames_flow_until_the_loop_gives_up(method, params):
            # The cancel write takes the whole grace window and the agent keeps
            # streaming meanwhile: the write returns only once the dispatch loop
            # has ended the turn itself. Ageing the cancel's own stamp by the
            # grace is that slow write, without a short window or a clock patch.
            # The streamed frame wakes the loop, whose next pass finds the grace
            # spent and ends the turn.
            handle._cancel_ts -= handle._cancel_grace_secs
            queue.put_nowait(_chunk_frame())
            await await_until(handle._turn_done, what="the unacked-cancel terminal")

        runtime.send_notification.side_effect = frames_flow_until_the_loop_gives_up
        consumer = asyncio.create_task(self._consume(handle))
        provider = _stopper(via, AcpSessionProvider(handle, runtime))

        outcome = await provider.cancel(wait_ack_timeout=FALLBACK_TIMEOUT_SECS)
        events = await await_until(consumer, what="the dispatch loop's terminal")

        assert events[-1].kind == EVENT_COMPLETE
        assert events[-1].stop_reason == STOP_REASON_CANCEL_UNACKED
        assert outcome == "timeout"

    @_STOP_ENTRY_POINTS
    @pytest.mark.asyncio
    async def test_agent_answering_the_prompt_cancelled_is_acked(self, via):
        """The agent answers the cancelled prompt itself: that is the ack."""
        handle, runtime, queue = self._turn_in_flight()

        async def agent_acks(method, params):
            queue.put_nowait(
                JsonRpcMessage(id=_PROMPT_REQ_ID, result={"stopReason": STOP_REASON_CANCELLED})
            )

        runtime.send_notification.side_effect = agent_acks
        consumer = asyncio.create_task(self._consume(handle))
        provider = _stopper(via, AcpSessionProvider(handle, runtime))

        outcome = await provider.cancel(wait_ack_timeout=FALLBACK_TIMEOUT_SECS)
        events = await await_until(consumer, what="the dispatch loop's terminal")

        assert events[-1].stop_reason == STOP_REASON_CANCELLED
        assert outcome == "acked"

    @pytest.mark.asyncio
    async def test_next_turn_does_not_inherit_the_unacked_ending(self):
        """The unacked mark belongs to the turn it ended: the next prompt's
        reset clears it, so that turn's acked Stop is not read as unconfirmed."""
        handle, runtime, queue = self._turn_in_flight()
        handle._turn_done.set()
        handle._cancel_unacked = True

        async def answer_prompt(method, params, **_kw):
            queue.put_nowait(JsonRpcMessage(id=8, result={"stopReason": "end_turn"}))
            return 8

        runtime.send_request = AsyncMock(side_effect=answer_prompt)
        events = [ev async for ev in handle.prompt("next turn", timeout=FALLBACK_TIMEOUT_SECS)]

        assert events[-1].kind == EVENT_COMPLETE
        assert handle.cancel_went_unacked is False


class TestAcpSessionProviderErrorPropagation:
    """Tests for error propagation through the adapter."""

    @pytest.mark.asyncio
    async def test_stream_propagates_acp_process_died(self):
        """When runtime dies mid-prompt, AcpProcessDied propagates to caller."""
        from kiro_crew.acp.client import AcpProcessDied

        handle = _make_handle()

        async def dying_prompt(msg):
            yield AcpEvent(kind=EVENT_TEXT_CHUNK, text="partial ")
            raise AcpProcessDied("Runtime process died during prompt")

        handle.prompt = dying_prompt
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)

        collected = []
        with pytest.raises(AcpProcessDied, match="Runtime process died"):
            async for event in provider.stream("test"):
                collected.append(event)

        # Should have received the partial chunk before dying
        assert len(collected) == 1
        assert collected[0].text == "partial "

    @pytest.mark.asyncio
    async def test_stream_propagates_runtime_dead(self):
        """When the handle raises AcpRuntimeDead, stream() TRANSLATES it to
        AcpProcessDied (parity with AcpClient) so chat_runner's handlers catch
        it -- AcpRuntimeDead (an AcpRuntimeError, NOT an AcpError) would
        otherwise escape uncaught. Auth-expiry -> AcpAuthRequired is covered by
        TestAcpSessionProviderRound4Parity."""
        from kiro_crew.acp.client import AcpProcessDied

        handle = _make_handle()

        async def dead_prompt(msg):
            raise AcpRuntimeDead("runtime is dead")
            yield  # noqa: unreachable — makes this an async generator

        handle.prompt = dead_prompt
        runtime = _make_runtime()
        runtime.saw_not_logged_in = lambda: False  # not an auth failure
        provider = AcpSessionProvider(handle, runtime)

        with pytest.raises(AcpProcessDied):
            async for _ in provider.stream("test"):
                pass

    def test_touch_activity_updates_runtime(self):
        """touch_activity refreshes the runtime's _last_activity timestamp."""
        handle = _make_handle()
        runtime = _make_runtime()
        runtime._last_activity = 0.0
        provider = AcpSessionProvider(handle, runtime)

        provider.touch_activity()
        assert runtime._last_activity > 0.0

    def test_touch_activity_stamps_its_own_handle(self):
        """The keepalive also reaches this session's handle, the clock the
        tool-stall watchdog reads (the runtime clock is process-wide)."""
        import asyncio

        from kiro_crew.acp.session_handle import AcpSessionHandle

        runtime = _make_runtime()
        handle = AcpSessionHandle("test-session-1", asyncio.Queue(), runtime)
        provider = AcpSessionProvider(handle, runtime)

        provider.touch_activity()

        assert handle._keepalive_ts > 0.0


class TestAcpSessionProviderClientCompat:
    """Tests for the AcpClient-compatible API surface."""

    def test_backend_is_empty_for_kiro(self):
        """backend reports empty string for a kiro runtime (not claude)."""
        handle = _make_handle()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.backend == ""

    def test_backend_reports_the_runtimes_backend(self):
        """Delegated, not constant.

        This provider replaces the placeholder AcpClient on
        ``AcpProvider._client`` once startup finishes, so it is the only place
        a started provider's backend can still be read. Returning kiro
        unconditionally would persist every KAS session under the kiro label.
        """
        handle = _make_handle()
        runtime = _make_runtime(acp_backend="kas")
        provider = AcpSessionProvider(handle, runtime)
        assert provider.backend == "kas"

    def test_cwd_reports_the_sessions_bound_dir_not_the_shared_runtimes(self):
        """A shared runtime carries sessions opened against different projects.

        The task runtime is started once in workspace A; a task session then opens against
        B. Answering with the runtime's directory reports a workspace this session never
        bound, so reuse validation reads it as moved and evicts a live session -- losing
        its conversation for failing to be somewhere it never was.
        """
        handle = _make_handle()
        # A folder as the host spells it: the cwd a session was opened on.
        handle._bound_cwd = str(Path("/workspaces/b"))
        runtime = _make_runtime()
        runtime._work_dir = Path("/workspaces/a")
        provider = AcpSessionProvider(handle, runtime)
        assert provider.cwd == handle._bound_cwd, (
            "the session bound to B must report B; reporting the runtime's A evicts it "
            f"on every project-scoped claim; got {provider.cwd!r}"
        )

    def test_cwd_falls_back_to_the_runtime_when_no_bound_dir_was_recorded(self):
        """A handle predating the record is the single-session case, where they agree."""
        handle = _make_handle()
        handle._bound_cwd = ""
        runtime = _make_runtime()
        runtime._work_dir = Path("/workspaces/a")
        provider = AcpSessionProvider(handle, runtime)
        assert provider.cwd == str(Path("/workspaces/a"))

    def test_has_active_turn(self):
        """has_active_turn is a METHOD (parity with AcpClient) delegating to
        handle.is_turn_active. Callers invoke it with () -- a @property here
        caused 'TypeError: bool object is not callable' on the kiro path."""
        handle = _make_handle(is_turn_active=True)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert callable(provider.has_active_turn)
        assert provider.has_active_turn() is True

        handle.is_turn_active = False
        assert provider.has_active_turn() is False

    @pytest.mark.asyncio
    async def test_ensure_ready_alive(self):
        """ensure_ready succeeds when runtime is alive."""
        handle = _make_handle()
        runtime = _make_runtime(alive=True)
        provider = AcpSessionProvider(handle, runtime)
        assert await provider.ensure_ready() is None
        runtime.is_alive.assert_called_once_with()

    @pytest.mark.asyncio
    async def test_ensure_ready_dead_raises(self):
        """ensure_ready raises within the AcpError hierarchy (AcpProcessDied) when
        the runtime is dead -- R6: NOT the raw AcpRuntimeError, so callers that
        catch AcpError (chat_runner) see it instead of hitting `except Exception`."""
        from kiro_crew.acp.client import AcpProcessDied

        handle = _make_handle()
        runtime = _make_runtime(alive=False)
        runtime.saw_not_logged_in = lambda: False
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpProcessDied):
            await provider.ensure_ready()

    def test_is_responsive(self):
        """is_responsive delegates to handle.is_responsive."""
        handle = _make_handle()
        handle.is_responsive = lambda t=600.0: True
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.is_responsive() is True

    @pytest.mark.asyncio
    async def test_send_command(self):
        """send_command delegates to handle.send_command."""
        handle = _make_handle()
        handle.send_command = AsyncMock(return_value="done")
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        result = await provider.send_command("/compact")
        handle.send_command.assert_awaited_once_with("/compact", None)
        assert result == "done"

    @pytest.mark.asyncio
    async def test_send_command_with_args(self):
        """send_command passes args to handle."""
        handle = _make_handle()
        handle.send_command = AsyncMock(return_value="ok")
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        result = await provider.send_command("/effort", {"level": "high"})
        handle.send_command.assert_awaited_once_with("/effort", {"level": "high"})
        assert result == "ok"

    @pytest.mark.asyncio
    async def test_set_config_option(self):
        """set_config_option delegates to handle."""
        handle = _make_handle()
        handle.set_config_option = AsyncMock()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert await provider.set_config_option("effort", "high") is None
        assert handle.set_config_option.await_args_list == [call("effort", "high")]

    @pytest.mark.asyncio
    async def test_wait_for_compaction(self):
        """wait_for_compaction delegates to handle."""
        handle = _make_handle()
        handle.wait_for_compaction = AsyncMock(
            return_value={"type": "completed", "summary": "reduced to 50%"}
        )
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        result = await provider.wait_for_compaction()
        assert result == {"type": "completed", "summary": "reduced to 50%"}

    def test_model_property(self):
        """_model property reads from handle.model."""
        handle = _make_handle()
        handle.model = "opus-4"
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider._model == "opus-4"

    def test_model_setter(self):
        """_model setter writes to handle._model."""
        handle = _make_handle()
        handle._model = ""
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        provider._model = "sonnet-4"
        assert handle._model == "sonnet-4"

    def test_work_dir(self):
        """_work_dir reads from runtime._work_dir."""
        handle = _make_handle()
        runtime = _make_runtime()
        from pathlib import Path

        runtime._work_dir = Path("/home/user/workspace")
        provider = AcpSessionProvider(handle, runtime)
        assert provider._work_dir == Path("/home/user/workspace")

    def test_permission_mode_always_empty(self):
        """_permission_mode is always empty string for kiro."""
        handle = _make_handle()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider._permission_mode == ""
        # Setter is a no-op
        provider._permission_mode = "auto"
        assert provider._permission_mode == ""

    def test_supports_permission_mode_always_false(self):
        """supports_permission_mode always returns False for kiro."""
        handle = _make_handle()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.supports_permission_mode("auto") is False

    def test_acp_config_options(self):
        """acp_config_options returns handle.config_options."""
        handle = _make_handle()
        handle.config_options = [{"id": "effort", "options": []}]
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.acp_config_options == [{"id": "effort", "options": []}]

    def test_available_models(self):
        """available_models returns handle.available_models."""
        handle = _make_handle()
        handle.available_models = [{"id": "opus-4", "name": "Claude Opus 4"}]
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.available_models() == [{"id": "opus-4", "name": "Claude Opus 4"}]

    def test_get_valid_effort_levels(self):
        """get_valid_effort_levels delegates to handle."""
        handle = _make_handle()
        handle.get_valid_effort_levels = MagicMock(return_value=["low", "high"])
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.get_valid_effort_levels() == ["low", "high"]

    def test_supports_config_option(self):
        """supports_config_option delegates to handle."""
        handle = _make_handle()
        handle.supports_config_option = MagicMock(return_value=True)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert provider.supports_config_option("effort") is True
        handle.supports_config_option.assert_called_once_with("effort")

    def test_pid_property(self):
        """_pid returns runtime.pid."""
        handle = _make_handle()
        runtime = _make_runtime()
        runtime.pid = 54321
        provider = AcpSessionProvider(handle, runtime)
        assert provider._pid == 54321


class TestAcpSessionProviderOwnsRuntime:
    """Tests for owns_runtime=True behavior (parent session path)."""

    @pytest.mark.asyncio
    async def test_shutdown_handles_kill_failure(self):
        """shutdown doesn't raise when runtime.kill() fails."""
        handle = _make_handle()
        runtime = _make_runtime()
        runtime.kill = AsyncMock(side_effect=OSError("already dead"))
        provider = AcpSessionProvider(handle, runtime, owns_runtime=True)

        assert await provider.shutdown() is None
        assert runtime.kill.await_args_list == [call(expected=True, reason="provider shutdown")]


class TestAcpSessionProviderRound4Parity:
    """AcpSessionProvider matches the AcpClient call surface.

    On the kiro shared-runtime path ``provider.client`` is an ``AcpSessionProvider``,
    so a missing member fails with TypeError/AttributeError only there.
    """

    def test_rekey_stores_keys_and_refreshes_activity(self):
        """#2 -- session.py warm-pool claim calls provider.client.rekey(...);
        mirror AcpClient.rekey: store correlation keys + touch runtime activity."""
        handle = _make_handle()
        runtime = _make_runtime()
        runtime._last_activity = 0.0
        provider = AcpSessionProvider(handle, runtime)
        provider.rekey("dashboard:slot9", "chan-7")
        assert provider._session_key == "dashboard:slot9"
        assert provider._channel_id == "chan-7"
        assert runtime._last_activity > 0.0

    def test_rekey_rebinds_watchdog_to_claiming_crew(self):
        """The claiming session's canonical crew identity travels with the
        claim: rekey rebinds the live handle's watchdog snapshot AND updates
        the runtime default so later sessions (new_conversation) inherit the
        claimed crew, not the pool's spawn state."""
        handle = _make_handle()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        wd = WatchdogSettings(tool_stall_suspect_secs=123.0)
        provider.rekey("dashboard:slot9", "chan-7", crew_agent="pr-reviewer", watchdog=wd)
        handle.rebind_watchdog.assert_called_once_with("pr-reviewer", settings=wd)
        assert runtime._crew_agent == "pr-reviewer"
        # An identity-less claim still rebinds (to the globals): a recycled
        # runtime must not carry a previous crew's windows. Without a
        # pre-resolved snapshot the rebind loads synchronously (settings=None).
        provider.rekey("dashboard:slot3", None)
        handle.rebind_watchdog.assert_called_with("", settings=None)
        assert runtime._crew_agent == ""

    def test_rekey_resets_context_state(self):
        """The handoff must drop the previous session's context state
        (mirror of AcpClient.rekey): _make_handle seeds pct=42/5000/200000, so
        a leak here would hand those numbers to the claiming session and let
        check_context_usage compact its empty conversation."""
        handle = _make_handle()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert handle.last_prompt_stats.context_pct == 42.0  # seeded stale state
        provider.rekey("dashboard:slot9", "chan-7")
        stats = handle.last_prompt_stats
        assert stats.context_pct == 0.0
        assert stats.context_used_tokens == 0
        assert stats.context_window_tokens == 0
        assert stats.context_tokens_from_usage is False
        assert stats.context_pct_unknown is False

    def test_rekey_drops_credits_held_between_turns(self):
        """Credits held for the next turn belong to the session served before
        the claim, so the claiming session's first turn must not bill them."""
        handle = _make_handle()
        handle._between_turn_credits = 0.5
        provider = AcpSessionProvider(handle, _make_runtime())
        provider.rekey("dashboard:slot9", "chan-7")
        assert handle._between_turn_credits == 0.0

    def test_agent_reads_from_runtime(self):
        """#5 -- session.py session-info introspection reads
        provider.client._agent; mirror AcpClient._agent via the runtime."""
        handle = _make_handle()
        runtime = _make_runtime()
        runtime._agent = "kirocrew-lite"
        provider = AcpSessionProvider(handle, runtime)
        assert provider._agent == "kirocrew-lite"

    @pytest.mark.asyncio
    async def test_stream_events_translates_runtime_dead(self):
        """#3 -- stream_events delegates to stream() so AcpRuntimeDead is
        translated to AcpProcessDied (chat_runner-catchable), not left to escape."""
        from kiro_crew.acp.client import AcpProcessDied

        handle = _make_handle()

        async def _boom(_msg):
            raise AcpRuntimeDead("dead")
            yield  # pragma: no cover -- unreachable, makes this an async gen

        handle.prompt = _boom
        runtime = _make_runtime()
        runtime.saw_not_logged_in = lambda: False
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpProcessDied):
            async for _ in provider.stream_events("hi"):
                pass

    @pytest.mark.asyncio
    async def test_stream_events_translates_auth_required(self):
        """#3 -- stream_events -> AcpAuthRequired when runtime saw 'not logged in'."""
        from kiro_crew.acp.client import AcpAuthRequired

        handle = _make_handle()

        async def _boom(_msg):
            raise AcpRuntimeDead("dead")
            yield  # pragma: no cover

        handle.prompt = _boom
        runtime = _make_runtime()
        runtime.saw_not_logged_in = lambda: True
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpAuthRequired):
            async for _ in provider.stream_events("hi"):
                pass

    @pytest.mark.asyncio
    async def test_wait_turn_done_returns_stop_reason_str(self):
        """Bug B -- provider.wait_turn_done returns the stop_reason STR so
        AcpProvider.cancel's `reason in (...)` check works (not a bool)."""
        handle = _make_handle()
        handle.wait_turn_done = AsyncMock(return_value=True)
        handle._last_stop_reason = "end_turn"
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        reason = await provider.wait_turn_done(timeout=1.0)
        assert isinstance(reason, str)
        assert reason == "end_turn"

    @pytest.mark.asyncio
    async def test_wait_turn_done_raises_timeout(self):
        """Bug B -- provider.wait_turn_done raises asyncio.TimeoutError when the
        turn does not finish (parity with AcpClient), rather than returning False."""
        import asyncio

        handle = _make_handle()
        handle.wait_turn_done = AsyncMock(return_value=False)
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(asyncio.TimeoutError):
            await provider.wait_turn_done(timeout=0.05)

    @pytest.mark.asyncio
    async def test_wait_turn_done_defaults_to_end_turn_when_empty(self):
        """A done turn with an EMPTY _last_stop_reason (synthetic-terminal paths:
        tool-interrupted / unresponsive-cancel / stale) must NOT return "" — that
        makes AcpProvider.cancel misread it as a timeout and HARD-KILL the shared
        runtime (killing co-tenants). It must fall back to a benign END_TURN."""
        from kiro_crew.acp.types import STOP_REASON_END_TURN

        handle = _make_handle()
        handle.wait_turn_done = AsyncMock(return_value=True)
        handle._last_stop_reason = ""  # synthetic terminal, no stopReason set
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        reason = await provider.wait_turn_done(timeout=1.0)
        assert reason == STOP_REASON_END_TURN
        assert reason  # never empty

    @pytest.mark.asyncio
    async def test_cancel_session_accepts_grace_secs(self):
        """Round-3 -- cancel_session must accept grace_secs (AcpProvider.cancel
        calls it with grace_secs=...) and forward to handle.cancel."""
        import asyncio

        from kiro_crew.acp.session_handle import AcpSessionHandle

        runtime = _make_runtime()
        runtime.send_notification = AsyncMock()
        # A real handle, so the cancel it records is read back, not the call.
        handle = AcpSessionHandle("sA", asyncio.Queue(), runtime)
        provider = AcpSessionProvider(handle, runtime)
        # Above the handle's own 10s floor, so a dropped grace_secs reads as 10.0.
        await provider.cancel_session(grace_secs=30.0)
        assert handle._cancelled is True
        assert handle._cancel_grace_secs == 30.0

    @pytest.mark.asyncio
    async def test_cancel_session_swallows_runtime_dead(self):
        """R5 -- cancel_session MUST NOT raise (parity with AcpClient's swallow-all):
        if handle.cancel() raises AcpRuntimeDead (runtime died mid-turn), it is
        swallowed so it can't escape AcpProvider.cancel()'s `except AcpError`
        handler and 500 the stop handler."""
        handle = _make_handle()
        handle.cancel = AsyncMock(side_effect=AcpRuntimeDead("runtime is dead"))
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        assert await provider.cancel_session(grace_secs=1.0) is None  # no raise
        handle.cancel.assert_awaited_once_with(grace_secs=1.0)


class TestAcpSessionProviderRuntimeDeadTranslation:
    """R6 fault-injection: the ENTIRE AcpSessionProvider surface must translate
    AcpRuntimeDead (an AcpRuntimeError, OUTSIDE the AcpError hierarchy) into
    AcpProcessDied / AcpAuthRequired, so a runtime.send_* failure never escapes
    to a caller that only catches AcpError (chat_runner) and lands on its
    generic `except Exception` (raw error card, no retry/reset)."""

    @pytest.mark.parametrize(
        "call",
        [
            lambda p: p.approve_tool("req-1"),
            lambda p: p.reject_tool("req-1"),
            lambda p: p.send_command("/compact"),
            lambda p: p.set_config_option("effort", "high"),
            lambda p: p.compact(),
            lambda p: p.set_model("m"),
            lambda p: p.set_mode("kirocrew"),
        ],
        ids=[
            "approve_tool",
            "reject_tool",
            "send_command",
            "set_config_option",
            "compact",
            "set_model",
            "set_mode",
        ],
    )
    @pytest.mark.asyncio
    async def test_runtime_dead_translates_to_process_died(self, call):
        from kiro_crew.acp.client import AcpProcessDied

        handle = _make_handle()
        for m in (
            "approve_tool",
            "reject_tool",
            "send_command",
            "set_config_option",
            "compact",
            "set_model",
            "set_mode",
        ):
            setattr(handle, m, AsyncMock(side_effect=AcpRuntimeDead("dead")))
        runtime = _make_runtime()
        runtime.saw_not_logged_in = lambda: False
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpProcessDied):
            await call(provider)

    @pytest.mark.asyncio
    async def test_runtime_dead_when_not_logged_in_is_auth_required(self):
        """AcpRuntimeDead + saw_not_logged_in -> AcpAuthRequired (login prompt),
        mirroring stream()'s auth-aware translation."""
        from kiro_crew.acp.client import AcpAuthRequired

        handle = _make_handle()
        handle.approve_tool = AsyncMock(side_effect=AcpRuntimeDead("dead"))
        runtime = _make_runtime()
        runtime.saw_not_logged_in = lambda: True
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpAuthRequired):
            await provider.approve_tool("req-1")

    @pytest.mark.asyncio
    async def test_ensure_ready_dead_not_logged_in_is_auth_required(self):
        from kiro_crew.acp.client import AcpAuthRequired

        handle = _make_handle()
        runtime = _make_runtime(alive=False)
        runtime.saw_not_logged_in = lambda: True
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpAuthRequired):
            await provider.ensure_ready()

    @pytest.mark.asyncio
    async def test_a_kas_sign_in_prompt_names_this_runtimes_route(self, monkeypatch):
        """The prompt names the route THIS runtime was spawned on, even
        when another chat's spawn has since moved the process-wide one."""
        from kiro_crew.acp import kas_route
        from kiro_crew.acp.client import AcpAuthRequired
        from kiro_crew.agent_sdk import host_auth

        # Every route is Crew's own engine; this runtime's was started on a stored
        # sign-in a KIRO_API_KEY waits behind, the later spawn's was not.
        own = kas_route.KasRoute(key_waits=True)
        monkeypatch.setattr(kas_route, "_LAST_SPAWN_ROUTE", kas_route.OWN_ENGINE)
        handle = _make_handle()
        handle.approve_tool = AsyncMock(side_effect=AcpRuntimeDead("dead"))
        runtime = _make_runtime(acp_backend="kas")
        runtime.saw_not_logged_in = lambda: True
        runtime.kas_spawn_route = own
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpAuthRequired) as caught:
            await provider.approve_tool("req-1")
        assert str(caught.value) == host_auth.signed_out_message("kas", route=own)
        assert str(caught.value) != host_auth.signed_out_message("kas", route=kas_route.OWN_ENGINE)
        assert "kiro-cli login" not in str(caught.value)


class TestAcpSessionProviderContractParity:
    """Contract-parity deep-dive fixes: base-AcpRuntimeError translation, steer
    guarding, approve_tool option_id."""

    @pytest.mark.asyncio
    async def test_stream_base_runtime_error_translates_to_acp_error(self):
        """The base AcpRuntimeError ('turn already active' guard) is OUTSIDE the
        AcpError hierarchy; stream() must translate it to AcpError so callers
        catch it instead of hitting `except Exception`."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.acp.session_handle import AcpRuntimeError

        handle = _make_handle()

        async def boom(msg):
            raise AcpRuntimeError("A turn is already active")
            yield  # pragma: no cover

        handle.prompt = boom
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpError):
            async for _ in provider.stream("x"):
                pass

    @pytest.mark.asyncio
    async def test_steer_translates_runtime_dead(self):
        """steer() must translate AcpRuntimeDead (completes the exception-contract
        invariant across the whole provider surface)."""
        from kiro_crew.acp.client import AcpProcessDied

        handle = _make_handle()
        handle.steer = AsyncMock(side_effect=AcpRuntimeDead("dead"))
        runtime = _make_runtime()
        runtime.saw_not_logged_in = lambda: False
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpProcessDied):
            await provider.steer("go")

    @pytest.mark.parametrize("own_frame_buffered", [False, True])
    @pytest.mark.asyncio
    async def test_a_steer_is_ambiguous_only_when_its_own_frame_was_buffered(
        self, own_frame_buffered
    ):
        """The session's outstanding prompt makes a TURN's death ambiguous, but
        not a steer that was refused before its first byte: marking that steer
        possibly delivered would make the next turn skip an instruction the
        backend never received."""
        from kiro_crew.acp.client import AcpProcessDied
        from kiro_crew.acp.runtime import AcpRuntimeStdinStalled

        handle = _make_handle()
        handle.prompt_outstanding_on_stall = True
        handle.steer = AsyncMock(
            side_effect=(
                AcpRuntimeStdinStalled("stdin stalled", ambiguous_delivery=True)
                if own_frame_buffered
                else AcpRuntimeDead("runtime is dead")
            )
        )
        runtime = _make_runtime()
        runtime.saw_not_logged_in = lambda: False
        provider = AcpSessionProvider(handle, runtime)
        with pytest.raises(AcpProcessDied) as ei:
            await provider.steer("also add tests")
        assert ei.value.ambiguous_delivery is own_frame_buffered

    @pytest.mark.asyncio
    async def test_approve_tool_explicit_option_id(self):
        """approve_tool honors an explicit option_id (signature parity)."""
        handle = _make_handle()
        runtime = _make_runtime()
        provider = AcpSessionProvider(handle, runtime)
        handle.approve_tool.return_value = False
        assert await provider.approve_tool("req", option_id="allow_always") is False
        assert handle.approve_tool.await_args_list == [call("req", option_id="allow_always")]


class TestNewConversation:
    """AcpSessionProvider.new_conversation — the cheap warm-reset primitive the
    workflow session pool relies on. Correctness matters more than speed here: a
    buggy reset would leak one workflow step's context into the next. Asserts it
    (1) creates a FRESH session on the SAME runtime and swaps the handle,
    (2) DESTROYS the old session (frees context — the isolation guarantee),
    (3) raises AcpProcessDied on a dead runtime so the pool self-heals, and
    (4) creates-before-destroys so a failed create leaves the old handle usable."""

    def _runtime_with_new_session(self, alive: bool = True):
        runtime = _make_runtime(alive=alive)
        runtime._work_dir = "/tmp/ws"
        runtime._agent = "kirocrew"
        new_handle = _make_handle(session_id="fresh-session-2")
        runtime.create_session = AsyncMock(return_value=new_handle)
        return runtime, new_handle

    @pytest.mark.asyncio
    async def test_creates_fresh_session_on_same_runtime_and_swaps_handle(self):
        old = _make_handle(session_id="old-session-1")
        runtime, new_handle = self._runtime_with_new_session()
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        # Fresh session/new on the SAME runtime (cwd+agent from the runtime).
        runtime.create_session.assert_awaited_once_with(
            cwd="/tmp/ws",
            agent="kirocrew",
            crew_agent=None,
            member_context=None,
            harness_options=None,
            memory_mode="persistent",
            kas_memory_mode="",
            session_key="",
            member_session_key="",
            channel_id="",
        )
        # Handle swapped to the fresh session → next prompt starts clean.
        assert provider._handle is new_handle
        assert provider.session_id == "fresh-session-2"

    @pytest.mark.asyncio
    async def test_on_kas_the_old_sessions_delete_goes_to_the_sweep(self):
        """KAS's delete reads the engine's whole session store before it answers, on
        the process this provider's next turn runs on, so the old session is closed
        and its delete is left to ``released_sessions`` (``_release_ending``)."""
        old = _make_handle(session_id="old-session-1")
        seen: list[object] = []
        old.destroy = AsyncMock(side_effect=lambda: seen.append(old.defer_record_delete))
        runtime, _new_handle = self._runtime_with_new_session()
        runtime.acp_backend = "kas"
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        assert seen == [True]

    @pytest.mark.asyncio
    async def test_on_kiro_the_old_session_is_torn_down_as_before(self):
        old = _make_handle(session_id="old-session-1")
        old.defer_record_delete = False
        runtime, _new_handle = self._runtime_with_new_session()
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        old.destroy.assert_awaited_once()
        assert old.defer_record_delete is False

    @pytest.mark.asyncio
    async def test_a_joiner_on_a_shared_process_keeps_its_own_agent(self):
        # On a shared chat runtime the process agent is the founder's (the lead);
        # Edit & Resend on the conductor must not start it under the lead's spec.
        old = _make_handle(session_id="old-session-1")
        old.active_agent = "kirocrew-conductor"
        runtime, _new_handle = self._runtime_with_new_session()
        runtime._agent = "kirocrew-team-lead"
        provider = AcpSessionProvider(
            old,
            runtime,
            owns_runtime=True,
            shared_runtime=True,
            agent="kirocrew-conductor",
            crew_agent="kirocrew-conductor",
            member_context=False,
        )

        assert provider._agent == "kirocrew-conductor"
        await provider.new_conversation()

        kwargs = runtime.create_session.await_args.kwargs
        assert kwargs["agent"] == "kirocrew-conductor"
        assert kwargs["crew_agent"] == "kirocrew-conductor"
        assert kwargs["member_context"] is False

    @pytest.mark.asyncio
    async def test_a_pooled_provider_claimed_by_a_crew_keeps_that_crew_on_reset(self):
        # A warm-pool provider is built before any crew claims it; the claim's
        # rekey must reach the identity new_conversation passes, not only the runtime.
        old = _make_handle(session_id="old-session-1")
        runtime, _new_handle = self._runtime_with_new_session()
        provider = AcpSessionProvider(old, runtime, crew_agent="")

        provider.rekey("dashboard:claimer", crew_agent="crew-ada")
        await provider.new_conversation()

        assert runtime.create_session.await_args.kwargs["crew_agent"] == "crew-ada"

    @pytest.mark.asyncio
    async def test_owning_shutdown_stops_in_flight_hook_executions(self):
        order: list[str] = []
        handle = _make_handle(session_id="owned")
        handle._cancel_hook_tasks = MagicMock(side_effect=lambda: order.append("hooks"))
        runtime = _make_runtime()
        runtime.kill = AsyncMock(side_effect=lambda **_kw: order.append("kill"))
        provider = AcpSessionProvider(handle, runtime, owns_runtime=True)

        await provider.shutdown()

        # The runtime kill does not reach the handle's hook tasks, so they stop first.
        assert order == ["hooks", "kill"]

    @pytest.mark.asyncio
    async def test_the_fresh_session_keeps_the_providers_owner(self):
        # The hooks execute path keys its record and its governance by the owning
        # session, so a fresh conversation must not come back unowned.
        old = _make_handle(session_id="old-session-1")
        runtime, _new_handle = self._runtime_with_new_session()
        provider = AcpSessionProvider(old, runtime, session_key="slot:owner")

        await provider.new_conversation()

        assert runtime.create_session.await_args.kwargs["session_key"] == "slot:owner"

    @pytest.mark.asyncio
    async def test_a_bot_or_channel_chat_keeps_its_mount_and_channel(self):
        # A Bot DM's dispatch tools and a Slack chat's channel ride session/new on a
        # cold start; a chat's fresh conversation must carry them too.
        old = _make_handle(session_id="old-session-1")
        runtime, _new_handle = self._runtime_with_new_session()
        provider = AcpSessionProvider(old, runtime, session_key="member:bot")

        await provider.new_conversation(member_session_key="member:bot", channel_id="C123")

        kwargs = runtime.create_session.await_args.kwargs
        assert kwargs["member_session_key"] == "member:bot"
        assert kwargs["channel_id"] == "C123"

    @pytest.mark.asyncio
    async def test_the_fresh_conversation_keeps_the_delete_delay(self):
        """A pooled worker sets the delay once; every later conversation inherits it."""
        old = _make_handle(session_id="old-session-1")
        old.delete_delay_secs = 1800.0
        runtime, new_handle = self._runtime_with_new_session()
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        assert new_handle.delete_delay_secs == 1800.0

    @pytest.mark.asyncio
    @pytest.mark.parametrize("routed", [True, False])
    async def test_the_fresh_conversation_keeps_the_keepalive_routes_mark(self, routed):
        """The registry ``/api/session-keepalive`` reads holds the provider, not the
        handle: a fresh conversation still times its calls on Kiro Crew's servers
        exactly when the old one did."""
        old = _make_handle(session_id="old-session-1")
        old.keepalive_routed = False
        runtime, new_handle = self._runtime_with_new_session()
        new_handle.keepalive_routed = False
        provider = AcpSessionProvider(old, runtime)
        if routed:
            provider.mark_keepalive_routed()
            assert old.keepalive_routed is True

        await provider.new_conversation()

        assert new_handle.keepalive_routed is routed

    def test_the_workflow_provider_passes_the_delete_delay_to_its_session(self):
        """A workflow worker holds an ``AcpProvider``; only its shared-runtime client
        can release a session, and the per-session client ends its sessions as before."""
        from kiro_crew.providers.acp import AcpProvider

        handle = _make_handle()
        provider = AcpProvider.__new__(AcpProvider)
        provider._client = AcpSessionProvider(handle, _make_runtime())
        provider.set_delete_delay(1800)
        assert handle.delete_delay_secs == 1800.0

        provider._client = MagicMock(spec=[])
        provider.set_delete_delay(1800)

    def test_set_delete_delay_reaches_the_handle(self):
        handle = _make_handle()
        provider = AcpSessionProvider(handle, _make_runtime())
        provider.set_delete_delay(-5)
        assert handle.delete_delay_secs == 0.0
        provider.set_delete_delay(1800)
        assert handle.delete_delay_secs == 1800.0

    @pytest.mark.asyncio
    async def test_destroys_old_session_to_free_context(self):
        old = _make_handle(session_id="old-session-1")
        runtime, _ = self._runtime_with_new_session()
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        # The isolation guarantee: the prior session is torn down on the shared
        # process (frees its transcript/context + MCP children — no cross-task bleed).
        old.destroy.assert_awaited_once()
        assert provider._handle is not old

    @pytest.mark.asyncio
    async def test_raises_when_runtime_dead(self):
        old = _make_handle(session_id="old-session-1")
        runtime, _ = self._runtime_with_new_session(alive=False)
        provider = AcpSessionProvider(old, runtime)

        with pytest.raises(AcpProcessDied):
            await provider.new_conversation()
        # No attempt to create a session on a dead runtime; old handle untouched.
        runtime.create_session.assert_not_awaited()
        assert provider._handle is old

    @pytest.mark.asyncio
    async def test_create_before_destroy_keeps_old_handle_on_failure(self):
        old = _make_handle(session_id="old-session-1")
        runtime, _ = self._runtime_with_new_session()
        runtime.create_session = AsyncMock(side_effect=RuntimeError("session/new boom"))
        provider = AcpSessionProvider(old, runtime)

        with pytest.raises(RuntimeError):
            await provider.new_conversation()
        # Create failed → provider still points at the ORIGINAL live session
        # (never a window referencing a terminated one), and old was NOT destroyed.
        assert provider._handle is old
        old.destroy.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_fresh_conversation_clears_the_resumed_observation(self):
        # A session restored via session/load reads resumed=True, which tells the
        # turn path the backend already holds the history. The fresh session/new
        # holds none, so a stale True would run the next turn on an empty context.
        old = _make_handle(session_id="old-session-1")
        runtime, _new_handle = self._runtime_with_new_session()
        provider = AcpSessionProvider(old, runtime)
        provider.resumed = True

        await provider.new_conversation()

        assert provider.resumed is False

    @pytest.mark.asyncio
    async def test_failed_create_keeps_the_resumed_observation(self):
        old = _make_handle(session_id="old-session-1")
        runtime, _ = self._runtime_with_new_session()
        runtime.create_session = AsyncMock(side_effect=RuntimeError("session/new boom"))
        provider = AcpSessionProvider(old, runtime)
        provider.resumed = True

        with pytest.raises(RuntimeError):
            await provider.new_conversation()

        # Still on the restored session, so it still holds its history.
        assert provider.resumed is True

    @pytest.mark.asyncio
    async def test_refuses_a_backend_that_does_not_evict_before_creating_anything(self):
        """A backend outside ``ACP_BACKENDS_SESSION_EVICTION`` must refuse warm reuse.

        Its ``old.destroy()`` is not shown to reclaim the session, so refuse before
        ``session/new``. claude stands in as a registered non-member; the gate reads
        the set, not a name."""
        from kiro_crew.acp.client import AcpError
        from kiro_crew.acp.types import ACP_BACKEND_CLAUDE, ACP_BACKENDS_SESSION_EVICTION

        assert ACP_BACKEND_CLAUDE not in ACP_BACKENDS_SESSION_EVICTION

        old = _make_handle(session_id="old-session-1")
        runtime, _ = self._runtime_with_new_session()
        runtime.acp_backend = ACP_BACKEND_CLAUDE
        provider = AcpSessionProvider(old, runtime)

        with pytest.raises(AcpError, match="does not evict sessions"):
            await provider.new_conversation()

        # Nothing was created and nothing was torn down: the caller's hard-reset
        # fallback runs against a provider still pointing at its live session.
        runtime.create_session.assert_not_awaited()
        old.destroy.assert_not_awaited()
        assert provider._handle is old

    @pytest.mark.asyncio
    async def test_refuses_codex_before_creating_anything(self):
        """codex's ``session/close`` leaves the closed session's ``config.toml`` MCP
        servers running, so a reuse on the live process would add a fleet each time.
        The refusal is ``NotImplementedError``, the signal the pool and the chat's
        fresh conversation already turn into a kill and respawn."""
        from kiro_crew.acp.types import ACP_BACKEND_CODEX

        old = _make_handle(session_id="old-session-1")
        runtime, _ = self._runtime_with_new_session()
        runtime.acp_backend = ACP_BACKEND_CODEX
        provider = AcpSessionProvider(old, runtime)

        with pytest.raises(NotImplementedError, match="MCP servers"):
            await provider.new_conversation()

        runtime.create_session.assert_not_awaited()
        old.destroy.assert_not_awaited()
        assert provider._handle is old

    @pytest.mark.asyncio
    async def test_allows_kas_which_evicts_on_teardown(self):
        """Positive membership, not "is not codex": KAS is the other member of
        ``ACP_BACKENDS_SESSION_EVICTION`` and must keep the cheap path."""
        old = _make_handle(session_id="old-session-1")
        runtime, new_handle = self._runtime_with_new_session()
        runtime.acp_backend = "kas"
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        assert provider._handle is new_handle
        old.destroy.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_kiro_keeps_the_cheap_path_and_its_id_is_the_empty_string(self):
        """Kiro keeps warm reuse, and ``""`` is not a missing value to resolve:
        ``ACP_BACKEND_KIRO`` IS ``""``, so a default runtime reads as a member of
        the eviction set directly. Pinned because a reader meeting
        ``acp_backend == ""`` naturally hears "unset" and adds a resolution step
        the set does not need -- which is exactly the dead branch this replaced."""
        from kiro_crew.acp.types import ACP_BACKEND_KIRO, ACP_BACKENDS_SESSION_EVICTION

        assert ACP_BACKEND_KIRO == ""
        assert ACP_BACKEND_KIRO in ACP_BACKENDS_SESSION_EVICTION

        old = _make_handle(session_id="old-session-1")
        runtime, new_handle = self._runtime_with_new_session()
        assert runtime.acp_backend == ACP_BACKEND_KIRO
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        assert provider._handle is new_handle

    @pytest.mark.asyncio
    async def test_success_survives_old_destroy_failure(self):
        """A failure destroying the OLD session must not fail the reset — the new
        session is already live and swapped in (best-effort cleanup)."""
        old = _make_handle(session_id="old-session-1")
        old.destroy = AsyncMock(side_effect=RuntimeError("terminate boom"))
        runtime, new_handle = self._runtime_with_new_session()
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()  # must NOT raise
        assert provider._handle is new_handle

    @pytest.mark.asyncio
    async def test_reapplies_configured_model_to_fresh_session(self):
        """A fresh session/new reverts to the agent-default model, so a warm
        worker configured with a NON-default model must have it re-applied on
        every reset — else every reused task silently runs on the wrong model."""
        old = _make_handle(session_id="old-session-1")
        old.model = "claude-opus-4-8"  # the configured non-default model
        runtime, new_handle = self._runtime_with_new_session()
        new_handle.set_model = AsyncMock()
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        assert new_handle.set_model.await_args_list == [call("claude-opus-4-8")]
        assert provider._handle is new_handle
        assert old.destroy.await_count == 1

    @pytest.mark.asyncio
    async def test_default_model_sentinel_not_reapplied(self):
        """The "auto" sentinel means "let kiro pick per agent config" — no
        set_model call, matching the cold-start handshake."""
        old = _make_handle(session_id="old-session-1")
        old.model = "auto"
        runtime, new_handle = self._runtime_with_new_session()
        new_handle.set_model = AsyncMock()
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        new_handle.set_model.assert_not_awaited()
        assert provider._handle is new_handle

    @pytest.mark.asyncio
    async def test_an_inherited_model_is_reapplied_as_inherited(self):
        """An unpinned KAS session on kiro-cli's chat.defaultModel keeps it across a
        fresh conversation, still as an inherited model, not a pin."""
        old = _make_handle(session_id="old-session-1")
        old.model = ""
        old.inherited_model = "claude-opus-5.5"
        runtime, new_handle = self._runtime_with_new_session()
        new_handle.set_model = AsyncMock()
        provider = AcpSessionProvider(old, runtime)

        await provider.new_conversation()

        assert new_handle.set_model.await_args_list == [call("claude-opus-5.5", inherit=True)]
        assert provider._handle is new_handle

    @pytest.mark.asyncio
    async def test_model_reapply_failure_tears_down_and_raises(self):
        """A set_model failure on the fresh session must NOT commit a wrong-model
        handle: the fresh session is torn down and the call raises so the caller
        (WorkerPool) hard-resets. Committing it would silently run every later
        pooled step on the default model."""
        from kiro_crew.acp.client import AcpError

        old = _make_handle(session_id="old-session-1")
        old.model = "claude-opus-4-8"
        runtime, new_handle = self._runtime_with_new_session()
        new_handle.set_model = AsyncMock(side_effect=RuntimeError("set_model boom"))
        new_handle.destroy = AsyncMock()
        provider = AcpSessionProvider(old, runtime)

        with pytest.raises(AcpError):
            await provider.new_conversation()
        # Fresh (wrong-model) session was torn down; the old handle is NOT
        # destroyed and stays the provider's handle for the hard-reset fallback.
        new_handle.destroy.assert_awaited_once()
        assert provider._handle is old


class TestLivePathModelEntitlement:
    """The guard has to sit on the path real sessions actually take.

    Dashboard sessions do NOT go through AcpClient's handshake — providers.acp
    spawns an AcpRuntime and applies the configured model with
    ``handle.set_model``. A guard in AcpClient alone would be inert here, which
    is exactly how the unusable model kept reaching the wire.
    """

    @staticmethod
    def _provider(advertised):
        from kiro_crew.acp.session_provider import AcpSessionProvider

        handle = _make_handle()
        handle.available_models = [{"modelId": m, "name": m} for m in advertised]
        handle.set_model = AsyncMock()
        # Default: the revalidation probe cannot confirm anything (returns []),
        # so a stale-snapshot refusal stands. Tests exercising the heal path
        # override this with a side_effect that also updates available_models.
        handle.refresh_available_models = AsyncMock(return_value=[])
        # A kiro runtime: the refusal wording, sign-in hint included, is kiro's.
        return AcpSessionProvider(handle, _make_runtime()), handle

    @pytest.mark.asyncio
    async def test_explicit_switch_refused_on_live_path(self):
        from kiro_crew.acp.client import AcpModelUnavailable

        provider, handle = self._provider(["claude-sonnet-4.6", "claude-haiku-4.5"])

        with pytest.raises(AcpModelUnavailable) as excinfo:
            await provider.set_model("claude-opus-4.8")

        handle.set_model.assert_not_awaited()
        msg = str(excinfo.value)
        assert "not available on your account" in msg
        assert "claude-sonnet-4.6" in msg
        # Terminal, so the retry ladder does not reproduce the same rejection.
        assert excinfo.value.transient is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "advertised",
        [
            pytest.param(
                ["claude-sonnet-4.6", "claude-opus-4.8"],
                id="advertised_switch_still_applied_on_live_path",
            ),
            # A backend that advertises nothing must not have every switch refused.
            pytest.param([], id="unknown_advertised_set_still_applied"),
            # Remote-shaped input degrades to "unknown", never an exception.
            pytest.param("not-a-list", id="malformed_advertised_payload_does_not_raise"),
            # The probe runs only on a would-be refusal: an allowed switch costs
            # no extra round-trip.
            pytest.param(["claude-opus-4.8"], id="advertised_pick_never_probes"),
        ],
    )
    async def test_an_allowed_switch_is_applied_without_a_probe(self, advertised):
        provider, handle = self._provider([])
        if isinstance(advertised, list):
            handle.available_models = [{"modelId": m, "name": m} for m in advertised]
        else:
            handle.available_models = advertised

        await provider.set_model("claude-opus-4.8")

        assert handle.set_model.await_args_list == [call("claude-opus-4.8")]
        assert handle.refresh_available_models.await_count == 0

    @pytest.mark.asyncio
    async def test_stale_refusal_revalidates_and_allows(self):
        """A would-be refusal on the session-init snapshot is revalidated
        against a fresh probe; when the fresh answer advertises the model, the
        switch proceeds instead of freezing a false 'not entitled' verdict."""
        provider, handle = self._provider(["claude-sonnet-4", "claude-sonnet-4.5"])
        fresh = [
            {"modelId": "auto", "name": "auto", "description": ""},
            {"modelId": "claude-opus-5", "name": "claude-opus-5", "description": ""},
        ]

        async def _refresh(*_a, **_kw):
            handle.available_models = fresh
            return fresh

        handle.refresh_available_models = AsyncMock(side_effect=_refresh)

        await provider.set_model("claude-opus-5")

        assert handle.refresh_available_models.await_args_list == [call(force=True)]
        assert handle.set_model.await_args_list == [call("claude-opus-5")]

    @pytest.mark.asyncio
    async def test_refusal_stands_when_fresh_probe_still_lacks_model(self):
        """A real downgrade survives revalidation — and the error names the
        FRESH advertised set, not the stale one."""
        from kiro_crew.acp.client import AcpModelUnavailable

        provider, handle = self._provider(["claude-sonnet-4.6"])
        handle.refresh_available_models = AsyncMock(
            return_value=[
                {"modelId": "claude-sonnet-4", "name": "s4", "description": ""},
                {"modelId": "claude-sonnet-4.5", "name": "s45", "description": ""},
            ]
        )

        with pytest.raises(AcpModelUnavailable) as excinfo:
            await provider.set_model("claude-opus-4.8")

        handle.set_model.assert_not_awaited()
        assert "claude-sonnet-4.5" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_refusal_names_stale_set_when_probe_fails(self):
        """An empty probe result is not evidence: the stale verdict stands and
        the error names the only set we actually have."""
        from kiro_crew.acp.client import AcpModelUnavailable

        provider, handle = self._provider(["claude-sonnet-4.6"])

        with pytest.raises(AcpModelUnavailable) as excinfo:
            await provider.set_model("claude-opus-4.8")

        handle.refresh_available_models.assert_awaited_once()
        assert "claude-sonnet-4.6" in str(excinfo.value)

    @pytest.mark.asyncio
    async def test_refusal_heal_forces_a_fresh_probe(self):
        """D1: an explicit pick is a user action, so its revalidation passes
        force=True — it must not be refused on a no-evidence failure the picker
        read path may have cached in the shared attempt-clock window."""
        from kiro_crew.acp.client import AcpModelUnavailable

        provider, handle = self._provider(["claude-sonnet-4.6"])

        with pytest.raises(AcpModelUnavailable):
            await provider.set_model("claude-opus-4.8")

        handle.refresh_available_models.assert_awaited_once()
        assert handle.refresh_available_models.await_args.kwargs.get("force") is True


class TestAdvertisedModelIds:
    def test_extracts_ids_and_tolerates_junk(self):
        from kiro_crew.acp.client import advertised_model_ids

        assert advertised_model_ids([{"modelId": "a"}, {"value": "b"}]) == ["a", "b"]
        # Non-list, non-dict members, and blank ids are all dropped rather than
        # raising inside session startup.
        assert advertised_model_ids(None) == []
        assert advertised_model_ids("nope") == []
        assert advertised_model_ids([{"modelId": "  "}, "x", 7]) == []


#: Where ``AcpSessionHandle.cleanup_transcript_files`` looks up the sessions dir.
_SESSIONS_DIR_SEAM = "kiro_crew.acp.session_handle_lifecycle.kiro_sessions_dir"


class TestAcpSessionProviderCleanupSession:
    """``cleanup_session`` deletes the transcript pair off the event loop."""

    @staticmethod
    def _sessions(tmp_path: Path, monkeypatch, sid: str = "sid-cleanup") -> tuple[Path, list[Path]]:
        sessions = tmp_path / "sessions" / "cli"
        sessions.mkdir(parents=True)
        files = [sessions / f"{sid}.json", sessions / f"{sid}.jsonl"]
        for f in files:
            f.write_text("{}", encoding="utf-8")
        monkeypatch.setattr(_SESSIONS_DIR_SEAM, lambda: sessions)
        return sessions, files

    @pytest.mark.asyncio
    async def test_deletes_both_transcript_files_and_nothing_else(self, tmp_path, monkeypatch):
        sessions, files = self._sessions(tmp_path, monkeypatch)
        other = sessions / "other-sid.json"
        other.write_text("{}", encoding="utf-8")
        provider = AcpSessionProvider(_make_handle(session_id="sid-cleanup"), _make_runtime())

        await provider.cleanup_session()

        assert [f.exists() for f in files] == [False, False]
        assert other.exists()

    @pytest.mark.asyncio
    async def test_path_resolution_runs_in_a_worker_thread(self, tmp_path, monkeypatch):
        """The resolve/unlink work must not run on the event-loop thread."""
        import threading

        sessions, files = self._sessions(tmp_path, monkeypatch)
        seen: list[int] = []

        def _recording_sessions_dir() -> Path:
            seen.append(threading.get_ident())
            return sessions

        monkeypatch.setattr(_SESSIONS_DIR_SEAM, _recording_sessions_dir)
        provider = AcpSessionProvider(_make_handle(), _make_runtime())

        await provider.cleanup_session("sid-cleanup")

        assert seen and threading.get_ident() not in seen
        assert not any(f.exists() for f in files)

    @pytest.mark.asyncio
    async def test_traversal_session_id_deletes_nothing(self, tmp_path, monkeypatch, caplog):
        self._sessions(tmp_path, monkeypatch)
        outside = tmp_path / "sessions" / "victim.json"
        outside.write_text("{}", encoding="utf-8")
        provider = AcpSessionProvider(_make_handle(), _make_runtime())

        with caplog.at_level("ERROR", logger="kiro_crew.acp.session_handle"):
            await provider.cleanup_session("../victim")

        assert outside.exists()
        assert "path traversal blocked" in caplog.text

    @pytest.mark.asyncio
    async def test_no_session_id_is_a_no_op(self, tmp_path, monkeypatch):
        _, files = self._sessions(tmp_path, monkeypatch)
        provider = AcpSessionProvider(_make_handle(session_id=""), _make_runtime())

        await provider.cleanup_session()

        assert all(f.exists() for f in files)
