"""A chat past its compaction threshold is compacted, and nothing but a real end says otherwise.

Three ways a due compaction was dropped:

* a claude ``/compact`` still running when a built-in budget ran out was reported as
  failed, though the harness finished it later;
* nothing asked again after the failure cooldown, so the chat stayed over the threshold
  until a person's next message, which then ran on the full context;
* a turn that ended in an error, a stall or a cancel never reached the threshold check.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from compaction_stop_declined_helpers import (  # noqa: F401 - autouse fixture
    _clear_channel_decline_markers,
    _setup,
)
from test_compact_after_turn_notice import _state_and_slot, _tool_round

from kiro_crew.acp.transport_errors import AcpError, AcpProcessDied, AcpTimeoutError
from kiro_crew.acp.types import (
    EVENT_COMPLETE,
    STOP_REASON_CANCELLED,
    STOP_REASON_TOOL_STALL,
    AcpEvent,
)
from kiro_crew.agent_sdk.backend_identity import ACP_BACKEND_CLAUDE
from kiro_crew.agent_sdk.capabilities import capabilities_for
from kiro_crew.dashboard.chat_runner import STOP_RECOVERY_MAX_RETRIES, _run_chat
from kiro_crew.testing.wait import async_wait_until, await_until, finished, until_parked

#: Shorter than any test's compaction, so a compaction that outlives it was not cut by it.
BUILT_IN_BUDGET = 0.01
COOLDOWN = 0.05


async def _claude(*, cooldown: float = 60.0, limit: float | None = None):
    """An idle claude chat at 90% whose ``/compact`` is the returned mock."""
    mgr, key, _compact, _order, notices = await _setup()
    session = mgr._sessions[key]
    session.provider.capabilities = capabilities_for(ACP_BACKEND_CLAUDE)
    session.provider.take_compaction_verdict = MagicMock(return_value=None)
    mgr._compaction._deps = dataclasses.replace(
        mgr._compaction._deps,
        compact_wait_timeout_secs=lambda: BUILT_IN_BUDGET,
        compact_run_limit_secs=lambda: limit,
        compact_failure_cooldown_secs=cooldown,
    )
    return mgr, key, session, notices


def _settled(mgr, key):
    return lambda: key not in mgr._compaction.state.compacting


def _end_cooldown(mgr, key, session) -> None:
    """Run the retry armed for *key* now, as its timer does once the cooldown is over."""
    retry = mgr._compaction.retry
    assert retry.pending(key)
    retry.cancel(key)
    mgr._compaction.state.cooldown_until[key] = 0.0
    retry._fire(key, session)


# ── A compaction ends on the harness's own signal ─────────────────────────────


@pytest.mark.asyncio
async def test_a_slow_claude_compaction_is_waited_for_and_reported_as_done():
    mgr, key, session, notices = await _claude()
    harness_done = asyncio.Event()
    session.provider.compact = AsyncMock(side_effect=harness_done.wait)
    started = time.monotonic()
    task = asyncio.ensure_future(mgr.compact_if_needed(key))
    await until_parked(harness_done)
    await async_wait_until(lambda: time.monotonic() - started > 10 * BUILT_IN_BUDGET)
    assert not task.done(), "cut while the harness was still compacting"
    assert session.semaphore.locked(), "the permit was given up mid-compaction"

    harness_done.set()
    assert await finished(task, what="the slow compaction") == "ok"
    assert notices == [(True, "compacted")]
    assert session.provider.compact.await_count == 1
    await mgr.close_all()


@pytest.mark.parametrize(
    "error", [AcpProcessDied("Process exited"), RuntimeError("Compacting failed")]
)
@pytest.mark.asyncio
async def test_a_real_failure_still_ends_the_compaction(error):
    mgr, key, session, notices = await _claude()
    session.provider.compact = AsyncMock(side_effect=error)
    assert await mgr.compact_if_needed(key) == "failed"
    assert notices == [(False, "compacted")]
    assert not session.semaphore.locked()
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_limit_a_person_set_still_ends_the_compaction():
    mgr, key, session, notices = await _claude(limit=BUILT_IN_BUDGET)
    session.provider.compact = AsyncMock(side_effect=asyncio.Event().wait)
    assert await finished(mgr.compact_if_needed(key), what="the limited compaction") == "failed"
    assert notices == [(False, "compacted")]
    # The harness may still finish it, so the next turn carries its context again.
    assert session.needs_context_reinjection is True
    await mgr.close_all()


@pytest.mark.asyncio
async def test_the_prompt_ceiling_marks_a_compaction_that_may_still_finish():
    mgr, key, session, _notices = await _claude()
    session.provider.compact = AsyncMock(side_effect=AcpTimeoutError())
    assert await mgr.compact_if_needed(key) == "failed"
    assert session.needs_context_reinjection is True
    await mgr.close_all()


@pytest.mark.asyncio
async def test_only_a_configured_wait_becomes_a_limit():
    mgr, _key, _compact, _order, _notices = await _setup()
    limit = mgr._compaction._deps.compact_run_limit_secs
    assert mgr._cfg.session.compact_wait_secs == 0
    assert limit() is None
    mgr._cfg.session.compact_wait_secs = 900.0
    assert limit() == 900.0
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_compaction_waiting_for_a_turn_ends_when_a_reload_drops_the_session(monkeypatch):
    """The reload pops a session a turn holds; that turn's release then finds nothing."""
    mgr, key, session, notices = await _claude()
    monkeypatch.setattr(mgr, "start_pool", AsyncMock())
    session.provider.compact = AsyncMock()

    async def _turn():
        await session.semaphore.acquire()
        session.turn_owner = asyncio.current_task()
        await turn_over.wait()

    turn_over = asyncio.Event()
    turn = asyncio.ensure_future(_turn())
    await until_parked(turn_over)
    mgr._compaction._set_compacting(key, True)
    task = asyncio.ensure_future(mgr._compact_session(key, 90.0))
    await until_parked(session.semaphore)

    await mgr.reload_provider_factory(mgr._cfg)
    assert await await_until(task, what="the waiting compaction ending") == "absent"
    assert key not in mgr._compaction.state.compacting
    session.provider.compact.assert_not_awaited()
    assert notices == []
    turn_over.set()
    await turn
    await mgr.close_all()


