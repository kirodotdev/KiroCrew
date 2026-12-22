"""A call in flight when gatewayd dies is answered once, by the next daemon, never run twice.

The engine's MCP client hangs on a response stream that just ends, unless an event id
came with it: then it asks for the rest with a GET naming that id (``Last-Event-ID``).
The gateway holds the listening socket, so that GET reaches the next daemon, which says
the call may or may not have executed. These play the client over HTTP against two fronts
on one held listener; :func:`_killed` ends the first as a ``kill -9`` does, answering
nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from typing import Any, AsyncIterator, Optional

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import needs_listener_handoff, release, start_front

from kiro_crew.mcp_gateway import http_front, http_per_chat, per_chat_copy, per_chat_record
from kiro_crew.testing.wait import finished

pytestmark = [pytest.mark.usefixtures("runtime_fabric_on"), needs_listener_handoff]

TOKEN = "c" * 64
UNKNOWN = "it may or may not have executed"
SERVER = "browser"
INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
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


class _Server:
    """The backend behind every connection: it notes each call it was handed."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.held = asyncio.Event()
        self.release = asyncio.Event()

    async def serve(self, reader: Any, writer: Any, identity: Any) -> None:
        await reader.readline()
        writer.write(b'{"type":"registered"}\n')
        await reader.readline()
        writer.write(b'{"type":"ready"}\n')
        with contextlib.suppress(ConnectionError):
            await writer.drain()
            while line := await reader.readline():
                msg = json.loads(line)
                if "id" not in msg or "method" not in msg:
                    continue
                if msg["method"] == "tools/call":
                    self.calls.append(msg["params"]["name"])
                    if msg["params"]["name"] == "hold":
                        self.held.set()
                        await self.release.wait()
                result = {"capabilities": {}} if msg["method"] == "initialize" else {"ok": True}
                writer.write(
                    json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}).encode()
                )
                writer.write(b"\n")
                await writer.drain()


def _client() -> aiohttp.ClientSession:
    # A connection a request: which pooled one a kill cut is not what these ask.
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(force_close=True))


