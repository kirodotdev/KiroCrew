"""The send handler marks only the owner's own composer turn as direct.

A monitor directive grants the owner's provider credentials only to that turn
(``session_directive_apply``), so a send the pane relay forwarded must not carry it.
"""

from __future__ import annotations

import asyncio

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_MARKER
from kiro_crew.testing.wait import await_until


@web.middleware
async def _as_local_owner(request, handler):
    request["user"] = "local-app"
    request["app"] = ""
    return await handler(request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "extra", "direct"),
    [
        pytest.param({}, {}, True, id="composer"),
        pytest.param({PANE_RELAY_MARKER: "1"}, {}, False, id="pane_relay"),
        pytest.param({}, {"launch_origin": "software"}, False, id="software_launch"),
    ],
)
async def test_only_an_unrelayed_owner_send_is_direct(
    tmp_path, monkeypatch, headers, extra, direct
):
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.owner_id = ""
    state.get_or_create_slot("s1")
    seen: dict[str, bool] = {}
    ran = asyncio.Event()

    async def fake_run_chat(st, sl, msg, **kwargs):
        seen["owner"] = kwargs.get("_directive_owner_origin")
        seen["direct"] = kwargs.get("_directive_direct_owner")
        sl.append("assistant", "reply")
        sl.append("done", "", "done", broadcast=False)
        ran.set()

    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers._run_chat", fake_run_chat)
    app = _make_app(state)
    app.middlewares.insert(0, _as_local_owner)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/chat", json={"message": "hello", "slot": "s1", **extra}, headers=headers
        )
        assert resp.status == 200
        await await_until(ran, what="the send handler to start the turn")
        await resp.text()

    assert seen == {"owner": True, "direct": direct}