# ── The cooldown puts a compaction off, it does not drop it ───────────────────


@pytest.mark.asyncio
async def test_a_failed_compaction_is_retried_once_when_the_cooldown_ends():
    mgr, key, session, notices = await _claude(cooldown=COOLDOWN)
    session.provider.compact = AsyncMock(side_effect=[RuntimeError("overloaded"), None])
    mgr.check_context_usage(key, session.provider)
    await async_wait_until(lambda: len(notices) == 2)
    assert notices == [(False, "compacted"), (True, "compacted")]
    assert not mgr._compaction.retry.pending(key)
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_retry_that_fails_is_not_retried():
    mgr, key, session, notices = await _claude()
    session.provider.compact = AsyncMock(side_effect=RuntimeError("overloaded"))
    mgr.check_context_usage(key, session.provider)
    await async_wait_until(_settled(mgr, key))
    _end_cooldown(mgr, key, session)
    await async_wait_until(_settled(mgr, key))
    assert len(notices) == 2
    assert not mgr._compaction.retry.pending(key)
    # The next turn's end starts over.
    mgr._compaction.state.cooldown_until[key] = 0.0
    mgr.check_context_usage(key, session.provider)
    await async_wait_until(_settled(mgr, key))
    assert len(notices) == 3
    assert mgr._compaction.retry.pending(key)
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_turn_ending_inside_the_cooldown_is_compacted_when_it_ends():
    mgr, key, session, notices = await _claude()
    session.provider.compact = AsyncMock()
    mgr._compaction.state.cooldown_until[key] = time.monotonic() + 60.0
    mgr.check_context_usage(key, session.provider)
    assert key not in mgr._compaction.state.compacting
    _end_cooldown(mgr, key, session)
    await async_wait_until(_settled(mgr, key))
    assert notices == [(True, "compacted")]
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_retry_leaves_a_running_turn_and_a_replaced_session_alone():
    mgr, key, session, _notices = await _claude()
    session.provider.compact = AsyncMock()
    retry = mgr._compaction.retry
    await session.semaphore.acquire()
    retry._fire(key, session)
    session.semaphore.release()
    retry._fire(key, object())
    assert key not in mgr._compaction.state.compacting
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_retry_sends_nothing_once_the_gateway_is_stopping():
    """The shutdown has listed the turns it drains, so a prompt sent now is cut mid-run."""
    mgr, key, session, _notices = await _claude()
    session.provider.compact = AsyncMock()
    mgr._closing = True
    mgr._compaction.retry._fire(key, session)
    assert key not in mgr._compaction.state.compacting
    mgr._closing = False
    mgr._compaction.retry._fire(key, session)
    assert key in mgr._compaction.state.compacting, "the same retry runs on an open gateway"
    await async_wait_until(_settled(mgr, key))
    session.provider.compact.assert_awaited_once()
    await mgr.close_all()


