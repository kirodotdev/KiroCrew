"""A sub-agent run cut by its deadline, a reap, a cancel or a give-up reaches its parent with what it wrote.

The parent's completion quotes a failed run's output only when the run is
flagged partial. These endings keep the streamed text in the record and must
flag it, so the parent continues from it instead of re-running the whole task.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from subagent_turn_resilience_helpers import _close_subagent_managers  # noqa: F401
from subagent_turn_resilience_helpers import _context_overflow_error

from kiro_crew.acp.client import AcpError
from kiro_crew.slack import gateway as gw_mod
from kiro_crew.subagent import SubagentInfo, SubagentManager
from kiro_crew.testing.synthetic_credentials import synth

FINDING = "FINDING-42: the cache key drops the tenant"
DEADLINE = 3600
TIMED_OUT = f"Timed out after {DEADLINE // 60} minutes"


def _manager(sessions: MagicMock | None = None, default_timeout: int = DEADLINE) -> SubagentManager:
    manager = SubagentManager(
        sessions=sessions or MagicMock(), ctx_builder=MagicMock(), default_timeout=default_timeout
    )
    if sessions is None:
        manager._claim_finalize = MagicMock(return_value=False)
        manager._teardown_run_session = AsyncMock()
        manager._release_slot = MagicMock(return_value=False)
    return manager


def _info(run_id: str, timeout_secs: int = DEADLINE, **fields) -> SubagentInfo:
    return SubagentInfo(id=run_id, task="hunt", timeout_secs=timeout_secs, **fields)


def _streams_then(info: SubagentInfo, exc: BaseException, text: str = FINDING):
    async def _inner(*_a, **_k):
        info.streaming_text = text
        raise exc

    return _inner


def _detail(info: SubagentInfo) -> str:
    return gw_mod._compose_subagent_completion(info, _flush_only=False).detail


@pytest.mark.asyncio
async def test_a_run_its_deadline_cut_reports_what_it_wrote() -> None:
    manager = _manager()
    info = _info("deadline")
    manager._run_inner = _streams_then(info, asyncio.TimeoutError())

    with patch("kiro_crew.subagent.Stats"):
        await manager._run(info)

    assert info.error.startswith(TIMED_OUT)
    assert FINDING in _detail(info)
    assert info.partial is True


@pytest.mark.asyncio
async def test_a_run_cancelled_after_a_tool_call_reports_what_it_wrote() -> None:
    manager = _manager()
    info = _info("cancelled")
    info.tool_count = 1
    manager._run_inner = _streams_then(info, asyncio.CancelledError())

    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        await manager._run(info)

    assert info.error.startswith("cancelled")
    assert FINDING in _detail(info)
    assert info.partial is True


def test_a_run_a_deadline_reap_ended_reports_what_it_wrote() -> None:
    manager = _manager()
    info = _info("reaped")
    info.streaming_text = FINDING

    manager._record_reap_ending(info, "the runtime was torn down before the run finished")

    assert info.error
    assert FINDING in _detail(info)
    assert info.partial is True


@pytest.mark.asyncio
async def test_a_run_the_reaper_ended_at_its_deadline_reports_what_it_wrote() -> None:
    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.release = MagicMock()
    sessions.reset = AsyncMock(return_value=True)
    sessions.tearing_down = MagicMock(return_value=[])
    sessions._sessions = {}
    manager = _manager(sessions)
    elapsed = DEADLINE + 100
    started = time.time() - elapsed
    info = _info("force-reaped", started=started)
    info._exec_started = started
    info.streaming_text = FINDING
    manager._agents[info.id] = info
    manager._running_count = 1

    with patch("kiro_crew.subagent.Stats"), patch("kiro_crew.subagent.sel"):
        await manager._force_reap(info.id, info, float(elapsed))

    assert info.error.startswith(f"Reaped after {elapsed}s")
    assert FINDING in _detail(info)
    assert info.partial is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc",
    [_context_overflow_error(), AcpError("session not found", transient=False)],
    ids=["context-overflow", "session-not-found"],
)
async def test_a_run_given_up_after_a_tool_call_reports_what_it_wrote(exc: Exception) -> None:
    manager = _manager()
    info = _info("given-up")
    info.tool_count = 1
    manager._run_inner = _streams_then(info, exc)

    with patch("kiro_crew.subagent.Stats"):
        await manager._run(info)

    assert info.error
    assert FINDING in _detail(info)
    assert info.partial is True


@pytest.mark.asyncio
async def test_a_deadline_partial_is_redacted_in_the_record() -> None:
    secret = synth(32, seed=7)
    manager = _manager()
    info = _info("redacted")
    streamed = f"{FINDING} via https://example.com/cb?access_token={secret}"
    manager._run_inner = _streams_then(info, asyncio.TimeoutError(), streamed)

    with patch("kiro_crew.subagent.Stats"):
        await manager._run(info)

    assert info.partial is True
    assert FINDING in info.result
    assert secret not in info.result


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed", ["", "\n\n  "], ids=["nothing", "only-whitespace"])
async def test_a_deadline_run_that_wrote_no_text_is_not_partial(streamed: str) -> None:
    manager = _manager()
    info = _info("silent")
    manager._run_inner = _streams_then(info, asyncio.TimeoutError(), streamed)

    with patch("kiro_crew.subagent.Stats"):
        await manager._run(info)

    assert info.partial is False
    assert _detail(info).startswith(f"Error: {TIMED_OUT}")
