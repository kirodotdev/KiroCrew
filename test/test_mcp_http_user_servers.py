"""A KAS chat's shared user MCP servers over the loopback HTTP front: no process per chat.

A server main's sharing rule stubs (the person shared it) cost one broker stub
process per chat per server, about 19 MB, that only relays frames to the one shared
backend gatewayd runs. The front gatewayd already runs for Kiro Crew's own servers
now serves those too, to the session the gateway granted, and only those a session's
own stub entries name. A person's server is served only when its shared backend is
already up at the grant, asked without waiting; otherwise that session keeps the stub,
whose own fallback (an exec per chat, a typed capacity error) is what a first open
that fails needs, and the backend is warmed for the next session.
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import socket
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import hold, needs_listener_handoff, release, start_front

from kiro_crew.acp import fabric_runtime_session_setup
from kiro_crew.acp import runtime as acp_runtime
from kiro_crew.acp import runtime_session_setup
from kiro_crew.agent_sdk.backends import ACP_BACKEND_CLAUDE, ACP_BACKEND_KAS
from kiro_crew.mcp_gateway import http_front, http_listener, http_rule, http_session
from kiro_crew.testing.wait import finished

# The Runtime Fabric's own behaviour: it runs with the fabric on.
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

ME = os.getpid()
NEW_DAEMON = 2**22 + 991
_WAIT = 20.0
TOKEN_A = "a" * 64
TOKEN_B = "b" * 64


@pytest.fixture(autouse=True)
def _held_listeners():
    """Every listener a test holds is closed after it."""
    yield
    release()


def _stub(name: str, *extra: str) -> dict[str, Any]:
    """A broker stub element as ``pooled_session_servers`` writes one."""
    return {
        "name": name,
        "command": "/venv/bin/python",
        "args": ["-m", http_session.STUB_MODULE, "--server", name, *extra],
        "env": [{"name": "KIROCREW_STUB_SESSION_TOKEN", "value": "stub-token"}],
    }


def _frame(token: str, key: str, servers: dict[str, list[str]], stub: str) -> dict[str, Any]:
    return {
        "type": "http_grant",
        "token": token,
        "pid": ME,
        "pid_start_id": None,
        "stub_session_token": stub,
        "caller": {"session_key": key, "session_type": "dashboard"},
        "servers": servers,
        # No organization sandbox rule is in force for these sessions (``http_rule``).
        "rule": http_rule.NOT_IN_FORCE,
    }


#: What the fake daemon does with a register, by server name: "ready", "compat",
#: "capacity", or "slow" (no answer to ensure_backend until _RELEASE is set).
_VERDICTS: dict[str, str] = {}
_RELEASE = asyncio.Event()
#: Servers whose shared backend is not up yet; a "ready" open takes a name out.
_COLD: set[str] = set()
_OPENED: list[str] = []
_WARMED = asyncio.Event()


async def _daemon(reader, writer, identity) -> None:
    """Answers as the stub handler does, then echoes each request with its caller."""
    register = json.loads(await reader.readline())
    name = register["server_name"]
    _OPENED.append(name)
    verdict = _VERDICTS.get(name, "ready")
    writer.write(b'{"type":"registered"}\n')
    assert json.loads(await reader.readline())["type"] == "ensure_backend"
    if verdict == "slow":
        await _RELEASE.wait()
    elif verdict in ("compat", "capacity"):
        frame = {"type": "rejected", "class": verdict, "reason": verdict}
        writer.write(json.dumps(frame).encode() + b"\n")
        await writer.drain()
        return
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    _COLD.discard(name)
    _WARMED.set()
    while line := await reader.readline():
        msg = json.loads(line)
        if msg.get("method") == "tools/call" and (msg.get("params") or {}).get("name") == "change":
            note = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
            writer.write(json.dumps(note).encode() + b"\n")
        if (msg.get("params") or {}).get("name") == "hold":
            await _RELEASE.wait()
        if "id" in msg and "method" in msg:
            answer = {"server": name, "caller": identity.caller.session_key}
            writer.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": answer}).encode())
            writer.write(b"\n")
        await writer.drain()


async def _grant_in_process(socket_path: str, frame: dict[str, Any]):
    """What gatewayd's control handler does with an ``http_grant`` from its owner.

    The session's verdict is in the frame: no organization sandbox rule is in force (in
    a gateway it arrives with the ``http_rule`` frame once the session's start succeeds).
    """
    answer = http_front.apply_grant(dict(frame, rule=http_rule.NOT_IN_FORCE), ME, ME)
    if answer.get("type") != "http-granted":
        return 0, 0, [], []
    return answer["port"], answer["daemon_pid"], answer["served"], answer["per_chat"]


@pytest_asyncio.fixture
async def front(monkeypatch):
    global _RELEASE, _WARMED
    _RELEASE = asyncio.Event()
    _WARMED = asyncio.Event()
    _VERDICTS.clear()
    _COLD.clear()
    _OPENED.clear()
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(http_session, "_grant", _grant_in_process)
    http_session._GRANTED.clear()
    port = await start_front(
        _daemon, backend_up=lambda register: register["server_name"] not in _COLD
    )
    try:
        yield port
    finally:
        _RELEASE.set()
        http_session._GRANTED.clear()
        await http_front.stop()


async def _post(element: dict[str, Any], msg: dict[str, Any], sid: str = "", **kw):
    headers = {e["name"]: e["value"] for e in element["headers"]}
    if sid:
        headers["Mcp-Session-Id"] = sid
    headers.update(kw.pop("headers", {}))
    async with aiohttp.ClientSession() as http:
        async with http.post(element["url"], json=msg, headers=headers) as resp:
            body = await resp.json() if resp.status == 200 else None
            return resp.status, body, resp.headers.get("Mcp-Session-Id", "")


def _init(i: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": i, "method": "initialize", "params": {}}


def _call(i: int, name: str = "x", **params: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, **params}}


@pytest.mark.asyncio
async def test_a_shared_user_server_is_an_http_element_in_every_chat_and_no_process(front):
    """N chats, each declaring the shared server: no chat's array has a process for it."""
    for n in range(5):
        out = await http_session.serve_over_http(
            "/sock",
            ME,
            f"dashboard:chat-{n}",
            f"stub-{n}",
            [_stub("kirocrew-core"), _stub("memory")],
        )
        assert [e.get("type") for e in out] == ["http", "http"]
        assert not any("command" in e for e in out)
        assert out[1]["url"].endswith("/mcp/memory")
        assert "env" not in out[1]


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["key", "meta"])
async def test_a_server_the_session_start_waits_for_keeps_its_stub(front, where):
    """The engine holds ``session/new`` for it, and the rule that serves it comes after."""
    waited = {"waitForReady": True} if where == "key" else {}
    if where == "meta":
        waited["_meta"] = {"kiro": {"waitForReady": True}}
    entries = [dict(_stub("kirocrew-core"), **waited), dict(_stub("memory"), **waited)]
    entries.append(_stub("other"))
    out = await http_session.serve_over_http("/sock", ME, "dashboard:chat", "stub-w", entries)
    # Kiro Crew's own never wait for the rule, so a waited one goes over the front.
    assert [e.get("type") for e in out] == ["http", None, "http"] and out[1] is entries[1]


