"""Kiro Crew's own MCP servers over loopback HTTP: who may call, and what a call reaches.

A broker stub was one Python process per session per server (about 19 MB) that
only relayed frames. gatewayd now serves those servers on ``127.0.0.1`` to the
session the gateway granted a token to, and refuses everyone else.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import hold, release, start_front

from kiro_crew import platform_compat
from kiro_crew.mcp_gateway import http_front, http_session
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import finished

TOKEN = "a" * 64
_WAIT = 20.0


@pytest.fixture(autouse=True)
def _held_listeners():
    """Every listener a test holds is closed after it."""
    yield
    release()


def _grant_frame(servers: dict[str, list[str]] | None = None) -> dict[str, Any]:
    return {
        "type": "http_grant",
        "token": TOKEN,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": "stub-token",
        "caller": {"session_key": "dashboard:chat-a", "session_type": "dashboard"},
        "servers": servers or {"kirocrew-core": []},
    }


async def _fake_daemon(reader, writer, identity) -> None:
    """Answers as the stub handler does: registered, ready, then echoes each call."""
    register = json.loads(await reader.readline())
    assert register["type"] == "register" and register["server_name"] == "kirocrew-core"
    writer.write(b'{"type":"registered"}\n')
    assert json.loads(await reader.readline())["type"] == "ensure_backend"
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if msg.get("method") == "tools/call":
            writer.write(b'{"jsonrpc":"2.0","method":"notifications/message","params":{}}\n')
        if "id" in msg and "method" in msg:
            answer = {"caller": identity.caller.session_key, "method": msg["method"]}
            writer.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": answer}).encode())
            writer.write(b"\n")
        await writer.drain()


@pytest_asyncio.fixture
async def front(monkeypatch):
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    port = await start_front(_fake_daemon)
    try:
        yield port
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_endpoint_listens_on_loopback_and_refuses_anyone_without_the_token(front):
    port = front
    assert http_front._STATE["runner"].addresses[0][0] == "127.0.0.1"
    url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    async with aiohttp.ClientSession() as http:
        # Before any grant, and with no header at all.
        async with http.post(url, json=body) as resp:
            assert resp.status == 401
        assert http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())["type"] == (
            "http-granted"
        )
        for headers in (
            {},
            {"Authorization": "Bearer " + "b" * 64},
            {"Authorization": TOKEN},
            {"Authorization": f"Bearer {TOKEN}", "Origin": "http://evil.example"},
            {"Authorization": f"Bearer {TOKEN}", "Host": "evil.example"},
        ):
            async with http.post(url, json=body, headers=headers) as resp:
                assert resp.status == 401, headers
                assert await resp.read() == b""


@pytest.mark.asyncio
async def test_only_the_owning_gateway_may_grant_and_only_its_own_servers(front):
    assert http_front.apply_grant(_grant_frame(), 4242, os.getpid())["type"] == "http-refused"
    assert http_front.apply_grant(_grant_frame(), None, os.getpid())["type"] == "http-refused"
    # A person's server whose backend is not up (no probe here) is not served: the
    # session keeps its stub and no grant is kept.
    answer = http_front.apply_grant(_grant_frame({"github": []}), os.getpid(), os.getpid())
    assert answer["type"] == "http-granted" and answer["served"] == []
    assert not http_front._GRANTS


@pytest.mark.asyncio
async def test_a_granted_session_reaches_its_server_as_the_granted_caller(front):
    port = front
    http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())
    url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
    auth = {"Authorization": f"Bearer {TOKEN}"}
    async with aiohttp.ClientSession() as http:
        discover = {"jsonrpc": "2.0", "id": 0, "method": "server/discover", "params": {}}
        async with http.post(url, json=discover, headers=auth) as resp:
            assert (await resp.json())["error"]["code"] == -32601
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        async with http.post(url, json=init, headers=auth) as resp:
            assert resp.status == 200
            sid = resp.headers["Mcp-Session-Id"]
            assert (await resp.json())["result"]["caller"] == "dashboard:chat-a"
        auth_sid = {**auth, "Mcp-Session-Id": sid}
        async with http.get(
            url, headers=auth_sid, timeout=_WAIT
        ) as events:  # flake-ok: bounds the event stream read
            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "x"}}
            async with http.post(url, json=call, headers=auth_sid) as resp:
                assert (await resp.json())["result"] == {
                    "caller": "dashboard:chat-a",
                    "method": "tools/call",
                }
            line = await finished(events.content.readline(), "a line")
            while not line.startswith(b"data:"):
                line = await finished(events.content.readline(), "a line")
            assert json.loads(line[5:])["method"] == "notifications/message"
        # Another grant's token does not reach this session.
        async with http.post(url, json=call, headers={"Mcp-Session-Id": sid}) as resp:
            assert resp.status == 401
        # A revoked token reaches nothing.
        http_front.apply_revoke({"token": TOKEN}, os.getpid(), os.getpid())
        async with http.post(url, json=call, headers=auth_sid) as resp:
            assert resp.status == 401


@pytest.mark.asyncio
async def test_a_grant_opens_its_servers_before_kas_asks_and_the_first_initialize_takes_it(
    monkeypatch,
):
    # The backend starts while session/new runs, not after KAS's first initialize.
    opened: list[str] = []
    closed: list[str] = []
    both_closed = asyncio.Event()

    async def daemon(reader, writer, identity) -> None:
        name = json.loads(await reader.readline())["server_name"]
        opened.append(name)
        try:
            writer.write(b'{"type":"registered"}\n')
            assert json.loads(await reader.readline())["type"] == "ensure_backend"
            writer.write(b'{"type":"ready"}\n')
            await writer.drain()
            while line := await reader.readline():
                msg = json.loads(line)
                if "id" in msg:
                    reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {"m": msg["method"]}}
                    writer.write(json.dumps(reply).encode() + b"\n")
                    await writer.drain()
        finally:
            closed.append(name)
            if len(closed) == 2:
                both_closed.set()

    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    port = await start_front(daemon)
    try:
        frame = _grant_frame({"kirocrew-core": [], "kirocrew-cron": []})
        http_front.apply_grant(frame, os.getpid(), os.getpid())
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        await finished(asyncio.gather(*grant.ahead.values()), "the ahead opens")
        assert sorted(opened) == ["kirocrew-core", "kirocrew-cron"]
        auth = {"Authorization": f"Bearer {TOKEN}"}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
            async with http.post(url, json=init, headers=auth) as resp:
                assert (await resp.json())["result"] == {"m": "initialize"}
                assert resp.headers["Mcp-Session-Id"]
        # No second register for the server KAS asked for.
        assert sorted(opened) == ["kirocrew-core", "kirocrew-cron"]
        assert closed == []
        # The one KAS never asked for closes with the grant, as the one it took does.
        http_front.apply_revoke({"token": TOKEN}, os.getpid(), os.getpid())
        await finished(both_closed.wait(), "both sessions closed")
        assert sorted(closed) == ["kirocrew-core", "kirocrew-cron"]
    finally:
        await http_front.stop()


def test_a_grant_ends_with_its_runtime(monkeypatch):
    http_front._STATE["port"] = 1
    try:
        monkeypatch.setattr(
            http_front, "_register_for", lambda name, argv, pid, tok: {"server_name": name}
        )
        assert http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())["type"] == (
            "http-granted"
        )
        digest = http_front.token_digest(TOKEN)
        # A pid no host can allocate, reported gone: pid_exists answers True for a pid
        # it cannot ask about (OverflowError), so the exit is stated at its seam.
        real_exists = platform_compat.pid_exists
        monkeypatch.setattr(
            platform_compat, "pid_exists", lambda pid: pid != UNALLOCATABLE_PID and real_exists(pid)
        )
        http_front._GRANTS[digest].pid = UNALLOCATABLE_PID
        http_front._GRANTS[digest].checked_at = -1e9
        assert http_front._live_grant(digest) is None
        assert digest not in http_front._GRANTS
    finally:
        http_front._GRANTS.clear()
        http_front._STATE["port"] = 0


def _stub(name: str) -> dict[str, Any]:
    return {
        "name": name,
        "command": "/venv/bin/python",
        "args": ["-m", http_session.STUB_MODULE, "--stub-flags-b64", "e30"],
        "env": [{"name": "KIROCREW_STUB_SESSION_TOKEN", "value": "stub-token"}],
    }


@pytest.mark.asyncio
async def test_only_the_stubs_the_grant_serves_become_http_and_only_on_a_grant(monkeypatch):
    entries = [_stub("kirocrew-core"), _stub("github"), {"name": "fetch", "command": "uvx"}]
    sent: list[dict[str, Any]] = []

    port = hold("/sock", 9999).getsockname()[1]

    async def granted(socket_path, frame):
        sent.append(frame)
        return port, 9999, ["kirocrew-core"], []

    monkeypatch.setattr(http_session, "_grant", granted)
    http_session._GRANTED.clear()
    out = await http_session.serve_over_http("/sock", os.getpid(), "dashboard:a", "st", entries)
    http_session._GRANTED.clear()
    assert out[1:] == entries[1:]
    core = out[0]
    assert core["type"] == "http" and core["url"] == f"http://127.0.0.1:{port}/mcp/kirocrew-core"
    [header] = core["headers"]
    token = header["value"].removeprefix("Bearer ")
    assert token == sent[0]["token"] and token != "st" and len(token) == 64
    assert "env" not in core
    assert sent[0]["servers"] == {
        "kirocrew-core": ["--stub-flags-b64", "e30"],
        "github": ["--stub-flags-b64", "e30"],
    }

    async def refused(socket_path, frame):
        return 0, 0, [], []

    monkeypatch.setattr(http_session, "_grant", refused)
    out = await http_session.serve_over_http("/sock", os.getpid(), "dashboard:a", "st", entries)
    assert out == entries


def test_a_front_element_pins_the_engines_oauth_callback_to_the_fronts_own_port():
    """KAS binds a loopback OAuth listener on port 0 for every http element unless
    ``oauth.redirectUri`` pins it; the pin names the front's own held port, and the
    stub element's own ``_meta.kiro`` keys stay."""
    own = {"redirectUri": "http://127.0.0.1:7778/elsewhere", "clientId": "c"}
    stub = dict(
        _stub("kirocrew-core"), _meta={"kiro": {"timeout": 30000, "oauth": own}, "other": 1}
    )
    element = http_session.http_element(stub, 41234, "t" * 64)
    # The pin wins over any ``oauth`` the stub element carried.
    assert element["_meta"] == {
        "kiro": {
            "timeout": 30000,
            "oauth": {"redirectUri": "http://127.0.0.1:41234/kiro-mcp/oauth/callback"},
        },
        "other": 1,
    }
    assert stub["_meta"] == {"kiro": {"timeout": 30000, "oauth": own}, "other": 1}
    bare = http_session.http_element(_stub("memory"), 41234, "t" * 64)
    assert bare["_meta"] == {
        "kiro": {"oauth": {"redirectUri": "http://127.0.0.1:41234/kiro-mcp/oauth/callback"}}
    }


