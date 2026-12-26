"""Which press on an approval card is a yes for the session (``session_approvals``).

Under Trust a card's button names what a yes covers until the chat ends. Only that button
says so (``scope`` in the decide body), and only a person on the owner's dashboard may: an
answer from anywhere else, or one that does not say it, covers the one call. Both decide
routes are the real ones, through an aiohttp client.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state

from kiro_crew.dashboard import session_approvals
from kiro_crew.dashboard.chat_handlers import api_chat_slot_approve
from kiro_crew.dashboard.handlers.sessions import api_approval_resolve
from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.dashboard.state import SlotOrigin
from kiro_crew.shared_crew import teammate_access
from kiro_crew.testing.wait import async_wait_until, await_until

SLOT = "chat-1"


@pytest.fixture
def state(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    _floor_monkeypatch.setattr(
        teammate_access, "teammate_passes_owner_gate", lambda r: r.get("user") == "teammate"
    )
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.owner_id = ""
    st.get_or_create_slot(SLOT, origin=SlotOrigin.USER)
    return st


def _client(state: Any, user: str) -> TestClient:
    @web.middleware
    async def _signed_in(request: web.Request, handler: Any) -> Any:
        if user == "internal":
            request["internal_auth"] = True
        else:
            request["app"], request["user"] = "", user
        return await handler(request)

    app = web.Application(middlewares=[_signed_in])
    app["state"] = state
    app.router.add_post("/api/approvals/{id}/{action}", api_approval_resolve)
    app.router.add_post("/api/chat/slots/{slot}/approve", api_chat_slot_approve)
    return TestClient(TestServer(app))


_CALLERS = [
    ("local-app", {}, {"scope": "session"}, True),
    ("teammate", {}, {"scope": "session"}, True),
    ("local-app", {}, {}, False),
    ("local-app", {}, {"scope": "call"}, False),
    ("local-app", {PANE_RELAY_MARKER: "1"}, {"scope": "session"}, False),
]
_IDS = ["owner", "teammate", "says_nothing", "says_something_else", "relayed_pane"]


@pytest.mark.parametrize(("user", "headers", "says", "for_session"), _CALLERS, ids=_IDS)
@pytest.mark.asyncio
async def test_a_chats_own_card(state, user, headers, says, for_session):
    slot, future = state.get_slot(SLOT), asyncio.get_running_loop().create_future()
    card = {"request_id": "req-1", session_approvals.CARD_META_KEY: "aws ec2"}
    slot.register_approval("req-1", future, slot.append("permission", "Tool", json.dumps(card)))
    body = {
        "action": "approved",
        "origin": "native",
        "request_id": "req-1",
        "request_mid": slot.approval_instance("req-1"),
    }
    async with _client(state, user) as client:
        resp = await client.post(
            f"/api/chat/slots/{SLOT}/approve", json={**body, **says}, headers=headers
        )
        assert resp.status == 200, await resp.text()
    assert future.result() == "approved"
    assert session_approvals.is_session_yes(future) is for_session


@pytest.mark.parametrize(
    ("user", "headers", "says", "for_session"),
    [*_CALLERS, ("internal", {}, {"scope": "session"}, False)],
    ids=[*_IDS, "internal_caller"],
)
@pytest.mark.asyncio
async def test_a_sub_agents_card(state, user, headers, says, for_session):
    """The approver there is told only yes or no, so it takes the session's yes beside it."""
    asked = asyncio.ensure_future(
        state.request_approval("req-1", "subagent", "shell", slot=SLOT, session_allow="aws ec2")
    )
    pending = state._pending_approvals
    await async_wait_until(lambda: "req-1" in pending, describe=lambda: "no card was drawn")
    target = {"origin": "coordinator", "slot": SLOT, "instance": pending["req-1"]["instance"]}
    async with _client(state, user) as client:
        resp = await client.post(
            "/api/approvals/req-1/approve", params=target, json=says, headers=headers
        )
        assert resp.status == 200, await resp.text()
    assert await await_until(asked, what="the request being answered") is True
    assert session_approvals.take_session_yes(state, "req-1") is for_session
    assert session_approvals.take_session_yes(state, "req-1") is False


@pytest.mark.asyncio
async def test_an_answer_by_id_alone_covers_the_one_call(state):
    """It names no card, so it cannot say what the card's button said."""
    asked = asyncio.ensure_future(
        state.request_approval("req-1", "subagent", "shell", slot=SLOT, session_allow="aws ec2")
    )
    await async_wait_until(
        lambda: "req-1" in state._pending_approvals, describe=lambda: "no card was drawn"
    )
    async with _client(state, "local-app") as client:
        resp = await client.post("/api/approvals/req-1/approve", json={"scope": "session"})
        assert resp.status == 200, await resp.text()
    assert await await_until(asked, what="the request being answered") is True
    assert session_approvals.take_session_yes(state, "req-1") is False
