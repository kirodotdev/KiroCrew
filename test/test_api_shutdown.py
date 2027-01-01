"""Tests for POST /api/shutdown endpoint."""
from __future__ import annotations

import asyncio
import logging
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers.core import api_shutdown


@pytest.fixture()
def shutdown_event():
    return asyncio.Event()


@pytest.fixture()
def app(shutdown_event):
    a = web.Application()
    a.router.add_post("/api/shutdown", api_shutdown)
    a["local_secret"] = "test-secret-abc123"
    return a


@pytest.mark.asyncio
async def test_shutdown_rejects_non_loopback(app):
    # FORK-DIVERGENCE: api_shutdown mirrors api_logout's local-import style —
    # it calls _h.is_loopback (where _h is the kiro_crew.dashboard.handlers
    # package), so patch the name there, not on core.
    with patch("kiro_crew.dashboard.handlers.core._sel") as mock_sel, \
         patch("kiro_crew.dashboard.handlers.is_loopback", return_value=False):
        mock_sel.return_value = MagicMock()
        async with TestClient(TestServer(app)) as c:
            resp = await c.post(
                "/api/shutdown",
                headers={"X-Local-Secret": "test-secret-abc123"},
            )
            assert resp.status == 403
            body = await resp.json()
            assert body["error"] == "loopback only"


@pytest.mark.asyncio
async def test_shutdown_rejects_invalid_secret(app):
    with patch("kiro_crew.dashboard.handlers.core._sel") as mock_sel:
        mock_sel.return_value = MagicMock()
        async with TestClient(TestServer(app)) as c:
            resp = await c.post(
                "/api/shutdown",
                headers={"X-Local-Secret": "wrong-secret"},
            )
            assert resp.status == 403
            body = await resp.json()
            assert body["error"] == "invalid secret"


@pytest.mark.asyncio
async def test_shutdown_success_sets_event(app, shutdown_event):
    # FORK-DIVERGENCE: the handler does a function-local
    # `from kiro_crew import shutdown_event`, so patch the source attribute.
    with patch("kiro_crew.dashboard.handlers.core._sel") as mock_sel, \
         patch("kiro_crew.shutdown_event", shutdown_event):
        mock_sel.return_value = MagicMock()
        async with TestClient(TestServer(app)) as c:
            resp = await c.post(
                "/api/shutdown",
                headers={"X-Local-Secret": "test-secret-abc123"},
            )
            assert resp.status == 200
            body = await resp.json()
            assert body["ok"] is True
            assert body["shutting_down"] is True
            # The event is set after a 250ms delay via call_later.
            await asyncio.sleep(0.35)
            assert shutdown_event.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "restart", "overnight"),
    [
        ({"restart": True}, True, False),
        ({"restart": True, "overnight": True}, True, True),
        ({"overnight": True}, False, False),
        ({"restart": True, "overnight": "yes"}, True, False),
        ({"restart": True, "user_stop": True}, False, False),
        ({"restart": True, "overnight": True, "user_stop": True}, False, False),
        ({"restart": "yes"}, False, False),
        (None, False, False),
    ],
)
async def test_only_a_relaunch_stop_is_recorded_as_a_planned_restart(
    app, shutdown_event, body, restart, overnight
):
    from types import SimpleNamespace

    state = SimpleNamespace(_shutdown_is_restart=False, _shutdown_is_overnight=False)
    app["state"] = state
    with patch("kiro_crew.dashboard.handlers.core._sel") as mock_sel, \
         patch("kiro_crew.kept_grants.mark_user_stop", return_value=True), \
         patch("kiro_crew.shutdown_event", shutdown_event):
        mock_sel.return_value = MagicMock()
        async with TestClient(TestServer(app)) as c:
            resp = await c.post(
                "/api/shutdown",
                headers={"X-Local-Secret": "test-secret-abc123"},
                json=body,
            )
            assert resp.status == 200
            # With the answer, not with the event a moment later: a restart about to exec
            # reads it (``test_restart_yields_to_a_stop.py``).
            assert state._shutdown_accepted is True
    assert state._shutdown_is_restart is restart
    # Only the overnight update's relaunch keeps the session yeses; Quit never does.
    assert state._shutdown_is_overnight is overnight


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "fields"),
    [
        ({"restart": True}, "restart=True overnight=False user_stop=False"),
        ({"restart": True, "overnight": True}, "restart=True overnight=True user_stop=False"),
        ({"user_stop": True}, "restart=False overnight=False user_stop=True"),
        (None, "restart=False overnight=False user_stop=False"),
    ],
)
async def test_the_stop_line_says_whether_it_is_a_restart_or_a_user_stop(
    app, shutdown_event, caplog, body, fields
):
    # The gateway log's default gate: ``kiro_crew`` at WARNING drops a plain INFO line.
    caplog.set_level(logging.WARNING, logger="kiro_crew")
    caplog.set_level(logging.INFO)
    with (
        patch("kiro_crew.dashboard.handlers.core._sel") as mock_sel,
        patch("kiro_crew.kept_grants.mark_user_stop", return_value=True),
        patch("kiro_crew.shutdown_event", shutdown_event),
    ):
        mock_sel.return_value = MagicMock()
        async with TestClient(TestServer(app)) as c:
            resp = await c.post(
                "/api/shutdown",
                headers={"X-Local-Secret": "test-secret-abc123"},
                json=body,
            )
            assert resp.status == 200
    lines = [
        r.getMessage() for r in caplog.records if r.getMessage().startswith("shutdown requested")
    ]
    assert lines == [f"shutdown requested via /api/shutdown — triggering graceful stop: {fields}"]
