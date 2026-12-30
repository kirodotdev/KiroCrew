"""``POST /v1/responses`` with ``background: true`` for an app credential of local
authorization: the turn holds its grant's lease and ends on that grant's own stream."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from test_crew_api_grant_turn import (  # noqa: F401 -- the autouse fixture registers by import
    AS_OWNER,
    ASK,
    GRANT,
    OTHER_GRANT,
    _as_grant,
    _ask,
    _hermetic_home,
)
from test_crew_api_grant_turn import client as _grant_turn_client
from test_crew_api_grant_turn import grants as _grants_fixture

from kiro_crew.dashboard import crew_api_instance_events as instance_events
from kiro_crew.dashboard import crew_api_response_background as backgrounds
from kiro_crew.dashboard.local_authorization import LocalCredential
from kiro_crew.testing.wait import async_wait_until

client = _grant_turn_client  # the route fixture of the grant turn tests
grants = _grants_fixture

SCOPES = "responses:write bots:chat conversations:read"
AS_APP = _as_grant(scopes=SCOPES)
BACKGROUND = {**ASK, "background": True}


@pytest.fixture(autouse=True)
def _grant_works(grants) -> None:
    """The grant works, and its token is still good when a long poll is answered."""
    names = ["bots_a_turn_may_run", "memory_setting", "holds_scope", "works_now", "verify"]
    grants.mock_add_spec([*names, "update", "_working_grant", "revoke_asked"])
    grants.revoke_asked.return_value = False
    grants._working_grant.return_value = {"kind": "local", "status": "active"}
    grants.holds_scope.return_value = True
    grants.works_now.return_value = True
    grants.verify.return_value = LocalCredential(
        client_id="notely-desktop",
        grant_id=GRANT,
        scopes=frozenset(SCOPES.split()),
        namespace="default",
    )


async def _ends(stream: str) -> list[str]:
    """The turns whose end *stream* holds."""
    log = instance_events.gateway_instance_log()
    page = await asyncio.to_thread(log.events_after, stream, 0, 100)
    kinds = instance_events.RESPONSE_ENDS
    return [event["response"] for event in page["events"] if event["type"] in kinds]


@pytest.mark.asyncio
async def test_a_grants_background_turn_wakes_its_own_stream_and_no_other(client) -> None:
    client.turn.release = asyncio.Event()
    response, body = await _ask(client, BACKGROUND, AS_APP)
    assert response.status == 200, body
    assert body["status"] == "queued"

    waiting = asyncio.ensure_future(
        client.get("/v1/crew/events", params={"since": "0", "wait": "30"}, headers=AS_APP)
    )
    client.turn.release.set()
    answer = await waiting
    assert answer.status == 200, await answer.text()
    (event,) = (await answer.json())["events"]

    assert event["type"] == "response.completed"
    assert event["response"] == body["id"]
    assert event["conversation"] == body["conversation"]["id"]
    assert event["data"] == {"status": "completed"}
    assert await _ends(GRANT) == [body["id"]]
    assert await _ends(OTHER_GRANT) == await _ends(instance_events.OWNER_STREAM) == []


@pytest.mark.asyncio
async def test_a_grants_background_turn_holds_its_lease_until_it_ends(client, monkeypatch) -> None:
    held: list[tuple[str, asyncio.Task[None]]] = []
    hold_lease = backgrounds.hold_lease

    def _hold(state: Any, store: Any, turn: Any, entry: dict[str, Any]) -> Any:
        held.append((turn.grant_id, hold_lease(state, store, turn, entry)))
        return held[-1][1]

    monkeypatch.setattr(backgrounds, "hold_lease", _hold)
    client.turn.release = asyncio.Event()
    response, body = await _ask(client, BACKGROUND, AS_APP)
    assert response.status == 200, body
    await async_wait_until(lambda: held)
    ((grant_id, lease),) = held
    assert grant_id == GRANT and not lease.done()
    client.turn.release.set()
    await async_wait_until(lease.done)
    assert lease.cancelled()


@pytest.mark.asyncio
async def test_the_owner_taking_a_bot_from_a_grant_ends_its_background_turn_at_once(
    client,
) -> None:
    view = {
        "grant_id": GRANT,
        "kind": "local",
        "namespace": "default",
        "client_id": "notely-desktop",
        "client_name": "Notely",
        "scopes": SCOPES.split(),
        "bots": {"mode": "selected", "ids": []},
        "entitlements": [],
        "workspace_roots": [],
        "memory": "read",
        "chat_titles": None,
        "status": "active",
        "pause": None,
        "created_at": 1,
        "expires_at": 2,
    }

    def _update(_grant_id: str, **_kwargs: Any) -> tuple[dict[str, Any], bool]:
        client.grants.bots_a_turn_may_run.side_effect = lambda _id, _now_is: []
        return view, False

    async def _stop_turn(_key: str, **_kwargs: Any) -> str:
        client.turn.entered[0]["slot"].task.cancel()
        return "soft"

    client.grants.update.side_effect = _update
    client.state.sessions.stop_turn = _stop_turn
    client.state.sessions.compaction_in_flight = lambda _key: False
    client.turn.release = asyncio.Event()  # never set: only the owner's change ends it
    response, body = await _ask(client, BACKGROUND, AS_APP)
    assert response.status == 200, body
    changed = await client.patch(
        f"/v1/crew/owner/grants/{GRANT}", json={"bots": {"ids": []}}, headers=AS_OWNER
    )
    assert changed.status == 200, await changed.text()

    answer = await client.get(
        "/v1/crew/events", params={"since": "0", "wait": "30"}, headers=AS_APP
    )
    (event,) = (await answer.json())["events"]
    assert (event["type"], event["response"]) == ("response.incomplete", body["id"])
    read = await client.get(f"/v1/responses/{body['id']}", headers=AS_APP)
    assert (await read.json())["incomplete_details"] == {"reason": "grant_unverified"}
