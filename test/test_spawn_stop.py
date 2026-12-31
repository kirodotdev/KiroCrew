"""``spawn_stop``: a parent stops a run it started, running or queued.

The tool sends the dashboard card's own stop (``DELETE /api/spawn/{id}``) with
``stop_only=1``, behind the same ownership check as every ``spawn_*`` control.
Real handlers and a real manager; only the session teardown of the reap and the
continuation dispatch are stubbed.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from member_memory_helpers import env as _member_env
from member_memory_helpers import make_request
from test_spawn_release_queued import _close, _deferring_manager

from kiro_crew import taskq
from kiro_crew.dashboard.handlers import messaging
from kiro_crew.mcp_tools import spawn as spawn_tools
from kiro_crew.testing.wait import async_wait_until

pytestmark = [
    pytest.mark.xdist_group("member_memory_api"),
    pytest.mark.usefixtures("close_subagent_managers", "healthy_host_memory"),
]

env = _member_env

PARENT = "dashboard:alice"
PARENT_ORIGIN = "cancelled by its parent session"


def _stop(env, run_id: str, session: str):
    """``spawn_stop``'s request: an internal caller's DELETE as *session*."""
    return make_request(
        env.state,
        f"/api/spawn/{run_id}",
        method="DELETE",
        query={"stop_only": "1"},
        match_info={"agent_id": run_id},
        internal=True,
        session=session,
        attested=True,
    )


async def _running(mgr, monkeypatch):
    """A run of PARENT's that has started, whose reap ends it without a session."""
    info = await mgr.spawn_async("summarize the log", parent_session_key=PARENT)
    assert info is not None and info.queued is True
    info.queued = False
    mgr._agents[info.id] = info

    async def reap(agent_id, owned, elapsed, *, reason):
        owned.done = True

    monkeypatch.setattr(mgr, "_force_reap", AsyncMock(side_effect=reap))
    return info


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_parent_stops_its_own_running_run_and_it_ends_stopped(env, monkeypatch) -> None:
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        info = await _running(mgr, monkeypatch)
        resp = await messaging.api_spawn_delete(_stop(env, info.id, PARENT))
        assert resp.status == 200, resp.text
        assert json.loads(resp.text) == {"ok": True, "cancelled": True}
        mgr._force_reap.assert_awaited_once()
        # A neutral stop, named as the parent's: no error, so no Retry failed.
        assert info.done is True and info.user_stopped is True and not info.error
        assert info._stop_origin == PARENT_ORIGIN
        assert mgr.get(info.id) is info, "a stop must not dismiss the run"
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_another_session_cannot_stop_the_run(env, monkeypatch) -> None:
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        info = await _running(mgr, monkeypatch)
        resp = await messaging.api_spawn_delete(_stop(env, info.id, "dashboard:bob"))
        assert resp.status == 404
        assert json.loads(resp.text)["code"] == "task_scope_denied"
        mgr._force_reap.assert_not_awaited()
        assert info.done is False and info.user_stopped is False
        assert info._stop_origin == ""
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_follow_up_queued_on_a_stopped_run_never_starts(env, monkeypatch) -> None:
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        info = await _running(mgr, monkeypatch)
        info.pending_followups = ["narrow it to the parser"]
        continued = AsyncMock(side_effect=AssertionError("a stopped run's follow_up started"))
        monkeypatch.setattr(mgr, "continue_conversation_async", continued)
        monkeypatch.setattr(mgr, "_announce_followup_failure", AsyncMock())
        resp = await messaging.api_spawn_delete(_stop(env, info.id, PARENT))
        assert resp.status == 200, resp.text

        await mgr._deliver_followups(info)
        continued.assert_not_awaited()
        assert info.pending_followups == []
        mgr._announce_followup_failure.assert_awaited_once()
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_finished_run_is_not_running_and_is_not_dismissed(env, monkeypatch) -> None:
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        info = await _running(mgr, monkeypatch)
        info.done = True
        settle = AsyncMock(side_effect=AssertionError("spawn_stop dismissed a finished run"))
        monkeypatch.setattr(mgr, "settle_before_delete", settle)
        resp = await messaging.api_spawn_delete(_stop(env, info.id, PARENT))
        assert resp.status == 409
        assert json.loads(resp.text)["code"] == "not_running"
        assert mgr.get(info.id) is info
        assert info._stop_origin == ""
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_queued_run_is_cancelled_as_spawn_release_cancels_it(env, monkeypatch) -> None:
    mgr, started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        info = await mgr.spawn_async("summarize the log", parent_session_key=PARENT)
        assert info is not None and info.queued is True
        resp = await messaging.api_spawn_delete(_stop(env, info.id, PARENT))
        assert resp.status == 200, resp.text
        assert json.loads(resp.text) == {"ok": True, "cancelled": True, "queued": True}
        row = await mgr._taskq.run(mgr._taskq.get, info.id)
        assert row is not None and row.state == taskq.CANCELLED
        record = mgr.get(info.id)
        assert record is not None and record.user_stopped is True
        assert record._stop_origin == PARENT_ORIGIN
        assert started == []
    finally:
        await _close(mgr)


