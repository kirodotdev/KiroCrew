"""A restored chat shares its creator's process again once that creator acts on it.

A slot read back from disk (an idle close, a gateway restart) carries no live stamp,
so ``share_principal_of`` answers its own key and it shares with nobody. The next
reopen or send by a request the gateway authenticated as the recorded creator puts
the stamp back (``shared_crew.attribution.restamp_live_creator``). The record alone
grants nothing: an agent that writes another person's id into it gets a shared
process only if that person then acts on the chat.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from sharing_isolated import _people_isolated  # noqa: F401

from kiro_crew.acp import chat_runtime_sharing_fabric as sharing_fabric
from kiro_crew.shared_crew.attribution import restore_from_metadata
from kiro_crew.shared_crew.contracts import (
    ACTOR_REQUEST_KEY,
    SESSION_ATTRIBUTION_META_KEY,
    ActorContext,
    AttributionAvailability,
    DisplaySnapshot,
    Principal,
    PrincipalKind,
    Provenance,
    SessionAttribution,
    Transport,
    principal_id_for,
)

#: The head's sharing rules are the runtime fabric's; main's preview answer is
#: pinned by main's own copy of these tests (Guard 3).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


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


def _record(creator: Principal) -> dict:
    return {
        SESSION_ATTRIBUTION_META_KEY: SessionAttribution(
            creator=creator, availability=AttributionAvailability.RECORDED, created_at=1.0
        ).to_dict()
    }


def _client(state, principal: Principal) -> TestClient:
    from kiro_crew.dashboard.chat_handlers import api_chat, api_chat_slot_resume

    @web.middleware
    async def actor(request: web.Request, handler):
        request["app"] = ""
        request["user"] = "local-app"
        request["is_dashboard_user"] = True
        request["internal_auth"] = False
        request[ACTOR_REQUEST_KEY] = ActorContext(
            principal=principal, request_id="r", transport=Transport.HTTP
        )
        return await handler(request)

    app = web.Application(middlewares=[actor])
    app["state"] = state
    app.router.add_post("/api/chat", api_chat)
    app.router.add_post("/api/chat/slots/{slot}/resume", api_chat_slot_resume)
    return TestClient(TestServer(app))


@pytest.fixture
def state(tmp_path, monkeypatch):
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_share_readers import _share_principal

    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.broadcast_ws_owners = MagicMock()
    st.push_slots_update = MagicMock()
    st.owner_id = ""
    st.subagents = None
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", AsyncMock())
    sharing_fabric.set_share_principal_reader(lambda key: _share_principal(st, key))
    yield st
    sharing_fabric.set_share_principal_reader(None)


def _on_disk(state, name: str, creator: Principal) -> None:
    """A session the idle sweep closed: transcript and metadata line, no live slot."""
    key = f"dashboard:{name}"
    state.conversation_log.append(key, "user", "earlier")
    state.conversation_log.append(key, "assistant", "reply")
    state.conversation_log.update_metadata(key, _record(creator))
    assert state._slots.get(name) is None


def _restored(state, name: str, creator: Principal):
    """A slot the startup restore rebuilt from its metadata line after a restart."""
    slot = state.get_or_create_slot(name)
    restore_from_metadata(slot, _record(creator))
    return slot


async def _resume(state, name: str, principal: Principal) -> None:
    async with _client(state, principal) as client:
        resp = await client.post(
            f"/api/chat/slots/{name}/resume", json={"key": f"dashboard:{name}"}
        )
        assert resp.status == 200, await resp.text()


async def _send(state, name: str, principal: Principal) -> None:
    with patch("kiro_crew.dashboard.chat_handlers._maybe_auto_title", new=AsyncMock()):
        async with _client(state, principal) as client:
            resp = await client.post("/api/chat", json={"slot": name, "message": "back"})
            assert resp.status == 200, await resp.text()


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # the live restamp is the fabric's
async def test_the_creator_reopening_an_idle_closed_chat_shares_again(state):
    await asyncio.to_thread(_on_disk, state, "c-idle", ALICE)
    await _resume(state, "c-idle", ALICE)
    assert sharing_fabric.share_principal_of("dashboard:c-idle") == ALICE.id


@pytest.mark.asyncio
@pytest.mark.usefixtures("runtime_fabric_on")  # the live restamp is the fabric's
async def test_the_creator_sending_after_a_restart_shares_again(state):
    _restored(state, "c-restart", ALICE)
    assert sharing_fabric.share_principal_of("dashboard:c-restart") == "dashboard:c-restart"
    await _send(state, "c-restart", ALICE)
    assert sharing_fabric.share_principal_of("dashboard:c-restart") == ALICE.id


@pytest.mark.asyncio
async def test_a_forged_creator_record_and_another_person_s_request_share_nothing(state):
    # Bob's agent wrote Alice's principal into the chat's record; Bob reopens and sends.
    await asyncio.to_thread(_on_disk, state, "c-forged", ALICE)
    await _resume(state, "c-forged", BOB)
    assert sharing_fabric.share_principal_of("dashboard:c-forged") == "dashboard:c-forged"
    _restored(state, "c-forged-live", ALICE)
    await _send(state, "c-forged-live", BOB)
    assert sharing_fabric.share_principal_of("dashboard:c-forged-live") == "dashboard:c-forged-live"
