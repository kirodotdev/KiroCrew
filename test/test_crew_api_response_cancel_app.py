"""``POST /v1/responses/{response_id}/cancel`` for an app credential of local
authorization: an app stops only the turns its own grant started.

The turns run through ``POST /v1/responses`` on ``test_crew_api_grant_turn``'s harness,
whose middleware sets what token auth sets for a verified credential, so each running
turn's session names the grant that started it. ``stop_slot_turn`` is the real one;
only the session manager's ``stop_turn`` is a stand-in that ends the turn's task. What
token auth itself decides (the route is served to apps, a paused grant) is checked
through the real middleware at the end.
"""

from __future__ import annotations

import asyncio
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
    ASK,
    OTHER_GRANT,
    _as_grant,
    _ask,
    _contract_error,
    _hermetic_home,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_crew_api_grant_turn import grants as _grants_fixture

from kiro_crew.dashboard.crew_api_response_records import STORE_KEY
from kiro_crew.testing.wait import async_wait_until, await_until

audit = _audit_fixture
clear_nonces = _clear_nonces_fixture
clock = _clock_fixture
store = _store_fixture
client = _grant_turn_client  # the route fixture of the grant turn tests
grants = _grants_fixture

PATH = "/v1/responses"
APPROVALS = "/v1/crew/owner/approvals"
WRITER = "responses:write bots:chat"
OWNERS_ASK = {"model": "writer", "input": "hi"}


async def _cancel(client, response_id: str, headers: dict[str, str]):
    response = await client.post(f"{PATH}/{response_id}/cancel", headers=headers)
    return response, await response.json()


async def _ask_stream(client, headers: dict[str, str]):
    response = await client.post(PATH, json={**ASK, "stream": True}, headers=headers)
    lines = (await response.text()).splitlines()
    return response, [json.loads(line[6:]) for line in lines if line.startswith("data: {")]


class _Held:
    """Turns held running, and how many stops the engine was sent for each session."""

    def __init__(self, client) -> None:
        self.client = client
        self.live = client.app[STORE_KEY].live
        self.asking: list[asyncio.Future] = []
        self.stops: list[str] = []
        client.turn.release = asyncio.Event()

        async def _stop_turn(key: str, **_kwargs: Any) -> str:
            # What the engine does with a stop: the turn's task ends.
            # The session's key is its slot's key behind the dashboard channel's name.
            self.stops.append(key)
            for entry in list(self.live.values()):
                if key.rpartition(":")[2] == entry["slot"].key:
                    entry["slot"].task.cancel()
            return "soft"

        client.state.sessions.stop_turn = _stop_turn
        client.state.sessions.compaction_in_flight = lambda _key: False

    async def start(self, headers: dict[str, str], body: Any = None, ask: Any = None) -> str:
        """Start one turn as *headers*' caller; the id of the turn now running."""
        before = set(self.live)
        asked = _ask(self.client, body, headers) if ask is None else ask(self.client, headers)
        self.asking.append(asyncio.ensure_future(asked))
        await async_wait_until(
            lambda: len(self.live) == len(before) + 1,
            describe=lambda: f"{len(self.live)} turns are running",
        )
        (response_id,) = set(self.live) - before
        return response_id

    def running(self, response_id: str) -> bool:
        return response_id in self.live and not self.live[response_id]["slot"].task.done()

    async def end(self) -> list[Any]:
        self.client.turn.release.set()
        return await await_until(asyncio.gather(*self.asking), what="the held turns to end")


@pytest.mark.asyncio
async def test_an_app_stops_its_own_running_turn_and_every_answer_agrees(client) -> None:
    held = _Held(client)
    mine = await held.start(_as_grant())

    response, body = await _cancel(client, mine, _as_grant(scopes=WRITER))
    assert response.status == 200, body
    assert (body["id"], body["status"], body["output"]) == (mine, "cancelled", [])
    assert len(held.stops) == 1
    # The request that ran the turn, the app's read and a second call answer the same.
    ((_response, answered),) = await held.end()
    assert answered == body
    read = await client.get(f"{PATH}/{mine}", headers=_as_grant(scopes=WRITER))
    assert await read.json() == body
    again, second = await _cancel(client, mine, _as_grant(scopes=WRITER))
    assert (again.status, second) == (200, body)
    assert len(held.stops) == 1
    assert held.live == {}


@pytest.mark.asyncio
async def test_an_apps_streamed_turn_is_stopped_and_its_stream_ends(client) -> None:
    held = _Held(client)
    mine = await held.start(_as_grant(), ask=_ask_stream)

    response, body = await _cancel(client, mine, _as_grant())
    assert (response.status, body["status"]) == (200, "cancelled")
    ((stream, events),) = await held.end()
    assert stream.content_type == "text/event-stream"
    assert events[0]["response"]["id"] == mine
    assert events[-1]["response"] == body


@pytest.mark.asyncio
async def test_a_turn_that_had_ended_answers_the_app_its_state_unchanged(client) -> None:
    _response, ended = await _ask(client)
    assert ended["status"] == "completed"
    for _ in range(2):
        response, body = await _cancel(client, ended["id"], _as_grant())
        assert (response.status, body) == (200, ended)