@pytest.mark.asyncio
async def test_the_caller_of_a_user_server_call_is_the_grants_whatever_the_request_says(front):
    [element] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:chat-a", "stub-a", [_stub("memory")]
    )
    status, body, sid = await _post(element, _init())
    assert status == 200 and body["result"] == {"server": "memory", "caller": "dashboard:chat-a"}
    forged = _call(2, _meta={"sessionKey": "dashboard:chat-b"})
    status, body, _ = await _post(
        element, forged, sid, headers={"X-Kirocrew-Session-Key": "dashboard:chat-b"}
    )
    assert body["result"]["caller"] == "dashboard:chat-a"


@pytest.mark.asyncio
async def test_a_chat_reaches_only_the_servers_its_own_entries_declare(front):
    [a] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:a", "stub-a", [_stub("memory")]
    )
    [b] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:b", "stub-b", [_stub("github")]
    )
    # Chat A's token on chat B's server: not in A's grant.
    stolen = dict(b, headers=a["headers"])
    status, _, _ = await _post(stolen, _init())
    assert status == 404
    status, body, _ = await _post(b, _init())
    assert status == 200 and body["result"]["caller"] == "dashboard:b"


@pytest.mark.asyncio
async def test_a_revoked_or_unknown_token_gets_401_on_a_user_server(front):
    [element] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:a", "stub-a", [_stub("memory")]
    )
    unknown = dict(element, headers=[{"name": "Authorization", "value": "Bearer " + "c" * 64}])
    assert (await _post(unknown, _init()))[0] == 401
    status, _, sid = await _post(element, _init())
    assert status == 200
    http_front.apply_revoke({"stub_session_token": "stub-a"}, ME, ME)
    assert (await _post(element, _call(2), sid))[0] == 401
    assert (await _post(element, _init(3)))[0] == 401