async def _resuming(mgr, state: str):
    """A deferred row of PARENT's, put in *state* as a started run waiting to go on."""
    info = await mgr.spawn_async("summarize the log", parent_session_key=PARENT)
    assert info is not None and info.queued is True

    def force(store) -> None:
        with store._lock:
            store._c().execute("UPDATE tasks SET state=?, attempts=1 WHERE id=?", (state, info.id))

    await mgr._taskq.run(force, mgr._taskq)
    queued = await mgr.queued_run_async(info.id)
    assert queued is not None and queued.resuming, "fixture: spawn_status shows it resuming"
    return info


@pytest.mark.asyncio
@pytest.mark.timeout(30)
@pytest.mark.parametrize("state", [taskq.RETRY_WAIT, taskq.RECOVERING])
async def test_a_run_waiting_to_retry_or_resume_is_cancelled(env, monkeypatch, state) -> None:
    mgr, started, free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        info = await _resuming(mgr, state)
        resp = await messaging.api_spawn_delete(_stop(env, info.id, PARENT))
        assert resp.status == 200, resp.text
        assert json.loads(resp.text) == {"ok": True, "cancelled": True, "queued": True}
        row = await mgr._taskq.run(mgr._taskq.get, info.id)
        assert row is not None and row.state == taskq.CANCELLED
        record = mgr.get(info.id)
        assert record is not None and record.user_stopped is True
        assert record._stop_origin == PARENT_ORIGIN

        # The retry or resume never runs it: a newer control row, made due beside
        # it once the memory floor clears, starts and the stopped row does not.
        control = await mgr.spawn_async("the work still needed", parent_session_key=PARENT)
        assert control is not None and control.queued is True
        free["gb"] = 32.0
        mgr._taskq_admit_wait_secs = 0.05
        await mgr._taskq.run(mgr._taskq.defer, info.id, wait=-1.0, reason="test: eligible now")
        await mgr._taskq.run(mgr._taskq.defer, control.id, wait=-1.0, reason="test: eligible now")

        def _control_started() -> bool:
            if control.id in started:
                return True
            mgr._drain_queue()
            return False

        await async_wait_until(_control_started, describe=lambda: f"started: {started}")
        assert started == [control.id], "a stopped retry or resume started"
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
@pytest.mark.parametrize("state", [taskq.RETRY_WAIT, taskq.RECOVERING])
async def test_another_session_cannot_stop_a_resuming_run(env, monkeypatch, state) -> None:
    mgr, started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        info = await _resuming(mgr, state)
        resp = await messaging.api_spawn_delete(_stop(env, info.id, "dashboard:bob"))
        assert resp.status == 404
        assert json.loads(resp.text)["code"] == "task_scope_denied"
        row = await mgr._taskq.run(mgr._taskq.get, info.id)
        assert row is not None and row.state == state
        assert started == []
    finally:
        await _close(mgr)


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_a_native_card_is_refused_before_any_card_change(env, monkeypatch) -> None:
    """A harness-native child is not a run ``spawn_run`` started: the stop refuses
    it, and the card is neither closed nor redrawn as stopped."""
    from kiro_crew.dashboard import native_child_stop

    card = {"slot": "alice", "session_id": "s1", "started": 0.0}
    # No managed runs: ownership comes from the card's slot, as on a live gateway.
    env.state.subagents = None
    env.state._native_cards = {"native:abc": card}
    asked = AsyncMock(side_effect=AssertionError("the harness was asked to stop"))
    monkeypatch.setattr(native_child_stop, "harness_stops_native_child", asked)
    env.state.broadcast_ws = MagicMock(side_effect=AssertionError("the card was redrawn"))
    resp = await messaging.api_spawn_delete(_stop(env, "native:abc", PARENT))
    assert resp.status == 409
    assert json.loads(resp.text)["code"] == "not_stoppable"
    assert env.state._native_cards == {"native:abc": card}
    asked.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.timeout(30)