class _Engine:
    """The engine's MCP client: one bearer, one session id, the requests it sends."""

    def __init__(self, http: aiohttp.ClientSession, port: int, server: str) -> None:
        self.http, self.server = http, server
        self.url = f"http://127.0.0.1:{port}/mcp/{server}"
        self.headers = {"Authorization": f"Bearer {TOKEN}", "MCP-Protocol-Version": "2025-06-18"}

    def post(self, method: str, req_id: Any, **params: Any) -> Any:
        body = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        return self.http.post(self.url, json=body, headers=self.headers)

    async def initialize(self) -> None:
        self.headers.pop("Mcp-Session-Id", None)
        async with self.post("initialize", 0, **INIT) as resp:
            assert resp.status == 200, resp.status
            await resp.read()
            self.headers["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]

    async def call(self, req_id: Any, name: str = "act") -> tuple[int, Optional[dict[str, Any]]]:
        async with self.post("tools/call", req_id, name=name) as resp:
            return resp.status, await resp.json() if resp.status == 200 else None

    async def resume(self, event_id: str, **headers: str) -> tuple[int, list[dict[str, Any]]]:
        """The GET the client sends for a response stream that ended after *event_id*."""
        sent = {**self.headers, "Last-Event-ID": event_id, **headers}
        async with self.http.get(self.url, headers=sent) as resp:
            body = await resp.text() if resp.status == 200 else ""
        data = [line[5:] for line in body.splitlines() if line.startswith("data:")]
        return resp.status, [json.loads(d) for d in data]


async def _event_id(resp: aiohttp.ClientResponse) -> str:
    """The id of the empty event that opens a held call's stream."""
    assert resp.headers["Content-Type"].startswith("text/event-stream")
    first = (await resp.content.readline()).decode()
    assert first.startswith("id: ")
    assert (await resp.content.readline()).strip() == b"data:"
    return first[4:].rstrip("\n")


def _frame(per_chat: bool, regrant: bool = False) -> dict[str, Any]:
    name = SERVER if per_chat else "kirocrew-core"
    frame: dict[str, Any] = {
        "type": "http_grant",
        "token": TOKEN,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": "stub-cut",
        "caller": {"session_key": "dashboard:chat-a", "session_type": "dashboard"},
        "servers": {name: []},
        "rule": "not_in_force",
    }
    if regrant:
        frame.update(regrant=True, per_chat_names=[name] if per_chat else [])
    return frame


def _grant(per_chat: bool, regrant: bool = False) -> None:
    prepared = {"launch": per_chat_copy.parse_launch(dict(_LAUNCH)), "secret": set()}
    frame = _frame(per_chat, regrant)
    answer = http_front.apply_grant(frame, os.getpid(), os.getpid(), prepared)
    assert answer.get("per_chat") == ([SERVER] if per_chat else []), answer


async def _killed() -> None:
    """End the running front as ``kill -9`` does: each connection cut, nothing answered."""
    runner = http_front._STATE["runner"]
    for site in list(runner.sites):
        await site.stop()
    for connection in list(runner.server.connections):
        connection.transport.abort()
    http_front._STATE["sweep"].cancel()
    for digest in list(http_front._GRANTS):
        http_front._drop(digest)  # the process's memory: its clients are gone already


@pytest_asyncio.fixture
async def server(monkeypatch) -> AsyncIterator[_Server]:
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    monkeypatch.setattr(
        http_front, "_per_chat_keys", lambda name, register, launch: (f"c-{name}", "r", launch)
    )
    monkeypatch.setattr(per_chat_record, "recorded_handshake", lambda key, method, params: None)
    monkeypatch.setattr(per_chat_record, "note_handshake", lambda *a, **k: None)
    monkeypatch.setattr(http_front, "_CALL_AS_JSON_SECS", 0.0)
    made = _Server()
    try:
        yield made
    finally:
        made.release.set()
        await http_front.stop()
        for copy in list(http_per_chat._COPIES.values()):
            copy.close()
        http_per_chat._COPIES.clear()
        http_per_chat._HOLDERS.clear()
        release()


@pytest.mark.asyncio
@pytest.mark.parametrize("per_chat", [False, True], ids=["shared", "per-chat"])
async def test_a_call_cut_by_a_kill_gets_one_answer_from_the_next_daemon(server, per_chat):
    port = await start_front(server.serve)
    _grant(per_chat)
    async with _client() as http:
        engine = _Engine(http, port, SERVER if per_chat else "kirocrew-core")
        await engine.initialize()
        async with engine.post("tools/call", 7, name="hold") as resp:
            event_id = await finished(_event_id(resp), "the stream's opening event")
            await finished(server.held.wait(), "the call reaching its server")
            await _killed()
            with contextlib.suppress(aiohttp.ClientError):
                await finished(resp.read(), "the cut stream's end")
        await start_front(server.serve)
        _grant(per_chat, regrant=True)
        # The next daemon never saw this session's initialize: the answer needs none.
        status, answers = await finished(engine.resume(event_id), "the cut call's answer")
    assert status == 200
    (answer,) = answers
    assert answer["id"] == 7 and answer["error"]["code"] == -32603
    assert UNKNOWN in answer["error"]["message"]
    assert server.calls == ["hold"]  # answered, never submitted again


@pytest.mark.asyncio
@pytest.mark.parametrize("req_id", [0, "a-1", "\u00e9\n"])
async def test_the_answer_names_the_calls_own_id(server, req_id):
    port = await start_front(server.serve)
    _grant(False)
    async with _client() as http:
        engine = _Engine(http, port, "kirocrew-core")
        event = http_front.call_event(req_id).decode()
        event_id = event.splitlines()[0][4:]
        status, answers = await finished(engine.resume(event_id), "the answer")
    assert (status, [a["id"] for a in answers]) == (200, [req_id])


@pytest.mark.asyncio
async def test_only_a_live_grant_of_that_server_is_answered(server):
    port = await start_front(server.serve)
    _grant(False)
    async with _client() as http:
        engine = _Engine(http, port, "kirocrew-core")
        assert (await engine.resume("call:7", Authorization="Bearer " + "0" * 64))[0] == 401
        assert (await _Engine(http, port, "git").resume("call:7"))[0] == 405
        # An id this front never sent resumes nothing: the plain GET's own answer.
        for foreign in ("7", "call:", "call:{}", "call:true"):
            assert (await engine.resume(foreign))[0] == 405


def test_an_id_too_long_for_a_header_opens_the_stream_without_one():
    assert http_front.call_event("x" * 2000) == b""


@pytest.mark.asyncio
async def test_the_next_call_to_a_private_copy_after_a_kill_is_never_submitted_twice(server):
    """The copy died with its daemon. The engine reads the 404 as "it is unknown whether
    the call took effect", opens the server again, and the model decides what to do."""
    port = await start_front(server.serve)
    _grant(True)
    async with _client() as http:
        engine = _Engine(http, port, SERVER)
        await engine.initialize()
        async with engine.post("tools/call", 1, name="before") as resp:
            assert "ok" in await resp.text()
        await _killed()
        await start_front(server.serve)
        _grant(True, regrant=True)
        assert await finished(engine.call(2, "after"), "the next call") == (404, None)
        assert server.calls == ["before"]
        await engine.initialize()
        async with engine.post("tools/call", 3, name="again") as resp:
            assert "ok" in await finished(resp.text(), "a call on the new copy")
    assert server.calls == ["before", "again"]


@pytest.mark.asyncio
async def test_two_errors_of_the_old_connection_leave_the_new_one_serving(server, monkeypatch):
    """The engine reconnects under the same grant while its old connection's cut call and
    old session id are still being answered: neither error ends the new session."""
    port = await start_front(server.serve)
    _grant(True)
    async with _client() as http:
        old, new = _Engine(http, port, SERVER), _Engine(http, port, SERVER)
        await old.initialize()
        await _killed()
        await start_front(server.serve)
        _grant(True, regrant=True)
        (grant,) = http_front._GRANTS.values()
        assert (await finished(old.call(1), "the first error"))[0] == 404
        await new.initialize()
        async with new.post("tools/call", 2, name="hold") as resp:
            await finished(server.held.wait(), "the new connection's call")
            status, answers = await finished(old.resume("call:1"), "the second error")
            assert status == 200 and UNKNOWN in answers[0]["error"]["message"]
            async with http.delete(old.url, headers=old.headers) as gone:
                assert gone.status == 200
            assert new.headers["Mcp-Session-Id"] in grant.sessions
            server.release.set()
            assert '"ok": true' in await finished(resp.text(), "the new connection's answer")
    assert server.calls == ["hold"]


@pytest.mark.asyncio
async def test_only_a_tool_call_is_streamed_early(server):
    """A session start's requests keep the longer wait: the start's one re-attempt reads
    the ``fetch failed`` a cut plain request leaves (``acp.mcp_reattempt``)."""
    port = await start_front(server.serve)
    _grant(False)
    async with _client() as http:
        engine = _Engine(http, port, "kirocrew-core")
        await engine.initialize()
        async with engine.post("tools/list", 1) as resp:
            assert resp.headers["Content-Type"].startswith("application/json")
