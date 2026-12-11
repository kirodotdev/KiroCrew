"""``DELETE /v1/crew/owner/grants/{grant_id}`` stops the turns the grant runs.

No route starts a turn for a grant yet, so each test stamps the grant's claim on the
session of a turn the owner started. The harness is the one
``test_crew_api_response_cancel.py`` uses.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_crew_api_response_cancel import (
    _allow,
    _approval,
    _approval_read,
    _compacting,
    _running,
)
from test_crew_api_responses import _hermetic_home  # noqa: F401  (autouse: its own data home)
from test_crew_api_responses import AS_OWNER
from test_crew_api_responses import client as _responses_client

from kiro_crew.dashboard import crew_api_grant_requests as grant_requests
from kiro_crew.dashboard import crew_api_response_cancel as cancel
from kiro_crew.dashboard.crew_api_auth import APP_CREDENTIAL_APP_PREFIX
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY

client = _responses_client  # the route fixture of the POST tests
GRANT = "grt_0123456789abcdef"
OTHER = "grt_fedcba9876543210"


@pytest.fixture
def grants(monkeypatch) -> Mock:
    """The grant store: every grant asked about is there and is revoked."""
    store = Mock(spec=["revoke_grant"])
    store.revoke_grant.return_value = True
    monkeypatch.setattr(grant_requests.la, "gateway_local_authorization", lambda: store)
    return store


async def _revoke(client, grant_id: str) -> tuple[int, dict]:
    response = await client.delete(f"/v1/crew/owner/grants/{grant_id}", headers=AS_OWNER)
    return response.status, await response.json()


@pytest.mark.asyncio
async def test_revoking_a_grant_stops_the_turn_it_runs(client, grants) -> None:
    running = await _running(client)
    running.slot._app = f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"

    assert await _revoke(client, GRANT) == (200, {"id": GRANT, "object": "grant", "deleted": True})

    assert (await running.answer())["status"] == "cancelled"
    assert len(running.stops) == 1
    assert client.app[STORE_KEY].live == {}


@pytest.mark.asyncio
async def test_revoking_a_grant_stops_the_turn_while_its_session_compacts(client, grants) -> None:
    """A cooperative stop is declined while the session compacts: the revoke's is forced."""
    running = await _running(client)
    running.slot._app = f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"
    asked = _compacting(client)
    assert (await _revoke(client, GRANT))[0] == 200
    assert [call["force"] for call in asked] == [True]
    assert (await running.answer())["status"] == "cancelled"


@pytest.mark.asyncio
async def test_an_approval_the_revoked_turn_waited_on_cannot_be_allowed(client, grants) -> None:
    running = await _running(client)
    running.slot._app = f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"
    future, approval_id = await _approval(client, running)

    assert (await _revoke(client, GRANT))[0] == 200

    assert future.result() == "rejected_once"
    assert await _approval_read(client, approval_id) == ("expired", "turn_cancelled", None)
    assert await _allow(client, approval_id) == (409, "approval_already_resolved")


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["", f"{APP_CREDENTIAL_APP_PREFIX}{OTHER}", "notely"])
async def test_revoking_a_grant_leaves_every_other_turn_running(client, grants, owner) -> None:
    running = await _running(client)
    running.slot._app = owner

    assert (await _revoke(client, GRANT))[0] == 200

    assert running.stops == []
    assert (await running.release())["status"] == "completed"


@pytest.mark.asyncio
async def test_a_stop_that_raises_does_not_change_the_revokes_answer(
    client, grants, monkeypatch
) -> None:
    running = await _running(client)
    running.slot._app = f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"

    async def _fails(_request, _grant_id):
        raise RuntimeError("the stop failed")

    monkeypatch.setattr("kiro_crew.dashboard.crew_api_response_cancel.stop_turns_of_grant", _fails)

    assert await _revoke(client, GRANT) == (200, {"id": GRANT, "object": "grant", "deleted": True})
    assert (await running.release())["status"] == "completed"


