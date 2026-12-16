"""The seven conversation routes for an app credential of local authorization: an app
makes, lists, reads, updates, archives and deletes only the conversations of its own
grant.

The routes run on ``test_crew_api_grant_turn``'s harness, whose middleware sets what
token auth sets for a verified credential, so each record names the grant that made
it. What token auth itself decides (the routes are served to apps, a paused grant) is
checked through the real middleware at the end.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_crew_api_app_credential import _bearer, _error, _grant, _send
from test_crew_api_app_credential import audit as _audit_fixture
from test_crew_api_app_credential import clear_nonces as _clear_nonces_fixture
from test_crew_api_app_credential import clock as _clock_fixture
from test_crew_api_app_credential import store as _store_fixture
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    AS_OWNER,
    ASK,
    GRANT,
    OTHER_GRANT,
    _as_grant,
    _ask,
    _contract_error,
    _hermetic_home,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_crew_api_grant_turn import grants as _grants_fixture

from kiro_crew.dashboard import crew_api_auth, crew_api_conversations
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, Caller, ConversationStore
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.testing.wait import async_wait_until, await_until

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
clock = _clock_fixture
store = _store_fixture
client = _grant_turn_client  # the route fixture of the grant turn tests
grants = _grants_fixture

PATH = "/v1/conversations"
WRITER = "responses:write"
READER = "conversations:read"
BOTH = f"{WRITER} {READER}"
CHATS = "chats:write"
#: Every scope the seven routes ask for between them.
EVERY = f"{BOTH} {CHATS}"
#: Every scope a local grant can hold that these routes do not ask for.
NEITHER = "bots:chat bots:read artifacts:read"

#: The seven routes: method, path under one conversation, the scope its row asks for.
ROUTES = [
    ("POST", "", WRITER),
    ("GET", "", READER),
    ("GET", "/{id}", READER),
    ("POST", "/{id}", WRITER),
    ("DELETE", "/{id}", WRITER),
    ("GET", "/{id}/items", READER),
    ("POST", "/{id}/archive", CHATS),
]
#: The five that name one conversation.
ONE = [route for route in ROUTES if route[1]]


async def _call(client, method: str, suffix: str, headers: dict[str, str], conversation: str = ""):
    """One route's answer and its body. A POST sends the body its route asks for."""
    path = PATH + suffix.replace("{id}", conversation)
    body = {"json": {"metadata": {"k": "v"}}} if method == "POST" else {}
    response = await client.request(method, path, headers=headers, **body)
    return response, await response.json()


async def _made(client, headers: dict[str, str]) -> str:
    response, body = await _call(client, "POST", "", headers)
    assert response.status == 200, body
    return str(body["id"])


@pytest.mark.asyncio
async def test_an_app_makes_reads_updates_lists_and_deletes_its_own_conversation(
    client, monkeypatch
) -> None:
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: client.audit)
    mine = await _made(client, _as_grant(scopes=WRITER))
    record = client.app[CONVERSATIONS_KEY].load(mine, Caller(GRANT))
    assert record is not None and record["created_by_grant"] == GRANT
    row = client.audit.log_api_access.call_args.kwargs
    assert (row["caller"], row["resources"]) == (f"app:{GRANT}", f"conversation={mine}")

    response, read = await _call(client, "GET", "/{id}", _as_grant(scopes=READER), mine)
    assert (response.status, read["id"], read["metadata"]) == (200, mine, {"k": "v"})

    response = await client.post(
        f"{PATH}/{mine}", json={"metadata": {"n": "2"}}, headers=_as_grant(scopes=WRITER)
    )
    assert (response.status, (await response.json())["metadata"]) == (200, {"n": "2"})

    # A turn the app runs in it is its history; a turn that names no conversation
    # starts one of the app's own, which its list holds too.
    turn, ran = await _ask(client, {**ASK, "conversation": mine})
    assert (turn.status, ran["conversation"]) == (200, {"id": mine})
    _turn, alone = await _ask(client)
    started = alone["conversation"]["id"]

    response, listed = await _call(client, "GET", "", _as_grant(scopes=READER))
    assert response.status == 200
    assert {row["id"] for row in listed["data"]} == {mine, started}

    response, items = await _call(client, "GET", "/{id}/items", _as_grant(scopes=READER), mine)
    assert response.status == 200
    assert [item["role"] for item in items["data"]] == ["assistant", "user"]

    response, deleted = await _call(client, "DELETE", "/{id}", _as_grant(scopes=WRITER), mine)
    assert (response.status, deleted) == (
        200,
        {"id": mine, "object": "conversation.deleted", "deleted": True},
    )
    for method, suffix, scopes in ONE:
        response, body = await _call(client, method, suffix, _as_grant(scopes=scopes), mine)
        _contract_error(response, body, 404, "not_found")
    # Its turn went with it.
    response = await client.get(f"/v1/responses/{ran['id']}", headers=_as_grant(scopes=READER))
    _contract_error(response, await response.json(), 404, "not_found")


