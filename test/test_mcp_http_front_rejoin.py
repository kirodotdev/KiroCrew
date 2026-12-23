"""A restarted daemon rebuilds a re-granted session in place instead of answering 404.

The engine keeps the ``Mcp-Session-Id`` the daemon before the restart gave it. A 404
makes KAS reset the server and tell the model the call may not have run, so under a
grant this daemon took as a re-grant an unknown id is rebuilt: a new session, a
handshake replaying an ``initialize`` this daemon took from the same engine process
(with the request's protocol version on a shared server, whole on a per-chat copy),
then the request on it. A first grant's
unknown id stays 404, as does one before the engine process sent this daemon any
``initialize``, and nothing is served without a live grant.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
from types import SimpleNamespace
from typing import Any, Optional

import aiohttp
import pytest
from mcp_http_front_helpers import release, start_front

from kiro_crew.mcp_gateway import http_front, http_per_chat, per_chat_copy, per_chat_record
from kiro_crew.testing.wait import finished

TOKEN = "e" * 64
OTHER = "f" * 64
THIRD = "9" * 64
SEEN = "5" * 64
OLD = "a1" * 16
VERSION = "2025-11-25"
ENGINE = {
    "protocolVersion": "2025-06-18",
    "capabilities": {"elicitation": {}, "roots": {"listChanged": True}},
    "clientInfo": {"name": "kas", "version": "1"},
}


_LAUNCH = {
    "wrap": {"mode": "standard", "strip_python_env": True},
    "background": False,
    "scoped": False,
    "wrapped": False,
    "rlimit": "session-host",
    "env": {"PATH": "/usr/bin"},
    "work_dir": "/work/chat",
    "scope_owner": "dashboard:chat-a",
}


class _Daemon:
    """The stub handler's answers, one record per virtual connection."""

    def __init__(self) -> None:
        self.conns: list[dict[str, Any]] = []
        #: When set, each connection waits for it before ``registered``.
        self.gate: Optional[asyncio.Event] = None
        self.refuse = False
        self.init_reply: Any = None
        #: When set, an ``initialize`` is answered only once it is set, while the
        #: connection goes on reading; what arrives meanwhile is noted in ``early``.
        self.init_hold: Optional[asyncio.Event] = None
        #: Set at each change of :attr:`conns`, for :meth:`until`.
        self.changed = asyncio.Event()

    async def until(self, predicate: Any) -> None:
        while not predicate():
            self.changed.clear()
            await self.changed.wait()

    def _mark(self, conn: dict[str, Any], **change: Any) -> None:
        conn.update(change)
        self.changed.set()

    async def serve(self, reader: Any, writer: Any, identity: Any) -> None:
        n = len(self.conns) + 1
        conn: dict[str, Any] = {
            "msgs": [],
            "closed": False,
            "token": identity.stub_session_token,
            "early": [],
        }
        held: list[asyncio.Task[None]] = []
        self.conns.append(conn)
        self.changed.set()
        try:
            await reader.readline()
            if self.gate is not None:
                await self.gate.wait()
            if self.refuse:
                writer.write(b'{"type":"refused","reason":"no"}\n')
                await writer.drain()
                return
            writer.write(b'{"type":"registered"}\n')
            await reader.readline()
            writer.write(b'{"type":"ready"}\n')
            await writer.drain()
            while line := await reader.readline():
                msg = json.loads(line)
                conn["msgs"].append(msg)
                if held and not held[0].done():
                    self._mark(conn, early=[*conn["early"], msg.get("method")])
                if msg.get("method") == "initialize" and self.init_hold is not None:
                    held.append(asyncio.ensure_future(self._answer_late(writer, msg)))
                    self.changed.set()
                    continue
                if msg.get("method") == "initialize" and self.init_reply is not None:
                    if self.init_reply == "hang up":
                        return
                    reply = dict(self.init_reply, id=msg["id"])
                elif "id" in msg and "method" in msg:
                    reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {"conn": n}}
                else:
                    continue
                if msg.get("method") == "tools/call":
                    # A server request tied to this call goes out before its answer.
                    ask = {"jsonrpc": "2.0", "id": "s1", "method": "elicitation/create"}
                    writer.write(json.dumps(ask).encode() + b"\n")
                writer.write(json.dumps(reply).encode() + b"\n")
                await writer.drain()
        finally:
            self._mark(conn, closed=True)
            writer.close()

    async def _answer_late(self, writer: Any, msg: dict[str, Any]) -> None:
        assert self.init_hold is not None
        await self.init_hold.wait()
        reply = dict(self.init_reply or {"jsonrpc": "2.0", "result": {}}, id=msg["id"])
        with contextlib.suppress(ConnectionError):
            # The front may have ended the session first (a cancel, a revoke).
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()

    def handshakes_waiting(self) -> int:
        return sum(1 for c in self.conns for m in c["msgs"] if m.get("method") == "initialize")


@pytest.fixture
def daemon(monkeypatch):
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    d = _Daemon()
    yield d
    release()
    http_front._GRANTS.clear()


