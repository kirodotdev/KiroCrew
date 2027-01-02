"""With the runtime fabric on, every liveness consult runs on the consults' own pool.

``liveness.consult_offloaded`` picks ``executors_fabric.liveness_executor`` once for every
caller. The guard's behaviour on either pool is pinned in ``test_acp_stale_recovery.py``
and ``test_acp_client_stale_turn.py`` (their ``consult_pool`` fixture).
"""

from __future__ import annotations

from concurrent.futures import Future as ThreadFuture
from unittest.mock import MagicMock, patch

import pytest
from acp_client_helpers import _native_projection_for_fake_processes  # noqa: F401 - fixture
from acp_client_helpers import _pin_the_installed_kiro_cli_version  # noqa: F401 - fixture
from test_acp_stale_recovery import _consult_handle
from test_subagent_stall_attribution import _event, _info, _make_manager

from kiro_crew.acp.client import AcpClient
from kiro_crew.acp.liveness import VERDICT_UNKNOWN, VERDICT_WORKING
from kiro_crew.subagent import SubagentManager

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_ON_POOL = "kiro_crew.executors_fabric.liveness_executor"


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
