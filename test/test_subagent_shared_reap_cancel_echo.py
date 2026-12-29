"""A deadline reap of a session-sharing sub-agent is reported as the reap.

A session-sharing run never has its runtime killed by a reap: ``_reap_once``
shuts down only the run's own provider, and that shutdown cancels the run's
in-flight turn on the shared process (``session/cancel``). The run's stream then
ends on ``stop_reason=cancelled`` while the reap is still in flight. That
cancelled ending is the echo of the reap's own teardown, exactly as the
``AcpProcessDied`` a dedicated run sees is, so the record and the completion the
parent receives must name the deadline, not "turn cancelled by the runtime".

Drives the real ``spawn`` -> ``_run`` -> ``_run_inner`` path and the real
``_force_reap``; only the ACP session provider is faked.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_stop_reason_helpers import _complete, _manager, _mock_sessions, _text

from kiro_crew.acp.mcp_session_report import McpSessionReport
from kiro_crew.acp.types import STOP_REASON_CANCEL_UNACKED, STOP_REASON_CANCELLED
from kiro_crew.subagent_ending import SubagentEnding
from kiro_crew.testing.wait import async_wait_until, await_until

pytestmark = pytest.mark.usefixtures("healthy_host_memory", "close_subagent_managers")


async def _wait_until(predicate, what: str) -> None:
    await async_wait_until(predicate, describe=lambda: f"waiting for {what}")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "stop_reason"),
    [
        ("deadline", STOP_REASON_CANCELLED),
        ("idle_stall", STOP_REASON_CANCELLED),
        # A stalled runtime may never answer the cancel; the turn then ends unacked.
        ("idle_stall", STOP_REASON_CANCEL_UNACKED),
    ],
)
async def test_a_shared_runs_cancelled_echo_is_recorded_as_the_reap(reason: str, stop_reason: str):
    cancelled = asyncio.Event()
    shutdown_go = asyncio.Event()

    def factory(msg: str, *a, **kw):
        async def _gen():
            yield _text("half of the work ")
            # The turn runs until the reap's shutdown cancels it on the shared
            # process; kiro-cli then answers the prompt with stopReason cancelled.
            await cancelled.wait()
            yield _complete(stop_reason)

        return _gen()

    sessions = _mock_sessions(factory)
    # The run reads these provider accessors synchronously; concrete answers keep
    # the helper's AsyncMock from leaving coroutines nobody awaits.
    provider = sessions._provider
    provider.settings_withheld_reason = MagicMock(return_value="")
    provider.mcp_session_report = MagicMock(return_value=McpSessionReport())
    provider.context_window_tokens = MagicMock(return_value=0)
    provider.context_used_tokens = MagicMock(return_value=0)
    mgr = _manager(sessions)
    delivered: list[tuple[str, str, object]] = []

    async def _on_done(done_info):
        delivered.append((done_info.outcome, done_info.error, done_info.ending))

    mgr._on_done = _on_done

    async def _shared_shutdown():
        # AcpSessionProvider._shutdown_session's shared arm: cancel the turn,
        # then (after the ack) destroy the handle.
        cancelled.set()
        await shutdown_go.wait()

    shared = AsyncMock()
    shared.shutdown = AsyncMock(side_effect=_shared_shutdown)
    shared.set_keep_transcript = lambda _keep: None
    try:
        with (
            patch("kiro_crew.subagent.Stats") as stats,
            patch("kiro_crew.subagent.sel"),
        ):
            info = mgr.spawn("do work")
            assert info is not None
            await _wait_until(lambda: info.streaming_text, "the first chunk")
            # The run is a co-tenant of its parent's runtime.
            info._session_sharing = True
            info._shared_provider = shared
            reaping = asyncio.ensure_future(mgr._force_reap(info.id, info, 1801.0, reason=reason))
            # The cancelled completion reaches the run while the reap waits on
            # its shutdown -- the order a real shared runtime produces.
            await _wait_until(lambda: info.done, "the run's own ending")
            shutdown_go.set()
            await await_until(reaping, what="the reap finishing")
            await _wait_until(
                lambda: all(t.done() for t in mgr._report_tasks) and delivered,
                "the terminal report",
            )
    finally:
        cancelled.set()
        shutdown_go.set()

    assert len(delivered) == 1, delivered
    outcome, error, ending = delivered[0]
    # The parent must be told the reaper ended the run, not that the runtime
    # cancelled it for no stated reason.
    assert ending is SubagentEnding.REAPED, (ending, error)
    assert "turn cancelled by the runtime" not in error, error
    assert outcome == "failed"
    assert f"reaped after 1801s ({reason})" in error, error
    # The partial is still delivered with the reap's record.
    assert info.result.startswith("half of the work"), info.result
    assert stats.return_value.inc_subagent_failed.call_count == 1
