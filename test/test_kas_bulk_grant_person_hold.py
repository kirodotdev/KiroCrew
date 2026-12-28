"""An all-slots ``trust`` or a ``yolo`` grant answers a waiting KAS plan approval.

``api_chat_mode`` sweeps every pending background approval
(``state._approval_futures``) and every channel card (``agent._approval_future``)
when the grant is not scoped to one slot. A KAS plan handoff that waits for the
person (a rule such as a source's auto-approve did not answer it) is answered by
that sweep like any other request (``person_ask.held_past_trust``), whoever turns
on Trust, a Shared Crew teammate included, or YOLO. Each test
parks the plan beside another request, an ordinary one or one only a person may
approve for another reason, makes the grant through the real route, and checks
both.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_mode_security_helpers import (  # noqa: F401 -- fixtures are requested by name
    _hermetic_home,
    _isolate_safety_override,
    state_fixture,
)

from kiro_crew.acp.types import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, AcpEvent
from kiro_crew.dashboard import chat_yolo
from kiro_crew.dashboard.chat_handlers import api_chat_mode
from kiro_crew.testing.wait import async_wait_until, await_until

_GRANTS = [
    pytest.param({"mode": "trust"}, id="all-slots-trust"),
    pytest.param({"mode": "yolo"}, id="yolo"),
]


@web.middleware
async def _owner(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    return await handler(request)


def _mode_client(state) -> TestClient:
    app = web.Application(middlewares=[_owner])
    app["state"] = state
    app.router.add_post("/api/chat/mode", api_chat_mode)
    return TestClient(TestServer(app))


async def _settle(*tasks: asyncio.Task) -> None:
    """End every turn still parked (a failed assert leaves one) and collect them all."""
    for task in tasks:
        if not task.done():
            task.cancel()
    await await_until(asyncio.gather(*tasks, return_exceptions=True), what="the parked turns")


def _plan(request_id: str) -> AcpEvent:
    """A KAS workflow plan handoff (``update_workflow``)."""
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title="Approve the workflow plan",
        tool_kind="read",
        options=[{"optionId": "ok", "kind": "allow_once", "name": "Approve"}],
        harness_tool_id="update_workflow",
        kas_builtin_ids=True,
    )


def _ordinary(request_id: str) -> AcpEvent:
    return AcpEvent(
        kind=EVENT_PERMISSION_REQUEST,
        request_id=request_id,
        title="fs_write",
        tool_kind="edit",
        options=[{"optionId": "allow", "kind": "allow_once", "name": "Allow"}],
    )


def _background_approver(state, monkeypatch):
    """The gateway's background approver for ``cron``, whose auto-approve rule is on."""
    import kiro_crew.slack.gateway as gw

    monkeypatch.setattr(gw, "safety_override", lambda: SimpleNamespace(is_active=lambda: False))
    monkeypatch.setattr(gw, "dashboard_slot_key", lambda key: key.removeprefix("dashboard:"))
    monkeypatch.setattr(gw, "sel", lambda: MagicMock())
    gateway = gw.GatewayOrchestrator.__new__(gw.GatewayOrchestrator)
    gateway.sessions = MagicMock()
    gateway.slack = None
    gateway._owner_id = ""
    gateway.dashboard_state = state
    gateway._cfg = MagicMock()
    gateway._cfg.hooks.get = MagicMock(return_value=["cron"])
    gateway._approval_mode = None
    return gateway._interactive_approval("cron")


@pytest.mark.parametrize("grant", _GRANTS)
@pytest.mark.asyncio
async def test_a_bulk_grant_answers_a_waiting_background_plan_handoff(
    state, grant, monkeypatch
) -> None:
    # YOLO is on the whole gateway in Settings, so a pick may re-arm it.
    monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
    # Given: a cron's plan handoff its auto-approve rule left to the person, beside a
    # call only a person may approve
    approve = _background_approver(state, monkeypatch)
    loop = asyncio.get_running_loop()
    plan = loop.create_task(approve(_plan("rq-plan"), ""))
    held = loop.create_task(
        state.request_approval("bg-held", "subagent", "Fetch a page", person_only=True)
    )
    try:
        await async_wait_until(
            lambda: len(state._approval_futures) == 2,
            describe=lambda: "both registrations",
        )
        # When: the person turns on Trust for every chat, or YOLO
        async with _mode_client(state) as client:
            resp = await client.post("/api/chat/mode", json=grant)
            assert resp.status == 200
        # Then: the plan goes ahead, and the other call still waits
        assert await await_until(plan, what="the plan handoff") is True
        assert not held.done(), "a bulk grant answered a call only a person may approve"
    finally:
        state.resolve_approval("bg-held", False)
        await _settle(plan, held)


def _as_teammate(monkeypatch) -> None:
    """The mode request comes from a Shared Crew teammate, not the machine owner, whose
    access is live (each fence of the pick asks it again)."""
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_handlers._shared_crew_teammate", lambda request: True
    )
    monkeypatch.setattr("kiro_crew.shared_crew.turn_sender.still_admitted", lambda _s: True)


