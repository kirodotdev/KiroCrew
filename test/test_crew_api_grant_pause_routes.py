"""``PATCH /v1/crew/owner/grants/{grant_id}`` and ``.../resume``: only the host owner
pauses, narrows and resumes a grant, and the update serves ``status``, ``bots`` and
``rate_limit_per_minute`` here."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import pytest
from test_crew_api_grant_requests import (
    AS_APP,
    AS_OWNER,
    GRANTS,
    _approved_tokens,
    _valid,
)
from test_crew_api_grant_requests import client as _client_fixture
from test_crew_api_grant_requests import clock as _clock_fixture

from kiro_crew.dashboard import crew_api_grant_changes as changes
from kiro_crew.dashboard import local_authorization as la

client = _client_fixture
clock = _clock_fixture


def _one(grant_id: str) -> str:
    return f"{GRANTS}/{grant_id}"


def _resume(grant_id: str) -> str:
    return f"{GRANTS}/{grant_id}/resume"


async def _patch(client, grant_id: str, body: Any, headers=AS_OWNER):
    response = await client.patch(_one(grant_id), json=body, headers=headers)
    return response.status, await response.json()


@pytest.fixture(autouse=True)
def _no_turns(_floor_monkeypatch) -> list[str]:
    """The stop the pause calls; this file's app keeps no running turn."""
    stopped: list[str] = []

    async def _stop(_request, grant_id: str) -> int:
        stopped.append(grant_id)
        return 0

    _floor_monkeypatch.setattr(changes, "stop_turns_of_grant", _stop)
    return stopped


@pytest.mark.asyncio
async def test_the_owner_pauses_and_resumes_a_grant(client, clock, _no_turns):
    _, tokens = await _approved_tokens(client, clock)
    grant_id = tokens["grant_id"]
    status, body = await _patch(client, grant_id, {"status": "paused"})
    assert status == 200
    _valid("Grant", body)
    assert (body["id"], body["status"], body["pause"]) == (
        grant_id,
        "paused",
        {"by": "user", "at": int(clock.now)},
    )
    assert _no_turns == [grant_id]
    assert client.store.verify(tokens["access_token"]).paused is True

    resumed = await client.post(_resume(grant_id), headers=AS_OWNER)
    body = await resumed.json()
    assert resumed.status == 200
    _valid("Grant", body)
    assert (body["status"], body["pause"]) == ("active", None)
    assert client.store.verify(tokens["access_token"]).paused is False
    # Resume again: the same answer.
    again = await client.post(_resume(grant_id), headers=AS_OWNER)
    assert again.status == 200 and (await again.json())["status"] == "active"