def _frame(
    token: str = TOKEN,
    *,
    regrant: bool = True,
    pid: int = 0,
    servers: tuple = ("fetch",),
    start_id: Optional[str] = None,
) -> dict[str, Any]:
    frame = {
        "type": "http_grant",
        "token": token,
        "pid": pid or os.getpid(),
        "pid_start_id": start_id,
        "stub_session_token": f"stub-{token[:4]}",
        "caller": {"session_key": "dashboard:chat-a", "session_type": "dashboard"},
        "servers": {name: [] for name in servers},
        # No organization sandbox rule is in force for these sessions: the verdict
        # the gateway names (``http_rule``), which a re-grant carries.
        "rule": "not_in_force",
    }
    if regrant:
        frame["regrant"] = True
    return frame


def _headers(token: str = TOKEN, sid: str = OLD, version: Optional[str] = VERSION) -> dict:
    out = {"Authorization": f"Bearer {token}", "Mcp-Session-Id": sid}
    if version:
        out["MCP-Protocol-Version"] = version
    return out


async def _post(port: int, headers: dict, server: str = "fetch", msg_id: int = 7) -> tuple:
    call = {"jsonrpc": "2.0", "id": msg_id, "method": "tools/call", "params": {"name": "f"}}
    async with aiohttp.ClientSession() as http:
        url = f"http://127.0.0.1:{port}/mcp/{server}"
        async with http.post(url, json=call, headers=headers) as resp:
            body = await resp.json() if resp.status == 200 else None
            return resp.status, body, resp.headers.get("Mcp-Session-Id")


async def _front(daemon: _Daemon, *frames: dict[str, Any], seen: bool = True) -> int:
    """A front with *frames* granted; with *seen*, after the engine's own initialize."""
    port = await start_front(daemon.serve, backend_up=lambda register: True)
    if seen:
        await _engine_initialize(port)
    for frame in frames:
        http_front.apply_grant(frame, os.getpid(), os.getpid())
    return port


async def _engine_initialize(port: int, pid: int = 0, start_id: Optional[str] = None) -> None:
    """The engine process opening a new session on this daemon (a first grant)."""
    frame = _frame(SEEN, regrant=False, pid=pid, start_id=start_id)
    http_front.apply_grant(frame, os.getpid(), os.getpid())
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": ENGINE}
    async with aiohttp.ClientSession() as http:
        url = f"http://127.0.0.1:{port}/mcp/fetch"
        headers = {"Authorization": f"Bearer {SEEN}"}
        async with http.post(url, json=init, headers=headers) as resp:
            assert resp.status == 200


def _mine(daemon: _Daemon, token: str = TOKEN) -> list[dict[str, Any]]:
    return [c for c in daemon.conns if c["token"] == f"stub-{token[:4]}"]