async def test_an_app_token_reaches_no_more_with_stop_only_than_without(env, monkeypatch) -> None:
    mgr, _started, _free = await _deferring_manager(monkeypatch)
    env.state.subagents = mgr
    try:
        info = await _running(mgr, monkeypatch)

        def as_app(query: dict[str, str] | None):
            req = make_request(
                env.state,
                f"/api/spawn/{info.id}",
                method="DELETE",
                query=query,
                match_info={"agent_id": info.id},
                session=PARENT,
            )
            req["app"] = "some-app"
            return req

        plain = await messaging.api_spawn_delete(as_app(None))
        stop = await messaging.api_spawn_delete(as_app({"stop_only": "1"}))
        assert plain.status != 200
        assert (stop.status, json.loads(stop.text)) == (plain.status, json.loads(plain.text))
        mgr._force_reap.assert_not_awaited()
        assert info.done is False and info.user_stopped is False
        assert info._stop_origin == ""
    finally:
        await _close(mgr)


def test_the_tool_sends_the_card_stop_and_words_each_answer(monkeypatch) -> None:
    calls: list[tuple[str, bool]] = []

    def delete(path, body=None, *, mark_transport_error=False, **_kw):
        calls.append((path, mark_transport_error))
        return answers.pop(0)

    answers = [
        {"ok": True, "cancelled": True},
        {"ok": True, "cancelled": True, "queued": True},
        {"error": "not_running: run abc123 is not running or queued; nothing was stopped"},
        {"error": "timed out", "transport_error": True},
    ]
    monkeypatch.setattr(spawn_tools.mcp_core, "_delete", delete)
    stopped = spawn_tools.spawn_stop("spawn_stop", {"agent_id": "abc123"})
    assert stopped.startswith("Stop sent to run abc123")
    assert "completion event carries its outcome" in stopped
    assert "not failed" not in stopped
    queued = spawn_tools.spawn_stop("spawn_stop", {"agent_id": "abc123"})
    assert queued.startswith("Cancelled run abc123 while it waited to start")
    finished = spawn_tools.spawn_stop("spawn_stop", {"agent_id": "abc123"})
    assert finished.startswith("Error: not_running")
    unanswered = spawn_tools.spawn_stop("spawn_stop", {"agent_id": "abc123"})
    assert "may still be finishing" in unanswered and not unanswered.startswith("Error")
    assert calls == [("/api/spawn/abc123?stop_only=1", True)] * 4


def test_the_tool_keeps_the_id_one_path_segment(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(
        spawn_tools.mcp_core, "_delete", lambda path, body=None, **_kw: calls.append(path) or {}
    )
    spawn_tools.spawn_stop("spawn_stop", {"agent_id": "../crons/j1?x=1"})
    spawn_tools.spawn_stop("spawn_stop", {"agent_id": "native:abc"})
    assert calls == [
        "/api/spawn/..%2Fcrons%2Fj1%3Fx%3D1?stop_only=1",
        "/api/spawn/native:abc?stop_only=1",
    ]