@pytest.mark.asyncio
async def test_another_grants_conversation_and_the_owners_are_not_found_to_an_app(client) -> None:
    theirs = await _made(client, _as_grant(OTHER_GRANT, WRITER))
    owners = await _made(client, AS_OWNER)
    mine = await _made(client, _as_grant(scopes=WRITER))

    for conversation in (theirs, owners):
        for method, suffix, scopes in ONE:
            response, body = await _call(
                client, method, suffix, _as_grant(scopes=scopes), conversation
            )
            _contract_error(response, body, 404, "not_found")
        # Nothing of it changed, and it is still its own caller's.
    assert client.app[CONVERSATIONS_KEY].load(theirs, Caller(OTHER_GRANT))["metadata"] == {"k": "v"}
    response, body = await _call(client, "GET", "/{id}", AS_OWNER, owners)
    assert (response.status, body["metadata"]) == (200, {"k": "v"})

    response, listed = await _call(client, "GET", "", _as_grant(scopes=READER))
    assert [row["id"] for row in listed["data"]] == [mine]
    # ``after`` is looked up in the caller's own list: another caller's id is the
    # answer an id nobody has gets.
    answers = []
    for after in (theirs, owners, "conv_" + "0" * 32):
        response = await client.get(f"{PATH}?after={after}", headers=_as_grant(scopes=READER))
        answers.append((response.status, (await response.json())["error"]["code"]))
    assert answers == [(400, "invalid_request")] * 3


@pytest.mark.asyncio
async def test_a_grants_conversation_is_not_found_to_the_owner(client) -> None:
    mine = await _made(client, _as_grant(scopes=WRITER))
    for method, suffix, _scopes in ONE:
        response, body = await _call(client, method, suffix, AS_OWNER, mine)
        _contract_error(response, body, 404, "not_found")
    response, listed = await _call(client, "GET", "", AS_OWNER)
    assert (response.status, listed["data"]) == (200, [])
    assert client.app[CONVERSATIONS_KEY].load(mine, Caller(GRANT)) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "suffix", "wanted"), ROUTES)