@needs_listener_handoff
@pytest.mark.asyncio
async def test_a_gatewayd_restart_grants_a_live_sessions_user_server_again(front, monkeypatch):
    [element] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:a", "stub-a", [_stub("memory")]
    )
    assert (await _post(element, _init()))[0] == 200
    # gatewayd restarts: the gateway spawns the next one with the same held socket.
    await http_front.stop()
    http_listener.note_spawned("/sock", NEW_DAEMON)
    monkeypatch.setattr(http_front, "_daemon_pid", lambda: NEW_DAEMON)
    _COLD.add("memory")  # a restarted gatewayd has no backend up
    await start_front(_daemon, backend_up=lambda register: register["server_name"] not in _COLD)
    assert (await _post(element, _init()))[0] == 401
    # Only the daemon spawned with the held socket is granted again.
    assert await http_session.regrant_after_restart("/sock", NEW_DAEMON + 1) == 0
    assert await http_session.regrant_after_restart("/sock", NEW_DAEMON) == 1
    status, body, _ = await _post(element, _init())
    assert status == 200 and body["result"] == {"server": "memory", "caller": "dashboard:a"}


def _pinned_callback(element: dict[str, Any]) -> Any:
    return ((element.get("_meta") or {}).get("kiro") or {}).get("oauth")


@needs_listener_handoff
@pytest.mark.asyncio
async def test_only_a_front_element_pins_the_oauth_callback_and_on_the_held_port(
    front, monkeypatch
):
    """Crew's own and a shared server's front elements, in a chat and its sub-agent,
    pin KAS's OAuth callback to the port the gateway holds; a stub kept for a cold
    server, a person's own remote http server and a stdio entry are left as they were,
    and a re-grant keeps that port."""
    _COLD.add("fetch")
    remote = {"type": "http", "name": "docs", "url": "https://mcp.example.com/mcp", "headers": []}
    local = {"name": "local", "command": "/usr/bin/local-mcp", "args": []}
    entries = [_stub("kirocrew-core"), _stub("memory"), _stub("fetch"), remote, local]
    held = http_listener.held_port("/sock")
    callback = {"redirectUri": f"http://127.0.0.1:{held}/kiro-mcp/oauth/callback"}
    for key, stub in (("dashboard:chat-a", "stub-a"), ("subagent:chat-a:1", "stub-a1")):
        out = await http_session.serve_over_http("/sock", ME, key, stub, entries)
        assert [_pinned_callback(e) for e in out[:2]] == [callback, callback]
        assert all(f"//127.0.0.1:{held}/" in e["url"] for e in out[:2])
        assert out[2:] == entries[2:]
    # gatewayd restarts on the same held socket: the elements KAS holds stay valid.
    await http_front.stop()
    http_listener.note_spawned("/sock", NEW_DAEMON)
    monkeypatch.setattr(http_front, "_daemon_pid", lambda: NEW_DAEMON)
    await start_front(_daemon, backend_up=lambda register: register["server_name"] not in _COLD)
    assert await http_session.regrant_after_restart("/sock", NEW_DAEMON) == 2
    assert http_listener.held_port("/sock") == held