@pytest.mark.asyncio
async def test_a_teammates_all_slots_trust_answers_a_waiting_background_plan_approval(
    state, monkeypatch
) -> None:
    # Given: a cron's plan approval waiting beside an ordinary background request
    approve = _background_approver(state, monkeypatch)
    _as_teammate(monkeypatch)
    loop = asyncio.get_running_loop()
    plan = loop.create_task(approve(_plan("rq-plan"), ""))
    plain = loop.create_task(state.request_approval("bg-plain", "subagent", "Write a file"))
    try:
        await async_wait_until(
            lambda: len(state._approval_futures) == 2,
            describe=lambda: "both registrations",
        )
        # When: a teammate turns on Trust for every chat
        async with _mode_client(state) as client:
            resp = await client.post("/api/chat/mode", json={"mode": "trust"})
            assert resp.status == 200
        # Then: the ordinary request and the plan both go ahead
        assert await await_until(plain, what="the ordinary request") is True
        assert await await_until(plan, what="the plan approval") is True
    finally:
        for aid in [a for a in state._approval_futures if a.startswith("rq-plan")]:
            state.resolve_approval(aid, False)
        await _settle(plan, plain)


def _member(name: str):
    return SimpleNamespace(
        id=name,
        role="dev",
        agent_name=name,
        session_key=f"channel:{name}",
        _approval_future=None,
        _trusted_commands=set(),
        _trusted_bases=set(),
        _pending_approval_command="",
    )


def _parked_channel(members):
    """A channel whose approval card waits for an answer instead of giving one."""
    ch = SimpleNamespace(id="c1", trusted=False, members={m.id: m for m in members})
    ch._broadcast = MagicMock()
    ch._save = MagicMock()  # an all-slots trust also trusts the channel and saves it
    ch.post = AsyncMock()
    return ch


def _client(event):
    client = SimpleNamespace()

    async def _stream(message):
        yield event
        yield SimpleNamespace(kind=EVENT_COMPLETE)

    client.stream = _stream
    client.approve_tool = AsyncMock()
    client.reject_tool = AsyncMock()
    return client


@pytest.mark.parametrize("grant", _GRANTS)
@pytest.mark.asyncio
async def test_a_bulk_grant_answers_a_waiting_channel_plan_handoff(
    state, grant, _floor_monkeypatch
) -> None:
    # YOLO is on the whole gateway in Settings, so a pick may re-arm it.
    _floor_monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
    from kiro_crew.channel import _stream_task

    # Given: two agent channel cards waiting, a plan handoff and an ordinary request
    _floor_monkeypatch.setattr("kiro_crew.permission_floor.refusal_for", lambda event, **kw: None)
    planner, worker = _member("planner"), _member("worker")
    ch = _parked_channel([planner, worker])
    state.channel_manager = SimpleNamespace(_channels={"c1": ch})
    plan_client, plain_client = _client(_plan("rq-plan")), _client(_ordinary("rq-plain"))
    loop = asyncio.get_running_loop()
    plan_turn = loop.create_task(
        _stream_task(planner, ch, plan_client, "go", is_yolo=lambda: False)
    )
    plain_turn = loop.create_task(
        _stream_task(worker, ch, plain_client, "go", is_yolo=lambda: False)
    )
    try:
        await async_wait_until(
            lambda: planner._approval_future is not None and worker._approval_future is not None,
            describe=lambda: "both channel cards",
        )
        # When: the person turns on Trust for every chat, or YOLO
        async with _mode_client(state) as client:
            resp = await client.post("/api/chat/mode", json=grant)
            assert resp.status == 200
        # Then: both go ahead
        await await_until(plain_turn, what="the ordinary turn")
        await await_until(plan_turn, what="the plan turn")
        plain_client.approve_tool.assert_awaited_once_with("rq-plain")
        plan_client.approve_tool.assert_awaited_once_with("rq-plan")
    finally:
        if planner._approval_future is not None and not planner._approval_future.done():
            planner._approval_future.set_result("rejected")
        await _settle(plan_turn, plain_turn)


@pytest.mark.asyncio
async def test_a_teammates_all_slots_trust_answers_a_waiting_channel_plan_approval(
    state, monkeypatch, _floor_monkeypatch
) -> None:
    from kiro_crew.channel import _stream_task

    # Given: two agent channel permission requests waiting, a plan approval and another
    _floor_monkeypatch.setattr("kiro_crew.permission_floor.refusal_for", lambda event, **kw: None)
    _as_teammate(monkeypatch)
    planner, worker = _member("planner"), _member("worker")
    ch = _parked_channel([planner, worker])
    state.channel_manager = SimpleNamespace(_channels={"c1": ch})
    plan_client, plain_client = _client(_plan("rq-plan")), _client(_ordinary("rq-plain"))
    loop = asyncio.get_running_loop()
    plan_turn = loop.create_task(
        _stream_task(planner, ch, plan_client, "go", is_yolo=lambda: False)
    )
    plain_turn = loop.create_task(
        _stream_task(worker, ch, plain_client, "go", is_yolo=lambda: False)
    )
    try:
        await async_wait_until(
            lambda: planner._approval_future is not None and worker._approval_future is not None,
            describe=lambda: "both channel requests",
        )
        # When: a teammate turns on Trust for every chat
        async with _mode_client(state) as client:
            resp = await client.post("/api/chat/mode", json={"mode": "trust"})
            assert resp.status == 200
        # Then: both go ahead
        await await_until(plain_turn, what="the ordinary turn")
        await await_until(plan_turn, what="the plan turn")
        plain_client.approve_tool.assert_awaited_once_with("rq-plain")
        plan_client.approve_tool.assert_awaited_once_with("rq-plan")
    finally:
        if planner._approval_future is not None and not planner._approval_future.done():
            planner._approval_future.set_result("rejected")
        await _settle(plan_turn, plain_turn)