@pytest.mark.asyncio
@pytest.mark.parametrize("theirs", [_as_grant(OTHER_GRANT), AS_OWNER], ids=["grant", "owner"])
async def test_another_callers_turn_is_not_found_to_an_app_and_runs_on(client, theirs) -> None:
    held = _Held(client)
    body = OWNERS_ASK if theirs is AS_OWNER else None
    running = await held.start(theirs, body)
    try:
        response, refused = await _cancel(client, running, _as_grant())
        _contract_error(response, refused, 404, "not_found")
        assert held.stops == [] and held.running(running)
    finally:
        ((_response, answered),) = await held.end()
    # It ended by itself, and its kept record is as absent to the app as it was running.
    assert answered["status"] == "completed"
    response, refused = await _cancel(client, running, _as_grant())
    _contract_error(response, refused, 404, "not_found")


@pytest.mark.asyncio
async def test_a_grants_turn_is_not_found_to_the_owner_and_runs_on(client) -> None:
    held = _Held(client)
    mine = await held.start(_as_grant())
    try:
        response, refused = await _cancel(client, mine, AS_OWNER)
        _contract_error(response, refused, 404, "not_found")
        assert held.stops == [] and held.running(mine)
    finally:
        await held.end()


@pytest.mark.asyncio
@pytest.mark.parametrize("scopes", ["bots:chat", "conversations:read"])
async def test_an_app_without_the_scope_is_refused_and_nothing_is_read_or_stopped(
    client, monkeypatch, scopes
) -> None:
    held = _Held(client)
    mine = await held.start(_as_grant())

    def _no_read(*_args: Any) -> None:
        raise AssertionError("a refused caller must not reach the records")

    from kiro_crew.dashboard.crew_api_conversations import ConversationStore

    try:
        with monkeypatch.context() as patched:
            patched.setattr(ConversationStore, "kept_turn", _no_read)
            response, refused = await _cancel(client, mine, _as_grant(scopes=scopes))
        _contract_error(response, refused, 403, "insufficient_scope")
        assert held.stops == [] and held.running(mine)
    finally:
        await held.end()


@pytest.mark.asyncio
async def test_an_id_nobody_ran_is_not_found_to_an_app(client) -> None:
    response, refused = await _cancel(client, "resp_" + "0" * 32, _as_grant())
    _contract_error(response, refused, 404, "not_found")


@pytest.mark.asyncio
async def test_an_approval_the_apps_turn_waited_on_reads_turn_cancelled(client) -> None:
    held = _Held(client)
    mine = await held.start(_as_grant())
    slot = held.live[mine]["slot"]
    waiting = _native(client.state, "rid", slot_key=slot.key)
    listed = await client.get(APPROVALS, params={"conversation": slot.key}, headers=AS_OWNER)
    (row,) = (await listed.json())["data"]
    assert row["state"] == "pending"

    response, body = await _cancel(client, mine, _as_grant())
    assert (response.status, body["status"]) == (200, "cancelled")
    await held.end()

    read = await client.get(f"{APPROVALS}/{row['id']}", headers=AS_OWNER)
    approval = await read.json()
    assert (approval["state"], approval["expired_reason"]) == ("expired", "turn_cancelled")
    assert waiting.done()
    # The owner cannot allow it afterwards: the tool does not run.
    allowed = await client.post(
        f"{APPROVALS}/{row['id']}/decision", json={"decision": "allow"}, headers=AS_OWNER
    )
    assert allowed.status == 409


# -- through token auth ---------------------------------------------------------------

ID = "resp_" + "0123456789abcdef" * 2


@pytest.mark.asyncio
async def test_token_auth_lets_an_app_credential_through_to_the_cancel(store, clock, audit) -> None:
    token = _grant(store, clock, scope="responses:write")["access_token"]
    resp, _request, ran = await _send(
        method="POST", path=f"{PATH}/{ID}/cancel", headers=_bearer(token)
    )
    assert (resp.status, ran) == (200, True)
    assert audit.log_api_access.call_args.kwargs["outcome"] == "allowed"


@pytest.mark.asyncio
async def test_token_auth_refuses_a_credential_without_the_scope(store, clock, audit) -> None:
    token = _grant(store, clock, scope="conversations:read")["access_token"]
    resp, _request, ran = await _send(
        method="POST", path=f"{PATH}/{ID}/cancel", headers=_bearer(token)
    )
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "insufficient_scope")


@pytest.mark.asyncio
async def test_a_paused_grant_is_refused_on_the_cancel(store, clock, audit) -> None:
    tokens = _grant(store, clock, scope="responses:write")
    assert store.update(tokens["grant_id"], pause=True, bots=None, caller="U_HOST_OWNER")
    resp, _request, ran = await _send(
        method="POST", path=f"{PATH}/{ID}/cancel", headers=_bearer(tokens["access_token"])
    )
    assert (resp.status, ran, _error(resp)["code"]) == (403, False, "grant_paused")