@pytest.mark.asyncio
async def test_an_old_id_under_a_regrant_gets_the_calls_answer_on_a_rebuilt_session(daemon):
    port = await _front(daemon, _frame())
    try:
        status, body, sid = await _post(port, _headers())
        conn_n = {"conn": daemon.conns.index(_mine(daemon)[0]) + 1}
        assert (status, body["result"], sid) == (200, conn_n, OLD)
        (conn,) = _mine(daemon)
        init, initialized, call = conn["msgs"]
        assert init["method"] == "initialize"
        # The engine's own declaration, under the version this request names.
        assert init["params"] == dict(ENGINE, protocolVersion=VERSION)
        assert initialized == {"jsonrpc": "2.0", "method": "notifications/initialized"}
        assert call["method"] == "tools/call" and call["id"] == 7
        # The same id afterwards is the same session: no second connection.
        status, body, _ = await _post(port, _headers(), msg_id=8)
        assert (status, body["result"], len(_mine(daemon))) == (200, conn_n, 1)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_first_grants_unknown_id_stays_404_and_opens_nothing(daemon):
    port = await _front(daemon, _frame(regrant=False))
    try:
        assert (await _post(port, _headers()))[0] == 404
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        # Only the first grant's own session opened ahead, and it was handed nothing.
        assert grant.sessions == {} and all(c["msgs"] == [] for c in _mine(daemon))
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_request_naming_no_protocol_version_stays_404(daemon):
    port = await _front(daemon, _frame())
    try:
        assert (await _post(port, _headers(version=None)))[0] == 404
        assert _mine(daemon) == []
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_an_initialize_without_params_keeps_the_engines_last_declaration(daemon):
    port = await _front(daemon, _frame())
    try:
        bare = {"jsonrpc": "2.0", "id": 2, "method": "initialize"}
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/mcp/fetch"
            async with http.post(url, json=bare, headers={"Authorization": f"Bearer {SEEN}"}) as r:
                assert r.status == 200
        assert (await _post(port, _headers()))[0] == 200
        assert _mine(daemon)[0]["msgs"][0]["params"] == dict(ENGINE, protocolVersion=VERSION)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_crew_servers_old_id_is_rebuilt_before_any_engine_initialize(daemon):
    port = await _front(daemon, _frame(servers=("fetch", "kirocrew-cron")), seen=False)
    try:
        # A person's server in the same state still meets the 404.
        assert (await _post(port, _headers()))[0] == 404
        status, _, sid = await _post(port, _headers(), server="kirocrew-cron")
        assert (status, sid) == (200, OLD)
        (conn,) = _mine(daemon)
        assert conn["msgs"][0]["params"] == {"capabilities": {}, "protocolVersion": VERSION}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_before_the_engine_sent_this_daemon_an_initialize_an_old_id_stays_404(daemon):
    port = await _front(daemon, _frame(), seen=False)
    try:
        assert (await _post(port, _headers()))[0] == 404
        # Another engine process's initialize is not this one's declaration.
        await _engine_initialize(port, pid=os.getppid())
        assert (await _post(port, _headers()))[0] == 404
        assert _mine(daemon) == []
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_another_grants_token_never_reaches_this_session(daemon):
    port = await _front(daemon, _frame(), _frame(OTHER, regrant=False))
    try:
        assert (await _post(port, _headers()))[0] == 200
        # Ungranted token: 401; a first grant's token with the same id: 404.
        assert (await _post(port, _headers("0" * 64)))[0] == 401
        assert (await _post(port, _headers(OTHER)))[0] == 404
        # The same first grant sent again to this daemon stays a first grant.
        http_front.apply_grant(_frame(OTHER), os.getpid(), os.getpid())
        assert (await _post(port, _headers(OTHER)))[0] == 404
        # A second re-granted grant gets a session of its own, never the first's.
        http_front.apply_grant(_frame(THIRD), os.getpid(), os.getpid())
        assert (await _post(port, _headers(THIRD)))[0] == 200
        served = [c["token"] for c in daemon.conns if c["msgs"] and c["token"] != "stub-5555"]
        assert served == ["stub-eeee", "stub-9999"]
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_session_cap_evicts_the_oldest_rebuilt_session(daemon, monkeypatch):
    monkeypatch.setattr(http_front, "_MAX_SESSIONS_PER_GRANT", 1)
    port = await _front(daemon, _frame())
    try:
        for n in range(3):
            assert (await _post(port, _headers(sid=f"{n}" * 32)))[0] == 200
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        assert sorted(grant.sessions) == ["1" * 32, "2" * 32]
        first = _mine(daemon)[0]
        await finished(daemon.until(lambda: first["closed"]), "the evicted one ends")
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_failed_handshake_answers_404_and_keeps_nothing(daemon):
    port = await _front(daemon, _frame())
    daemon.init_reply = {"jsonrpc": "2.0", "error": {"code": -32603, "message": "no"}}
    try:
        assert (await _post(port, _headers()))[0] == 404
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        assert grant.sessions == {}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_daemon_that_hangs_up_in_the_handshake_answers_404(daemon):
    port = await _front(daemon, _frame())
    daemon.init_reply = "hang up"
    try:
        assert (await _post(port, _headers()))[0] == 404
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_refused_register_answers_404(daemon):
    port = await _front(daemon, _frame())
    daemon.refuse = True
    try:
        assert (await _post(port, _headers()))[0] == 404
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_two_requests_racing_on_one_old_id_share_one_open(daemon, entered):
    port = await _front(daemon, _frame())
    daemon.gate = asyncio.Event()
    try:
        first = asyncio.ensure_future(_post(port, _headers(), msg_id=1))
        await finished(daemon.until(lambda: len(_mine(daemon)) == 1), "the open waits")
        second = asyncio.ensure_future(_post(port, _headers(), msg_id=2))
        await finished(daemon.until(lambda: len(entered) >= 2 or len(_mine(daemon)) > 1), "in")
        daemon.gate.set()
        answers = [await finished(first, "first"), await finished(second, "second")]
        assert [a[0] for a in answers] == [200, 200]
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        assert list(grant.sessions) == [OLD]
        # One rebuild per id: the second request opened nothing of its own.
        (conn,) = _mine(daemon)
        assert [a[1]["result"]["conn"] for a in answers] == [daemon.conns.index(conn) + 1] * 2
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_get_rebuilds_and_streams_the_sessions_server_request(daemon):
    port = await _front(daemon, _frame())
    try:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/mcp/fetch"
            async with http.get(url, headers=_headers()) as stream:
                assert stream.status == 200
                assert (await _post(port, _headers()))[0] == 200
                event = await finished(_data_line(stream), "the server request on GET")
        assert event["method"] == "elicitation/create" and event["id"].endswith('-"s1"')
        assert len(_mine(daemon)) == 1
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_get_for_a_server_the_grant_does_not_serve_rebuilds_nothing(daemon):
    port = await _front(daemon, _frame())
    try:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/mcp/git"
            async with http.get(url, headers=_headers()) as resp:
                assert resp.status == 405
        assert _mine(daemon) == []
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_delete_of_an_old_id_rebuilds_nothing(daemon):
    port = await _front(daemon, _frame())
    try:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/mcp/fetch"
            async with http.delete(url, headers=_headers()) as resp:
                assert resp.status == 200
        assert _mine(daemon) == []
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_per_chat_server_is_rebuilt_on_the_chats_copy_under_the_old_id(monkeypatch):
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(
        http_front, "_per_chat_keys", lambda name, register, launch: (f"c-{name}", "r", launch)
    )
    monkeypatch.setattr(
        per_chat_record, "recorded_handshake", lambda key, method, params: {"capabilities": {}}
    )
    monkeypatch.setitem(http_front._STATE, "serve", None)
    monkeypatch.setitem(http_front._STATE, "port", 4321)
    launch = per_chat_copy.parse_launch(dict(_LAUNCH))
    frame = dict(_frame(), servers={"browser": []}, per_chat_names=["browser"])
    try:
        answer = http_front.apply_grant(
            frame, os.getpid(), os.getpid(), {"launch": launch, "secret": set()}
        )
        assert answer.get("per_chat") == ["browser"], answer
        (grant,) = http_front._GRANTS.values()
        request = SimpleNamespace(headers={"MCP-Protocol-Version": VERSION})
        assert await http_front._rejoin(request, grant, "browser", OLD) is None
        grant.init_params = ENGINE
        session = await http_front._rejoin(request, grant, "browser", OLD)
        assert isinstance(session, http_per_chat.PerChatSession)
        assert grant.sessions == {OLD: session} and session.copy.sessions == {OLD: session}
        # The chat's copy starts on the engine's own handshake, version included.
        assert session.copy.init_request["params"] == ENGINE
        assert session.copy.initialized_seen
    finally:
        http_front._GRANTS.clear()
        for copy in list(http_per_chat._COPIES.values()):
            copy.close()
        http_per_chat._COPIES.clear()
        http_per_chat._HOLDERS.clear()


