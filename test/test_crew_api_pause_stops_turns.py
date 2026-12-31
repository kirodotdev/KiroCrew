"""``PATCH /v1/crew/owner/grants/{grant_id}`` with ``status: paused`` stops the grant's turns.

The pause is written first, with the grant record's lock let go, and then the turns
are stopped as a revoke stops them. No route starts a turn for a grant yet, so each
test stamps the grant's claim on the session of a turn the owner started. The harness
is the one ``test_crew_api_revoke_stops_turns.py`` uses.
"""

from __future__ import annotations

import asyncio
from unittest.mock import Mock

import pytest
from test_crew_api_response_cancel import (
    _approval,
    _approval_read,
    _compacting,
    _running,
    _stops_asked,
)
from test_crew_api_responses import _hermetic_home  # noqa: F401  (autouse: its own data home)
from test_crew_api_responses import AS_OWNER
from test_crew_api_responses import client as _responses_client

from kiro_crew.dashboard import crew_api_grant_changes as changes
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard.chat_api.turn_stop import stop_slot_turn
from kiro_crew.dashboard.crew_api_auth import APP_CREDENTIAL_APP_PREFIX
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY

client = _responses_client  # the route fixture of the POST tests
GRANT = "grt_0123456789abcdef"
OTHER = "grt_fedcba9876543210"
#: Only turns a hang into a named failure; the test waits on events, not on this.
_HANG_SECS = 60


def _view(status: str = "paused") -> dict:
    return {
        "grant_id": GRANT,
        "kind": "local",
        "namespace": "default",
        "client_id": "notely-desktop",
        "client_name": "Notely",
        "scopes": ["bots:chat"],
        "bots": {"mode": "selected", "ids": []},
        "entitlements": [],
        "workspace_roots": [],
        "memory": "read",
        "chat_titles": None,
        "status": status,
        "pause": {"by": "user", "at": 1} if status == "paused" else None,
        "created_at": 1,
        "expires_at": 2,
    }


def _lock_comes_free() -> bool:
    """Whether the grant record's lock can be taken; it is let go again at once.

    Waits, since the gateway's start-up sweep of ended streams reads the grants under it
    for a moment. In one call, so a cancelled caller never leaves the lock held.
    """
    if not la._LOCK.acquire(True, _HANG_SECS):
        return False
    la._LOCK.release()
    return True


@pytest.fixture
def grants(monkeypatch) -> Mock:
    """The grant store: every grant asked about is there and this call pauses it."""
    store = Mock(spec=["update"])
    store.update.return_value = (_view(), True)
    monkeypatch.setattr(changes.la, "gateway_local_authorization", lambda: store)
    return store


def _claim(running, grant_id: str = GRANT) -> None:
    running.slot._app = f"{APP_CREDENTIAL_APP_PREFIX}{grant_id}"


async def _pause(client, body=None) -> int:
    response = await client.patch(
        f"/v1/crew/owner/grants/{GRANT}", json=body or {"status": "paused"}, headers=AS_OWNER
    )
    return response.status


@pytest.mark.asyncio
async def test_pausing_a_grant_stops_the_turn_it_runs(client, grants) -> None:
    running = await _running(client)
    _claim(running)
    asked = _stops_asked(client)
    assert await _pause(client) == 200
    assert [call["force"] for call in asked] == [False]
    assert (await running.answer())["status"] == "cancelled"
    assert client.app[STORE_KEY].live == {}


@pytest.mark.asyncio
async def test_pausing_a_grant_stops_the_turn_while_its_session_compacts(client, grants) -> None:
    """A cooperative stop is declined while the session compacts: the pause's is forced."""
    running = await _running(client)
    _claim(running)
    asked = _compacting(client)
    assert await _pause(client) == 200
    assert [call["force"] for call in asked] == [True]
    assert (await running.answer())["status"] == "cancelled"


@pytest.mark.asyncio
async def test_the_owners_first_stop_while_the_session_compacts_is_still_declined(
    client, grants
) -> None:
    running = await _running(client)
    _claim(running)
    asked = _compacting(client)
    assert (await stop_slot_turn(client.state, running.slot))["compacting"] is True
    assert asked == []
    assert (await running.release())["status"] == "completed"


@pytest.mark.asyncio
async def test_an_approval_the_paused_turn_waited_on_reads_turn_cancelled(client, grants) -> None:
    running = await _running(client)
    _claim(running)
    future, approval_id = await _approval(client, running)
    assert await _pause(client) == 200
    assert future.result() == "rejected_once"
    assert await _approval_read(client, approval_id) == ("expired", "turn_cancelled", None)


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["", f"{APP_CREDENTIAL_APP_PREFIX}{OTHER}", "notely"])
async def test_pausing_a_grant_leaves_every_other_turn_running(client, grants, owner) -> None:
    running = await _running(client)
    running.slot._app = owner
    assert await _pause(client) == 200
    assert running.stops == []
    assert (await running.release())["status"] == "completed"


@pytest.mark.asyncio
async def test_a_call_that_did_not_pause_stops_nothing(client, grants) -> None:
    """Bots removed, or a grant already paused: no turn is stopped."""
    grants.update.return_value = (_view(), False)
    running = await _running(client)
    _claim(running)
    assert await _pause(client, {"bots": {"ids": []}}) == 200
    assert running.stops == []
    assert (await running.release())["status"] == "completed"


@pytest.mark.asyncio
async def test_a_stop_that_raises_does_not_change_the_pauses_answer(
    client, grants, monkeypatch
) -> None:
    running = await _running(client)
    _claim(running)

    async def _fails(_request, _grant_id):
        raise RuntimeError("the stop failed")

    monkeypatch.setattr(changes, "stop_turns_of_grant", _fails)
    assert await _pause(client) == 200
    assert (await running.release())["status"] == "completed"


@pytest.mark.asyncio
async def test_a_turn_that_starts_after_the_pause_is_stored_is_stopped_without_the_lock(
    client, grants, monkeypatch
) -> None:
    """The window between the record's write and the stop: a turn registered there is
    stopped, and the grant record's lock is free while the stop runs."""
    stored = asyncio.Event()
    go_on = asyncio.Event()
    lock_free: list[bool] = []
    real_stop = changes.stop_turns_of_grant

    async def _held_stop(request, grant_id):
        stored.set()
        await asyncio.wait_for(go_on.wait(), timeout=_HANG_SECS)
        lock_free.append(await asyncio.to_thread(_lock_comes_free))
        return await real_stop(request, grant_id)

    monkeypatch.setattr(changes, "stop_turns_of_grant", _held_stop)
    pausing = asyncio.create_task(_pause(client))
    await asyncio.wait_for(stored.wait(), timeout=_HANG_SECS)
    # The pause is written: the store was called once, and its lock is not held.
    assert grants.update.call_count == 1
    running = await _running(client)
    _claim(running)
    go_on.set()
    assert await asyncio.wait_for(pausing, timeout=_HANG_SECS) == 200
    assert lock_free == [True]
    assert (await running.answer())["status"] == "cancelled"
