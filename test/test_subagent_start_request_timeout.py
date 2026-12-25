"""A sub-agent whose session start times out at ``session/set_mode`` before any prompt.

The dedicated arm's claim (``SessionManager.get_or_create``) runs the whole ACP start:
spawn, ``session/new`` and the agent's ``session/set_mode`` activation, each under the
start budget. A control-plane timeout there means no prompt was sent, so the run is
started once more (``turn_session._claim_with_one_retry``); a second timeout ends it with
an error that says so. Session-start stalls, MCP-readiness timeouts and overload keep
their own handling and are not retried here.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from subagent_turn_resilience_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _close_subagent_managers,
    _complete_event,
    _manager,
    _mock_sessions,
    _text_event,
)

from kiro_crew.acp.session_handle import AcpRequestTimeout, AcpRuntimeOverloaded
from kiro_crew.testing.wait import async_wait_until, await_until, finished

pytestmark = pytest.mark.usefixtures("healthy_host_memory")

_SET_MODE_TIMEOUT = "Request session/set_mode timed out after 90s"


def _set_mode_timeout() -> AcpRequestTimeout:
    return AcpRequestTimeout(_SET_MODE_TIMEOUT)


def _session_new_timeout() -> AcpRequestTimeout:
    exc = AcpRequestTimeout("Request session/new timed out after 90s")
    exc.session_start_failed = True
    return exc


def _mcp_readiness_timeout() -> AcpRequestTimeout:
    exc = AcpRequestTimeout("Crew's MCP servers were not ready in time")
    exc.mcp_readiness_timeout = True
    return exc


def _overloaded() -> AcpRequestTimeout:
    return AcpRuntimeOverloaded("Request initialize timed out after 90s")


def _answer(msg: str, *_a, **_kw):
    async def _gen():
        yield _text_event("the answer")
        yield _complete_event()

    return _gen()


def _claims_failing(sessions, fail) -> list[int]:
    """Make the claim raise ``fail(n)`` on its n-th call when that is not None."""
    calls: list[int] = []
    provider = sessions._provider

    async def _get_or_create(*_args, **_kwargs):
        calls.append(len(calls) + 1)
        failure = fail(len(calls))
        if failure is not None:
            raise failure
        return provider, True, False

    sessions.get_or_create = AsyncMock(side_effect=_get_or_create)
    return calls


async def _settle(mgr, info) -> None:
    """Wait for *info* to end, following a respawned recovery task."""

    def _live_task():
        for key in (info.id, f"{info.id}:recovery"):
            task = mgr._tasks.get(key)
            if task is not None and not task.done():
                return task
        return None

    while not info.done:
        await async_wait_until(
            lambda: info.done or _live_task() is not None, describe=lambda: dict(mgr._tasks)
        )
        task = _live_task()
        if task is not None:
            await await_until(task, what=f"run {info.id} finishing")


async def _run(fail):
    sessions = _mock_sessions(_answer)
    claims = _claims_failing(sessions, fail)
    mgr = _manager(sessions)
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0),
    ):
        info = mgr.spawn("work")
        assert info is not None
        await _settle(mgr, info)
    return info, claims


@pytest.mark.asyncio
async def test_a_set_mode_timeout_before_the_first_turn_starts_the_run_again():
    info, claims = await _run(lambda n: _set_mode_timeout() if n == 1 else None)

    assert len(claims) == 2, claims
    assert info.error == ""
    assert "the answer" in info.result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fail", "claim_count", "error"),
    [
        (lambda n: _set_mode_timeout() if n == 2 else None, 3, ""),
        (lambda n: _set_mode_timeout() if n in (1, 3) else None, 3, "again after one retry"),
    ],
    ids=["re-claim-retried", "one-retry-across-both"],
)
async def test_the_stale_session_re_claim_shares_the_one_retry(fail, claim_count, error):
    """``reproject_claimed_session`` claims again for a stale session; that re-claim's
    timeout is retried, and the run gets one retry across both claims."""

    async def _re_claim(_sessions, _key, _agent, _claimed, claim):
        return await claim()

    with patch("kiro_crew.subagent.reproject_claimed_session", _re_claim):
        info, claims = await _run(fail)

    assert len(claims) == claim_count, claims
    if error:
        assert error in info.error
        assert _SET_MODE_TIMEOUT in info.error
    else:
        assert info.error == ""
        assert "the answer" in info.result


@pytest.mark.asyncio
async def test_a_second_set_mode_timeout_ends_the_run_and_says_it_was_retried():
    info, claims = await _run(lambda n: _set_mode_timeout())

    assert len(claims) == 2, claims
    assert info.done is True
    assert info.turns == 0
    assert "timed out again after one retry" in info.error
    assert _SET_MODE_TIMEOUT in info.error


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure",
    [_session_new_timeout, _mcp_readiness_timeout, _overloaded],
    ids=["session_new", "mcp_readiness", "overloaded"],
)
async def test_a_timeout_with_its_own_handling_is_not_retried(failure):
    info, claims = await _run(lambda n: failure() if n == 1 else None)

    assert claims == [1]
    assert info.done is True
    assert "timed out again" not in info.error


@pytest.mark.asyncio
async def test_a_timeout_during_shutdown_is_not_retried():
    sessions = _mock_sessions(_answer)
    mgr = _manager(sessions)

    def _shut_down_during_the_claim(_n):
        mgr._shutting_down = True
        return _set_mode_timeout()

    claims = _claims_failing(sessions, _shut_down_during_the_claim)
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        patch("kiro_crew.subagent.transient_retry_delay", return_value=0.0),
    ):
        info = mgr.spawn("work")
        assert info is not None
        await _settle(mgr, info)

    assert claims == [1]
    assert _SET_MODE_TIMEOUT in info.error


@pytest.mark.asyncio
async def test_a_stop_during_the_retry_wait_ends_the_run_without_a_second_start():
    sessions = _mock_sessions(_answer)
    claims = _claims_failing(sessions, lambda n: _set_mode_timeout() if n == 1 else None)
    mgr = _manager(sessions)
    retrying = asyncio.Event()

    async def _spy(etype, _info, extra=None):
        if etype == "subagent_retrying":
            retrying.set()

    mgr._fire_event = _spy
    with (
        patch("kiro_crew.subagent.Stats"),
        patch("kiro_crew.subagent.sel"),
        # Long enough that only the stop can end the wait.
        patch("kiro_crew.subagent.transient_retry_delay", return_value=3600.0),
    ):
        info = mgr.spawn("work")
        assert info is not None
        await await_until(retrying, what="the start retry's announcement")
        assert await finished(mgr.cancel(info.id), "the stop") is True
        await await_until(
            asyncio.gather(*mgr._tasks.values(), return_exceptions=True),
            what="the run's tasks ending",
        )

    assert claims == [1]
    assert info.user_stopped is True
    assert info.done is True
    assert not info.error