@pytest.mark.asyncio
async def test_while_no_daemon_runs_the_port_stays_ours_and_nobody_else_can_bind_it(front):
    """The held socket keeps the session's port bound with gatewayd down."""
    [element] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:a", "stub-a", [_stub("memory")]
    )
    port = int(element["url"].split(":")[2].split("/")[0])
    await http_front.stop()
    for reuse in (False, True):
        stranger = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if reuse:
                stranger.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if hasattr(socket, "SO_REUSEPORT"):
                    stranger.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            with pytest.raises(OSError) as err:
                stranger.bind(("127.0.0.1", port))
            refused = {errno.EADDRINUSE}
            if reuse and sys.platform == "win32":
                # Windows refuses a SO_REUSEADDR bind onto a port another socket
                # holds with WSAEACCES, which Python reports as EACCES.
                refused.add(errno.EACCES)
            assert err.value.errno in refused
        finally:
            stranger.close()


def test_the_held_socket_carries_no_option_that_lets_another_socket_share_its_port():
    sock = http_listener.bind_listener()
    try:
        assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR) == 0
        if hasattr(socket, "SO_REUSEPORT"):
            assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT) == 0
        assert sock.getsockname()[0] == "127.0.0.1"
    finally:
        sock.close()


@pytest.mark.asyncio
async def test_no_grant_and_no_http_element_without_a_listener_this_gateway_holds(monkeypatch):
    asked: list[str] = []

    async def granted(socket_path, frame):
        asked.append(socket_path)
        return 4321, ME, None, []

    monkeypatch.setattr(http_session, "_grant", granted)
    out = await http_session.serve_over_http(
        "/other", ME, "dashboard:a", "st", [_stub("kirocrew-core")]
    )
    assert out == [_stub("kirocrew-core")] and asked == []
    # A daemon answering on another port, or as another pid, converts nothing.
    port = hold("/sock", ME).getsockname()[1]
    for answer in ((port + 1, ME), (port, ME + 1)):
        monkeypatch.setattr(http_session, "_grant", lambda sp, fr, a=answer: _const(a))
        out = await http_session.serve_over_http(
            "/sock", ME, "dashboard:a", "st", [_stub("kirocrew-core")]
        )
        assert out == [_stub("kirocrew-core")], answer


async def _const(answer):
    return answer[0], answer[1], None, []


def _kernel_answers_listen_state() -> bool:
    """Whether the kernel ``adopt_handed`` asks says if a socket listens (macOS refuses)."""
    probe = http_listener.socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
    except OSError as exc:
        if exc.errno != errno.ENOPROTOOPT:
            raise
        return False
    finally:
        probe.close()
    return True


async def _served_on(sock: socket.socket) -> bytes:
    """The status line a client connecting to *sock*'s port gets once a front runs on it."""
    port = sock.getsockname()[1]
    assert await http_front.start(lambda *_a: None, sock) == port
    http_front._STATE["regrant_done"] = True
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(
            f"POST /mcp/x HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Content-Length: 0\r\nConnection: close\r\n\r\n".encode()
        )
        await writer.drain()
        return await finished(reader.readline(), "the front's status line")
    finally:
        writer.close()
        await http_front.stop()
        http_front._GRANTS.clear()