async def test_an_app_without_the_routes_scope_is_refused_before_a_record_is_read(
    client, monkeypatch, method, suffix, wanted
) -> None:
    mine = await _made(client, _as_grant(scopes=WRITER))

    def _no_read(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("a refused caller must not reach the records")

    for name in ("create", "load", "listed", "set_metadata", "delete", "claim"):
        monkeypatch.setattr(ConversationStore, name, _no_read)
    other = READER if wanted == WRITER else WRITER
    for scopes in (NEITHER, f"{NEITHER} {other}"):
        response, body = await _call(client, method, suffix, _as_grant(scopes=scopes), mine)
        _contract_error(response, body, 403, "insufficient_scope")


@pytest.mark.asyncio
async def test_a_conversation_with_a_turn_running_is_not_deleted(client) -> None:
    """409 to the app whose turn runs in it; an id nobody has to every other caller."""
    client.turn.release = asyncio.Event()
    asking = asyncio.ensure_future(_ask(client))
    live = client.app[STORE_KEY].live
    await async_wait_until(lambda: len(live) == 1, describe=lambda: "the app's turn is running")
    try:
        (entry,) = live.values()
        running = entry["response"]["conversation"]["id"]
        response, body = await _call(client, "DELETE", "/{id}", _as_grant(scopes=WRITER), running)
        _contract_error(response, body, 409, "response_in_progress")
        for headers in (_as_grant(OTHER_GRANT, WRITER), AS_OWNER):
            response, body = await _call(client, "DELETE", "/{id}", headers, running)
            _contract_error(response, body, 404, "not_found")
        # Read as running by its own app, and still there.
        response, read = await _call(client, "GET", "/{id}", _as_grant(scopes=READER), running)
        assert (response.status, read["crew"]["status"]) == (200, "running")
        assert len(live) == 1
    finally:
        client.turn.release.set()
        await await_until(asking, what="the turn to end")
    response, deleted = await _call(client, "DELETE", "/{id}", _as_grant(scopes=WRITER), running)
    assert (response.status, deleted["deleted"]) == (200, True)


@pytest.mark.asyncio
async def test_an_apps_idempotency_key_is_its_grants_own(client) -> None:
    keyed = {"Idempotency-Key": "make-7f3a"}
    first = await _made(client, {**_as_grant(scopes=WRITER), **keyed})
    again = await _made(client, {**_as_grant(scopes=WRITER), **keyed})
    theirs = await _made(client, {**_as_grant(OTHER_GRANT, WRITER), **keyed})
    owners = await _made(client, {**AS_OWNER, **keyed})
    assert again == first
    assert len({first, theirs, owners}) == 3


@pytest.mark.asyncio
async def test_an_app_keeps_at_most_its_limit_of_conversations_with_no_turn(
    client, monkeypatch
) -> None:
    from kiro_crew.dashboard.crew_api_instance_events import OWNER_STREAM

    # ``raising=False``: on a tree without the limit the third create is then answered
    # 200, and the test fails on that answer.
    monkeypatch.setattr(crew_api_conversations, "GRANT_EMPTY_CONVERSATIONS_MAX", 2, raising=False)
    monkeypatch.setattr(crew_api_conversations, "sel", lambda: client.audit)
    conversations = client.app[CONVERSATIONS_KEY]
    writer = _as_grant(scopes=WRITER)
    keyed = {**writer, "Idempotency-Key": "make-1"}
    first = await _made(client, keyed)
    second = await _made(client, writer)
    told = len(conversations.instance.events_after(OWNER_STREAM, 0, 100)["events"])

    response, body = await _call(client, "POST", "", writer)
    _contract_error(response, body, 403, "conversation_limit_reached")
    logged = client.audit.log_api_access.call_args.kwargs
    assert (logged["operation"], logged["outcome"], logged["error"]) == (
        crew_api_conversations.CREATE_OPERATION,
        "denied",
        "conversation_limit_reached",
    )
    assert {row["id"] for row in conversations.listed(Caller(GRANT))} == {first, second}
    assert len(conversations.instance.events_after(OWNER_STREAM, 0, 100)["events"]) == told
    # A retry of a create that was answered still gets its first answer.
    assert await _made(client, keyed) == first
    # A turn that starts a conversation is not refused.
    turn, _alone = await _ask(client)
    assert turn.status == 200
    # Another grant counts its own; the owner is not held to it.
    for _ in range(2):
        await _made(client, _as_grant(OTHER_GRANT, WRITER))
    for _ in range(3):
        await _made(client, AS_OWNER)

    # A turn run in one makes room, and so does a delete.
    turn, _ran = await _ask(client, {**ASK, "conversation": first})
    assert turn.status == 200
    third = await _made(client, writer)
    response, body = await _call(client, "POST", "", writer)
    _contract_error(response, body, 403, "conversation_limit_reached")
    response, _deleted = await _call(client, "DELETE", "/{id}", writer, third)
    assert response.status == 200
    await _made(client, writer)


# -- through token auth ---------------------------------------------------------------

ID = "conv_" + "0123456789abcdef" * 2
ALL = sorted(key for key in crew_api_auth.APP_SERVED_ROUTES if key[1].startswith(PATH))


def test_the_seven_routes_are_served_to_apps() -> None:
    assert ALL == sorted(
        (method, PATH + suffix.replace("{id}", "{conversation_id}"))
        for method, suffix, _scope in ROUTES
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "pattern"), ALL)
async def test_token_auth_lets_an_app_credential_through_to_each_route(
    store, clock, audit, method, pattern
) -> None:
    token = _grant(store, clock, scope=EVERY)["access_token"]
    path = pattern.replace("{conversation_id}", ID)
    resp, _request, ran = await _send(path=path, method=method, headers=_bearer(token))
    assert (resp.status, ran) == (200, True)
    assert audit.log_api_access.call_args.kwargs["outcome"] == "allowed"


@pytest.mark.asyncio
@pytest.mark.parametrize(("method", "pattern"), ALL)
async def test_a_paused_grant_is_refused_on_each_route(
    store, clock, audit, method, pattern
) -> None:
    tokens = _grant(store, clock, scope=EVERY)
    assert store.update(tokens["grant_id"], pause=True, bots=None, caller="U_HOST_OWNER")
    path = pattern.replace("{conversation_id}", ID)
    resp, _request, ran = await _send(
        path=path, method=method, headers=_bearer(tokens["access_token"])
    )
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "grant_paused")
