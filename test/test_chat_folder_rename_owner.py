"""Renaming a chat folder through PATCH /api/chat/folders/{id} is the owner's.

The owner, a Shared Crew teammate and the owner's agents rename a folder. Any other
dashboard session is answered 403 ``owner_only`` for a new name, and keeps every other
field it can change, a save that carries the stored name included.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.chat_folders import api_chat_folder_update
from kiro_crew.dashboard.state import DashboardState

OWNER = "U0OWNER"
LINK_USER = "U0LINKUSER"
ROUTE = "/api/chat/folders/f1"


def _state() -> DashboardState:
    state = DashboardState.__new__(DashboardState)
    state._folders = [{"id": "f1", "name": "Org", "parent_id": None, "order": 0}]
    state._tags = []
    state._slots = {}
    state.conversation_log = None
    state.owner_id = OWNER
    state.push_slots_update = MagicMock()

    async def _mutate(fn: Any, on_committed: Any = None) -> Any:
        changed, value = fn(state._folders)
        if changed and on_committed is not None:
            on_committed()
        return value

    state.mutate_folders = _mutate
    return state


def _client(state: DashboardState, **claims: Any) -> TestClient:
    """A client whose requests carry *claims*, as token auth publishes them."""
    app = web.Application()
    app["state"] = state

    @web.middleware
    async def _publish(request: web.Request, handler: Any) -> Any:
        for key, value in claims.items():
            request[key] = value
        return await handler(request)

    app.middlewares.append(_publish)
    app.router.add_patch("/api/chat/folders/{id}", api_chat_folder_update)
    return TestClient(TestServer(app))


@pytest.mark.asyncio
async def test_a_non_owner_session_cannot_rename_and_nothing_of_the_save_lands():
    state = _state()
    async with _client(state, app="", user=LINK_USER) as client:
        resp = await client.patch(ROUTE, json={"name": "Mine", "collapsed": True})
        body = await resp.json()
    assert resp.status == 403
    assert body == {
        "error": "only the owner of this Crew can rename a chat folder",
        "code": "owner_only",
    }
    assert state._folders[0]["name"] == "Org"
    assert "collapsed" not in state._folders[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", ["Org", " Org "])
async def test_a_non_owner_save_that_carries_the_stored_name_goes_through(sent):
    """The unchanged name counts as no edit, so the folder keeps its agent mark."""
    state = _state()
    state._folders[0]["created_by_session"] = "dashboard:chat-1"
    async with _client(state, app="", user=LINK_USER) as client:
        resp = await client.patch(ROUTE, json={"name": sent, "collapsed": True})
        assert resp.status == 200, await resp.text()
    assert state._folders[0]["name"] == "Org"
    assert state._folders[0]["collapsed"] is True
    assert state._folders[0]["created_by_session"] == "dashboard:chat-1"


@pytest.mark.asyncio
async def test_a_non_owner_save_cannot_undo_a_rename_made_meanwhile():
    state = _state()
    commit = state.mutate_folders

    async def _renamed_first(fn: Any, on_committed: Any = None) -> Any:
        state._folders[0]["name"] = "Org 2"
        return await commit(fn, on_committed)

    state.mutate_folders = _renamed_first
    async with _client(state, app="", user=LINK_USER) as client:
        resp = await client.patch(ROUTE, json={"name": "Org", "collapsed": True})
        assert resp.status == 403, await resp.text()
    assert state._folders[0]["name"] == "Org 2"
    assert "collapsed" not in state._folders[0]


@pytest.mark.asyncio
async def test_a_stored_name_cut_at_a_space_still_counts_as_the_stored_name():
    state = _state()
    stored = state._folders[0]["name"] = "a" * 99 + " "
    async with _client(state, app="", user=LINK_USER) as client:
        resp = await client.patch(ROUTE, json={"name": stored + "b", "collapsed": True})
        assert resp.status == 200, await resp.text()
    assert state._folders[0]["name"] == stored
    assert state._folders[0]["collapsed"] is True


@pytest.mark.asyncio
async def test_an_owner_session_from_before_the_owner_was_set_signs_in_again():
    state = _state()
    async with _client(state, app="", user="local-app") as client:
        resp = await client.patch(ROUTE, json={"name": "Org 2"})
        body = await resp.json()
    assert (resp.status, body["code"]) == (401, "stale_session_reauth")
    assert state._folders[0]["name"] == "Org"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claims",
    [{"app": "", "user": OWNER}, {"internal_auth": True}],
    ids=["owner", "owner-agent"],
)
async def test_the_owner_and_the_owners_agent_rename(claims):
    state = _state()
    async with _client(state, **claims) as client:
        resp = await client.patch(ROUTE, json={"name": "Org 2"})
        assert resp.status == 200, await resp.text()
    assert state._folders[0]["name"] == "Org 2"


@pytest.mark.asyncio
async def test_a_teammate_renames(monkeypatch):
    from kiro_crew.shared_crew import teammate_access

    monkeypatch.setattr(teammate_access, "teammate_passes_owner_gate", lambda request: True)
    state = _state()
    async with _client(state, app="", user="U0TEAMMATE") as client:
        resp = await client.patch(ROUTE, json={"name": "Org 2"})
        assert resp.status == 200, await resp.text()
    assert state._folders[0]["name"] == "Org 2"