@pytest.mark.asyncio
async def test_a_stopped_compaction_is_not_retried():
    mgr, key, session, notices = await _claude()

    async def _stopped():
        mgr.note_stop(key)
        raise RuntimeError("cancelled")

    session.provider.compact = AsyncMock(side_effect=_stopped)
    assert await mgr.compact_if_needed(key) == "cancelled"
    assert notices == [(False, "cancelled")]
    assert not mgr._compaction.retry.pending(key)
    await mgr.close_all()


# ── Every ending of a turn asks the threshold ─────────────────────────────────


def _ending(tmp_path, end):
    """A chat whose turn runs a tool and then ends with *end* (an exception or stop reason)."""
    state, slot, client = _state_and_slot(tmp_path, [], due=True)
    state.sessions.is_provider_alive = AsyncMock(return_value=True)
    state.sessions.get_provider = MagicMock(return_value=client)

    async def _stream(*_a, **_kw):
        for event in _tool_round("t1"):
            yield event
        if isinstance(end, BaseException):
            raise end
        yield AcpEvent(kind=EVENT_COMPLETE, stop_reason=end)

    client.stream = _stream
    return state, slot, client


async def _checks_before_release(state, slot) -> int:
    """How often the turn asked the threshold while it still held the permit."""
    seen: list[int] = []
    check = state.sessions.check_context_usage
    state.sessions.release = MagicMock(side_effect=lambda _key: seen.append(check.call_count))
    await _run_chat(state, slot, "do the long task")
    return seen[0]


@pytest.mark.parametrize(
    "end",
    [
        pytest.param("end_turn", id="finished"),
        pytest.param(STOP_REASON_CANCELLED, id="stopped"),
        pytest.param(STOP_REASON_TOOL_STALL, id="tool-stall"),
        pytest.param(AcpError("model error"), id="acp-error"),
        pytest.param(RuntimeError("boom"), id="error"),
    ],
)
@pytest.mark.asyncio
async def test_every_ending_of_a_live_session_is_checked_once(tmp_path, end):
    state, slot, _client = _ending(tmp_path, end)
    # A stall out of retries: one with retries left is the "requeued" case below.
    slot._tool_stall_retries = STOP_RECOVERY_MAX_RETRIES
    assert await _checks_before_release(state, slot) == 1
    state.sessions.reset.assert_not_awaited()


@pytest.mark.parametrize("why", ["reset", "replaced", "dead", "requeued"])
@pytest.mark.asyncio
async def test_a_cut_turn_with_nothing_to_compact_is_not_checked(tmp_path, why):
    end = {
        "reset": AcpProcessDied("gone"),
        # Its recovery turn is queued, runs next and checks at its own end.
        "requeued": STOP_REASON_TOOL_STALL,
    }.get(why, RuntimeError("boom"))
    state, slot, client = _ending(tmp_path, end)
    if why == "replaced":
        state.sessions.get_provider.return_value = object()
    elif why == "dead":
        state.sessions.is_provider_alive.return_value = False
    assert await _checks_before_release(state, slot) == 0


@pytest.mark.asyncio
async def test_a_cancel_during_the_check_still_lets_the_permit_go(tmp_path):
    state, slot, _client = _ending(tmp_path, RuntimeError("boom"))
    state.sessions.is_provider_alive = AsyncMock(side_effect=asyncio.CancelledError)
    with contextlib.suppress(asyncio.CancelledError):
        await _run_chat(state, slot, "do the long task")
    state.sessions.is_provider_alive.assert_awaited_once()
    state.sessions.check_context_usage.assert_not_called()
    state.sessions.release.assert_called_once()


@pytest.mark.asyncio
async def test_a_message_queued_while_the_check_waits_is_left_to_its_own_turn(tmp_path):
    state, slot, _client = _ending(tmp_path, RuntimeError("boom"))

    async def _alive(_key):
        slot._queue.append({"text": "next"})
        return True

    state.sessions.is_provider_alive = AsyncMock(side_effect=_alive)
    state.sessions.release = MagicMock(side_effect=lambda _key: slot._queue.clear())
    await _run_chat(state, slot, "do the long task")
    state.sessions.is_provider_alive.assert_awaited_once()
    state.sessions.check_context_usage.assert_not_called()


@pytest.mark.asyncio
async def test_a_check_that_raises_still_lets_the_permit_go(tmp_path):
    state, slot, _client = _ending(tmp_path, RuntimeError("boom"))
    state.sessions.check_context_usage = MagicMock(side_effect=RuntimeError("gate"))
    await _run_chat(state, slot, "do the long task")
    state.sessions.check_context_usage.assert_called_once()
    state.sessions.release.assert_called_once()