@pytest.mark.asyncio
async def test_pausing_again_stops_no_turn_twice(client, clock, _no_turns):
    _, tokens = await _approved_tokens(client, clock)
    for _ in range(2):
        assert (await _patch(client, tokens["grant_id"], {"status": "paused"}))[0] == 200
    assert _no_turns == [tokens["grant_id"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", [AS_APP, {"X-Test-User": "123456789"}, {}])
async def test_only_the_host_owner_reaches_either_route(client, clock, caller):
    _, tokens = await _approved_tokens(client, clock)
    patched = await client.patch(
        _one(tokens["grant_id"]), json={"status": "paused"}, headers=caller
    )
    resumed = await client.post(_resume(tokens["grant_id"]), headers=caller)
    for refused in (patched, resumed):
        body = await refused.json()
        assert refused.status == 403
        _valid("Error", body)
        assert body["error"]["code"] == "owner_only"
    assert client.store.verify(tokens["access_token"]).paused is False


@pytest.mark.asyncio
@pytest.mark.parametrize("teammate", ["relay", "ssm", "tailscale"])
async def test_a_teammate_cannot_pause_or_resume(client, clock, monkeypatch, teammate):
    monkeypatch.setenv("KIROCREW_SHARED_CREW_PREVIEW", "1")
    _, tokens = await _approved_tokens(client, clock)
    caller = {"X-Test-Teammate": teammate}
    patched = await client.patch(
        _one(tokens["grant_id"]), json={"status": "paused"}, headers=caller
    )
    resumed = await client.post(_resume(tokens["grant_id"]), headers=caller)
    for refused in (patched, resumed):
        assert refused.status == 403
        assert (await refused.json())["error"]["code"] == "owner_only"
    assert client.store.verify(tokens["access_token"]).paused is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({}, 400, "invalid_request"),
        ([], 400, "invalid_request"),
        ({"status": "active"}, 400, "invalid_request"),
        ({"status": "revoked"}, 400, "invalid_request"),
        ({"colour": "blue"}, 400, "invalid_request"),
        ({"bots": ["a"]}, 400, "invalid_request"),
        ({"bots": {"ids": "a"}}, 400, "invalid_request"),
        ({"bots": {"ids": [], "mode": "all"}}, 400, "invalid_request"),
        ({"bots": {"ids": ["a", "a"]}}, 400, "invalid_request"),
        ({"quota": {"daily_credits": 1}}, 422, "capability_unavailable"),
        ({"wake_limits": {"per_bot_per_hour": 1}}, 422, "capability_unavailable"),
        ({"monitor": {"sensitivity": "strict"}}, 422, "capability_unavailable"),
        ({"notify_per_hour": 0}, 422, "capability_unavailable"),
        ({"status": "paused", "notify_per_hour": 0}, 422, "capability_unavailable"),
    ],
)
async def test_an_update_the_gateway_does_not_serve_changes_nothing(
    client, clock, _no_turns, body, status, code
):
    _, tokens = await _approved_tokens(client, clock)
    got, answer = await _patch(client, tokens["grant_id"], body)
    assert got == status
    _valid("Error", answer)
    assert answer["error"]["code"] == code
    assert client.store.verify(tokens["access_token"]).paused is False
    assert _no_turns == []


@pytest.mark.asyncio
async def test_adding_a_bot_is_insufficient_scope_and_changes_nothing(client, clock, _no_turns):
    _, tokens = await _approved_tokens(client, clock)
    status, body = await _patch(
        client, tokens["grant_id"], {"status": "paused", "bots": {"ids": ["helper"]}}
    )
    assert status == 403
    assert body["error"]["code"] == "insufficient_scope"
    assert client.store.verify(tokens["access_token"]).paused is False
    assert _no_turns == []


@pytest.mark.asyncio
async def test_removing_bots_alone_pauses_nothing_and_stops_no_turn(client, clock, _no_turns):
    _, tokens = await _approved_tokens(client, clock)
    status, body = await _patch(client, tokens["grant_id"], {"bots": {"ids": []}})
    assert status == 200
    assert (body["status"], body["bots"]) == ("active", {"mode": "selected", "ids": []})
    assert _no_turns == []


@pytest.mark.asyncio
@pytest.mark.parametrize("gone", ["unknown", "revoked", "expired"])
async def test_a_grant_that_does_not_work_is_404_on_both(client, clock, gone, _no_turns):
    grant_id = "grt_0123456789abcdef"
    if gone != "unknown":
        _, tokens = await _approved_tokens(client, clock)
        grant_id = tokens["grant_id"]
        if gone == "revoked":
            assert (await client.delete(_one(grant_id), headers=AS_OWNER)).status == 200
        else:
            clock.now += la.REFRESH_IDLE_SECS + 1
    status, body = await _patch(client, grant_id, {"status": "paused"})
    resumed = await client.post(_resume(grant_id), headers=AS_OWNER)
    assert (status, body["error"]["code"]) == (404, "not_found")
    assert resumed.status == 404
    assert _no_turns == []


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", ["record", "audit"])
async def test_a_pause_that_cannot_be_recorded_is_503_and_pauses_nothing(
    client, clock, monkeypatch, fails, _no_turns
):
    _, tokens = await _approved_tokens(client, clock)
    with monkeypatch.context() as broken:
        if fails == "audit":
            broken.setattr(client.audit, "log_api_access", Mock(side_effect=OSError("audit")))
        else:
            broken.setattr(client.store, "_write", Mock(side_effect=OSError("disk")))
        status, body = await _patch(client, tokens["grant_id"], {"status": "paused"})
    assert (status, body["error"]["code"]) == (503, "instance_unavailable")
    assert client.store.verify(tokens["access_token"]).paused is False
    assert _no_turns == []


