"""A chat's approval mode change judges its held Kiro Workflows step approvals again.

The mode route (``POST /api/chat/mode``) and a Trust press on a chat's permission
request each await ``kas_workflow_triggers.recheck_step_approvals`` once after the
change took, the mode route naming the chats its sweep approved; a refused change
and an ordinary approve do not. What the re-check decides is tested in
``test_kas_workflow_triggers.py`` and ``test_kas_workflows_step_mode_sweep.py``.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_mode_security_helpers import (  # noqa: F401 -- fixtures are requested by name
    _hermetic_home,
    _isolate_safety_override,
    state_fixture,
)

from kiro_crew.dashboard.chat_handlers import api_chat_mode, api_chat_slot_approve
from kiro_crew.dashboard.state import SlotOrigin, row_mid

_RECHECK = "kiro_crew.dashboard.kas_workflow_triggers.recheck_step_approvals"


@web.middleware
async def _dashboard_owner_request(request: web.Request, handler):
    request["app"] = ""
    request["user"] = "local-app"
    return await handler(request)


def _app(state) -> web.Application:
    app = web.Application(middlewares=[_dashboard_owner_request])
    app["state"] = state
    app.router.add_post("/api/chat/mode", api_chat_mode)
    app.router.add_post("/api/chat/slots/{slot}/approve", api_chat_slot_approve)
    return app


@pytest.mark.parametrize(
    ("mode", "approving", "yolo_on"),
    [("trust", {"s1"}, ()), ("trust_reads", set(), ()), ("yolo", {"s1", "s2"}, {"s1", "s2"})],
)
@pytest.mark.asyncio
async def test_a_mode_change_rechecks_held_step_approvals(
    state, monkeypatch, mode, approving, yolo_on
):
    from kiro_crew.dashboard import chat_yolo

    if mode == "yolo":
        # YOLO is on the whole gateway in Settings, so the picker's YOLO is not refused.
        monkeypatch.setattr(chat_yolo, "scope", lambda: chat_yolo.SCOPE_GATEWAY)
    state.get_or_create_slot("s1", origin=SlotOrigin.USER)
    state.get_or_create_slot("s2", origin=SlotOrigin.USER)
    with patch(_RECHECK, new=AsyncMock(return_value=0)) as recheck:
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/mode", json={"mode": mode, "slot": "s1"})
            assert resp.status == 200
    recheck.assert_awaited_once_with(approving, yolo_on=yolo_on)


@pytest.mark.asyncio
async def test_a_refused_mode_change_rechecks_nothing(state):
    state.get_or_create_slot("s1", origin=SlotOrigin.USER)
    with patch(_RECHECK, new=AsyncMock(return_value=0)) as recheck:
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post("/api/chat/mode", json={"mode": "bogus", "slot": "s1"})
            assert resp.status == 400
    recheck.assert_not_awaited()


@pytest.mark.parametrize(("action", "rechecks"), [("trust", 1), ("approved", 0)])
@pytest.mark.asyncio
async def test_the_cards_trust_press_rechecks_and_an_approve_does_not(state, action, rechecks):
    slot = state.get_or_create_slot("selected", origin=SlotOrigin.USER)
    row = slot.append(
        "permission", "Tool", json.dumps({"request_id": "req-1", "trust_grantable": "1"})
    )
    future = asyncio.get_running_loop().create_future()
    slot.register_approval("req-1", future, row)
    with patch(_RECHECK, new=AsyncMock(return_value=0)) as recheck:
        async with TestClient(TestServer(_app(state))) as client:
            resp = await client.post(
                "/api/chat/slots/selected/approve",
                json={
                    "origin": "native",
                    "request_id": "req-1",
                    "request_mid": row_mid(row),
                    "action": action,
                },
            )
            assert resp.status == 200, await resp.text()
    assert future.done()
    assert recheck.await_count == rechecks