@pytest.mark.skipif(not http_listener.SUPPORTED, reason="the listener handoff is Linux/macOS only")
@pytest.mark.asyncio
async def test_a_daemon_handed_nothing_or_not_a_loopback_listener_runs_no_front():
    assert http_listener.adopt_handed(-1) is None
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    assert http_listener.adopt_handed(os.dup(udp.fileno())) is None
    udp.close()
    unlistened = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    unlistened.bind(("127.0.0.1", 0))
    taken = http_listener.adopt_handed(os.dup(unlistened.fileno()))
    try:
        if _kernel_answers_listen_state():
            assert taken is None
        else:
            # No answer to tell it from a listener: taken, and the front listens on it.
            assert taken is not None and taken.getsockname() == unlistened.getsockname()
            assert (await _served_on(taken)).startswith(b"HTTP/1.1 401")
    finally:
        unlistened.close()
    good = http_listener.bind_listener()
    taken = http_listener.adopt_handed(os.dup(good.fileno()))
    assert taken is not None and taken.getsockname() == good.getsockname()
    taken.close()
    good.close()


@pytest.mark.asyncio
async def test_the_front_is_chosen_on_linux_and_macos_only(monkeypatch):
    import sys

    assert http_listener.SUPPORTED is (sys.platform in ("linux", "darwin"))
    # Where it is not, a KAS session keeps every stub, as on main.
    monkeypatch.setattr(http_listener, "SUPPORTED", False)
    assert await _own(ACP_BACKEND_KAS, "/sock", monkeypatch) == ["stdio"]


@pytest.mark.asyncio
async def test_a_tool_list_change_reaches_each_chat_on_its_event_stream(front):
    elements = [
        (
            await http_session.serve_over_http(
                "/sock", ME, f"dashboard:{c}", f"stub-{c}", [_stub("memory")]
            )
        )[0]
        for c in ("a", "b")
    ]
    async with aiohttp.ClientSession() as http:
        for element in elements:
            auth = {e["name"]: e["value"] for e in element["headers"]}
            async with http.post(element["url"], json=_init(), headers=auth) as resp:
                sid = resp.headers["Mcp-Session-Id"]
            headers = {**auth, "Mcp-Session-Id": sid}
            async with http.get(
                element["url"], headers=headers, timeout=_WAIT
            ) as events:  # flake-ok: bounds the event stream read
                async with http.post(element["url"], json=_call(2, "change"), headers=headers):
                    pass
                line = await finished(events.content.readline(), "a line")
                while not line.startswith(b"data:"):
                    line = await finished(events.content.readline(), "a line")
                assert json.loads(line[5:])["method"] == "notifications/tools/list_changed"


@pytest.mark.asyncio
async def test_a_held_user_server_call_keeps_its_stream_and_gets_its_answer(front, monkeypatch):
    """Scaled down from a call held past the engine's 300 s fetch timeout."""
    monkeypatch.setattr(
        http_front, "_ANSWER_AS_JSON_SECS", 0.1
    )  # flake-ok: time-scaled stand-ins for the front's 10 s and 15 s windows
    monkeypatch.setattr(
        http_front, "_SSE_KEEPALIVE_SECS", 0.1
    )  # flake-ok: time-scaled stand-ins for the front's 10 s and 15 s windows
    [element] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:a", "stub-a", [_stub("memory")]
    )
    auth = {e["name"]: e["value"] for e in element["headers"]}
    async with aiohttp.ClientSession() as http:
        async with http.post(element["url"], json=_init(), headers=auth) as resp:
            sid = resp.headers["Mcp-Session-Id"]
        headers = {**auth, "Mcp-Session-Id": sid}
        async with http.post(element["url"], json=_call(2, "hold"), headers=headers) as resp:
            assert resp.headers["Content-Type"].startswith("text/event-stream")
            keepalives = 0
            while keepalives < 3:
                line = await finished(resp.content.readline(), "a line")
                keepalives += line.startswith(b": keepalive")
            _RELEASE.set()
            body = await finished(resp.read(), "the body")
    data = [line for line in body.splitlines() if line.startswith(b"data:")]
    assert json.loads(data[0][5:])["result"] == {"server": "memory", "caller": "dashboard:a"}


