"""The owner's list of background sessions: ``GET /api/background-sessions``.

Its rows come from the gateway's birth records alone, newest first and bounded. A
transcript can neither add a row nor hide one, a row whose transcript is gone stays,
and only the owner reads it (``dashboard/handlers/background_sessions``).
"""

from __future__ import annotations

import asyncio
import os

import pytest
from test_cron_open_session_background import _make_route, _open

from kiro_crew.dashboard.handlers import background_sessions
from kiro_crew.dashboard.handlers.background_sessions import api_background_sessions


def _owner(monkeypatch, is_owner: bool = True) -> None:
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda _r: is_owner,
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.stale_owner_session_response",
        lambda _r: None,
    )


def _route(home, monkeypatch):
    state, app = _make_route(home, monkeypatch)
    app.router.add_get("/api/background-sessions", api_background_sessions)
    return state, app


async def _list(app):
    from aiohttp.test_utils import TestClient, TestServer

    async with TestClient(TestServer(app)) as client:
        response = await client.get("/api/background-sessions")
        return response.status, await response.json()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    return tmp_path


@pytest.mark.asyncio
async def test_a_background_session_is_listed_with_its_job_and_mode(home, monkeypatch):
    _owner(monkeypatch)
    state, app = _route(home, monkeypatch)
    state.crons.get_job = lambda job_id: (
        type("Job", (), {"name": "Nightly sweep"})() if job_id == "nightly-dispatcher" else None
    )
    assert (await _open(state, app, {"name": "hidden", "background": True}))[0] == 200
    assert (await _open(state, app, {"name": "shown"}))[0] == 200
    state._slots["hidden"]._trust = True

    status, body = await _list(app)

    assert status == 200
    assert [
        {k: row[k] for k in ("key", "job_id", "job_name", "open", "running", "mode", "transcript")}
        for row in body["sessions"]
    ] == [
        {
            "key": "hidden",
            "job_id": "nightly-dispatcher",
            "job_name": "Nightly sweep",
            "open": True,
            "running": False,
            "mode": "trust",
            "transcript": True,
        }
    ]
    assert (body["limit"], body["more"]) == (background_sessions.LIMIT, False)


@pytest.mark.asyncio
async def test_a_saved_background_flag_without_a_birth_adds_no_row(home, monkeypatch):
    _owner(monkeypatch)
    state, app = _route(home, monkeypatch)
    assert (await _open(state, app, {"name": "shown"}))[0] == 200
    await asyncio.to_thread(
        state.conversation_log.update_metadata, "dashboard:shown", {"background": True}
    )

    _status, body = await _list(app)

    assert body["sessions"] == []


@pytest.mark.asyncio
async def test_a_birth_whose_transcript_is_gone_stays_listed(home, monkeypatch):
    _owner(monkeypatch)
    state, app = _route(home, monkeypatch)
    assert (await _open(state, app, {"name": "hidden", "background": True}))[0] == 200
    state._slots.pop("hidden")
    path = state.conversation_log._path("dashboard:hidden")
    os.unlink(path)
    assert not state.conversation_log.has_log("dashboard:hidden")

    _status, body = await _list(app)

    assert [(r["key"], r["open"], r["mode"], r["transcript"]) for r in body["sessions"]] == [
        ("hidden", False, None, False)
    ]


@pytest.mark.asyncio
async def test_the_newest_come_first_and_the_list_is_bounded(home, monkeypatch):
    _owner(monkeypatch)
    monkeypatch.setattr(background_sessions, "LIMIT", 2)
    state, app = _route(home, monkeypatch)
    for name in ("first", "second", "third"):
        assert (await _open(state, app, {"name": name, "background": True}))[0] == 200
        await asyncio.sleep(0.01)

    _status, body = await _list(app)

    assert [r["key"] for r in body["sessions"]] == ["third", "second"]
    assert (body["limit"], body["more"]) == (2, True)


@pytest.mark.asyncio
async def test_a_caller_other_than_the_owner_is_refused(home, monkeypatch):
    _owner(monkeypatch, is_owner=False)
    state, app = _route(home, monkeypatch)
    assert (await _open(state, app, {"name": "hidden", "background": True}))[0] == 200

    status, body = await _list(app)

    assert (status, body.get("code")) == (403, "owner_only")
    assert "sessions" not in body