async def _data_line(stream: Any) -> dict[str, Any]:
    while line := await stream.content.readline():
        if line.startswith(b"data: "):
            return json.loads(line[6:])
    raise AssertionError("the stream ended")


# -- a request naming an id whose rebuild is still in its handshake -------------
@pytest.fixture
def entered(daemon, monkeypatch):
    """The session ids each request took into :func:`http_front._rejoin`, in order."""
    calls: list[str] = []
    real = http_front._rejoin

    async def spy(request: Any, grant: Any, server: str, session_id: str) -> Any:
        calls.append(session_id)
        daemon.changed.set()
        return await real(request, grant, server, session_id)

    monkeypatch.setattr(http_front, "_rejoin", spy)
    return calls


def _early(daemon: _Daemon) -> list[str]:
    return [m for c in _mine(daemon) for m in c["early"]]


def _signal(daemon: _Daemon, task: asyncio.Future) -> asyncio.Future:
    task.add_done_callback(lambda _t: daemon.changed.set())
    return task


async def _get_status(port: int, sid: str = OLD) -> int:
    async with aiohttp.ClientSession() as http:
        url = f"http://127.0.0.1:{port}/mcp/fetch"
        async with http.get(url, headers=_headers(sid=sid)) as resp:
            if resp.status == 200:
                # Held open until the call's server request arrives, as an engine's is.
                await _data_line(resp)
            return resp.status


async def _handshake_out(daemon: _Daemon) -> None:
    await finished(
        daemon.until(
            lambda: any(m["method"] == "initialize" for c in _mine(daemon) for m in c["msgs"])
        ),
        "the rebuilt session's handshake is out",
    )