@pytest.mark.asyncio
async def test_the_list_shows_paused_grants_by_default_and_filters_by_status(client, clock):
    _, first = await _approved_tokens(client, clock)
    clock.now += 10
    _, second = await _approved_tokens(client, clock)
    assert (await _patch(client, first["grant_id"], {"status": "paused"}))[0] == 200

    async def ids(params: dict[str, str]) -> list[str]:
        listed = await client.get(GRANTS, params=params, headers=AS_OWNER)
        body = await listed.json()
        _valid("GrantList", body)
        return [row["id"] for row in body["data"]]

    assert await ids({}) == [first["grant_id"], second["grant_id"]]
    assert await ids({"status": "paused"}) == [first["grant_id"]]
    assert await ids({"status": "active"}) == [second["grant_id"]]
    assert await ids({"status": "revoked"}) == []
    assert await ids({"status": "throttled"}) == []


@pytest.mark.asyncio
async def test_the_app_reads_its_paused_grant(client, clock):
    """``GET /v1/crew/grant`` reads the same record: status and pause, no reason."""
    from kiro_crew.dashboard.crew_api_grant_self import grant_self

    _, tokens = await _approved_tokens(client, clock)
    await _patch(client, tokens["grant_id"], {"status": "paused"})
    view = grant_self(client.store.grant(tokens["grant_id"]))
    assert (view["status"], view["pause"]) == ("paused", {"by": "user", "at": int(clock.now)})


@pytest.mark.asyncio
async def test_the_owner_lowers_a_grants_request_limit_and_its_app_reads_it(client, clock):
    from kiro_crew.dashboard.crew_api_grant_self import grant_self

    _, tokens = await _approved_tokens(client, clock)
    grant_id = tokens["grant_id"]
    status, body = await _patch(client, grant_id, {"rate_limit_per_minute": 3})
    assert status == 200
    _valid("Grant", body)
    assert (body["status"], body["rate_limit_per_minute"]) == ("active", 3)
    assert client.store.verify(tokens["access_token"]).rate_limit_per_minute == 3
    assert grant_self(client.store.grant(grant_id))["rate_limit_per_minute"] == 3
    # Back up to the number every grant starts with: no more than the consent gave.
    status, body = await _patch(client, grant_id, {"rate_limit_per_minute": 600})
    assert (status, body["rate_limit_per_minute"]) == (200, 600)


@pytest.mark.asyncio
async def test_a_whole_valued_json_number_request_limit_is_stored_as_an_int(client, clock):
    # `json=` sends 3.0 as the text `3.0`, which the server decodes as a float.
    _, tokens = await _approved_tokens(client, clock)
    status, body = await _patch(client, tokens["grant_id"], {"rate_limit_per_minute": 3.0})
    assert status == 200
    _valid("Grant", body)
    assert body["rate_limit_per_minute"] == 3
    # A stored float would read back as never lowered (None), not 3.
    assert client.store.verify(tokens["access_token"]).rate_limit_per_minute == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("given", [601, 0, True, 2.5, "3", None])
async def test_a_request_limit_that_is_not_1_to_600_is_400_and_changes_nothing(
    client, clock, given
):
    _, tokens = await _approved_tokens(client, clock)
    status, body = await _patch(client, tokens["grant_id"], {"rate_limit_per_minute": given})
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    assert client.store.verify(tokens["access_token"]).rate_limit_per_minute is None


@pytest.mark.asyncio
async def test_the_owner_drops_a_work_folder_and_cannot_add_one(client, clock):
    _, tokens = await _approved_tokens(client, clock)
    grant_id = tokens["grant_id"]
    status, body = await _patch(client, grant_id, {"workspace_roots": ["/not/held"]})
    assert (status, body["error"]["code"]) == (403, "insufficient_scope")
    status, body = await _patch(client, grant_id, {"workspace_roots": "x"})
    assert (status, body["error"]["code"]) == (400, "invalid_request")
    status, body = await _patch(client, grant_id, {"workspace_roots": []})
    assert status == 200
    _valid("Grant", body)
    assert body["workspace_roots"] == []