@pytest.mark.asyncio
async def test_a_sub_agent_reaches_its_parents_server_as_itself(front):
    """A child on its parent's process has its own session: its own grant, the same server."""
    [parent] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:chat-a", "stub-a", [_stub("memory")]
    )
    [child] = await http_session.serve_over_http(
        "/sock", ME, "subagent:chat-a:1", "stub-a1", [_stub("memory")]
    )
    assert parent["url"] == child["url"] and parent["headers"] != child["headers"]
    assert (await _post(parent, _init()))[1]["result"]["caller"] == "dashboard:chat-a"
    assert (await _post(child, _init()))[1]["result"]["caller"] == "subagent:chat-a:1"


@pytest.mark.asyncio
async def test_a_server_whose_backend_is_not_up_keeps_its_stub_and_the_grant_waits_for_nothing(
    front,
):
    """Cold, refused (compat, capacity) or slow: the stub stays and nothing is waited on."""
    _COLD.update({"fetch", "git", "time"})
    _VERDICTS.update(fetch="compat", git="capacity", time="slow")
    entries = [_stub("kirocrew-core"), _stub("memory"), _stub("fetch"), _stub("git"), _stub("time")]
    # The slow server never answers while this runs: a grant that waited on it would hang.
    out = await finished(
        http_session.serve_over_http("/sock", ME, "dashboard:a", "stub-a", entries), "the grant"
    )
    assert not _RELEASE.is_set()
    assert [e.get("type", "stdio") for e in out] == ["http", "http", "stdio", "stdio", "stdio"]
    assert out[2:] == entries[2:]
    # The granted session reaches nothing it was not served.
    url = out[1]["url"].replace("/mcp/memory", "/mcp/time")
    assert (await _post(dict(out[1], url=url), _init()))[0] == 404


@pytest.mark.asyncio
async def test_a_cold_person_server_is_not_opened_by_the_grant_and_the_next_chat_gets_http(front):
    """The chat's own stub starts a cold backend; the grant opens nothing for it."""
    _COLD.add("memory")
    [first] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:a", "stub-a", [_stub("memory")]
    )
    assert first == _stub("memory")
    assert _OPENED == []
    _COLD.discard("memory")  # that stub started it
    [second] = await http_session.serve_over_http(
        "/sock", ME, "dashboard:b", "stub-b", [_stub("memory")]
    )
    assert second["type"] == "http"
    status, body, _ = await _post(second, _init())
    assert status == 200 and body["result"]["caller"] == "dashboard:b"


@pytest.mark.asyncio
async def test_a_refusing_stub_stays_a_stub(front):
    entries = [_stub("memory"), _stub("secret-server", "--refuse")]
    out = await http_session.serve_over_http("/sock", ME, "dashboard:a", "stub-a", entries)
    assert out[0]["type"] == "http" and out[1] == entries[1]


@pytest.mark.asyncio
async def test_a_refusing_stub_the_rewriter_writes_stays_a_stub(front):
    """Its ``--refuse`` is inside the one flag envelope the rewriter emits."""
    from kiro_crew.mcp_gateway import rewriter_spec

    written = rewriter_spec._refusing_stub_entry(
        server_name="secret-server", agent_name="kirocrew", work_dir=Path("/w")
    )
    assert "--refuse" not in written["args"]
    entries = [_stub("memory"), {"name": "secret-server", **written, "env": []}]
    out = await http_session.serve_over_http("/sock", ME, "dashboard:a", "stub-a", entries)
    assert out[0]["type"] == "http" and out[1] == entries[1]


