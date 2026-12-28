"""A script cron that reopens its closed session keeps the person's filing.

A script cron opens a named session with ``ctx.open_session(name)``
(``POST /api/chat/slots``), sends to it and closes it with
``ctx.close_session`` at the end of each run (learn-cron-dashboard.md, "Script-mode
session close"). The next run's open mints a fresh slot on the same transcript
(``reopening_persisted_cron``). The create already reads the closed line through
``cron_creator_admission`` and restores the saved title from it, so a reopen never
undoes a rename. The folder the person filed the session into, its tags and its
pin are on the same line; without restoring them the reopened tab comes back
unfiled, and the run's first save writes the empty values over the line.

Driven through the real create route, the real ``close_slot`` and the real save on
a real ``ConversationLog``.
"""

from __future__ import annotations

import pytest

_CRON_KEY = "cron:nightly-dispatcher"
_FIELDS = ("folder_id", "tags", "pinned")


def _make_route(tmp_path, monkeypatch):
    from unittest.mock import AsyncMock, MagicMock

    from aiohttp import web
    from chat_test_helpers import _make_ready_kiro_prerequisite

    from kiro_crew.dashboard import chat_handlers
    from kiro_crew.dashboard.chat import api_chat_slot_create
    from kiro_crew.dashboard.state import DashboardState
    from kiro_crew.history import ConversationLog

    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    sessions = MagicMock(count=0)
    sessions.remove = AsyncMock()
    sessions.recycle_background = AsyncMock()
    sessions.get_pid = MagicMock(return_value=None)
    state = DashboardState(
        sessions=sessions,
        crons=MagicMock(list_jobs=MagicMock(return_value=[]), status=MagicMock(return_value={})),
        lessons=MagicMock(load_all=MagicMock(return_value=[])),
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )
    state.kiro_prerequisite_service = _make_ready_kiro_prerequisite()
    state._folders = [
        {"id": "reports", "name": "Reports", "parent_id": None, "hidden": False},
        {"id": "other", "name": "Other", "parent_id": None, "hidden": False},
    ]
    state._tags = [{"id": "tag-weekly", "name": "Weekly", "color": "#6b7280", "order": 0}]
    state._tags_authoritative = True

    async def _cron_creator(_request):
        return _CRON_KEY

    monkeypatch.setattr(chat_handlers, "cron_slot_creator", _cron_creator)
    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/slots", api_chat_slot_create)
    return state, app


async def _first_run_filed_and_closed(client, state) -> None:
    """Run 1 opens the session; the person files, tags and pins it; the run closes it."""
    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot

    response = await client.post("/api/chat/slots", json={"name": "nightly", "title": "Nightly"})
    assert response.status == 200, await response.text()
    slot = state._slots["nightly"]
    slot.append("user", "run 1 report")
    slot.folder_id = "reports"
    slot.tags = ["tag-weekly"]
    slot.pinned = True
    await close_slot(state, slot, slot.key)
    assert "nightly" not in state._slots
    closed = state.conversation_log.get_metadata("dashboard:nightly")
    # Precondition: the closed line holds the person's filing.
    assert (closed.get("folder_id"), closed.get("tags"), closed.get("pinned")) == (
        "reports",
        ["tag-weekly"],
        True,
    )


async def _reopen_and_save(client, state, body: dict):
    from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

    response = await client.post("/api/chat/slots", json={"name": "nightly", **body})
    assert response.status == 200, await response.text()
    reopened = state._slots["nightly"]
    live = (reopened.folder_id, list(reopened.tags), reopened.pinned)
    # Run 2's turn lands and the slot is saved, as a turn's end saves it.
    reopened.append("user", "run 2 report")
    await save_slot_off_loop(state, reopened)
    meta = state.conversation_log.get_metadata("dashboard:nightly")
    return live, (meta.get("folder_id"), meta.get("tags"), meta.get("pinned"))


@pytest.mark.asyncio
async def test_a_cron_reopen_keeps_the_folder_tags_and_pin_the_person_gave_it(
    tmp_path, monkeypatch
):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        await _first_run_filed_and_closed(client, state)
        live, on_disk = await _reopen_and_save(client, state, {"title": "Nightly"})

    filed = ("reports", ["tag-weekly"], True)
    # Both halves in one assertion, so a failure shows the tab and the line.
    assert {"tab": live, "line after run 2's save": on_disk} == {
        "tab": filed,
        "line after run 2's save": filed,
    }, "the reopen lost the person's folder, tags and pin"


@pytest.mark.asyncio
async def test_a_folder_the_reopen_names_still_wins(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        await _first_run_filed_and_closed(client, state)
        live, on_disk = await _reopen_and_save(
            client, state, {"title": "Nightly", "folder_id": "other"}
        )

    assert live == ("other", ["tag-weekly"], True)
    assert on_disk == ("other", ["tag-weekly"], True)


@pytest.mark.asyncio
async def test_a_folder_deleted_since_the_close_leaves_the_reopen_unfiled(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        await _first_run_filed_and_closed(client, state)
        state._folders = [f for f in state._folders if f["id"] != "reports"]
        live, _on_disk = await _reopen_and_save(client, state, {"title": "Nightly"})

    assert live[0] == ""
    assert live[1:] == (["tag-weekly"], True)


@pytest.mark.asyncio
async def test_a_first_open_is_unfiled(tmp_path, monkeypatch):
    from aiohttp.test_utils import TestClient, TestServer

    state, app = _make_route(tmp_path, monkeypatch)
    async with TestClient(TestServer(app)) as client:
        response = await client.post("/api/chat/slots", json={"name": "fresh", "title": "Fresh"})
        assert response.status == 200, await response.text()
    slot = state._slots["fresh"]
    assert (slot.folder_id, slot.tags, slot.pinned) == ("", [], False)


@pytest.mark.asyncio
async def test_a_reopen_into_a_colored_folder_keeps_the_sessions_own_color(tmp_path, monkeypatch):
    """A folder's color goes to a new chat only, never over the reopened session's own."""
    from aiohttp.test_utils import TestClient, TestServer

    from kiro_crew.dashboard.chat_api.slot_lifecycle import close_slot

    state, app = _make_route(tmp_path, monkeypatch)
    state._folders[1]["color"] = "#22c55e"
    async with TestClient(TestServer(app)) as client:
        response = await client.post(
            "/api/chat/slots", json={"name": "nightly", "title": "Nightly"}
        )
        assert response.status == 200, await response.text()
        slot = state._slots["nightly"]
        slot.append("user", "run 1 report")
        slot.color_hex = "#ef4444"
        await close_slot(state, slot, slot.key)
        response = await client.post(
            "/api/chat/slots", json={"name": "nightly", "title": "Nightly", "folder_id": "other"}
        )
        assert response.status == 200, await response.text()

    reopened = state._slots["nightly"]
    assert (reopened.folder_id, reopened.color_hex) == ("other", "#ef4444")