@pytest.mark.asyncio
async def test_a_second_post_on_the_id_waits_for_its_handshake(daemon, entered):
    port = await _front(daemon, _frame())
    daemon.init_hold = asyncio.Event()
    try:
        first = asyncio.ensure_future(_post(port, _headers(), msg_id=1))
        await _handshake_out(daemon)
        second = asyncio.ensure_future(_post(port, _headers(), msg_id=2))
        await finished(daemon.until(lambda: len(entered) >= 2 or _early(daemon)), "second in")
        assert _early(daemon) == []
        daemon.init_hold.set()
        answers = [await finished(first, "first"), await finished(second, "second")]
        assert [a[0] for a in answers] == [200, 200]
        assert _early(daemon) == [] and len(_mine(daemon)) == 1
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_get_during_a_posts_rebuild_waits_for_its_handshake(daemon, entered):
    port = await _front(daemon, _frame())
    daemon.init_hold = asyncio.Event()
    try:
        post = asyncio.ensure_future(_post(port, _headers()))
        await _handshake_out(daemon)
        get = _signal(daemon, asyncio.ensure_future(_get_status(port)))
        await finished(daemon.until(lambda: len(entered) >= 2 or get.done()), "the GET is in")
        assert not get.done()
        daemon.init_hold.set()
        assert (await finished(post, "post"))[0] == 200
        assert await finished(get, "get") == 200
        assert len(_mine(daemon)) == 1
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_post_during_a_gets_rebuild_waits_for_its_handshake(daemon, entered):
    port = await _front(daemon, _frame())
    daemon.init_hold = asyncio.Event()
    try:
        get = asyncio.ensure_future(_get_status(port))
        await _handshake_out(daemon)
        post = asyncio.ensure_future(_post(port, _headers()))
        await finished(daemon.until(lambda: len(entered) >= 2 or _early(daemon)), "POST in")
        assert _early(daemon) == []
        daemon.init_hold.set()
        assert await finished(get, "get") == 200
        assert (await finished(post, "post"))[0] == 200
        assert len(_mine(daemon)) == 1
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_failed_handshake_answers_every_request_that_named_the_id(daemon, entered):
    port = await _front(daemon, _frame())
    daemon.init_hold = asyncio.Event()
    daemon.init_reply = {"jsonrpc": "2.0", "error": {"code": -32603, "message": "no"}}
    try:
        first = asyncio.ensure_future(_post(port, _headers(), msg_id=1))
        await _handshake_out(daemon)
        second = asyncio.ensure_future(_post(port, _headers(), msg_id=2))
        get = _signal(daemon, asyncio.ensure_future(_get_status(port)))
        await finished(
            daemon.until(lambda: len(entered) >= 3 or _early(daemon) or get.done()), "all in"
        )
        daemon.init_hold.set()
        assert (await finished(first, "first"))[0] == 404
        assert (await finished(second, "second"))[0] == 404
        assert await finished(get, "get") == 405
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        assert grant.sessions == {} and _early(daemon) == []
        await finished(daemon.until(lambda: _mine(daemon)[0]["closed"]), "nothing left open")
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_grant_withdrawn_during_the_handshake_answers_every_waiter(daemon, entered):
    port = await _front(daemon, _frame())
    daemon.init_hold = asyncio.Event()
    try:
        first = asyncio.ensure_future(_post(port, _headers(), msg_id=1))
        await _handshake_out(daemon)
        second = asyncio.ensure_future(_post(port, _headers(), msg_id=2))
        get = _signal(daemon, asyncio.ensure_future(_get_status(port)))
        await finished(
            daemon.until(lambda: len(entered) >= 3 or _early(daemon) or get.done()), "all in"
        )
        http_front._drop(http_front.token_digest(TOKEN))
        # The grant is gone: answered as a request no grant admits.
        assert [(await finished(t, "answer"))[0] for t in (first, second)] == [401, 401]
        assert await finished(get, "get") == 401
        await finished(daemon.until(lambda: _mine(daemon)[0]["closed"]), "nothing left open")
    finally:
        daemon.init_hold.set()
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_first_request_cancelled_in_the_handshake_does_not_strand_the_next(daemon):
    await _front(daemon, _frame())
    daemon.init_hold = asyncio.Event()
    try:
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        request = SimpleNamespace(headers={"MCP-Protocol-Version": VERSION})
        first = asyncio.ensure_future(http_front._rejoin(request, grant, "fetch", OLD))
        await _handshake_out(daemon)
        second = asyncio.ensure_future(http_front._rejoin(request, grant, "fetch", OLD))
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
        daemon.init_hold.set()
        session = await finished(second, "the waiter")
        assert session is not None and not session.closed
        assert grant.sessions == {OLD: session} and len(_mine(daemon)) == 1
        assert [m.get("method") for m in _mine(daemon)[0]["msgs"]] == [
            "initialize",
            "notifications/initialized",
        ]
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_per_chat_request_waits_for_the_ids_handshake(daemon, entered, monkeypatch):
    released = threading.Event()

    def recorded(key: str, method: str, params: Any) -> dict[str, Any]:
        assert released.wait(60), "the test never released the record"
        return {"capabilities": {}}

    monkeypatch.setattr(per_chat_record, "recorded_handshake", recorded)
    monkeypatch.setattr(per_chat_record, "note_handshake", lambda *a, **k: None)
    monkeypatch.setattr(
        http_front, "_per_chat_keys", lambda name, register, launch: (f"c-{name}", "r", launch)
    )
    port = await start_front(daemon.serve, backend_up=lambda register: True)
    launch = per_chat_copy.parse_launch(dict(_LAUNCH))
    frame = dict(_frame(), servers={"browser": []}, per_chat_names=["browser"])
    http_front.apply_grant(frame, os.getpid(), os.getpid(), {"launch": launch, "secret": set()})
    grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
    grant.init_params = ENGINE
    try:
        first = asyncio.ensure_future(_post(port, _headers(), server="browser", msg_id=1))
        await finished(daemon.until(lambda: len(entered) >= 1), "first in")
        second = asyncio.ensure_future(_post(port, _headers(), server="browser", msg_id=2))
        await finished(daemon.until(lambda: len(entered) >= 2 or _mine(daemon)), "second in")
        # Nothing reached the chat's copy before the handshake was answered.
        assert _mine(daemon) == []
        released.set()
        assert [(await finished(t, "answer"))[0] for t in (first, second)] == [200, 200]
    finally:
        released.set()
        await http_front.stop()
        for copy in list(http_per_chat._COPIES.values()):
            copy.close()
        http_per_chat._COPIES.clear()
        http_per_chat._HOLDERS.clear()


