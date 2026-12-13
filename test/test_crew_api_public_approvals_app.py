"""``GET /v1/crew/approvals`` and ``GET /v1/crew/approvals/{approval_id}`` for an app
credential of local authorization: an app reads only the approvals of the turns its
own grant started, and answers none.

The turns run through ``POST /v1/responses`` on ``test_crew_api_grant_turn``'s harness,
whose middleware sets what token auth sets for a verified credential, so each running
turn's session names the grant that started it. The approval is the turn's own tool
prompt, registered on that session as the engine's request is. What token auth itself
decides (the routes are served to apps, a paused grant) is checked through the real
middleware at the end.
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
from test_crew_api_approvals import _native
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    AS_OWNER,
    OTHER_GRANT,
    _as_grant,
    _contract_error,
    _hermetic_home,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_crew_api_grant_turn import grants as _grants_fixture
from test_crew_api_response_cancel_app import OWNERS_ASK, _cancel, _Held
from test_crew_api_responses import _valid

from kiro_crew.dashboard import crew_api_public_approvals as public
from kiro_crew.dashboard.crew_api_app_turn import GRANT_SLOT_PREFIX

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
clock = _clock_fixture
store = _store_fixture
client = _grant_turn_client  # the route fixture of the grant turn tests
grants = _grants_fixture

OWNER_ROUTE = "/v1/crew/owner/approvals"
READER = "responses:write bots:chat conversations:read"
AS_APP = _as_grant(scopes=READER)
AS_OTHER_APP = _as_grant(OTHER_GRANT, READER)


async def _listed(client, headers: dict[str, str], **params: str) -> list[dict[str, Any]]:
    response = await client.get(public.LIST_PATH, params=params, headers=headers)
    body = await response.json()
    assert response.status == 200, body
    _valid("ApprovalList", body)
    return body["data"]


async def _read(client, approval_id: str, headers: dict[str, str]):
    response = await client.get(f"{public.LIST_PATH}/{approval_id}", headers=headers)
    return response, await response.json()


async def _waiting(client, held: _Held, headers: dict[str, str], body: Any = None, **meta: str):
    """Start one turn as *headers*' caller and raise its own tool prompt: the turn's
    id, the approval's id and the prompt's future."""
    response_id = await held.start(headers, body)
    slot = held.live[response_id]["slot"]
    future = _native(client.state, "rid-" + response_id, slot_key=slot.key, **meta)
    listed = await client.get(OWNER_ROUTE, params={"conversation": slot.key}, headers=AS_OWNER)
    (row,) = (await listed.json())["data"]
    assert row["state"] == "pending"
    return response_id, row["id"], future


async def _decide(client, approval_id: str, decision: str) -> None:
    answered = await client.post(
        f"{OWNER_ROUTE}/{approval_id}/decision", json={"decision": decision}, headers=AS_OWNER
    )
    assert answered.status == 200, await answered.text()


@pytest.mark.asyncio
async def test_an_app_reads_the_approval_its_own_turn_waits_on(client) -> None:
    held = _Held(client)
    mine, approval_id, _future = await _waiting(client, held, AS_APP)
    assert held.live[mine]["slot"].key.startswith(GRANT_SLOT_PREFIX)

    (row,) = await _listed(client, AS_APP)
    assert (row["id"], row["response"], row["state"]) == (approval_id, mine, "pending")
    assert row["conversation"] == held.live[mine]["response"]["conversation"]["id"]
    # An app answers no approval, so it is told it cannot answer this one.
    assert row["answerable_by_you"] is False
    response, read = await _read(client, approval_id, AS_APP)
    assert response.status == 200 and read == row
    _valid("Approval", read)
    assert await _listed(client, AS_APP, conversation=row["conversation"]) == [row]

    await _decide(client, approval_id, "allow")
    _response, answered = await _read(client, approval_id, AS_APP)
    assert (answered["state"], answered["decided_by"]) == ("allowed", {"kind": "owner"})
    assert answered["answerable_by_you"] is False
    assert await _listed(client, AS_APP) == []
    assert await _listed(client, AS_APP, state="allowed") == [answered]
    # From the turn's kept record once it has ended.
    await held.end()
    _response, kept = await _read(client, approval_id, AS_APP)
    assert kept == answered


#: What the engine and the model said of one call. The markers are in no other field.
CALL = {
    "tool_title": "Running: cat /srv/title-marker",
    "tool_purpose": "Read the purpose-marker file",
    "tool_input": "cat /srv/argument-marker",
}
MARKERS = ("title-marker", "purpose-marker", "argument-marker")


@pytest.mark.asyncio
async def test_an_app_reads_no_model_written_text_of_the_call(client) -> None:
    held = _Held(client)
    mine, approval_id, _future = await _waiting(client, held, AS_APP, **CALL)
    session = held.live[mine]["slot"].key

    def bare(row: dict[str, Any]) -> None:
        # The engine's own name for the tool, and nothing the model wrote.
        assert row["tool"] == "shell"
        assert "reason" not in row and "arguments" not in row
        text = json.dumps(row)
        assert not [marker for marker in MARKERS if marker in text]
        assert session not in text
        _valid("Approval", row)

    (listed,) = await _listed(client, AS_APP)
    bare(listed)
    # The owner reads the same approval whole, on the Owner route.
    read = await client.get(f"{OWNER_ROUTE}/{approval_id}", headers=AS_OWNER)
    owners = await read.json()
    assert (owners["tool"], owners["reason"]) == ("shell", CALL["tool_purpose"])
    assert owners["arguments"] == {"input": CALL["tool_input"]}

    await _decide(client, approval_id, "allow")
    await held.end()
    _response, kept = await _read(client, approval_id, AS_APP)
    bare(kept)
    assert kept["decided_by"] == {"kind": "owner"}


@pytest.mark.asyncio
async def test_an_app_is_not_given_the_calls_title_for_the_tools_name(client) -> None:
    held = _Held(client)
    # An engine that names no tool: the Owner route falls back to the call's title.
    _mine, approval_id, _future = await _waiting(client, held, AS_APP, **CALL, tool_name="")
    try:
        (row,) = await _listed(client, AS_APP)
        assert "tool" not in row and "reason" not in row
        assert not [marker for marker in MARKERS if marker in json.dumps(row)]
        _valid("Approval", row)
        read = await client.get(f"{OWNER_ROUTE}/{approval_id}", headers=AS_OWNER)
        assert (await read.json())["tool"] == CALL["tool_title"]
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_the_owner_still_reads_the_reason_and_the_title_of_its_own_turns_call(client) -> None:
    held = _Held(client)
    await _waiting(client, held, AS_OWNER, OWNERS_ASK, **CALL, tool_name="")
    try:
        (row,) = await _listed(client, AS_OWNER)
        assert (row["tool"], row["reason"]) == (CALL["tool_title"], CALL["tool_purpose"])
        assert "arguments" not in row
    finally:
        await held.end()


@pytest.mark.parametrize(
    ("starter", "body", "reader"),
    [
        (AS_APP, None, AS_OTHER_APP),
        (AS_APP, None, AS_OWNER),
        (AS_OWNER, OWNERS_ASK, AS_APP),
    ],
    ids=["another-app", "the-owner", "the-owners-turn-to-an-app"],
)
@pytest.mark.asyncio
async def test_another_callers_approval_is_not_listed_and_not_found(
    client, starter, body, reader
) -> None:
    held = _Held(client)
    _mine, approval_id, _future = await _waiting(client, held, starter, body)

    async def hidden() -> None:
        for state in ("pending", "allowed"):
            assert await _listed(client, reader, state=state) == []
        response, refused = await _read(client, approval_id, reader)
        _contract_error(response, refused, 404, "not_found")

    await hidden()
    # Its own caller reads it; only the owner could answer it.
    (row,) = await _listed(client, starter)
    assert (row["id"], row["answerable_by_you"]) == (approval_id, starter is AS_OWNER)
    await _decide(client, approval_id, "allow")
    await held.end()
    # Also from the kept record of the ended turn.
    await hidden()
    response, kept = await _read(client, approval_id, starter)
    assert (response.status, kept["state"]) == (200, "allowed")


@pytest.mark.asyncio
async def test_a_page_and_a_filter_reach_only_the_callers_own_approvals(client) -> None:
    held = _Held(client)
    _mine, mine_id, _future = await _waiting(client, held, AS_APP)
    _theirs, their_id, _other = await _waiting(client, held, AS_OTHER_APP)
    try:
        (theirs,) = await _listed(client, AS_OTHER_APP)
        assert theirs["id"] == their_id
        assert await _listed(client, AS_APP, conversation=theirs["conversation"]) == []
        # Another caller's approval is not in this list, so no page starts after it.
        response = await client.get(public.LIST_PATH, params={"after": their_id}, headers=AS_APP)
        _contract_error(response, await response.json(), 400, "invalid_request")
        assert await _listed(client, AS_APP, after=mine_id) == []
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_an_app_reads_turn_cancelled_after_it_cancels_its_turn(client) -> None:
    held = _Held(client)
    mine, approval_id, future = await _waiting(client, held, AS_APP)

    response, body = await _cancel(client, mine, AS_APP)
    assert (response.status, body["status"]) == (200, "cancelled")
    await held.end()

    response, read = await _read(client, approval_id, AS_APP)
    assert response.status == 200
    assert (read["state"], read["expired_reason"]) == ("expired", "turn_cancelled")
    assert read["answerable_by_you"] is False and future.done()


@pytest.mark.parametrize("path", [public.LIST_PATH, f"{public.LIST_PATH}/apr_{'0' * 32}"])
@pytest.mark.asyncio
async def test_an_app_without_conversations_read_reads_no_approval(client, path) -> None:
    response = await client.get(path, headers=_as_grant())
    _contract_error(response, await response.json(), 403, "insufficient_scope")


@pytest.mark.asyncio
async def test_an_id_nobody_was_given_is_not_found_to_an_app(client) -> None:
    response, refused = await _read(client, "apr_" + "0" * 32, AS_APP)
    _contract_error(response, refused, 404, "not_found")


# -- through token auth ---------------------------------------------------------------

PATHS = [public.LIST_PATH, f"{public.LIST_PATH}/apr_{'0123456789abcdef' * 2}"]


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.asyncio
async def test_token_auth_lets_an_app_credential_through_to_the_approvals(
    store, clock, audit, path
) -> None:
    token = _grant(store, clock, scope="conversations:read")["access_token"]
    resp, _request, ran = await _send(path=path, headers=_bearer(token))
    assert (resp.status, ran) == (200, True)
    assert audit.log_api_access.call_args.kwargs["outcome"] == "allowed"


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.asyncio
async def test_token_auth_refuses_a_credential_without_the_scope(store, clock, audit, path) -> None:
    token = _grant(store, clock, scope="responses:write")["access_token"]
    resp, _request, ran = await _send(path=path, headers=_bearer(token))
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "insufficient_scope")


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.asyncio
async def test_a_paused_grant_is_refused_on_the_approvals(store, clock, audit, path) -> None:
    tokens = _grant(store, clock, scope="conversations:read")
    assert store.update(tokens["grant_id"], pause=True, bots=None, caller="U_HOST_OWNER")
    resp, _request, ran = await _send(path=path, headers=_bearer(tokens["access_token"]))
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "grant_paused")
