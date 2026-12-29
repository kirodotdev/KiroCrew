"""Only a row's author may edit it or rewind to it, and the edited row names them.

The request's actor is published by a middleware in the request's own task,
as ``identity.publish_actor`` does; the real ``api_chat_slot_edit_resend`` and
``api_chat_slot_rewind`` then judge and write the row. ``_run_chat`` is patched,
so no backend session starts. The preview-off relay teammate reaches the routes
through the real relay ingress, header strip and token auth instead. The rule
itself is pinned by ``test_shared_crew_edit_rule.py``.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from shared_crew_host_isolation import host_isolation  # noqa: F401
from token_auth_helpers import clear_nonces  # noqa: F401 -- the autouse fixture registers by import

from kiro_crew.dashboard.chat_regenerate import (
    api_chat_slot_edit_resend,
    api_chat_slot_regenerate,
)
from kiro_crew.dashboard.chat_rewind import api_chat_slot_rewind
from kiro_crew.dashboard.kiro_relay.admission import relay_owner_subject
from kiro_crew.dashboard.kiro_relay.caller import CrewKind, HostBinding
from kiro_crew.dashboard.kiro_relay.ingress import (
    RELAY_INGRESS_APP_KEY,
    RelayIngress,
    relay_ingress_middleware,
)
from kiro_crew.dashboard.relay_headers import relay_header_strip_middleware
from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS
from kiro_crew.dashboard.token_auth import token_auth_middleware
from kiro_crew.shared_crew import attribution, preview
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    ActorContext,
    DisplaySnapshot,
    Principal,
    PrincipalKind,
    Provenance,
    Transport,
    principal_id_for,
)
from kiro_crew.shared_crew.identity import local_operator_principal


def _person(login: str) -> Principal:
    return Principal(
        id=principal_id_for("tailscale", "tailnet", login),
        kind=PrincipalKind.HUMAN,
        provider="tailscale",
        issuer="tailnet",
        subject=login,
        provenance=Provenance.TAILSCALE_SERVE,
        display=DisplaySnapshot(name=login.split("@")[0], login=login),
    )


ALICE = _person("alice@example.test")
BOB = _person("bob@example.test")


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.sessions.discard_conversation = AsyncMock(return_value=True)
    st.sessions.aflush = AsyncMock()
    st.sessions._session_map.get = MagicMock(return_value="")
    return st


def _client(state, actor: Principal) -> TestClient:
    @web.middleware
    async def as_actor(request: web.Request, handler):
        context = ActorContext(principal=actor, request_id="r", transport=Transport.HTTP)
        request[ACTOR_REQUEST_KEY] = context
        attribution.bind_request_author(context)
        return await handler(request)

    app = web.Application(middlewares=[as_actor])
    app["state"] = state
    app.router.add_post("/api/chat/slots/{slot}/edit-resend", api_chat_slot_edit_resend)
    app.router.add_post("/api/chat/slots/{slot}/regenerate", api_chat_slot_regenerate)
    app.router.add_post("/api/chat/slots/{slot}/rewind", api_chat_slot_rewind)
    return TestClient(TestServer(app))


def _author_id(row: dict) -> str | None:
    return ((row.get("meta") or {}).get("author") or {}).get("id")


@pytest.fixture
def preview_on(monkeypatch):
    monkeypatch.setattr(preview, "preview_enabled", lambda: True)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_bob_cannot_edit_or_rewind_to_alices_row(state, preview_on, route) -> None:
    slot = state.get_or_create_slot("s1")
    slot.append("user", "alice asks", meta={"author": ALICE.to_public_dict()})
    slot.append("assistant", "answer")
    slot.drain()
    run_chat = AsyncMock()

    with (
        patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat),
        patch("kiro_crew.dashboard.chat_rewind._run_chat", new=run_chat),
    ):
        async with _client(state, BOB) as client:
            resp = await client.post(
                f"/api/chat/slots/s1/{route}", json={"index": 0, "content": "bob edits"}
            )
            assert resp.status == 403
            assert (await resp.json())["code"] == "not_message_author"

    assert [m["content"] for m in slot.messages] == ["alice asks", "answer"]
    run_chat.assert_not_called()
    state.sessions.discard_conversation.assert_not_called()


def _relay_chat_client(state) -> TestClient:
    """The two chat routes behind the relay ingress, the header strip and token auth.

    Chained as both gateway chains order them, on a team Crew, as
    ``test_shared_crew_relay_people_read._relay_app`` builds them: token auth
    admits the caller the ingress published and publishes its actor.
    """
    ingress = RelayIngress(enabled=True)
    ingress.bind_host(HostBinding(crew_kind=CrewKind.TEAM, owner_user_id=""))
    app = web.Application(
        middlewares=[
            relay_ingress_middleware(strict_internal_paths=_STRICT_INTERNAL_API_PATHS),
            relay_header_strip_middleware,
            token_auth_middleware(),
        ]
    )
    app["state"] = state
    app["allowed_origins"] = set()
    app[RELAY_INGRESS_APP_KEY] = ingress
    app.router.add_post("/api/chat/slots/{slot}/edit-resend", api_chat_slot_edit_resend)
    app.router.add_post("/api/chat/slots/{slot}/rewind", api_chat_slot_rewind)
    return TestClient(TestServer(app))


@pytest.mark.asyncio
@pytest.mark.usefixtures("host_isolation")
@pytest.mark.parametrize("route", ["edit-resend", "rewind"])
async def test_preview_off_a_relay_teammate_cannot_edit_or_rewind_to_the_owners_row(
    state, monkeypatch, route
) -> None:
    monkeypatch.setattr(preview, "preview_enabled", lambda: False)
    owner_subject = relay_owner_subject(SimpleNamespace(app={"state": state}))
    slot = state.get_or_create_slot("s1")
    owner_row = attribution.stamp_principal_author({}, local_operator_principal(owner_subject))
    slot.append("user", "owner asks", meta=owner_row)
    slot.append("assistant", "answer")
    slot.drain()
    run_chat = AsyncMock()

    with (
        patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=run_chat),
        patch("kiro_crew.dashboard.chat_rewind._run_chat", new=run_chat),
    ):
        async with _relay_chat_client(state) as client:
            headers = client.server.app[RELAY_INGRESS_APP_KEY].stamp_headers(
                [], relay_user="kiro-user.teammate-ana-0002"
            )
            resp = await client.post(
                f"/api/chat/slots/s1/{route}",
                headers=headers,
                json={"index": 0, "content": "ana edits"},
            )
            assert resp.status == 403, await resp.text()
            assert (await resp.json())["code"] == "not_message_author"

    assert [m["content"] for m in slot.messages] == ["owner asks", "answer"]
    run_chat.assert_not_called()


@pytest.mark.asyncio
async def test_bob_editing_his_own_row_is_attributed_to_bob(state, preview_on) -> None:
    slot = state.get_or_create_slot("s1")
    slot.append("user", "bob asks", meta={"author": BOB.to_public_dict()})
    slot.append("assistant", "answer")
    slot.drain()

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=AsyncMock()):
        async with _client(state, BOB) as client:
            resp = await client.post(
                "/api/chat/slots/s1/edit-resend", json={"index": 0, "content": "bob edits"}
            )
            assert resp.status == 200
            await asyncio.sleep(0)

    rows = [m for m in slot.messages if m["role"] == "user"]
    assert [m["content"] for m in rows] == ["bob edits"]
    assert _author_id(rows[0]) == BOB.id


@pytest.mark.asyncio
async def test_regenerate_keeps_the_original_author(state) -> None:
    slot = state.get_or_create_slot("s1")
    slot.append("user", "alice asks", meta={"author": ALICE.to_public_dict()})
    slot.append("assistant", "answer")
    slot.drain()

    with patch("kiro_crew.dashboard.chat_regenerate._run_chat", new=AsyncMock()):
        async with _client(state, BOB) as client:
            resp = await client.post("/api/chat/slots/s1/regenerate")
            assert resp.status == 200
            await asyncio.sleep(0)

    rows = [m for m in slot.messages if m["role"] == "user"]
    assert [_author_id(m) for m in rows] == [ALICE.id]