@pytest.mark.asyncio
async def test_a_daemon_that_names_no_served_list_converts_only_the_control_plane(monkeypatch):
    port = hold("/sock", 9999).getsockname()[1]

    async def old_daemon(socket_path, frame):
        return port, 9999, None, []

    monkeypatch.setattr(http_session, "_grant", old_daemon)
    http_session._GRANTED.clear()
    try:
        entries = [_stub("kirocrew-core"), _stub("memory")]
        out = await http_session.serve_over_http("/sock", ME, "dashboard:a", "st", entries)
    finally:
        http_session._GRANTED.clear()
    assert out[0]["type"] == "http" and out[1] == entries[1]


def test_a_grant_with_many_servers_keeps_one_session_per_server():
    grant = http_front._Grant(
        SimpleNamespace(session_key="k"), ME, None, "", {f"s{i}": {} for i in range(40)}
    )
    assert http_front._session_cap(grant) >= 40


async def _own(acp_backend: str, socket_path: str, monkeypatch) -> list[str]:
    """``_own_stub_session`` for one session; returns the element types it hands KAS."""
    calls: list[str] = []

    async def fake_serve(sock, pid, key, token, entries, launch=None, confined=False, work_dir=""):
        calls.append("http")
        return [dict(e, type="http") for e in entries]

    async def noop(*a, **k):
        return True

    monkeypatch.setattr(fabric_runtime_session_setup, "serve_over_http", fake_serve)
    # Names the runtime family shares are patched through its facade, which
    # rebinds every holder and undoes them together.
    monkeypatch.setattr(acp_runtime, "send_claim", noop)
    monkeypatch.setattr(runtime_session_setup, "send_agent_binding", noop)
    monkeypatch.setattr(acp_runtime, "publish_session_token", lambda *a: None)
    rt = SimpleNamespace(acp_backend=acp_backend, _mcp_gateway_socket=socket_path, pid=ME)
    out, _ = await runtime_session_setup._own_stub_session(rt, [_stub("memory")], "dashboard:a")
    return [e.get("type", "stdio") for e in out] + calls


@pytest.mark.asyncio
async def test_a_confined_chat_and_a_non_kas_harness_keep_their_stubs(monkeypatch):
    # The platform half of the gate has its own test (the front is chosen on Linux and
    # macOS only); this one is about the socket and the harness, on any host.
    monkeypatch.setattr(fabric_runtime_session_setup.http_listener, "SUPPORTED", True)
    # A confined chat has no gateway socket (``loader_config``): no claim, no grant.
    assert await _own(ACP_BACKEND_KAS, "", monkeypatch) == ["stdio"]
    # A harness outside ACP_BACKENDS_HTTP_CREW_MCP keeps its stub process.
    assert await _own(ACP_BACKEND_CLAUDE, "/sock", monkeypatch) == ["stdio"]
    assert await _own(ACP_BACKEND_KAS, "/sock", monkeypatch) == ["http", "http"]


def test_the_pool_says_a_shared_backend_is_up_only_when_one_would_be_handed_out():
    from mcp_gatewayd_coverage_helpers import _pool_key

    from kiro_crew.mcp_gateway.pool import BackendPool

    pool = BackendPool(max_backends=8)
    key = _pool_key("memory")
    assert not pool.shared_backend_up(key)
    backend = SimpleNamespace(is_alive=True, quarantined=False, unshareable_reason="")
    pool._backends[key.stable_hash()] = backend
    assert pool.shared_backend_up(key)
    for change in ({"is_alive": False}, {"quarantined": True}, {"unshareable_reason": "roots"}):
        pool._backends[key.stable_hash()] = SimpleNamespace(**{**vars(backend), **change})
        assert not pool.shared_backend_up(key), change
    assert not pool.shared_backend_up(_pool_key("other"))


