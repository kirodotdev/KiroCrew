"""``POST /v1/responses`` with ``background: true`` for a grant of a real local
authorization store, let in by the real token auth: from the owner's answer to the
finished response, with nothing of the grant or its credential stood in for."""

from __future__ import annotations

import asyncio
from urllib.parse import parse_qs, urlsplit

import pytest
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    ASK,
    BOT,
    PATH,
    ROSTER,
    _hermetic_home,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_local_authorization import ASK as GRANT_ASK
from test_local_authorization import ISSUER, REDIRECT, SUBJECT, VERIFIER, Clock

from kiro_crew.dashboard import crew_api_grant_turn
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.token_auth import token_auth_middleware

client = _grant_turn_client  # the route fixture of the grant turn tests

SCOPES = ["responses:write", "bots:chat", "conversations:read"]


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def grants(tmp_path, clock, monkeypatch) -> la.LocalAuthorization:
    """The gateway's local authorization, on a record of this test's own."""
    store = la.LocalAuthorization(tmp_path / "local-grants" / "state.json", b"k" * 32, clock)
    monkeypatch.setattr(la, "gateway_local_authorization", lambda: store)
    monkeypatch.setattr(crew_api_grant_turn, "_bot_identities", lambda cfg: dict(ROSTER))
    monkeypatch.setattr(crew_api_grant_turn.KiroCrewConfig, "load", lambda: object())
    return store


@pytest.fixture(autouse=True)
def _real_token_auth(_floor_monkeypatch) -> None:
    """The route fixture's stand-in for token auth gives way to token auth itself."""
    middleware = token_auth_middleware(port=5476)
    _floor_monkeypatch.setattr("test_crew_api_grant_turn._identity", middleware)


@pytest.mark.asyncio
async def test_a_stored_grants_background_turn_is_queued_announced_and_read_back(
    client, grants, clock
) -> None:
    ask = {**GRANT_ASK, "scope": " ".join(SCOPES)}
    _created, view = grants.authorize(ask, bots=[BOT])
    request_id = view["request_id"]
    grants.decide(request_id, True, SCOPES, bots=[BOT], identities=ROSTER, caller=SUBJECT)
    clock.now += la.POLL_INTERVAL_SECS
    _redirect, location = grants.authorize({**ask, "request_id": request_id}, bots=[BOT])
    (code,) = parse_qs(urlsplit(location).query)["code"]
    tokens = grants.exchange_code("notely-desktop", code, REDIRECT, VERIFIER, ISSUER)
    assert tokens["scope"].split() == SCOPES
    as_app = {"Authorization": f"Bearer {tokens['access_token']}"}

    client.turn.release = asyncio.Event()
    started = await client.post(PATH, json={**ASK, "background": True}, headers=as_app)
    queued = await started.json()
    assert (started.status, queued.get("status")) == (200, "queued"), queued

    waiting = asyncio.ensure_future(
        client.get("/v1/crew/events", params={"since": "0", "wait": "30"}, headers=as_app)
    )
    client.turn.release.set()
    page = await waiting
    assert page.status == 200, await page.text()
    (event,) = (await page.json())["events"]
    assert (event["type"], event["response"]) == ("response.completed", queued["id"])

    read = await client.get(f"{PATH}/{queued['id']}", headers=as_app)
    body = await read.json()
    assert (read.status, body.get("status")) == (200, "completed"), body
    assert body["output"][0]["content"][0]["text"] == "Done."
