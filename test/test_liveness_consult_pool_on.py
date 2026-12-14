"""With the runtime fabric on, every liveness consult runs on the consults' own pool.

Main's copies of these tests (``test_acp_stale_recovery.py``,
``test_acp_client_stale_turn.py``) patch ``subprocess_executor``, the pool the three
consult sites pass, and pin it with the switch off. On, ``liveness.consult_offloaded``
picks ``executors.liveness_executor`` once for every caller, so these copies patch that
one binding and hold the guard's behaviour on that pool.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import Future as ThreadFuture
from unittest.mock import MagicMock, patch

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture
from test_acp_stale_recovery import _consult_handle, _settle, _stub_pool
from test_subagent_stall_attribution import _event, _info, _make_manager

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.liveness import VERDICT_UNKNOWN, VERDICT_WORKING
from kiro_crew.subagent import SubagentManager

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_ON_POOL = "kiro_crew.executors.liveness_executor"


def _done_pool(result) -> MagicMock:
    done: ThreadFuture = ThreadFuture()
    done.set_result(result)
    pool = MagicMock()
    pool.submit.return_value = done
    return pool


def _refusing_pool() -> MagicMock:
    pool = MagicMock()
    pool.submit.side_effect = AssertionError("on, a consult must not use the subprocess pool")
    return pool


# ── each consult site runs on the consults' own pool ─────────────────


@pytest.mark.asyncio
async def test_the_session_handle_consult_runs_on_the_liveness_pool():
    handle = _consult_handle()
    handle._oracle = MagicMock()
    pool = _done_pool((VERDICT_WORKING, "on pool"))
    with (
        patch(_ON_POOL, return_value=pool),
        patch("kiro_crew.acp.session_handle.subprocess_executor", return_value=_refusing_pool()),
    ):
        assert await handle._consult_oracle_offloaded(model_wait=False) == (
            VERDICT_WORKING,
            "on pool",
        )
    assert pool.submit.call_count == 1


@pytest.mark.asyncio
async def test_the_client_consult_runs_on_the_liveness_pool(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._pid = 4242
    client._liveness_oracle = MagicMock()
    pool = _done_pool((VERDICT_WORKING, "on pool"))
    with (
        patch(_ON_POOL, return_value=pool),
        patch("kiro_crew.acp.client.subprocess_executor", return_value=_refusing_pool()),
    ):
        assert await client._consult_liveness_model_wait() == (VERDICT_WORKING, "on pool")
    assert pool.submit.call_count == 1


@pytest.mark.asyncio
async def test_the_orphan_stall_consult_runs_on_the_liveness_pool():
    mgr = _make_manager()
    info = _info(_pid=4242)
    SubagentManager._note_tool_dispatch(info, _event())
    oracle = MagicMock()
    oracle.check_tool.return_value = (VERDICT_WORKING, "on pool")
    pool = _done_pool((VERDICT_WORKING, "on pool"))
    with (
        patch("kiro_crew.subagent.LivenessOracle", return_value=oracle),
        patch(_ON_POOL, return_value=pool),
        patch("kiro_crew.subagent.subprocess_executor", return_value=_refusing_pool()),
    ):
        verdict, _ = await mgr._stall_verdict(info)
    assert verdict == VERDICT_WORKING
    assert pool.submit.call_count == 1


# ── the session handle's guard on the liveness pool ──────────────────
# On copies of test_acp_stale_recovery.py's pool tests.


async def _fast_timeout(awaitable, timeout=None):
    return await _REAL_WAIT_FOR(
        awaitable,
        timeout=0.01,  # flake-ok: copy of main's local _fast_timeout; it shortens the consult bound
    )


_REAL_WAIT_FOR = asyncio.wait_for


@pytest.mark.asyncio
async def test_a_real_submission_is_recorded_and_gates_the_next_tick():
    handle = _consult_handle()
    handle._oracle = MagicMock()
    pool, thread_future = _stub_pool()

    with (
        patch(_ON_POOL, return_value=pool),
        patch("kiro_crew.acp.session_handle.asyncio.wait_for", _fast_timeout),
    ):
        assert await handle._consult_oracle_offloaded(model_wait=False) == (
            VERDICT_UNKNOWN,
            "oracle offload error",
        )
        assert handle._consult_future is not None
        assert pool.submit.call_count == 1

        assert await handle._consult_oracle_offloaded(model_wait=False) == (
            VERDICT_UNKNOWN,
            "prior consult still in flight",
        )
        assert pool.submit.call_count == 1

    thread_future.set_exception(OSError("wedged /proc read"))
    await _settle()


@pytest.mark.asyncio
async def test_failed_submission_reports_unknown_without_latching_the_gate():
    handle = _consult_handle()
    handle._oracle = MagicMock()

    with patch(_ON_POOL, side_effect=RuntimeError("cannot schedule new futures after shutdown")):
        assert await handle._consult_oracle_offloaded(model_wait=False) == (
            VERDICT_UNKNOWN,
            "oracle offload error",
        )

    assert handle._consult_future is None


@pytest.mark.asyncio
async def test_pending_walk_exception_is_consumed_without_any_boundary():
    handle = _consult_handle()
    handle._oracle = MagicMock()
    pool, thread_future = _stub_pool()

    with (
        patch(_ON_POOL, return_value=pool),
        patch("kiro_crew.acp.session_handle.asyncio.wait_for", _fast_timeout),
    ):
        await handle._consult_oracle_offloaded(model_wait=False)

    tracked = handle._consult_future
    assert tracked is not None and not tracked.done()

    thread_future.set_exception(OSError("wedged /proc read"))
    await _settle()

    assert tracked.done()
    assert tracked._log_traceback is False


@pytest.mark.asyncio
async def test_cancelled_consult_still_consumes_a_later_failure():
    handle = _consult_handle()
    handle._oracle = MagicMock()
    pool, thread_future = _stub_pool()

    with patch(_ON_POOL, return_value=pool):
        task = asyncio.ensure_future(handle._consult_oracle_offloaded(model_wait=False))
        while handle._consult_future is None:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    tracked = handle._consult_future
    assert tracked is not None and not tracked.done()

    thread_future.set_exception(OSError("wedged /proc read"))
    await _settle()

    assert tracked.done()
    assert tracked._log_traceback is False


@pytest.mark.asyncio
async def test_the_submitted_walk_is_bound_to_the_oracle_it_sampled():
    handle = _consult_handle()
    submitted_against = handle._oracle
    pool, thread_future = _stub_pool()

    with (
        patch(_ON_POOL, return_value=pool),
        patch("kiro_crew.acp.session_handle.asyncio.wait_for", _fast_timeout),
    ):
        await handle._consult_oracle_offloaded(model_wait=False)

    walk = pool.submit.call_args[0][0]
    assert getattr(walk, "__self__", None) is submitted_against

    handle._retire_liveness_state()
    assert handle._oracle is not submitted_against
    assert walk.__self__ is submitted_against

    thread_future.set_exception(OSError("wedged /proc read"))
    await _settle()


# ── the client's guard on the liveness pool ──────────────────────────
# On copies of test_acp_client_stale_turn.py's pool tests.


@pytest.mark.asyncio
async def test_client_consult_reports_unknown_when_the_submission_itself_fails(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._pid = 4242
    client._liveness_oracle = MagicMock()

    with patch(_ON_POOL, side_effect=RuntimeError("cannot schedule new futures after shutdown")):
        assert await client._consult_liveness_model_wait() == (
            VERDICT_UNKNOWN,
            "oracle offload error",
        )

    assert client._consult_future is None


@pytest.mark.asyncio
async def test_client_submitted_walk_is_bound_to_the_oracle_it_sampled(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._pid = 4242
    submitted_against = client._liveness_oracle
    pool, thread_future = _stub_pool()

    with (
        patch(_ON_POOL, return_value=pool),
        patch("kiro_crew.acp.client.asyncio.wait_for", _fast_timeout),
    ):
        await client._consult_liveness_model_wait()

    walk = pool.submit.call_args[0][0]
    assert getattr(walk, "__self__", None) is submitted_against

    client._retire_liveness_state()
    assert client._liveness_oracle is not submitted_against
    assert walk.__self__ is submitted_against

    thread_future.set_exception(OSError("wedged /proc read"))
    await _settle()


@pytest.mark.asyncio
async def test_client_real_submission_is_recorded_and_gates_the_next_poll(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._pid = 4242
    client._liveness_oracle = MagicMock()
    pool, thread_future = _stub_pool()

    with (
        patch(_ON_POOL, return_value=pool),
        patch("kiro_crew.acp.client.asyncio.wait_for", _fast_timeout),
    ):
        assert await client._consult_liveness_model_wait() == (
            VERDICT_UNKNOWN,
            "oracle offload error",
        )
        assert client._consult_future is not None
        assert pool.submit.call_count == 1

        assert await client._consult_liveness_model_wait() == (
            VERDICT_UNKNOWN,
            "prior consult still in flight",
        )
        assert pool.submit.call_count == 1

    thread_future.set_exception(OSError("wedged /proc read"))
    await _settle()


@pytest.mark.asyncio
async def test_client_pending_consult_exception_is_consumed_without_a_reset(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._pid = 4242
    client._liveness_oracle = MagicMock()
    pool, thread_future = _stub_pool()

    with (
        patch(_ON_POOL, return_value=pool),
        patch("kiro_crew.acp.client.asyncio.wait_for", _fast_timeout),
    ):
        assert await client._consult_liveness_model_wait() == (
            VERDICT_UNKNOWN,
            "oracle offload error",
        )

    tracked = client._consult_future
    assert tracked is not None and not tracked.done()

    thread_future.set_exception(OSError("wedged /proc read"))
    await _settle()

    assert tracked.done()
    assert tracked._log_traceback is False


@pytest.mark.asyncio
async def test_client_cancelled_consult_still_consumes_a_later_failure(tmp_path):
    client = AcpClient(work_dir=tmp_path)
    client._pid = 4242
    client._liveness_oracle = MagicMock()
    pool, thread_future = _stub_pool()

    with patch(_ON_POOL, return_value=pool):
        task = asyncio.ensure_future(client._consult_liveness_model_wait())
        while client._consult_future is None:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    tracked = client._consult_future
    assert tracked is not None and not tracked.done()

    thread_future.set_exception(OSError("wedged /proc read"))
    await _settle()

    assert tracked.done()
    assert tracked._log_traceback is False


# ── the guard itself on the liveness pool ────────────────────────────
# On copy of test_acp_liveness.py's refused-submission test: on, the caller's
# executor_factory is not used, so the refusal comes from the liveness pool.


@pytest.mark.asyncio
async def test_consult_offloaded_refused_submission_reads_unknown():
    from concurrent.futures import ThreadPoolExecutor

    from kiro_crew.acp.liveness import consult_offloaded

    pool = ThreadPoolExecutor(max_workers=1)
    pool.shutdown(wait=True)
    holder = MagicMock(_consult_future=None)

    with patch(_ON_POOL, return_value=pool):
        verdict = await consult_offloaded(
            holder,
            lambda: (VERDICT_WORKING, "never runs"),
            (),
            executor_factory=lambda: pytest.fail("on, the caller's pool is not used"),
        )

    assert verdict == (VERDICT_UNKNOWN, "oracle offload error")
    assert holder._consult_future is None
