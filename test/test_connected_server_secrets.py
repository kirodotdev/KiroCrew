"""The app's and the ``server_secrets`` tool's way to a server's secrets, end to end.

A real Kiro Crew Server runs in-process; the gateway's routes run on a
second loopback listener, signed in with the person's own API token.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any, AsyncIterator

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from kirocrew_server_pool_helpers import World, world

from kiro_crew.connected_servers import store
from kiro_crew.connected_servers.store import Connection
from kiro_crew.dashboard.handlers import connected_server_harness_sign_ins as signed_in
from kiro_crew.dashboard.handlers import connected_server_runners as tools
from kiro_crew.dashboard.handlers import connected_server_secrets as routes
from kiro_crew.mcp_tools import server_secrets as tool
from kiro_crew.testing.synthetic_credentials import github_classic

SESSION = "dashboard:abc"
TOKEN = github_classic()
CHAT = "/api/connected-servers/chat-secrets"
MINE = "/api/connected-servers/ps-0123456789ab/secrets"


@web.middleware
async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
    request["internal_auth"] = True
    return await handler(request)


@contextlib.asynccontextmanager
async def _gateway(w: World, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[TestClient]:
    status, body, _ = await w.ada.post("/api/v1/me/tokens", {"name": "gateway"})
    assert status == 201, body
    row = {"id": "ps-0123456789ab", "url": str(w.client.make_url("")).rstrip("/"), "name": "Corp"}

    async def owner(_request: web.Request, _operation: str) -> None:
        return None

    monkeypatch.setattr(store, "servers", lambda: [row])
    monkeypatch.setattr(store, "server", lambda _id: row)
    monkeypatch.setattr(
        store, "connection", lambda _id: Connection(body["secret"], "t", "Ada", "ada@corp")
    )
    monkeypatch.setattr(signed_in, "_gate", owner)
    monkeypatch.setattr(tools, "session_key_is_attested", lambda _r, _key: True)
    monkeypatch.setattr("kiro_crew.connected_servers.flag.refusal", lambda cfg=None: None)
    app = web.Application(middlewares=[_internal])
    routes.install(app)
    app.router.add_post(CHAT, routes.api_chat_secrets)
    gateway = TestClient(TestServer(app))
    await gateway.start_server()
    try:
        yield gateway
    finally:
        await gateway.close()


async def _chat(gateway: TestClient, body: Any, key: str = SESSION) -> tuple[int, Any]:
    async with gateway.post(CHAT, json=body, headers={"X-Session-Key": key}) as response:
        return response.status, await response.json()


@pytest.mark.asyncio
async def test_a_thread_saves_lists_turns_off_and_removes_a_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world(tmp_path) as w, _gateway(w, monkeypatch) as gateway:
        save = {"action": "save", "name": "GitHub", "kind": "github", "fields": {"token": TOKEN}}
        status, body = await _chat(gateway, save)
        assert status == 200, body
        assert body["server"] == "Corp" and body["saved"]["available_as"][0] == "GH_TOKEN"
        assert TOKEN not in json.dumps(body) and TOKEN[-4:] not in json.dumps(body)

        # Saving again under the name changes the fields given and keeps the rest.
        change = {"action": "save", "name": "github", "fields": {"git_name": "Ada"}}
        status, body = await _chat(gateway, change)
        assert status == 200 and body["saved"]["fields"]["git_name"] == "Ada", body
        status, body = await _chat(gateway, {**change, "kind": "env"})
        assert status == 409 and body["code"] == "KIND_DIFFERS"

        status, body = await _chat(gateway, {"action": "off", "name": "GitHub"})
        assert status == 200 and body["saved"]["mount"] is False
        status, body = await _chat(gateway, {"action": "list"})
        assert [s["name"] for s in body["secrets"]] == ["GitHub"]
        assert TOKEN not in json.dumps(body)
        status, body = await _chat(gateway, {"action": "remove", "name": "other"})
        assert status == 404 and "GitHub" in body["error"]
        status, body = await _chat(gateway, {"action": "remove", "name": "GitHub"})
        assert status == 200 and body["removed"] == "GitHub"
        for bad in ({"action": "read", "name": "x"}, {"action": "on"}, {"action": "save"}):
            status, body = await _chat(gateway, bad)
            assert status == 400, body


@pytest.mark.asyncio
async def test_a_chat_other_people_write_in_manages_no_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world(tmp_path) as w, _gateway(w, monkeypatch) as gateway:
        status, body = await _chat(gateway, {"action": "list"}, key="slack:1700000000.0001")
        assert status == 403 and body["code"] == "SHARED_CHAT"


@pytest.mark.asyncio
async def test_the_app_manages_them_and_shows_the_servers_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with world(tmp_path) as w, _gateway(w, monkeypatch) as gateway:
        new = {"name": "npm", "kind": "env", "fields": {"variable": "NPM_TOKEN", "value": "v"}}
        async with gateway.post(MINE, json=new) as response:
            assert response.status == 200, await response.text()
            secret = (await response.json())["secret"]
        async with gateway.post(MINE, json=new) as response:
            assert response.status == 409 and (await response.json())["code"] == "NAME_TAKEN"
        one = f"{MINE}/{secret['id']}"
        async with gateway.patch(one, json={"mount": False}) as response:
            assert (await response.json())["secret"]["mount"] is False
        async with gateway.delete(one) as response:
            assert response.status == 200
        async with gateway.get(MINE) as response:
            assert (await response.json())["secrets"] == []
        async with gateway.delete(f"{MINE}/nope") as response:
            assert response.status == 404


def test_the_tool_passes_only_its_own_arguments_and_says_when_a_change_applies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[Any] = []

    def post(path: str, body: Any, **_kw: Any) -> Any:
        sent.append((path, body))
        return {"server": "Corp", "removed": "x"}

    monkeypatch.setattr(tool.mcp_core, "require_strict_session_key", lambda _r: (SESSION, ""))
    monkeypatch.setattr(tool.mcp_core, "_post", post)
    said = tool.server_secrets("server_secrets", {"action": "remove", "name": "x", "extra": 1})
    assert sent == [(CHAT, {"action": "remove", "name": "x"})]
    assert "next message" in json.loads(said)["note"]
    monkeypatch.setattr(tool.mcp_core, "_post", lambda *_a, **_k: {"error": "no", "code": "C"})
    assert tool.server_secrets("server_secrets", {"action": "list"}) == "Error: no (C)"
    monkeypatch.setattr(tool.mcp_core, "require_strict_session_key", lambda _r: ("", "refused"))
    assert tool.server_secrets("server_secrets", {"action": "list"}) == "refused"