async def _holding_daemon(reader, writer, identity) -> None:
    """As :func:`_fake_daemon`, but a ``tools/call`` named ``hold`` is answered only
    once ``_HOLD`` is set: an unanswered question, a long wait."""
    register = json.loads(await reader.readline())
    assert register["type"] == "register"
    writer.write(b'{"type":"registered"}\n')
    assert json.loads(await reader.readline())["type"] == "ensure_backend"
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" in msg and "method" in msg:
            if (msg.get("params") or {}).get("name") == "hold":
                await _HOLD.wait()
            answer = {"method": msg["method"]}
            writer.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": answer}).encode())
            writer.write(b"\n")
            await writer.drain()


_HOLD = asyncio.Event()


@pytest.mark.asyncio
async def test_a_held_call_gets_its_headers_at_once_keepalives_while_held_and_its_answer(
    monkeypatch,
):
    """The engine's HTTP client ends a request that sends no response headers within
    its own timeout (300 s in KAS's fetch: "fetch failed"), so a call held longer, an
    unanswered ask_question or a long wait, lost its answer. Scaled down here: the
    headers come within the plain-JSON window, a keepalive comment comes every
    keepalive interval while the call is held well past both, then the answer."""
    global _HOLD
    _HOLD = asyncio.Event()
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(
        http_front, "_ANSWER_AS_JSON_SECS", 0.2, raising=False
    )  # flake-ok: time-scaled stand-ins for the front's 10 s and 15 s windows
    monkeypatch.setattr(
        http_front, "_SSE_KEEPALIVE_SECS", 0.2
    )  # flake-ok: time-scaled stand-ins for the front's 10 s and 15 s windows
    port = await start_front(_holding_daemon)
    try:
        http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())
        url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
        auth = {"Authorization": f"Bearer {TOKEN}"}
        async with aiohttp.ClientSession() as http:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            async with http.post(url, json=init, headers=auth) as resp:
                sid = resp.headers["Mcp-Session-Id"]
                assert resp.headers["Content-Type"].startswith("application/json")
            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "hold"}}
            headers = {**auth, "Mcp-Session-Id": sid}
            # Headers well before the call is answered (the client-side timer).
            resp = await finished(
                http.post(url, json=call, headers=headers), "the response headers"
            )
            async with resp:
                assert resp.status == 200
                assert resp.headers["Content-Type"].startswith("text/event-stream")
                keepalives = 0
                while keepalives < 5:
                    line = await finished(resp.content.readline(), "a line")
                    keepalives += line.startswith(b": keepalive")
                _HOLD.set()
                line = await finished(resp.content.readline(), "a line")
                while not line.startswith(b"data:"):
                    line = await finished(resp.content.readline(), "a line")
                answer = json.loads(line[5:])
            assert answer == {"jsonrpc": "2.0", "id": 2, "result": {"method": "tools/call"}}
            # A quick call still answers as plain JSON.
            quick = {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "x"}}
            async with http.post(url, json=quick, headers=headers) as resp:
                assert resp.headers["Content-Type"].startswith("application/json")
                assert (await resp.json())["id"] == 3
    finally:
        _HOLD.set()
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_call_is_never_ended_by_the_front_itself_however_long_it_is_held(monkeypatch):
    """The stdio path puts no time bound on a call, and a spawn_sub_agents wave may wait
    two hours, so the HTTP front puts none either. Scaled down: a front that ended a
    call after 0.3 s answers this one, held 1.5 s, with its own answer."""
    global _HOLD
    _HOLD = asyncio.Event()
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(
        http_front, "_REQUEST_TIMEOUT_SECS", 0.3, raising=False
    )  # flake-ok: time-scaled stand-ins for the front's 10 s and 15 s windows
    monkeypatch.setattr(
        http_front, "_ANSWER_AS_JSON_SECS", 0.1, raising=False
    )  # flake-ok: time-scaled stand-ins for the front's 10 s and 15 s windows
    monkeypatch.setattr(
        http_front, "_SSE_KEEPALIVE_SECS", 0.1
    )  # flake-ok: time-scaled stand-ins for the front's 10 s and 15 s windows
    port = await start_front(_holding_daemon)
    try:
        http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())
        url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
        auth = {"Authorization": f"Bearer {TOKEN}"}
        async with aiohttp.ClientSession() as http:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            async with http.post(url, json=init, headers=auth) as resp:
                sid = resp.headers["Mcp-Session-Id"]
            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "hold"}}
            async with http.post(url, json=call, headers={**auth, "Mcp-Session-Id": sid}) as resp:
                held = asyncio.get_running_loop().call_later(1.5, _HOLD.set)
                body = await finished(resp.read(), "the body")
                held.cancel()
        data = [line[5:] for line in body.splitlines() if line.startswith(b"data:")]
        assert data.pop(0).strip() == b""  # the event that names the call (``call_event``)
        assert [json.loads(line) for line in data] == [
            {"jsonrpc": "2.0", "id": 2, "result": {"method": "tools/call"}}
        ]
    finally:
        _HOLD.set()
        await http_front.stop()
