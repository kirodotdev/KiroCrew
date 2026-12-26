"""``GET /v1/responses/{response_id}`` and its ``input_items`` for an app credential of
local authorization: an app reads back only the turns its own grant started.

The turns are run through ``POST /v1/responses`` on ``test_crew_api_grant_turn``'s
harness, whose middleware sets what token auth sets for a verified credential, so each
record names the grant that started it. What token auth itself decides (the route is
served to apps, a paused grant) is checked through the real middleware at the end;
``test_crew_api_grant_pause_auth`` walks every app route for ``grant_paused``.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from test_crew_api_app_credential import _bearer, _error, _grant, _send
from test_crew_api_app_credential import audit as _audit_fixture
from test_crew_api_app_credential import clear_nonces as _clear_nonces_fixture
from test_crew_api_app_credential import clock as _clock_fixture
from test_crew_api_app_credential import store as _store_fixture
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    AS_OWNER,
    OTHER_GRANT,
    _as_grant,
    _ask,
    _contract_error,
    _hermetic_home,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_crew_api_grant_turn import grants as _grants_fixture

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
clock = _clock_fixture
store = _store_fixture
client = _grant_turn_client  # the route fixture of the grant turn tests
grants = _grants_fixture

PATH = "/v1/responses"
CHAT = "responses:write bots:chat"
#: The scopes a reader holds: only the one that runs turns, or the one that reads them.
WRITER = CHAT
READER = "conversations:read"
BOTH = ("", "/input_items")


async def _turn(client, headers: dict[str, str]) -> str:
    response, body = await _ask(client, headers=headers)
    assert (response.status, body["status"]) == (200, "completed"), body
    return str(body["id"])


async def _read(client, response_id: str, suffix: str, headers: dict[str, str]):
    response = await client.get(f"{PATH}/{response_id}{suffix}", headers=headers)
    return response, await response.json()


def _events(text: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: {")]


@pytest.mark.asyncio
async def test_an_app_reads_its_own_turn_as_the_owner_reads_the_owners(client) -> None:
    mine = await _turn(client, _as_grant())
    owners = await _turn(client, AS_OWNER)

    response, read = await _read(client, mine, "", _as_grant(scopes=WRITER))
    assert (response.status, read["id"], read["status"]) == (200, mine, "completed")
    for scopes in (READER, f"{READER} {WRITER}"):
        for suffix in BOTH:
            response, body = await _read(client, mine, suffix, _as_grant(scopes=scopes))
            assert response.status == 200, (scopes, suffix, body)
    _response, items = await _read(client, mine, "/input_items", _as_grant(scopes=READER))
    assert items["object"] == "list"
    assert [item["content"][0]["text"] for item in items["data"]] == ["hello from the app"]
    # The owner reads the owner's own turn, as before.
    for suffix in BOTH:
        response, _body = await _read(client, owners, suffix, AS_OWNER)
        assert response.status == 200, suffix


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes", [WRITER, READER])
async def test_another_grants_turn_and_the_owners_are_not_found_to_an_app(client, scopes) -> None:
    theirs = await _turn(client, _as_grant(OTHER_GRANT))
    owners = await _turn(client, AS_OWNER)

    for response_id in (theirs, owners):
        for suffix in ("", "?stream=true", "/input_items"):
            if suffix == "/input_items" and scopes == WRITER:
                continue  # refused by scope first, below
            response, body = await _read(client, response_id, suffix, _as_grant(scopes=scopes))
            _contract_error(response, body, 404, "not_found")


@pytest.mark.asyncio
async def test_a_grants_turn_is_not_found_to_the_owner(client) -> None:
    mine = await _turn(client, _as_grant())
    for suffix in BOTH:
        response, body = await _read(client, mine, suffix, AS_OWNER)
        _contract_error(response, body, 404, "not_found")


@pytest.mark.asyncio
async def test_an_app_without_the_scope_is_refused_before_anything_is_read(
    client, monkeypatch
) -> None:
    mine = await _turn(client, _as_grant())

    def _no_read(*_args: Any) -> None:
        raise AssertionError("a refused caller must not reach the records")

    from kiro_crew.dashboard.crew_api_conversations import ConversationStore

    monkeypatch.setattr(ConversationStore, "kept_turn", _no_read)
    cases = [
        ("", "bots:chat"),
        ("/input_items", "bots:chat"),
        # input_items is conversations:read alone.
        ("/input_items", WRITER),
    ]
    for suffix, scopes in cases:
        response, body = await _read(client, mine, suffix, _as_grant(scopes=scopes))
        _contract_error(response, body, 403, "insufficient_scope")


@pytest.mark.asyncio
async def test_an_apps_streamed_read_of_its_own_turn_replays_it(client) -> None:
    mine = await _turn(client, _as_grant())
    response = await client.get(f"{PATH}/{mine}?stream=true", headers=_as_grant(scopes=READER))
    assert (response.status, response.content_type) == (200, "text/event-stream")
    events = _events(await response.text())
    assert events[0]["response"]["id"] == mine
    assert events[-1]["type"] == "response.completed"


# -- through token auth ---------------------------------------------------------------

ID = "resp_" + "0123456789abcdef" * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", BOTH)
async def test_token_auth_lets_an_app_credential_through_to_both_routes(
    store, clock, audit, suffix
) -> None:
    token = _grant(store, clock, scope=READER)["access_token"]
    resp, _request, ran = await _send(path=f"{PATH}/{ID}{suffix}", headers=_bearer(token))
    assert (resp.status, ran) == (200, True)
    assert audit.log_api_access.call_args.kwargs["outcome"] == "allowed"


@pytest.mark.asyncio
@pytest.mark.parametrize("suffix", BOTH)
async def test_a_paused_grant_is_refused_on_both_routes(store, clock, audit, suffix) -> None:
    tokens = _grant(store, clock, scope=READER)
    assert store.update(tokens["grant_id"], pause=True, bots=None, caller="U_HOST_OWNER")
    resp, _request, ran = await _send(
        path=f"{PATH}/{ID}{suffix}", headers=_bearer(tokens["access_token"])
    )
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "grant_paused")
