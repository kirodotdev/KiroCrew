"""The owner's Stop ends work a Shared Crew teammate's turn started, whatever the
teammate's access: "Stop all" ends the chat's sub-agents through the real manager and
route, and a Kiro Workflows run's Stop sends Kiro Agent its cancel."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from handlers_messaging_coverage_helpers import _OWNER_SUBJECT, _payload, _Req
from teammate_caller import TEAMMATE_SUBJECT, enable_teammates

from kiro_crew.dashboard import answering_mode, deny_override
from kiro_crew.shared_crew import ssm_invites
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

WHO = (TEAMMATE_SUBJECT,)
_INVITE = TEAMMATE_SUBJECT.partition(":")[2]
_TEST_DIR = str(Path(__file__).parent)

pytestmark = pytest.mark.usefixtures("healthy_host_memory")


@pytest.fixture(autouse=True)
def _teammate_admitted(_floor_monkeypatch):
    enable_teammates(_floor_monkeypatch)
    _floor_monkeypatch.setattr(ssm_invites, "_cache", {_INVITE: {"secret_sha256": "x"}})


async def _manager() -> Any:
    from kiro_crew.subagent import SubagentManager

    sessions = MagicMock()
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_agent_selection = MagicMock(return_value=("template", ""))
    sessions.get_agent = MagicMock(return_value="")
    sessions.get_approval_policy = MagicMock(return_value="auto")
    sessions.has_session = MagicMock(return_value=True)
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    ctx = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = True
    mgr = SubagentManager(sessions=sessions, ctx_builder=ctx, max_concurrent=2)
    await mgr.wait_taskq_ready()
    mgr._spawn_stagger_secs = 0.0
    mgr._last_spawn_ts = 0.0
    return mgr


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked", [False, True], ids=["admitted", "revoked"])
async def test_stop_all_ends_a_sub_agent_a_teammates_turn_started(tmp_path, revoked) -> None:
    if _TEST_DIR not in sys.path:
        sys.path.insert(0, _TEST_DIR)
    from chat_test_helpers import _make_state

    import kiro_crew.dashboard.handlers.messaging as messaging
    from kiro_crew.subagent import SubagentManager

    state = _make_state(tmp_path)
    state.owner_id = _OWNER_SUBJECT
    slot = state.get_or_create_slot("chat-1")
    parent = "dashboard:chat-1"
    mgr = await _manager()
    state.subagents = mgr

    parked = asyncio.Event()

    async def _park_forever(self: Any, info: Any) -> None:
        parked.set()
        await asyncio.Event().wait()  # until the stop cancels it

    try:
        with patch.object(SubagentManager, "_run", new=_park_forever):
            # The spawn the teammate's turn asked for: it follows the chat's mode for them.
            with deny_override.spawn_mode(state, True, WHO):
                run = mgr.spawn("the teammate's work", parent_session_key=parent)
            await asyncio.wait_for(parked.wait(), timeout=FALLBACK_TIMEOUT_SECS)
            assert run.id in mgr._tasks and run._spawn_senders == WHO
            assert answering_mode.run_follows(run) is True
            if revoked:
                ssm_invites._cache.pop(_INVITE)  # type: ignore[union-attr]
                assert answering_mode.run_follows(run) is False
            resp = await messaging.api_spawn_stop_all(_Req(state, {"slot": slot.key}))
            await async_wait_until(lambda: run.id not in mgr._tasks)
        assert resp.status == 200, _payload(resp)
        assert run.done is True and run.user_stopped is True
        assert run.id not in mgr._tasks, "the run's coroutine is gone"
    finally:
        await mgr.cancel_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("revoked", [False, True], ids=["admitted", "revoked"])
async def test_the_workflow_stop_cancels_a_run_a_teammates_turn_started(revoked) -> None:
    from kas_workflow_helpers import FakeRuntime
    from test_teammate_revoked_kas_run import _RUN_START, _end_turn, _router, _turn

    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.kas_workflows import wire
    from kiro_crew.kas_workflows.router_base import HeldOrigin

    state = DashboardState(
        sessions=MagicMock(), crons=MagicMock(), lessons=MagicMock(), start_time=0.0
    )
    slot = _turn("teammate")
    router = _router(state, slot)
    rt = FakeRuntime()
    router.sink_for(rt).on_notification(wire.NOTIFY_RUN_START, dict(_RUN_START))
    _end_turn(slot)
    assert isinstance(router._run_holds.get("w0"), HeldOrigin)
    if revoked:
        ssm_invites._cache.pop(_INVITE)  # type: ignore[union-attr]
    await router.control("w0", "cancel", "owner stopped it")
    assert any(
        method == wire.METHOD_CANCEL and params.get("workflowId") == "w0"
        for method, params in rt.calls
    ), rt.calls