@pytest.mark.asyncio
async def test_the_cap_evicting_an_id_in_its_handshake_answers_its_waiters(
    daemon, entered, monkeypatch
):
    monkeypatch.setattr(http_front, "_MAX_SESSIONS_PER_GRANT", 1)
    port = await _front(daemon, _frame())
    daemon.init_hold = asyncio.Event()
    try:
        first = asyncio.ensure_future(_post(port, _headers(), msg_id=1))
        await _handshake_out(daemon)
        waiter = asyncio.ensure_future(_post(port, _headers(), msg_id=2))
        await finished(daemon.until(lambda: len(entered) >= 2 or _early(daemon)), "waiter in")
        others = [asyncio.ensure_future(_post(port, _headers(sid=f"{n}" * 32))) for n in (1, 2)]
        await finished(daemon.until(lambda: _mine(daemon)[0]["closed"]), "the cap ends the first")
        daemon.init_hold.set()
        assert [(await finished(t, "answer"))[0] for t in (first, waiter)] == [404, 404]
        assert [(await finished(t, "other"))[0] for t in others] == [200, 200]
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        assert OLD not in grant.sessions
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_an_id_whose_rebuild_failed_is_rebuilt_by_a_later_request(daemon):
    port = await _front(daemon, _frame())
    daemon.init_reply = {"jsonrpc": "2.0", "error": {"code": -32603, "message": "no"}}
    try:
        assert (await _post(port, _headers()))[0] == 404
        daemon.init_reply = None
        assert (await _post(port, _headers()))[0] == 200
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_rebuilt_session_closed_before_its_waiter_resumes_answers_as_unknown(daemon):
    await _front(daemon, _frame())
    try:
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        done: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        done.set_result(SimpleNamespace(closed=True))
        grant.rebuilding[OLD] = done
        request = SimpleNamespace(headers={"MCP-Protocol-Version": VERSION})
        assert await http_front._rejoin(request, grant, "fetch", OLD) is None
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_per_chat_rebuild_never_takes_another_grants_entry_in_the_copy(monkeypatch):
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    # Both grants hold the one copy of the chat's server.
    monkeypatch.setattr(
        http_front, "_per_chat_keys", lambda name, register, launch: ("c-shared", "r", launch)
    )
    monkeypatch.setattr(
        per_chat_record, "recorded_handshake", lambda key, method, params: {"capabilities": {}}
    )
    monkeypatch.setitem(http_front._STATE, "serve", None)
    monkeypatch.setitem(http_front._STATE, "port", 4321)
    launch = per_chat_copy.parse_launch(dict(_LAUNCH))
    prepared = {"launch": launch, "secret": set()}
    request = SimpleNamespace(headers={"MCP-Protocol-Version": VERSION})
    try:
        grants = []
        for token in (TOKEN, OTHER):
            frame = dict(_frame(token), servers={"browser": []}, per_chat_names=["browser"])
            http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)
            grants.append(http_front._GRANTS[http_front.token_digest(token)])
            grants[-1].init_params = ENGINE
        a, b = grants
        mine = await http_front._rejoin(request, a, "browser", OLD)
        assert await http_front._rejoin(request, b, "browser", OLD) is None
        assert mine.copy.sessions == {OLD: mine} and b.sessions == {}
        # The copy's broadcasts and its server requests still reach A's session.
        await mine.copy.broadcast({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
        assert mine.events.qsize() == 1
        ask = {"jsonrpc": "2.0", "id": "s1", "method": "elicitation/create"}
        assert mine.copy._owner_for(ask) is mine
    finally:
        http_front._GRANTS.clear()
        for copy in list(http_per_chat._COPIES.values()):
            copy.close()
        http_per_chat._COPIES.clear()
        http_per_chat._HOLDERS.clear()


@pytest.mark.asyncio
async def test_a_revoke_during_a_rebuilds_open_keeps_nothing_and_answers_401(daemon):
    port = await _front(daemon, _frame())
    daemon.gate = asyncio.Event()
    try:
        call = asyncio.ensure_future(_post(port, _headers()))
        await finished(daemon.until(lambda: len(_mine(daemon)) == 1), "the open waits")
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        http_front._drop(http_front.token_digest(TOKEN))
        daemon.gate.set()
        assert (await finished(call, "the call"))[0] == 401
        assert grant.sessions == {}
        await finished(daemon.until(lambda: _mine(daemon)[0]["closed"]), "its connection ends")
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_revoke_during_an_initializes_open_keeps_nothing_and_answers_401(
    daemon, monkeypatch
):
    monkeypatch.setattr(http_front, "_open_ahead", lambda grant: None)
    port = await _front(daemon, _frame(regrant=False), seen=False)
    daemon.gate = asyncio.Event()
    try:
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": ENGINE}
        headers = {"Authorization": f"Bearer {TOKEN}"}

        async def initialize() -> int:
            async with aiohttp.ClientSession() as http:
                url = f"http://127.0.0.1:{port}/mcp/fetch"
                async with http.post(url, json=init, headers=headers) as resp:
                    return resp.status

        call = asyncio.ensure_future(initialize())
        await finished(daemon.until(lambda: len(_mine(daemon)) == 1), "the open waits")
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        http_front._drop(http_front.token_digest(TOKEN))
        daemon.gate.set()
        assert await finished(call, "the initialize") == 401
        assert grant.sessions == {}
        await finished(daemon.until(lambda: _mine(daemon)[0]["closed"]), "its connection ends")
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_an_initialize_from_a_process_with_another_start_id_does_not_count(daemon):
    port = await _front(daemon, _frame(start_id="start-b"), seen=False)
    try:
        # The same pid, started again: another process.
        await _engine_initialize(port, start_id="start-a")
        assert (await _post(port, _headers()))[0] == 404
        assert _mine(daemon) == []
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_session_that_closes_after_a_good_handshake_answers_404_and_keeps_nothing(
    daemon, monkeypatch
):
    released = threading.Event()
    asked = threading.Event()
    loop = asyncio.get_running_loop()

    def recorded(key: str, method: str, params: Any) -> dict[str, Any]:
        asked.set()
        loop.call_soon_threadsafe(daemon.changed.set)
        assert released.wait(60), "the test never released the record"
        return {"capabilities": {}}

    monkeypatch.setattr(per_chat_record, "recorded_handshake", recorded)
    monkeypatch.setattr(
        http_front, "_per_chat_keys", lambda name, register, launch: (f"c-{name}", "r", launch)
    )
    port = await start_front(daemon.serve, backend_up=lambda register: True)
    launch = per_chat_copy.parse_launch(dict(_LAUNCH))
    frame = dict(_frame(), servers={"browser": []}, per_chat_names=["browser"])
    http_front.apply_grant(frame, os.getpid(), os.getpid(), {"launch": launch, "secret": set()})
    grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
    grant.init_params = ENGINE
    try:
        call = asyncio.ensure_future(_post(port, _headers(), server="browser"))
        await finished(daemon.until(asked.is_set), "the handshake is out")
        (rebuilt,) = grant.opening
        rebuilt.close()
        released.set()
        assert (await finished(call, "the call"))[0] == 404
        assert grant.sessions == {} and grant.opening == set() and _mine(daemon) == []
    finally:
        released.set()
        await http_front.stop()
        for copy in list(http_per_chat._COPIES.values()):
            copy.close()
        http_per_chat._COPIES.clear()
        http_per_chat._HOLDERS.clear()


@pytest.mark.asyncio
async def test_a_per_chat_rebuild_on_a_revoked_grant_runs_no_handshake(monkeypatch):
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(
        http_front, "_per_chat_keys", lambda name, register, launch: ("c-rev", "r", launch)
    )
    # No recorded handshake: one would be answered by starting the chat's copy.
    monkeypatch.setattr(per_chat_record, "recorded_handshake", lambda key, method, params: None)
    started: list[str] = []

    async def ensure(self: Any, open_virtual: Any = None, admit: Any = None) -> Optional[str]:
        started.append(self.key)
        return "not started in this test"

    monkeypatch.setattr(http_per_chat.PerChatCopy, "_ensure", ensure)
    monkeypatch.setitem(http_front._STATE, "serve", None)
    monkeypatch.setitem(http_front._STATE, "port", 4321)
    monkeypatch.setitem(http_front._STATE, "backend_up", lambda register: True)
    monkeypatch.setattr(http_front, "_open_ahead", lambda grant: None)
    launch = per_chat_copy.parse_launch(dict(_LAUNCH))
    request = SimpleNamespace(headers={"MCP-Protocol-Version": VERSION})
    try:
        frame = dict(_frame(), servers={"browser": []}, per_chat_names=["browser"])
        http_front.apply_grant(frame, os.getpid(), os.getpid(), {"launch": launch, "secret": set()})
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        # Another live grant of the same engine process still holds its initialize.
        http_front.apply_grant(_frame(SEEN, regrant=False), os.getpid(), os.getpid())
        http_front._GRANTS[http_front.token_digest(SEEN)].init_params = ENGINE
        http_front._drop(http_front.token_digest(TOKEN))
        assert await http_front._rejoin(request, grant, "browser", OLD) is None
        assert started == []
        assert all(copy.init_request is None for copy in http_per_chat._COPIES.values())
        # No copy is left that no grant holds.
        assert set(http_per_chat._COPIES) <= set(http_per_chat._HOLDERS)
    finally:
        http_front._GRANTS.clear()
        for copy in list(http_per_chat._COPIES.values()):
            copy.close()
        http_per_chat._COPIES.clear()
        http_per_chat._HOLDERS.clear()


@pytest.mark.asyncio
async def test_a_per_chat_initialize_on_a_grant_revoked_while_its_body_was_read(monkeypatch):
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(
        http_front, "_per_chat_keys", lambda name, register, launch: ("c-rev", "r", launch)
    )
    monkeypatch.setitem(http_front._STATE, "serve", None)
    monkeypatch.setitem(http_front._STATE, "port", 4321)
    launch = per_chat_copy.parse_launch(dict(_LAUNCH))
    frame = dict(_frame(regrant=False), servers={"browser": []})
    monkeypatch.setitem(http_front._STATE, "retreated", lambda register: True)
    try:
        http_front.apply_grant(frame, os.getpid(), os.getpid(), {"launch": launch, "secret": set()})
        grant = http_front._GRANTS[http_front.token_digest(TOKEN)]
        assert "browser" in grant.per_chat
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": ENGINE}

        async def read() -> bytes:
            # The chat's session ends while its request's body is still arriving.
            http_front._drop(http_front.token_digest(TOKEN))
            return json.dumps(body).encode()

        request = SimpleNamespace(
            headers={"Host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
            match_info={"server": "browser"},
            content=SimpleNamespace(is_eof=lambda: True),
            read=read,
        )
        response = await http_front._handle_post(request)
        assert response.status == 401
        assert grant.sessions == {}
        # No copy is left that no grant holds.
        assert set(http_per_chat._COPIES) <= set(http_per_chat._HOLDERS)
    finally:
        http_front._GRANTS.clear()
        for copy in list(http_per_chat._COPIES.values()):
            copy.close()
        http_per_chat._COPIES.clear()
        http_per_chat._HOLDERS.clear()


#: The version a per-chat server answers the engine's handshake with: the engine's
#: requests then name it in ``MCP-Protocol-Version``, which differs from what it asks.
ANSWERED = "2024-11-05"


def test_the_rejoin_handshake_is_the_engines_own_only_for_a_per_chat_server(monkeypatch):
    monkeypatch.setattr(http_front, "_engine_init", lambda grant: ENGINE)
    grant = SimpleNamespace(
        rejoined=True, registers={"browser": {}, "fetch": {}}, per_chat={"browser": ()}
    )
    request = SimpleNamespace(headers={"MCP-Protocol-Version": ANSWERED})
    assert http_front._rejoin_init(request, grant, "browser") == ENGINE
    # A shared server keeps the version the engine's request names, as before.
    assert http_front._rejoin_init(request, grant, "fetch") == dict(
        ENGINE, protocolVersion=ANSWERED
    )
    # A carried handshake naming no version takes the request's.
    monkeypatch.setattr(http_front, "_engine_init", lambda grant: {"capabilities": {}})
    assert http_front._rejoin_init(request, grant, "browser") == {
        "capabilities": {},
        "protocolVersion": ANSWERED,
    }


async def _rejoined_copy(daemon: _Daemon, monkeypatch) -> tuple[Any, Any]:
    """A re-granted chat whose per-chat server answers its own version, on a front."""
    monkeypatch.setattr(
        http_front, "_per_chat_keys", lambda name, register, launch: (f"c-{name}", "r", launch)
    )
    daemon.init_reply = {
        "jsonrpc": "2.0",
        "result": {"protocolVersion": ANSWERED, "capabilities": {"tools": {}}},
    }
    await start_front(daemon.serve, backend_up=lambda register: True)
    launch = per_chat_copy.parse_launch(dict(_LAUNCH))
    prepared = {"launch": launch, "secret": set()}
    frame = dict(_frame(), servers={"browser": []}, per_chat_names=["browser"])
    http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)
    old = http_front._GRANTS[http_front.token_digest(TOKEN)]
    old.init_params = ENGINE
    request = SimpleNamespace(headers={"MCP-Protocol-Version": ANSWERED})
    return old, (request, prepared)


def _reload_grant(prepared: dict[str, Any]) -> Any:
    """The chat's session load: its new grant holds the copy before the old one ends."""
    frame = dict(_frame(OTHER, regrant=False), servers={"browser": []})
    http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)
    new = http_front._GRANTS[http_front.token_digest(OTHER)]
    assert "browser" in new.per_chat
    http_front._drop(http_front.token_digest(TOKEN), "the old session ended")
    return new


async def _fresh_initialize(grant: Any) -> dict[str, Any]:
    session = http_front._per_chat_session(grant, "browser")
    msg = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": ENGINE}
    return await finished(session.request(msg), "the fresh initialize")


async def _end_copies() -> None:
    await http_front.stop()
    http_front._GRANTS.clear()
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()
    http_per_chat._COPIES.clear()
    http_per_chat._HOLDERS.clear()


@pytest.mark.asyncio
async def test_a_reload_after_a_rejoin_is_answered_by_the_kept_copy(daemon, monkeypatch):
    old, (request, prepared) = await _rejoined_copy(daemon, monkeypatch)
    try:
        rejoined = await finished(http_front._rejoin(request, old, "browser", OLD), "the rejoin")
        assert rejoined is not None
        new = _reload_grant(prepared)
        reply = await _fresh_initialize(new)
        assert reply.get("result", {}).get("protocolVersion") == ANSWERED, reply
        # One start: the copy the rejoin started answered the reload from its record.
        assert daemon.handshakes_waiting() == 1
    finally:
        await _end_copies()


@pytest.mark.asyncio
async def test_a_fresh_initialize_during_a_slow_rejoin_start_is_answered(daemon, monkeypatch):
    old, (request, prepared) = await _rejoined_copy(daemon, monkeypatch)
    daemon.init_hold = asyncio.Event()
    try:
        rejoin = asyncio.ensure_future(http_front._rejoin(request, old, "browser", OLD))
        await finished(daemon.until(lambda: daemon.handshakes_waiting() == 1), "rejoin out")
        new = _reload_grant(prepared)
        fresh = asyncio.ensure_future(_fresh_initialize(new))
        daemon.init_hold.set()
        reply = await finished(fresh, "the fresh initialize")
        assert reply.get("result", {}).get("protocolVersion") == ANSWERED, reply
        await finished(rejoin, "the rejoin")
        assert daemon.handshakes_waiting() == 1
    finally:
        daemon.init_hold.set()
        await _end_copies()