@pytest.mark.asyncio
async def test_a_server_to_client_request_reaches_the_chat_and_its_reply_reaches_the_server(
    monkeypatch,
):
    """Sampling or elicitation: the request goes out on the chat's event stream, and the
    chat's reply (a POST with no ``method``) goes back on the same connection."""

    async def asking_daemon(reader, writer, identity) -> None:
        json.loads(await reader.readline())
        writer.write(b'{"type":"registered"}\n')
        json.loads(await reader.readline())
        writer.write(b'{"type":"ready"}\n')
        await writer.drain()
        while line := await reader.readline():
            msg = json.loads(line)
            if msg.get("method") != "tools/call":
                if "id" in msg and "method" in msg:
                    writer.write(
                        json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}}).encode()
                        + b"\n"
                    )
                    await writer.drain()
                continue
            ask = {"jsonrpc": "2.0", "id": "srv-1", "method": "elicitation/create", "params": {}}
            writer.write(json.dumps(ask).encode() + b"\n")
            await writer.drain()
            reply = json.loads(await reader.readline())
            answer = {"jsonrpc": "2.0", "id": msg["id"], "result": {"reply": reply}}
            writer.write(json.dumps(answer).encode() + b"\n")
            await writer.drain()

    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(
        http_front, "_SSE_KEEPALIVE_SECS", 0.2
    )  # flake-ok: time-scaled stand-in so the event stream ends at teardown
    port = await start_front(asking_daemon, backend_up=lambda register: True)
    try:
        http_front.apply_grant(_frame(TOKEN_A, "dashboard:a", {"memory": []}, "stub-a"), ME, ME)
        url = f"http://127.0.0.1:{port}/mcp/memory"
        auth = {"Authorization": f"Bearer {TOKEN_A}"}
        async with aiohttp.ClientSession() as http:
            async with http.post(url, json=_init(), headers=auth) as resp:
                sid = resp.headers["Mcp-Session-Id"]
            headers = {**auth, "Mcp-Session-Id": sid}
            async with http.get(
                url, headers=headers, timeout=_WAIT
            ) as events:  # flake-ok: bounds the event stream read
                call = asyncio.ensure_future(http.post(url, json=_call(2), headers=headers))
                line = await finished(events.content.readline(), "a line")
                while not line.startswith(b"data:"):
                    line = await finished(events.content.readline(), "a line")
                request = json.loads(line[5:])
                assert request["method"] == "elicitation/create"
                reply = {"jsonrpc": "2.0", "id": request["id"], "result": {"action": "accept"}}
                async with http.post(url, json=reply, headers=headers) as resp:
                    assert resp.status == 202
                resp = await finished(call, "the call's response")
                async with resp:
                    body = await resp.json()
        assert body["result"]["reply"] == dict(reply, id="srv-1")  # under its own id
    finally:
        await http_front.stop()


def test_a_user_servers_register_names_the_sessions_token_and_carries_no_env_value(tmp_path):
    """The per-session env: the register gatewayd builds names this session's stub token
    (whose agent binding picks the declared env) and the env file by path; no value of it
    is in the grant frame or the register."""
    secret = "synthetic-env-value-7f3a"
    env_file = tmp_path / "env.json"
    env_file.write_text(json.dumps({"API_TOKEN": secret}))
    env_file.chmod(0o600)
    argv = [
        "--server",
        "memory",
        "--agent",
        "kirocrew",
        "--target-command",
        "/bin/true",
        "--work-dir",
        str(tmp_path),
        "--env-file",
        str(env_file),
        "--poolable",
    ]
    frame = _frame(TOKEN_A, "dashboard:a", {"memory": argv}, "stub-a")
    register = http_front._register_for("memory", argv, ME, "stub-a")
    assert register["stub_session_token"] == "stub-a"
    assert register["server_name"] == "memory" and register["poolable"] is True
    assert register["ancestor_pids"] == [ME]
    assert secret not in json.dumps(frame) and secret not in json.dumps(register)