@pytest.mark.asyncio
async def test_a_grant_that_is_not_there_stops_nothing(client, grants) -> None:
    grants.revoke_grant.return_value = False
    running = await _running(client)
    running.slot._app = f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"

    assert (await _revoke(client, GRANT))[0] == 404

    assert running.stops == []
    assert (await running.release())["status"] == "completed"


@pytest.mark.asyncio
async def test_one_turn_whose_stop_raises_does_not_keep_the_next_from_being_stopped(
    monkeypatch,
) -> None:
    loop = asyncio.get_running_loop()
    stopped: list[str] = []

    async def _stop(_state, _request, slot_key, _stop_turn, *, refused=None) -> None:
        stopped.append(slot_key)
        if slot_key == "resp-first":
            raise RuntimeError("the stop failed")

    monkeypatch.setattr(cancel, "stop_turn_refusing_its_approvals", _stop)

    def _entry(key: str, owner: str) -> dict:
        ended = loop.create_future()
        ended.set_result(None)
        return {"slot": SimpleNamespace(key=key, _app=owner), "stream": None, "ended": ended}

    claim = f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"
    store = SimpleNamespace(
        live={
            "resp_first": _entry("resp-first", claim),
            "resp_second": _entry("resp-second", claim),
            "resp_owners": _entry("resp-owners", ""),
        }
    )
    request = SimpleNamespace(app={STORE_KEY: store, "state": object()})

    assert await cancel.stop_turns_of_grant(request, GRANT) == 2
    assert stopped == ["resp-first", "resp-second"]


@pytest.mark.asyncio
async def test_only_the_turns_of_a_grant_that_no_longer_works_are_swept(monkeypatch) -> None:
    """For a grant that ended without the owner's revoke: the app gave it up, or a
    replayed code or refresh token revoked it."""
    loop = asyncio.get_running_loop()
    stopped: list[str] = []

    async def _stop(_state, _request, slot_key, _stop_turn, *, refused=None) -> None:
        stopped.append(slot_key)

    monkeypatch.setattr(cancel, "stop_turn_refusing_its_approvals", _stop)
    asked: list[str] = []

    def _works_now(grant_id: str) -> bool:
        asked.append(grant_id)
        return grant_id == OTHER

    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization.gateway_local_authorization",
        lambda: SimpleNamespace(works_now=_works_now),
    )

    def _entry(key: str, owner: str) -> dict:
        ended = loop.create_future()
        ended.set_result(None)
        return {"slot": SimpleNamespace(key=key, _app=owner), "stream": None, "ended": ended}

    store = SimpleNamespace(
        live={
            "resp_ended": _entry("resp-g-ended", f"{APP_CREDENTIAL_APP_PREFIX}{GRANT}"),
            "resp_working": _entry("resp-g-working", f"{APP_CREDENTIAL_APP_PREFIX}{OTHER}"),
            "resp_owners": _entry("resp-owners", ""),
            "resp_apps": _entry("resp-apps", "notely"),
        }
    )
    request = SimpleNamespace(app={STORE_KEY: store, "state": object()})

    assert await cancel.stop_turns_of_ended_grants(request) == 1
    assert stopped == ["resp-g-ended"]
    assert sorted(asked) == sorted([GRANT, OTHER])


@pytest.mark.asyncio
async def test_with_no_grants_turn_running_the_grant_record_is_not_read(monkeypatch) -> None:
    def _no_read():
        pytest.fail("the grant record must not be read when no grant runs a turn")

    monkeypatch.setattr(
        "kiro_crew.dashboard.local_authorization.gateway_local_authorization", _no_read
    )
    owners = {"slot": SimpleNamespace(key="resp-owners", _app=""), "stream": None}
    request = SimpleNamespace(app={STORE_KEY: SimpleNamespace(live={"resp_owners": owners})})

    assert await cancel.stop_turns_of_ended_grants(request) == 0
    assert await cancel.stop_turns_of_ended_grants(SimpleNamespace(app={})) == 0
