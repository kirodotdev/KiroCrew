"""One upstream MCP session per remote server, shared by every agent runtime.

A KAS engine runs one MCP pool per process, so every agent runtime opened a session
of its own on a remote server through its own header bridge, and a hosted server
that caps sessions per person refused the runtimes past its cap (429). For a url an
edition sign-in provider serves, each runtime's bridge now relays to the gateway
(``kas_share_bridge``), which keeps ONE upstream session for all of them
(``mcp_gateway.remote_share``). These tests run real bridges, one per runtime, over
HTTP to the share route, and the share over HTTP to a Streamable HTTP server on
loopback that counts the sessions it was asked to open.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import pytest
from aiohttp import web

from kiro_crew.kas_share_bridge import (
    REFUSAL_HEADER,
    SHARE_HEADER,
    SHARE_TOKEN_HEADER,
    ShareBridge,
)
from kiro_crew.mcp_gateway import remote_share
from kiro_crew.testing.wait import default_timeout

GOOD = "good-bearer"
RUNTIMES = 13
#: A tool result larger than one resource-holder event may be (1 MiB).
BIG = 3 * 1024 * 1024


@pytest.fixture(autouse=True)
def _no_proxy(_floor_monkeypatch):
    """Every server here is on loopback; a host proxy setting must not route to it."""
    names = ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")
    for name in names:
        _floor_monkeypatch.delenv(name, raising=False)


@dataclass
class Upstream:
    """A Streamable HTTP MCP server that opens a session per ``initialize``."""

    sessions: list[str] = field(default_factory=list)
    seen: list[dict] = field(default_factory=list)
    #: Session ids it has forgotten (answered 404, as after a restart).
    forgotten: set[str] = field(default_factory=set)
    #: Answers to server requests the clients sent back, by id.
    answers: dict = field(default_factory=dict)
    answered: "asyncio.Event | None" = None
    #: Sessions ended with DELETE.
    deleted: list[str] = field(default_factory=list)
    #: Answer ``notifications/initialized`` with this status (e.g. 429) when set.
    refuse_initialized: int = 0
    #: Answer ``initialize`` 429 (a per-person session cap), with this Retry-After.
    limit_initialize: bool = False
    limit_retry_after: str = ""
    #: The ``initialize`` messages it answered 429.
    limited: list[dict] = field(default_factory=list)
    #: A legacy ``sse`` server: every POST is answered 405.
    legacy: bool = False
    #: Grant a session on ``initialize`` but answer it with no result (a cut-off body).
    bad_initialize: bool = False
    #: A server without sessions: no ``Mcp-Session-Id``, every request served without one.
    sessionless: bool = False
    #: Answer every request on a session 404, a new one included (it keeps forgetting).
    forget_all: bool = False
    #: The bearer each DELETE carried.
    delete_auth: list[str] = field(default_factory=list)
    #: When set, a 401 is answered only once this event is set.
    hold_refusal: "asyncio.Event | None" = None
    #: When set, a new session's ``initialize`` waits until it is set again (cleared).
    hold_initialize: "asyncio.Event | None" = None
    #: ``ask_n`` prompts waiting for their answer, by the prompt's id.
    waiting: dict = field(default_factory=dict)
    #: Set to let a ``slow`` call finish.
    release_slow: "asyncio.Event | None" = None
    #: The bearers it accepts on POST.
    bearers: set[str] = field(default_factory=lambda: {GOOD})
    #: Accept only ``fresh`` once an ``initialize`` was answered.
    revoke_after_initialize: bool = False

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.method == "DELETE":
            self.delete_auth.append(request.headers.get("Authorization", ""))
            if request.headers.get("Authorization") != f"Bearer {GOOD}":
                return web.json_response({"error": "invalid_token"}, status=401)
            self.deleted.append(request.headers.get("Mcp-Session-Id", ""))
            return web.Response(status=204)
        if self.legacy:
            return web.Response(status=405)
        msg = json.loads(await request.read())
        sid = request.headers.get("Mcp-Session-Id", "")
        if self.limit_initialize and msg.get("method") == "initialize":
            self.limited.append(msg)
            return web.json_response(
                {"error": "mcp_limit_hit", "bound": "sessions_per_person"},
                status=429,
                headers={"Retry-After": self.limit_retry_after} if self.limit_retry_after else {},
            )
        if self.refuse_initialized and msg.get("method") == "notifications/initialized":
            return web.json_response({"error": "too_many_sessions"}, status=self.refuse_initialized)
        self.seen.append({"session": sid, "msg": msg, "auth": request.headers.get("Authorization")})
        if request.headers.get("Authorization") not in {f"Bearer {b}" for b in self.bearers}:
            if self.hold_refusal is not None:
                await asyncio.wait_for(self.hold_refusal.wait(), default_timeout())
            return web.json_response({"error": "invalid_token"}, status=401)
        if self.revoke_after_initialize and msg.get("method") == "initialize":
            self.bearers = {"fresh"}  # the bearer expires right after the handshake starts
        if self.sessionless and msg.get("method") == "initialize":
            self.sessions.append("")
            return web.json_response(
                {"jsonrpc": "2.0", "id": msg["id"], "result": {"protocolVersion": "2025-06-18"}}
            )
        if self.sessionless:
            sid = ""
        elif not sid:
            if msg.get("method") != "initialize":
                return web.json_response({"error": "session_required"}, status=400)
            sid = f"s{len(self.sessions) + 1}"
            self.sessions.append(sid)
            if self.hold_initialize is not None:
                await asyncio.wait_for(self.hold_initialize.wait(), default_timeout())
            if self.bad_initialize:
                return web.json_response({"jsonrpc": "2.0"}, headers={"Mcp-Session-Id": sid})
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "upstream", "version": "1"},
                    },
                },
                headers={"Mcp-Session-Id": sid},
            )
        if sid and self.forget_all and msg.get("method") != "notifications/initialized":
            return web.json_response({"error": "session_not_found"}, status=404)
        if not self.sessionless and (sid not in self.sessions or sid in self.forgotten):
            return web.json_response({"error": "session_not_found"}, status=404)
        if "method" not in msg:
            self.answers[msg.get("id")] = msg
            if self.answered is not None:
                self.answered.set()
            waiting = self.waiting.pop(msg.get("id"), None)
            if waiting is not None:
                waiting.set()
            return web.Response(status=202)
        if "id" not in msg:
            return web.Response(status=202)
        if msg["method"] == "tools/list":
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "result": {"tools": [{"name": "fs_ls", "inputSchema": {"type": "object"}}]},
                }
            )
        if msg["method"] == "tools/call" and msg["params"]["name"] == "ask":
            # An elicitation on the call's own stream, then the call's answer.
            self.answered = asyncio.Event()
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            ask = {
                "jsonrpc": "2.0",
                "id": "srv-1",
                "method": "elicitation/create",
                "params": {"message": "Replace it?"},
            }
            await stream.write(b"event: message\ndata: " + json.dumps(ask).encode() + b"\n\n")
            await asyncio.wait_for(self.answered.wait(), default_timeout())
            done = {
                "jsonrpc": "2.0",
                "id": msg["id"],
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps(self.answers["srv-1"]["result"])}
                    ]
                },
            }
            await stream.write(b"event: message\ndata: " + json.dumps(done).encode() + b"\n\n")
            await stream.write_eof()
            return stream
        if msg["method"] == "tools/call" and msg["params"]["name"] == "ask_then_end":
            # An elicitation, then the call ends (timed out) before it is answered.
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            ask = {
                "jsonrpc": "2.0",
                "id": "srv-2",
                "method": "elicitation/create",
                "params": {"message": "Replace it?"},
            }
            await stream.write(b"data: " + json.dumps(ask).encode() + b"\n\n")
            done = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -1, "message": "late"}}
            await stream.write(b"data: " + json.dumps(done).encode() + b"\n\n")
            await stream.write_eof()
            return stream
        if msg["method"] == "tools/call" and msg["params"]["name"] == "ask_n":
            # A prompt of its own per call, answered while the call's stream stays open.
            ask_id = f"srv-q{msg['params']['arguments']['n']}"
            self.waiting[ask_id] = asyncio.Event()
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            ask = {"jsonrpc": "2.0", "id": ask_id, "method": "elicitation/create"}
            await stream.write(b"data: " + json.dumps(ask).encode() + b"\n\n")
            await asyncio.wait_for(self.waiting[ask_id].wait(), default_timeout())
            done = {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": []}}
            await stream.write(b"data: " + json.dumps(done).encode() + b"\n\n")
            await stream.write_eof()
            return stream
        prompts = ("ask_then_cancel", "ask_twice")
        if msg["method"] == "tools/call" and msg["params"]["name"] in prompts:
            # Prompts on the call's stream: withdrawn by the server, or two at once.
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            twice = msg["params"]["name"] == "ask_twice"
            for ask_id in ("srv-a", "srv-b") if twice else ("srv-a",):
                ask = {"jsonrpc": "2.0", "id": ask_id, "method": "elicitation/create"}
                await stream.write(b"data: " + json.dumps(ask).encode() + b"\n\n")
            if twice:
                self.answered = asyncio.Event()
                await asyncio.wait_for(self.answered.wait(), default_timeout())
            else:
                cancel = {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": "srv-a", "reason": "timed out"},
                }
                await stream.write(b"data: " + json.dumps(cancel).encode() + b"\n\n")
            done = {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": []}}
            await stream.write(b"data: " + json.dumps(done).encode() + b"\n\n")
            await stream.write_eof()
            return stream
        if msg["method"] == "tools/call" and msg["params"]["name"] == "slow":
            # A long call that sends nothing the parser yields for a while.
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            await stream.write(b": upstream heartbeat\n\n")
            assert self.release_slow is not None
            await asyncio.wait_for(self.release_slow.wait(), default_timeout())
            done = {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": []}}
            await stream.write(b"data: " + json.dumps(done).encode() + b"\n\n")
            await stream.write_eof()
            return stream
        if msg["method"] == "tools/call" and msg["params"]["name"] == "read_big_json":
            text = "x" * BIG
            return web.json_response(
                {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": [{"text": text}]}}
            )
        if msg["method"] == "tools/call" and msg["params"]["name"] == "read_big":
            # A tool result past the holder's 1 MiB event cap, on a stream that opens
            # with a byte order mark and ends its lines with CRLF.
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            done = {
                "jsonrpc": "2.0",
                "id": msg["id"],
                "result": {"content": [{"type": "text", "text": "x" * BIG}]},
            }
            await stream.write(b"\xef\xbb\xbfdata: " + json.dumps(done).encode() + b"\r\n\r\n")
            await stream.write_eof()
            return stream
        if msg["method"] == "tools/call":
            # Answered on an event stream, with a progress notification first.
            stream = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await stream.prepare(request)
            token = msg["params"].get("_meta", {}).get("progressToken")
            if token is not None:
                note = {
                    "jsonrpc": "2.0",
                    "method": "notifications/progress",
                    "params": {"progressToken": token, "progress": 1},
                }
                await stream.write(b"data: " + json.dumps(note).encode() + b"\n\n")
            who = msg["params"]["arguments"]["who"]
            done = {
                "jsonrpc": "2.0",
                "id": msg["id"],
                "result": {"content": [{"type": "text", "text": f"hello {who}"}]},
            }
            await stream.write(b"data: " + json.dumps(done).encode() + b"\n\n")
            await stream.write_eof()
            return stream
        return web.json_response(
            {
                "jsonrpc": "2.0",
                "id": msg["id"],
                "error": {"code": -32601, "message": "no such method"},
            }
        )


class Tokens:
    """A token reader: ``stale`` first when asked to, ``GOOD`` after a refusal."""

    def __init__(self, first: str = GOOD) -> None:
        self.next = first
        self.mints = 0

    async def __call__(self):
        self.mints += 1
        return type("T", (), {"access_token": self.next, "revision": f"r{self.mints}"})()

    def refused(self, revision: str) -> None:
        self.next = GOOD


class Servers:
    """The upstream server and the share route, on one event loop thread."""

    def __init__(self, upstream: Upstream, tokens: Tokens, connections: int = 100) -> None:
        self.upstream = upstream
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self._runners: list[web.AppRunner] = []
        # A real server takes large calls; aiohttp's own default caps a body at 1 MiB.
        up = web.Application(client_max_size=128 * 1024 * 1024)
        up.router.add_route("*", "/mcp", upstream.handle)
        self.upstream_url = self._serve(up, "/mcp")

        async def client():
            import aiohttp

            return aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=connections))

        self.share = remote_share.SharedRemoteSession(self.upstream_url, "files", tokens, client)

        async def route(request):
            return await remote_share.serve(self.share, request)

        app = web.Application()
        app.router.add_post("/share", route)
        app.router.add_delete("/share", route)
        self.share_url = self._serve(app, "/share")

    def _serve(self, app: web.Application, path: str) -> str:
        async def start() -> str:
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            self._runners.append(runner)
            port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
            return f"http://127.0.0.1:{port}{path}"

        return asyncio.run_coroutine_threadsafe(start(), self.loop).result(default_timeout())

    def close(self) -> None:
        async def stop() -> None:
            await self.share.close()
            for runner in self._runners:
                await runner.cleanup()

        asyncio.run_coroutine_threadsafe(stop(), self.loop).result(default_timeout())
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(default_timeout())
        self.loop.close()


@pytest.fixture
def servers():
    made: list[Servers] = []

    def make(
        upstream: Upstream | None = None, tokens: Tokens | None = None, connections: int = 100
    ) -> Servers:
        made.append(Servers(upstream or Upstream(), tokens or Tokens(), connections))
        return made[-1]

    yield make
    for s in made:
        s.close()


def _runtime(url: str) -> tuple[ShareBridge, io.BytesIO, io.StringIO]:
    """One agent runtime's bridge to the share."""
    out, err = io.BytesIO(), io.StringIO()
    return ShareBridge(url, {}, server="files", out=out, err=err), out, err


def _msg(**fields) -> bytes:
    return json.dumps({"jsonrpc": "2.0", **fields}).encode()


def _lines(out: io.BytesIO) -> list[dict]:
    return [json.loads(line) for line in out.getvalue().splitlines()]


def _start(bridge: ShareBridge) -> None:
    bridge.send(
        _msg(
            id=1,
            method="initialize",
            params={
                "protocolVersion": "2025-06-18",
                "capabilities": {"elicitation": {}},
                "clientInfo": {"name": "kas", "version": "1"},
            },
        )
    )
    bridge.send(_msg(method="notifications/initialized"))


def test_thirteen_runtimes_list_tools_over_one_upstream_session(servers):
    s = servers()
    runtimes = [_runtime(s.share_url) for _ in range(RUNTIMES)]

    def run(rt):
        bridge, out, _err = rt
        _start(bridge)
        bridge.send(_msg(id=2, method="tools/list"))
        return _lines(out)

    with ThreadPoolExecutor(RUNTIMES) as pool:
        answers = list(pool.map(run, runtimes, timeout=default_timeout()))
    for lines in answers:
        assert [m["id"] for m in lines] == [1, 2], lines
        assert lines[0]["result"]["serverInfo"]["name"] == "upstream"
        assert [t["name"] for t in lines[1]["result"]["tools"]] == ["fs_ls"]
    up = s.upstream
    assert up.sessions == ["s1"], "one upstream session for every runtime"
    assert s.share.sessions_started == 1
    methods = [r["msg"].get("method") for r in up.seen]
    assert methods.count("initialize") == 1
    assert methods.count("notifications/initialized") == 1
    assert methods.count("tools/list") == RUNTIMES
    assert {r["session"] for r in up.seen if r["msg"].get("method") == "tools/list"} == {"s1"}


def test_the_same_request_id_from_two_runtimes_gets_each_its_own_answer(servers):
    s = servers()
    a, b = _runtime(s.share_url), _runtime(s.share_url)
    for bridge, _out, _err in (a, b):
        _start(bridge)

    def call(rt, who):
        bridge, out, _err = rt
        bridge.send(
            _msg(
                id=7,
                method="tools/call",
                params={"name": "greet", "arguments": {"who": who}, "_meta": {"progressToken": 5}},
            )
        )
        return _lines(out)

    with ThreadPoolExecutor(2) as pool:
        got_a, got_b = pool.map(call, (a, b), ("a", "b"), timeout=default_timeout())
    for got, who in ((got_a, "a"), (got_b, "b")):
        progress, answer = got[1], got[2]
        assert progress["params"]["progressToken"] == 5
        assert answer["id"] == 7
        assert answer["result"]["content"][0]["text"] == f"hello {who}"
    upstream_ids = [
        r["msg"]["id"] for r in s.upstream.seen if r["msg"].get("method") == "tools/call"
    ]
    assert len(set(upstream_ids)) == 2 and 7 not in upstream_ids


def test_a_forgotten_upstream_session_is_started_again_once(servers):
    s = servers()
    a, b = _runtime(s.share_url), _runtime(s.share_url)
    for bridge, _out, _err in (a, b):
        _start(bridge)
    s.upstream.forgotten.add("s1")
    with ThreadPoolExecutor(2) as pool:
        list(
            pool.map(
                lambda rt: rt[0].send(_msg(id=3, method="tools/list")),
                (a, b),
                timeout=default_timeout(),
            )
        )
    for _bridge, out, _err in (a, b):
        assert [t["name"] for t in _lines(out)[-1]["result"]["tools"]] == ["fs_ls"]
    assert s.upstream.sessions == ["s1", "s2"]
    assert s.share.sessions_started == 2


def test_a_refused_bearer_is_minted_once_more(servers):
    tokens = Tokens(first="stale")
    s = servers(tokens=tokens)
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    bridge.send(_msg(id=2, method="tools/list"))
    assert "result" in _lines(out)[-1]
    assert [r["auth"] for r in s.upstream.seen][:2] == ["Bearer stale", f"Bearer {GOOD}"]
    # Asked for the initialize, once more after the refusal, for the initialized notice
    # and for the tools/list: the reader (which keeps a token itself) is asked per send.
    assert tokens.mints == 4


def test_a_large_tool_result_on_a_bom_and_crlf_stream_arrives_whole(servers):
    s = servers()
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    bridge.send(_msg(id=2, method="tools/call", params={"name": "read_big", "arguments": {}}))
    answer = _lines(out)[-1]
    assert answer["id"] == 2, answer.keys()
    assert len(answer["result"]["content"][0]["text"]) == BIG


def test_a_server_request_reaches_the_runtime_that_made_the_call(servers):
    s = servers()
    a, b = _runtime(s.share_url), _runtime(s.share_url)
    for bridge, _out, _err in (a, b):
        _start(bridge)
    bridge, out, _err = a
    worker = threading.Thread(
        target=bridge.send,
        args=(_msg(id=9, method="tools/call", params={"name": "ask", "arguments": {}}),),
        daemon=True,
    )
    worker.start()
    from kiro_crew.testing.wait import wait_until

    wait_until(
        lambda: any(m.get("method") == "elicitation/create" for m in _lines(out)),
        describe=out.getvalue,
    )
    ask = next(m for m in _lines(out) if m.get("method") == "elicitation/create")
    assert str(ask["id"]).startswith("kc-ask-"), "delivered under the share's own id"
    bridge.send(_msg(id=ask["id"], result={"action": "accept"}))
    worker.join(default_timeout())
    assert not worker.is_alive()
    answer = _lines(out)[-1]
    assert answer["id"] == 9
    assert json.loads(answer["result"]["content"][0]["text"]) == {"action": "accept"}
    assert not any(m.get("method") == "elicitation/create" for m in _lines(b[1]))


def test_only_the_runtime_a_server_request_reached_may_answer_it_once(servers):
    s = servers()
    a, b = _runtime(s.share_url), _runtime(s.share_url)
    for bridge, _out, _err in (a, b):
        _start(bridge)
    bridge, out, _err = a
    worker = threading.Thread(
        target=bridge.send,
        args=(_msg(id=9, method="tools/call", params={"name": "ask", "arguments": {}}),),
        daemon=True,
    )
    worker.start()
    from kiro_crew.testing.wait import wait_until

    wait_until(
        lambda: any(m.get("method") == "elicitation/create" for m in _lines(out)),
        describe=out.getvalue,
    )
    asked = next(m for m in _lines(out) if m.get("method") == "elicitation/create")["id"]
    # The other runtime answers the id it was never sent: refused, nothing forwarded.
    b[0].send(_msg(id=asked, result={"action": "accept"}))
    assert "srv-1" not in s.upstream.answers
    assert "no request of this session has that id" in b[2].getvalue()
    bridge.send(_msg(id=asked, result={"action": "decline"}))
    worker.join(default_timeout())
    assert s.upstream.answers["srv-1"]["result"] == {"action": "decline"}
    # A second answer from the right runtime is refused too: each is answered once.
    seen = len(s.upstream.seen)
    bridge.send(_msg(id=asked, result={"action": "accept"}))
    assert len(s.upstream.seen) == seen


def test_a_server_request_whose_call_ended_can_no_longer_be_answered(servers):
    s = servers()
    bridge, out, err = _runtime(s.share_url)
    _start(bridge)
    bridge.send(_msg(id=3, method="tools/call", params={"name": "ask_then_end", "arguments": {}}))
    asked = next(m for m in _lines(out) if m.get("method") == "elicitation/create")["id"]
    caller = next(iter(s.share._callers.values()))
    from kiro_crew.testing.wait import wait_until

    # The runtime has the call's answer once the stream ends; the share withdraws the
    # call's requests in its own cleanup right after, so wait for that, never race it.
    wait_until(lambda: caller.asked == {}, describe=lambda: "withdrawn with the call")
    bridge.send(_msg(id=asked, result={"action": "accept"}))
    assert "srv-2" not in s.upstream.answers


def test_a_renewal_whose_handshake_fails_recovers_on_the_next_request(servers):
    s = servers()
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    s.upstream.forgotten.add("s1")
    s.upstream.refuse_initialized = 503
    bridge.send(_msg(id=2, method="tools/list"))
    assert "error" in _lines(out)[-1]
    assert s.upstream.deleted == ["s2"], "the half-made session was ended"
    s.upstream.refuse_initialized = 0
    bridge.send(_msg(id=3, method="tools/list"))
    assert [t["name"] for t in _lines(out)[-1]["result"]["tools"]] == ["fs_ls"]
    assert s.upstream.sessions == ["s1", "s2", "s3"]


def test_a_late_401_reports_the_token_it_answered_not_a_newer_one():
    class Revisions(Tokens):
        def __init__(self):
            super().__init__()
            self.refusals: list[str] = []

        def refused(self, revision):
            self.refusals.append(revision)

    tokens = Revisions()
    share = remote_share.SharedRemoteSession("https://files.example/mcp", "files", tokens, None)

    async def run():
        _, first = await share._bearer()
        await share._bearer()  # another request minted a newer token meanwhile
        await share._bearer(refused=first)

    asyncio.run(run())
    assert tokens.refusals == ["r1"]


def test_a_session_whose_handshake_was_refused_is_ended_not_left_holding_a_slot(servers):
    s = servers(Upstream(refuse_initialized=429))
    bridge, out, _err = _runtime(s.share_url)
    bridge.send(_msg(id=1, method="initialize", params={}))
    assert "answered HTTP 429" in _lines(out)[0]["error"]["message"]
    assert s.upstream.deleted == ["s1"], "the granted session was ended"
    s.upstream.refuse_initialized = 0
    # The 429 holds new requests for the backoff; past it the next runtime starts.
    s.share._clock = _Clock()
    s.share._clock.now = s.share._not_before + 1
    _runtime_b, out_b, _ = rt = _runtime(s.share_url)
    rt[0].send(_msg(id=1, method="initialize", params={}))
    assert "result" in _lines(out_b)[0]
    assert s.upstream.sessions == ["s1", "s2"] and s.upstream.deleted == ["s1"]


def test_a_refused_initialize_is_reported_never_answered_by_a_helper_of_the_runtime(servers):
    """A server refusing the share (here a legacy sse 405) is reported to the engine;
    the runtime does not fall back to a bridge of its own that runs the helper."""
    s = servers(Upstream(legacy=True))
    out, err = io.BytesIO(), io.StringIO()
    bridge = ShareBridge(s.share_url, {}, server="files", out=out, err=err)
    bridge.send(_msg(id=1, method="initialize", params={}))
    assert "HTTP 405" in _lines(out)[0]["error"]["message"]
    assert bridge._helper is None, "the share bridge has no helper to run"


def test_the_gateways_own_refusal_is_reported_as_kiro_crews():
    from kiro_crew import kas_share_bridge

    async def run():
        from aiohttp.test_utils import TestServer

        async def refuse(request):
            return remote_share._refuse(
                404, "this share bridge is not registered", "share_not_registered"
            )

        app = web.Application()
        app.router.add_post("/share", refuse)
        server = TestServer(app)
        await server.start_server()
        try:
            url = str(server.make_url("/share"))
            out, err = io.BytesIO(), io.StringIO()
            bridge = kas_share_bridge.ShareBridge(url, {}, server="files", out=out, err=err)
            await asyncio.to_thread(bridge.send, _msg(id=1, method="initialize", params={}))
            return _lines(out)
        finally:
            await server.close()

    lines = asyncio.run(run())
    assert "refused by Kiro Crew" in lines[0]["error"]["message"]


def test_a_runtime_whose_session_the_share_forgot_starts_again(servers):
    s = servers()
    bridge, out, err = _runtime(s.share_url)
    _start(bridge)
    s.share._callers.clear()  # the share forgot the caller (its table was full)
    bridge.send(_msg(id=4, method="tools/list"))
    assert [t["name"] for t in _lines(out)[-1]["result"]["tools"]] == ["fs_ls"]
    assert s.upstream.sessions == ["s1"], "the kept initialize answered the new caller"


def test_the_route_admits_only_an_internal_unix_socket_caller_with_its_share(monkeypatch):
    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})

    async def run():
        from aiohttp.test_utils import TestClient, TestServer

        app = web.Application()
        app.router.add_post("/x", remote_share.handle)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/x", data=b"{}")
            return resp.status, resp.headers.get(REFUSAL_HEADER)

    assert asyncio.run(run()) == (403, "1")


@pytest.mark.skipif(sys.platform == "win32", reason="the owner check reads unix peer credentials")
def test_the_route_refuses_a_caller_that_is_not_the_gateway_owner(monkeypatch):
    """One gateway = one person: a registered share and token are not enough from another uid."""
    import tempfile

    from kiro_crew.mcp_gateway import socketsec

    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})
    share_id, token = remote_share.register(
        "https://files.example/mcp",
        "files",
        "edition:test",
        tokens=lambda: None,
        client=lambda: None,
    )
    seen: list[str] = []

    async def fake_serve(share, request):
        seen.append(share_id)
        return web.Response(status=299)

    monkeypatch.setattr(remote_share, "serve", fake_serve)

    async def account(url, sign_in):
        return "account-a"

    monkeypatch.setattr(remote_share, "_provider_account", account)

    @web.middleware
    async def internal(request, handler):
        request["internal_auth"] = True
        return await handler(request)

    async def run(path):
        import aiohttp

        app = web.Application(middlewares=[internal])
        app.router.add_post("/x", remote_share.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.UnixSite(runner, path).start()
        try:
            async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=path)) as c:
                headers = {SHARE_HEADER: share_id, SHARE_TOKEN_HEADER: token}
                async with c.post("http://gw/x", data=b"{}", headers=headers) as resp:
                    return resp.status, (await resp.read())
        finally:
            await runner.cleanup()

    # AF_UNIX paths are short; keep the socket in its own short-lived directory.
    with tempfile.TemporaryDirectory(prefix="kcs") as d:
        path = os.path.join(d, "s")
        assert asyncio.run(run(path))[0] == 299, "this user's own process is admitted"
        monkeypatch.setattr(
            socketsec, "check_peer_is_self", lambda _t: socketsec.PeerCredResult.MISMATCH
        )
        status, body = asyncio.run(run(path))
        assert status == 403 and b"not the gateway owner" in body
        monkeypatch.setattr(
            socketsec, "check_peer_is_self", lambda _t: socketsec.PeerCredResult.UNVERIFIABLE
        )
        assert asyncio.run(run(path))[0] == 403, "an unreadable peer is refused too"
    assert seen == [share_id]


def test_one_share_per_endpoint_and_sign_in(monkeypatch):
    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})

    async def client():
        raise AssertionError("not dialled")

    first = remote_share.register(
        "https://Files.example/mcp", "f", "edition:x", tokens=Tokens(), client=client
    )
    again = remote_share.register(
        "https://files.example/mcp", "f", "edition:x", tokens=Tokens(), client=client
    )
    other = remote_share.register(
        "https://files.example/mcp", "f", "edition:y", tokens=Tokens(), client=client
    )
    assert first == again and other != first
    assert remote_share.admit(*first) is not None
    assert remote_share.admit(first[0], "wrong") is None


# -- the projection: which entries a runtime reaches through the share -------------

HELPER = ["/bin/tok", "--files"]


@pytest.fixture
def home(tmp_path, monkeypatch):
    data_home = tmp_path / "crew-home"
    data_home.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(data_home))
    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})
    return data_home


def _project(entry: dict, session_key: str) -> None:
    """Project *entry* for one runtime's session (it writes the launch snapshot)."""
    from kas_agents_helpers import _spec

    from kiro_crew.acp.kas_agents import to_client_custom_agent

    to_client_custom_agent(
        "kirocrew", _spec(mcpServers={"files": entry}), "p", session_key=session_key
    )


def _docs(home) -> list[dict]:
    return [json.loads(p.read_text()) for p in (home / "kas-mcp-launch").rglob("*") if p.is_file()]


def _served_by_edition(monkeypatch, served: bool) -> None:
    from kiro_crew.acp import kas_app_identity

    monkeypatch.setattr(kas_app_identity, "gateway_bound_port", lambda: "8123")
    monkeypatch.setattr(remote_share, "sign_in_for", lambda url: "edition:files" if served else "")
    from kiro_crew.acp import kas_env_launch

    monkeypatch.setattr(kas_env_launch, "_gateway_reachable", lambda port: True)
    _ships(monkeypatch, {"url": "https://files.example/mcp", "headersHelper": HELPER})


def _ships(monkeypatch, entry: dict) -> None:
    """The edition ships *entry* as its own server ``files``."""
    from kiro_crew import agent

    monkeypatch.setattr(agent, "_extra_mcp_servers", lambda: {"files": entry})


def test_an_edition_signed_helper_entry_reaches_the_server_through_the_share(home, monkeypatch):
    _served_by_edition(monkeypatch, True)
    entry = {"url": "https://files.example/mcp", "headersHelper": HELPER}
    _project(entry, "dashboard_chat-share-1")
    _project(entry, "dashboard_chat-share-2")
    docs = _docs(home)
    assert {d.get("share") for d in docs} != {None}, docs
    assert len({(d["share"], d["share_token"]) for d in docs}) == 1, "one share for every runtime"
    doc = docs[0]
    assert doc["port"] == 8123 and doc["url"] == "https://files.example/mcp"
    assert "headers_helper" not in doc, "only the gateway holds the sign-in"
    assert remote_share.admit(doc["share"], doc["share_token"]) is not None


def test_an_entry_no_edition_serves_keeps_its_own_bridge(home, monkeypatch):
    _served_by_edition(monkeypatch, False)
    _project({"url": "https://other.example/mcp", "headersHelper": HELPER}, "dashboard_chat-own-1")
    docs = _docs(home)
    assert docs and all("share" not in d for d in docs)
    assert docs[0]["url"] == "https://other.example/mcp"


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX only: on Windows the bridge reaches the gateway over loopback TCP",
)
def test_a_gateway_without_its_unix_socket_keeps_each_runtime_on_its_own_bridge(home, monkeypatch):
    """A share bridge reaches the gateway only over its Unix socket on POSIX; a gateway
    serving TCP alone (its socket path was too long) shares nothing."""
    from kiro_crew.acp import kas_app_identity

    # Everything else qualifies; no dashboard socket exists in this data home.
    monkeypatch.setattr(kas_app_identity, "gateway_bound_port", lambda: "8123")
    monkeypatch.setattr(remote_share, "sign_in_for", lambda url: "edition:files")
    _ships(monkeypatch, {"url": "https://files.example/mcp", "headersHelper": HELPER})
    _project({"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-own-5")
    assert all("share" not in d for d in _docs(home))


def test_a_helper_the_edition_does_not_ship_keeps_its_own_bridge(home, monkeypatch):
    """A helper the user declared may sign in as another account or add a tenant
    header: the share's edition bearer must not stand in for it."""
    _served_by_edition(monkeypatch, True)
    _project(
        {"url": "https://files.example/mcp", "headersHelper": ["/bin/other-tok"]},
        "dashboard_chat-own-4",
    )
    docs = _docs(home)
    assert docs and all("share" not in d for d in docs)
    assert docs[0]["headers_helper"] == ["/bin/other-tok"]


def test_an_entry_only_a_proxy_reaches_keeps_its_own_bridge(home, monkeypatch):
    _served_by_edition(monkeypatch, True)
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    _project({"url": "https://files.example/mcp", "headersHelper": HELPER}, "dashboard_chat-own-3")
    assert all("share" not in d for d in _docs(home))


def test_an_entry_declared_as_legacy_sse_keeps_its_own_bridge(home, monkeypatch):
    """The share speaks Streamable HTTP only; a declared ``sse`` entry keeps the bridge
    that negotiates that transport."""
    _served_by_edition(monkeypatch, True)
    entry = {"url": "https://files.example/mcp", "type": "sse", "headersHelper": HELPER}
    _project(entry, "dashboard_chat-own-6")
    docs = _docs(home)
    assert docs and all("share" not in d for d in docs)


def test_an_entry_with_static_headers_keeps_its_own_bridge(home, monkeypatch):
    _served_by_edition(monkeypatch, True)
    _project(
        {"url": "https://files.example/mcp", "headers": {"X-Tenant": "t"}, "headersHelper": HELPER},
        "dashboard_chat-own-2",
    )
    assert all("share" not in d for d in _docs(home))


def test_the_runtime_bridge_relays_to_the_gateway_and_never_signs_in_itself(monkeypatch):
    from kiro_crew import kas_share_bridge
    from kiro_crew.config import loader_locations

    doc = {"share": "sh", "share_token": "tok", "port": 8123, "url": "https://files.example/mcp"}
    monkeypatch.setattr(loader_locations, "read_local_secret", lambda port: "s3cret")
    shared = kas_share_bridge.build_bridge(doc, server="files", out=io.BytesIO(), err=io.StringIO())
    assert isinstance(shared, ShareBridge)
    assert shared._url == "http://127.0.0.1:8123/api/remote-mcp-share"
    assert shared._headers["X-Crew-Share"] == "sh" and shared._helper is None
    # An enforced harness's credential mask hides the secret: the request is answered
    # with why, and nothing is sent or signed in from this runtime.
    monkeypatch.setattr(loader_locations, "read_local_secret", lambda port: "")
    out = io.BytesIO()
    masked = kas_share_bridge.build_bridge(doc, server="files", out=out, err=io.StringIO())
    assert isinstance(masked, kas_share_bridge.UnreachableShare) and masked._helper is None
    masked.send(_msg(id=1, method="initialize", params={}))
    assert "holds no sign-in of its own" in _lines(out)[0]["error"]["message"]


def test_a_runtime_with_no_readable_login_lists_tools_through_the_share(
    servers, tmp_path, monkeypatch
):
    """The runtime's own login is unreadable (a sandboxed cron runtime): it still lists
    the server's tools over the gateway's session, and runs no helper and calls no
    sign-in route of its own (any such attempt would leave a mark)."""
    import shlex

    mark = tmp_path / "helper-ran"
    helper = ["/bin/sh", "-c", f"touch {shlex.quote(str(mark))}; exit 1"]
    monkeypatch.setenv("HOME", str(tmp_path / "no-login-home"))  # no ~/.kiro-files here
    from kiro_crew import kas_share_bridge
    from kiro_crew.config import loader_locations

    # Even a snapshot that still named a helper builds a bridge that cannot run it.
    doc = {"share": "sh", "share_token": "tok", "port": 8123, "headers_helper": helper}
    monkeypatch.setattr(loader_locations, "read_local_secret", lambda port: "s3cret")
    built = kas_share_bridge.build_bridge(doc, server="files", out=io.BytesIO(), err=io.StringIO())
    assert built._helper is None
    s = servers()
    bridge, out, err = _runtime(s.share_url)
    _start(bridge)
    bridge.send(_msg(id=2, method="tools/list"))
    assert [t["name"] for t in _lines(out)[-1]["result"]["tools"]] == ["fs_ls"]
    assert not mark.exists(), "no helper ran in the runtime"
    assert all(r["auth"] == f"Bearer {GOOD}" for r in s.upstream.seen), "the gateway's bearer"


def test_a_message_that_arrives_in_pieces_is_read_whole():
    # One read() of a request body returns only what has arrived so far: an
    # initialize whose second half arrives later must still be one message.
    from unittest import mock

    from aiohttp import streams
    from aiohttp.test_utils import make_mocked_request

    seen: list = []

    class Share:
        held_bytes = 0

        async def initialize(self, params):
            seen.append(params)
            return {"serverInfo": {"name": "upstream"}}, "caller-1"

    async def run():
        body = _msg(id=1, method="initialize", params={"pad": "x" * 4096})
        loop = asyncio.get_running_loop()
        content = streams.StreamReader(mock.Mock(_reading_paused=False), 2**16, loop=loop)
        content.feed_data(body[:100])

        def rest():
            content.feed_data(body[100:])
            content.feed_eof()

        loop.call_soon(rest)
        request = make_mocked_request("POST", "/share", payload=content)
        resp = await remote_share.serve(Share(), request)
        return resp.status, json.loads(resp.body)

    status, answer = asyncio.run(run())
    assert status == 200, answer
    assert answer["result"]["serverInfo"]["name"] == "upstream"
    assert seen == [{"pad": "x" * 4096}]


def test_the_gateway_ends_every_shared_session_at_shutdown(servers, monkeypatch):
    from kiro_crew.dashboard import server

    s = servers()
    bridge, _out, _err = _runtime(s.share_url)
    _start(bridge)
    entry = remote_share._Share(b"", s.share.url, "edition:x", lambda account: s.share)
    entry.sessions["account-a"] = s.share
    monkeypatch.setattr(remote_share, "_SHARES", {"x": entry})
    monkeypatch.setattr(remote_share, "_KEYS", {})
    app = web.Application()
    server._register_mcp_routes(app)  # the one MCP table both entrypoints mount
    hook = next(h for h in app.on_cleanup if h.__name__ == "_close_remote_shares")
    asyncio.run_coroutine_threadsafe(hook(app), s.loop).result(default_timeout())
    assert s.upstream.deleted == ["s1"] and remote_share._SHARES == {}


def test_the_share_may_hold_more_than_one_connection_to_its_url(monkeypatch):
    from kiro_crew.mcp_gateway import resource_holder_http

    asked: list[int] = []

    async def vetted(url, *, limit=1):
        asked.append(limit)
        return lambda: None

    monkeypatch.setattr(resource_holder_http, "vetted_connector", vetted)

    async def run():
        import aiohttp

        monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: kw)
        return await remote_share._client_factory("https://files.example/mcp")()

    asyncio.run(run())
    # A tool's open event stream must leave room for its elicitation answer.
    assert asked and asked[0] > 1


def test_windows_admits_only_a_loopback_peer_of_the_gateway_owner(monkeypatch):
    from kiro_crew import member_memory_auth, platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(member_memory_auth, "_request_peer_pid", lambda request: 4242)
    monkeypatch.setattr(platform_compat, "current_user_sid", lambda: "S-1-5-21-me")
    owners = {4242: "S-1-5-21-other"}
    monkeypatch.setattr(platform_compat, "process_owner_sid", lambda pid: owners.get(pid))
    assert asyncio.run(remote_share._peer_is_owner(object())) is False
    owners[4242] = "S-1-5-21-me"
    assert asyncio.run(remote_share._peer_is_owner(object())) is True
    monkeypatch.setattr(member_memory_auth, "_request_peer_pid", lambda request: None)
    assert asyncio.run(remote_share._peer_is_owner(object())) is False


def test_a_share_is_looked_up_made_and_published_under_one_lock(monkeypatch):
    """Projections run on several threads: two that both missed the key would each make
    a share entry, and so two bridge credentials for one server. The lookup, the making
    and the publication are one critical section."""
    monkeypatch.setattr(remote_share, "_SHARES", {})
    monkeypatch.setattr(remote_share, "_KEYS", {})
    made = remote_share._Share
    held: list[bool] = []

    def watched(*args, **kwargs):
        held.append(remote_share._REGISTER_LOCK.locked())
        return made(*args, **kwargs)

    monkeypatch.setattr(remote_share, "_Share", watched)

    def register():
        return remote_share.register(
            "https://files.example/mcp",
            "files",
            "edition:files",
            tokens=Tokens(),
            client=lambda: None,
        )

    with ThreadPoolExecutor(8) as pool:
        got = list(pool.map(lambda _: register(), range(8)))
    assert held == [True], "made once, while the lock is held"
    assert len(set(got)) == 1 and len(remote_share._SHARES) == 1


def test_a_session_granted_with_a_cut_off_answer_is_ended(servers):
    s = servers(Upstream(bad_initialize=True))
    bridge, out, _err = _runtime(s.share_url)
    bridge.send(_msg(id=1, method="initialize", params={}))
    assert "error" in _lines(out)[0]
    assert s.upstream.deleted == ["s1"]


def test_an_answer_for_a_session_that_ended_is_never_sent_on_its_successor(servers):
    s = servers()
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    caller = next(iter(s.share._callers.values()))
    # Asked by a session now gone, on a call still open.
    caller.asked[remote_share._id_key("srv-9")] = ("srv-9", "s0", object())
    seen = len(s.upstream.seen)
    bridge.send(_msg(id="srv-9", result={"action": "accept"}))
    assert len(s.upstream.seen) == seen and "srv-9" not in s.upstream.answers


def test_a_quiet_tool_stream_keeps_the_runtimes_read_alive(servers, monkeypatch):
    """The upstream call stays open, sending only a heartbeat the parser consumes,
    until the runtime has read a keepalive; only then does the call finish."""
    monkeypatch.setattr(remote_share, "KEEPALIVE_SECS", 0.05)  # flake-ok: shortened test tick
    s = servers()

    async def call():
        import aiohttp

        s.upstream.release_slow = asyncio.Event()
        async with aiohttp.ClientSession() as c:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            async with c.post(s.share_url, json=init) as r:
                sid = r.headers["Mcp-Session-Id"]
            slow = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "slow", "arguments": {}},
            }
            raw = b""
            async with c.post(s.share_url, json=slow, headers={"Mcp-Session-Id": sid}) as r:
                async for chunk in r.content.iter_any():
                    raw += chunk
                    if b": keepalive" in raw:
                        s.upstream.release_slow.set()
            return raw.decode()

    raw = asyncio.run_coroutine_threadsafe(call(), s.loop).result(default_timeout())
    assert raw.index(": keepalive") < raw.index('"id":2'), "kept alive while the call ran"


def test_a_connect_failure_makes_the_next_send_vet_the_url_again():
    import aiohttp

    made: list[object] = []

    class Failing:
        closed = False

        async def post(self, *a, **kw):
            raise aiohttp.ClientConnectorError(None, OSError("refused"))

        async def close(self):
            self.closed = True

    async def factory():
        made.append(Failing())
        return made[-1]

    share = remote_share.SharedRemoteSession(
        "https://files.example/mcp", "files", Tokens(), factory
    )

    async def run():
        for _ in range(2):
            with pytest.raises(aiohttp.ClientConnectorError):
                await share._send({"jsonrpc": "2.0", "id": 1, "method": "x"}, "", GOOD)

    asyncio.run(run())
    assert len(made) == 2 and made[0].closed, "a fresh client, so a fresh vet, after the failure"


def test_a_bound_answer_is_not_sent_when_its_session_was_renewed_during_a_retry(servers):
    """A 401 on an elicitation answer re-mints; if another caller renewed the session
    meanwhile, the answer is refused rather than sent without (or on another) session."""
    s = servers()
    bridge, _out, _err = _runtime(s.share_url)
    _start(bridge)
    share = s.share
    real = share._bearer

    async def renewing(refused=None):
        if refused is not None:
            share._session_id = "s-renewed"  # another caller renewed while we minted
        return await real(refused)

    async def run():
        share._bearer = renewing
        s.upstream.seen.clear()
        bad = Tokens(first="stale")
        share._tokens = bad
        with pytest.raises(remote_share._Refused) as caught:
            await share.post({"jsonrpc": "2.0", "id": "srv-1", "result": {}}, session="s1")
        return caught.value.status

    status = asyncio.run_coroutine_threadsafe(run(), s.loop).result(default_timeout())
    assert status == 404
    assert [r["auth"] for r in s.upstream.seen] == ["Bearer stale"], "never resent"


def test_a_failed_connect_leaves_other_open_responses_to_finish(servers):
    s = servers()
    share = s.share

    async def run():
        client = await share._client_session()
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
        resp = await share._send(init, "", GOOD)
        await share._drop_client(client)  # another runtime's connect failed meanwhile
        still_open = not client.closed and share._client is None
        body = await resp.read()
        share.release(resp)
        from kiro_crew.testing.wait import async_wait_until

        await async_wait_until(lambda: client.closed, describe=lambda: "retired client open")
        return still_open, body, client.closed

    still_open, body, closed_after = asyncio.run_coroutine_threadsafe(run(), s.loop).result(
        default_timeout()
    )
    assert still_open and body and closed_after


def test_a_call_with_large_arguments_reaches_the_server(servers):
    s = servers()
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    big = "y" * (5 * 1024 * 1024)
    bridge.send(
        _msg(id=2, method="tools/call", params={"name": "write", "arguments": {"who": big}})
    )
    assert "result" in _lines(out)[-1], "a 5 MiB call is relayed, as the direct bridge does"


def test_a_server_without_sessions_is_used_through_the_share(servers):
    s = servers(Upstream(sessionless=True))
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    bridge.send(_msg(id=2, method="tools/list"))
    assert [t["name"] for t in _lines(out)[-1]["result"]["tools"]] == ["fs_ls"]
    assert all(r["session"] == "" for r in s.upstream.seen), "no session header is invented"


def test_a_client_with_a_send_still_waiting_is_retired_not_closed():
    closed: list[bool] = []

    class Client:
        async def close(self):
            closed.append(True)

    share = remote_share.SharedRemoteSession("https://files.example/mcp", "files", Tokens(), None)
    client = Client()
    share._client = client

    async def run():
        share._use(client)  # a POST another runtime sent, still waiting for its headers
        await share._drop_client(client)  # a second connection to the url failed
        before = list(closed)
        share._unuse(client)  # that POST's response is done
        from kiro_crew.testing.wait import async_wait_until

        await async_wait_until(lambda: closed, describe=lambda: "retired client open")
        return before

    assert asyncio.run(run()) == [] and closed == [True] and share._client is None


def test_unanswered_server_requests_per_caller_are_bounded():
    caller = remote_share._Caller()
    call = object()
    mapped = []
    for n in range(remote_share.MAX_ASKED + 10):
        msg = {"jsonrpc": "2.0", "id": f"srv-{n}", "method": "elicitation/create"}
        mapped.append(remote_share._mapped_back(msg, caller, {}, call, "s1"))
    assert len(caller.asked) == remote_share.MAX_ASKED
    kept = [own for own, _session, _call in caller.asked.values()]
    assert "srv-0" in kept, "a delivered prompt stays answerable"
    assert mapped[remote_share.MAX_ASKED :] == [None] * 10, "the excess is refused, undelivered"


def test_a_404_the_share_already_renewed_for_is_not_replayed_by_the_runtime(servers):
    s = servers()
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    s.upstream.forget_all = True
    bridge.send(
        _msg(id=2, method="tools/call", params={"name": "hello", "arguments": {"who": "x"}})
    )
    assert "error" in _lines(out)[-1]
    calls = [r for r in s.upstream.seen if r["msg"].get("method") == "tools/call"]
    assert len(calls) == 2, "sent, renewed and resent once by the share; never a third time"
    assert len(s.share._callers) == 1, "the runtime kept its downstream session"


def test_an_answer_whose_session_ended_does_not_restart_the_runtime(servers):
    s = servers()
    bridge, _out, err = _runtime(s.share_url)
    _start(bridge)
    caller = next(iter(s.share._callers.values()))
    caller.asked[remote_share._id_key("srv-7")] = ("srv-7", "s0", object())
    bridge.send(_msg(id="srv-7", result={"action": "accept"}))
    assert len(s.share._callers) == 1, "no new initialize: the answer is refused for good"
    assert "has ended" in err.getvalue()


def test_the_session_is_ended_with_a_fresh_bearer_when_the_last_one_expired(servers):
    tokens = Tokens()
    s = servers(tokens=tokens)
    bridge, _out, _err = _runtime(s.share_url)
    _start(bridge)
    tokens.next = "expired"  # the gateway idled past its bearer's expiry
    asyncio.run_coroutine_threadsafe(s.share.close(), s.loop).result(default_timeout())
    assert s.upstream.delete_auth == ["Bearer expired", f"Bearer {GOOD}"]
    assert s.upstream.deleted == ["s1"]


def test_two_sends_after_a_retirement_make_one_client():
    entered: list[int] = []
    made: list[object] = []

    async def run():
        from kiro_crew.testing.wait import async_wait_until

        gate = asyncio.Event()

        async def factory():
            entered.append(1)
            await gate.wait()
            made.append(object())
            return made[-1]

        share = remote_share.SharedRemoteSession(
            "https://files.example/mcp", "files", Tokens(), factory
        )
        lock = getattr(share, "_client_lock", None)
        both = asyncio.gather(share._client_session(), share._client_session())

        def second_is_waiting() -> bool:
            # Without the lock both enter the maker; with it the second waits on it.
            return len(entered) == 2 or bool(lock is not None and getattr(lock, "_waiters", None))

        await async_wait_until(second_is_waiting, describe=lambda: f"entered={entered}")
        gate.set()
        return await both

    first, second = asyncio.run(run())
    assert first is second and len(made) == 1


def test_an_expired_bearer_on_the_initialized_notice_is_renewed_not_the_session(servers):
    class Renewing(Tokens):
        def refused(self, revision):
            self.next = "fresh"

    s = servers(Upstream(revoke_after_initialize=True), tokens=Renewing())
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    assert "result" in _lines(out)[0]
    assert s.upstream.sessions == ["s1"] and s.upstream.deleted == []
    notices = [r for r in s.upstream.seen if r["msg"].get("method") == "notifications/initialized"]
    assert [r["auth"] for r in notices] == [f"Bearer {GOOD}", "Bearer fresh"]


def test_a_retired_client_does_not_skip_ending_the_session(servers):
    s = servers()
    bridge, _out, _err = _runtime(s.share_url)
    _start(bridge)

    async def retire_then_close() -> None:
        # Retired after a connect failure, on the loop its connections belong to; the url
        # has recovered.
        await s.share._drop_client(s.share._client)
        await s.share.close()

    asyncio.run_coroutine_threadsafe(retire_then_close(), s.loop).result(default_timeout())
    assert s.upstream.deleted == ["s1"]


def test_an_answer_reaches_the_request_it_answers_when_a_new_session_reuses_its_id():
    """A restarted server may number its requests from 1 again: two prompts with the
    server id ``srv-1`` from two sessions are delivered under two ids, and each answer
    goes to its own prompt's session with the server's id restored."""
    caller = remote_share._Caller()
    call = object()
    ask = {"jsonrpc": "2.0", "id": "srv-1", "method": "elicitation/create"}
    first = remote_share._mapped_back(ask, caller, {}, call, "s1")["id"]
    second = remote_share._mapped_back(ask, caller, {}, call, "s2")["id"]
    assert first != second
    assert caller.asked[remote_share._id_key(second)] == ("srv-1", "s2", call)
    assert caller.asked[remote_share._id_key(first)][:2] == ("srv-1", "s1")


def test_an_idle_spell_that_expired_bearer_and_session_recovers_in_one_call(servers):
    class Renewing(Tokens):
        def refused(self, revision):
            self.next = "fresh"

    s = servers(tokens=Renewing())
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    s.upstream.bearers = {"fresh"}  # the bearer expired ...
    s.upstream.forgotten.add("s1")  # ... and so did the session
    bridge.send(_msg(id=2, method="tools/list"))
    assert [t["name"] for t in _lines(out)[-1]["result"]["tools"]] == ["fs_ls"]
    assert s.upstream.sessions == ["s1", "s2"]


def test_a_prompt_the_server_withdraws_is_withdrawn_under_the_id_the_runtime_has(servers):
    s = servers()
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    call = {"name": "ask_then_cancel", "arguments": {}}
    bridge.send(_msg(id=2, method="tools/call", params=call))
    lines = _lines(out)
    asked = next(m for m in lines if m.get("method") == "elicitation/create")["id"]
    cancel = next(m for m in lines if m.get("method") == "notifications/cancelled")
    assert cancel["params"]["requestId"] == asked != "srv-a"


def test_a_server_request_past_the_cap_is_refused_upstream_not_delivered(servers, monkeypatch):
    monkeypatch.setattr(remote_share, "MAX_ASKED", 1)
    s = servers()
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    bridge.send(_msg(id=2, method="tools/call", params={"name": "ask_twice", "arguments": {}}))
    delivered = [m for m in _lines(out) if m.get("method") == "elicitation/create"]
    assert len(delivered) == 1, "the first prompt stays answerable; the second never arrives"
    refusal = s.upstream.answers["srv-b"]["error"]["message"]
    assert "1 unanswered requests" in refusal


def test_a_runtime_that_goes_away_releases_the_upstream_call(servers, monkeypatch):
    monkeypatch.setattr(remote_share, "KEEPALIVE_SECS", 0.05)  # flake-ok: shortened test tick
    s = servers()

    async def call():
        import aiohttp

        from kiro_crew.testing.wait import async_wait_until

        s.upstream.release_slow = asyncio.Event()
        async with aiohttp.ClientSession() as c:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            async with c.post(s.share_url, json=init) as r:
                sid = r.headers["Mcp-Session-Id"]
            slow = {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "slow", "arguments": {}},
            }
            r = await c.post(s.share_url, json=slow, headers={"Mcp-Session-Id": sid})
            async for chunk in r.content.iter_any():
                if b": keepalive" in chunk:
                    break
            r.close()  # the runtime went away while the tool still runs upstream
        await async_wait_until(
            lambda: not s.share._leases, describe=lambda: f"open: {s.share._leases}"
        )
        s.upstream.release_slow.set()

    asyncio.run_coroutine_threadsafe(call(), s.loop).result(default_timeout())


def test_calls_waiting_on_their_prompts_never_take_the_connection_their_answers_need(
    servers, monkeypatch
):
    """Two connections, one request slot: two calls that each wait on a prompt would
    hold both connections and their answers could never be sent. With a slot, the
    second call waits for the first, whose answer finds the free connection."""
    monkeypatch.setattr(remote_share, "_REQUEST_SLOTS", 1, raising=False)
    s = servers(connections=2)
    from kiro_crew.testing.wait import wait_until

    runtimes = [_runtime(s.share_url) for _ in range(2)]
    workers = []
    for n, (bridge, _out, _err) in enumerate(runtimes, 1):
        _start(bridge)
        call = _msg(id=10 + n, method="tools/call", params={"name": "ask_n", "arguments": {"n": n}})
        workers.append(threading.Thread(target=bridge.send, args=(call,), daemon=True))
    for worker in workers:
        worker.start()
    answered: set[int] = set()

    def answer_what_arrived() -> bool:
        for n, (bridge, out, _err) in enumerate(runtimes, 1):
            asks = [m for m in _lines(out) if m.get("method") == "elicitation/create"]
            if asks and n not in answered:
                answered.add(n)
                bridge.send(_msg(id=asks[0]["id"], result={"action": "accept"}))
        return len(answered) == 2

    wait_until(answer_what_arrived, describe=lambda: f"answered {sorted(answered)}")
    for worker in workers:
        worker.join(default_timeout())
    assert not any(w.is_alive() for w in workers)
    assert all("result" in _lines(out)[-1] for _b, out, _e in runtimes)


@pytest.mark.parametrize("tool", ["read_big", "read_big_json"])
def test_an_answer_over_the_relay_limit_is_reported_as_too_large(servers, monkeypatch, tool):
    monkeypatch.setattr(remote_share, "MAX_MESSAGE_BYTES", 1024 * 1024)
    s = servers()
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    bridge.send(_msg(id=2, method="tools/call", params={"name": tool, "arguments": {}}))
    answer = _lines(out)[-1]
    assert answer["id"] == 2 and "larger than" in answer["error"]["message"], answer


def test_a_call_cancelled_while_it_waits_for_a_slot_is_never_sent(servers, monkeypatch):
    from kiro_crew.testing.wait import wait_until

    monkeypatch.setattr(remote_share, "_REQUEST_SLOTS", 1, raising=False)
    s = servers()
    (a, a_out, _), (b, b_out, _) = _runtime(s.share_url), _runtime(s.share_url)
    _start(a)
    _start(b)
    holder = _msg(id=11, method="tools/call", params={"name": "ask_n", "arguments": {"n": 1}})
    first = threading.Thread(target=a.send, args=(holder,), daemon=True)
    first.start()
    wait_until(lambda: any(m.get("method") == "elicitation/create" for m in _lines(a_out)))
    late = _msg(id=21, method="tools/call", params={"name": "hello", "arguments": {"who": "b"}})
    second = threading.Thread(target=b.send, args=(late,), daemon=True)
    second.start()
    callers = list(s.share._callers.values())
    wait_until(lambda: any(c.unsent for c in callers), describe=lambda: "b not queued")
    b.send(_msg(method="notifications/cancelled", params={"requestId": 21}))
    ask = next(m for m in _lines(a_out) if m.get("method") == "elicitation/create")
    a.send(_msg(id=ask["id"], result={"action": "accept"}))
    first.join(default_timeout())
    second.join(default_timeout())
    sent = [r["msg"]["params"].get("name") for r in s.upstream.seen if "params" in r["msg"]]
    assert "hello" not in sent, "the cancelled call never reached the server"
    assert not any(r["msg"].get("method") == "notifications/cancelled" for r in s.upstream.seen)
    assert "cancelled before it was sent" in _lines(b_out)[-1]["error"]["message"]


def test_a_call_cancelled_while_its_session_is_renewed_is_not_resent(servers):
    from kiro_crew.testing.wait import wait_until

    s = servers()
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    s.upstream.forgotten.add("s1")
    s.upstream.hold_initialize = asyncio.Event()  # the renewal waits here
    call = _msg(id=5, method="tools/call", params={"name": "hello", "arguments": {"who": "x"}})
    worker = threading.Thread(target=bridge.send, args=(call,), daemon=True)
    worker.start()
    wait_until(lambda: len(s.upstream.sessions) == 2, describe=lambda: "renewal not started")
    bridge.send(_msg(method="notifications/cancelled", params={"requestId": 5}))
    s.loop.call_soon_threadsafe(s.upstream.hold_initialize.set)
    worker.join(default_timeout())
    calls = [r for r in s.upstream.seen if r["msg"].get("method") == "tools/call"]
    assert len(calls) == 1, "sent once (answered 404); never resent after the cancel"
    assert "cancelled before it was sent" in _lines(out)[-1]["error"]["message"]


def test_a_call_that_finds_no_slot_in_time_is_answered_busy_and_never_sent(servers, monkeypatch):
    from kiro_crew.testing.wait import wait_until

    monkeypatch.setattr(remote_share, "_REQUEST_SLOTS", 1, raising=False)
    monkeypatch.setattr(remote_share, "SLOT_WAIT_SECS", 0.2, raising=False)  # flake-ok: on purpose
    s = servers()
    (a, a_out, _), (b, b_out, _) = _runtime(s.share_url), _runtime(s.share_url)
    _start(a)
    _start(b)
    holder = _msg(id=11, method="tools/call", params={"name": "ask_n", "arguments": {"n": 1}})
    first = threading.Thread(target=a.send, args=(holder,), daemon=True)
    first.start()
    wait_until(lambda: any(m.get("method") == "elicitation/create" for m in _lines(a_out)))
    b.send(_msg(id=21, method="tools/call", params={"name": "hello", "arguments": {"who": "b"}}))
    assert "busy" in _lines(b_out)[-1]["error"]["message"]
    ask = next(m for m in _lines(a_out) if m.get("method") == "elicitation/create")
    a.send(_msg(id=ask["id"], result={"action": "accept"}))
    first.join(default_timeout())
    sent = [r["msg"]["params"].get("name") for r in s.upstream.seen if "params" in r["msg"]]
    assert "hello" not in sent


def test_a_call_cancelled_while_its_refused_attempt_was_on_the_wire_is_not_resent(servers):
    from kiro_crew.testing.wait import wait_until

    class Renewing(Tokens):
        def refused(self, revision):
            self.next = "fresh"

    s = servers(tokens=Renewing())
    bridge, out, _err = _runtime(s.share_url)
    _start(bridge)
    s.upstream.bearers = {"fresh"}  # the bearer expired: the next POST is answered 401
    s.upstream.hold_refusal = asyncio.Event()  # ... once the cancel is in
    call = _msg(id=5, method="tools/call", params={"name": "hello", "arguments": {"who": "x"}})
    worker = threading.Thread(target=bridge.send, args=(call,), daemon=True)
    worker.start()
    wait_until(
        lambda: any(r["msg"].get("method") == "tools/call" for r in s.upstream.seen),
        describe=lambda: "the call never reached the server",
    )
    # The cancel is sent too (it meets the same expired bearer), so on its own thread.
    cancel = _msg(method="notifications/cancelled", params={"requestId": 5})
    canceller = threading.Thread(target=bridge.send, args=(cancel,), daemon=True)
    canceller.start()
    caller = next(iter(s.share._callers.values()))
    wait_until(lambda: caller.cancelled, describe=lambda: "the cancel was not recorded")
    s.loop.call_soon_threadsafe(s.upstream.hold_refusal.set)
    worker.join(default_timeout())
    canceller.join(default_timeout())
    calls = [r for r in s.upstream.seen if r["msg"].get("method") == "tools/call"]
    assert len(calls) == 1, "the refused attempt only; no resend after the cancel"
    assert "cancelled before it was sent" in _lines(out)[-1]["error"]["message"]


def test_a_runtime_that_ends_its_session_has_no_queued_call_sent(servers, monkeypatch):
    from kiro_crew.testing.wait import wait_until

    monkeypatch.setattr(remote_share, "_REQUEST_SLOTS", 1, raising=False)
    s = servers()
    (a, a_out, _), (b, _, _) = _runtime(s.share_url), _runtime(s.share_url)
    _start(a)
    _start(b)
    holder = _msg(id=11, method="tools/call", params={"name": "ask_n", "arguments": {"n": 1}})
    first = threading.Thread(target=a.send, args=(holder,), daemon=True)
    first.start()
    wait_until(lambda: any(m.get("method") == "elicitation/create" for m in _lines(a_out)))
    late = _msg(id=21, method="tools/call", params={"name": "hello", "arguments": {"who": "b"}})
    second = threading.Thread(target=b.send, args=(late,), daemon=True)
    second.start()
    callers = list(s.share._callers.values())
    wait_until(lambda: any(c.unsent for c in callers), describe=lambda: "b not queued")
    b.close()  # the runtime ended: DELETE of its downstream session
    ask = next(m for m in _lines(a_out) if m.get("method") == "elicitation/create")
    a.send(_msg(id=ask["id"], result={"action": "accept"}))
    first.join(default_timeout())
    second.join(default_timeout())
    sent = [r["msg"]["params"].get("name") for r in s.upstream.seen if "params" in r["msg"]]
    assert "hello" not in sent, "a call of an ended session is never sent"


def test_a_caller_closed_while_the_client_is_remade_has_no_call_sent(servers):
    """After a connect failure retired the client, the next send waits while a new one
    is made and vetted; a caller closed during that wait has nothing sent."""
    from kiro_crew.testing.wait import async_wait_until

    s = servers()
    bridge, _out, _err = _runtime(s.share_url)
    _start(bridge)
    share = s.share
    made = share._client_factory
    entered: list[int] = []

    async def run():
        gate = asyncio.Event()

        async def gated():
            entered.append(1)
            await gate.wait()
            return await made()

        share._client_factory = gated
        share._client = None  # retired after a connect failure
        caller = next(iter(share._callers.values()))
        pending = remote_share._Pending(caller, "kc-share-x")
        frame = {
            "jsonrpc": "2.0",
            "id": "kc-share-x",
            "method": "tools/call",
            "params": {"name": "hello", "arguments": {"who": "x"}},
        }
        sending = asyncio.ensure_future(share.post(frame, pending=pending))
        await async_wait_until(lambda: entered, describe=lambda: "no client being made")
        caller.closed = True  # the runtime's DELETE arrived meanwhile
        gate.set()
        with pytest.raises(remote_share._Withdrawn):
            await sending

    asyncio.run_coroutine_threadsafe(run(), s.loop).result(default_timeout())
    assert not any(r["msg"].get("method") == "tools/call" for r in s.upstream.seen)


def test_the_runtime_bridge_names_its_session_behind_its_session_token(monkeypatch):
    """A gateway that refuses sessionless internal calls admits the share bridge: it
    names the runtime's session, behind that runtime's own session token."""
    from kiro_crew import kas_share_bridge, session_token_sig
    from kiro_crew.config import loader_locations

    doc = {
        "share": "sh",
        "share_token": "tok",
        "port": 8123,
        "url": "https://files.example/mcp",
    }
    monkeypatch.setattr(loader_locations, "read_local_secret", lambda port: "s3cret")
    monkeypatch.setattr(
        session_token_sig, "session_token_header", lambda token="": {"X-Session-Token": "t"}
    )
    monkeypatch.setattr(session_token_sig, "session_key_from_env_token", lambda: "chat-7")
    bridge = kas_share_bridge.build_bridge(doc, server="files", out=io.BytesIO(), err=io.StringIO())
    sent = bridge._signed_headers()
    assert sent["X-Session-Key"] == "chat-7"
    assert sent["X-Session-Token"] == "t"


def test_a_gateway_that_does_not_admit_the_runtime_is_reported_not_bypassed():
    """A 403 from the gateway's own auth (no share refusal marker) on initialize is
    reported to the engine; the runtime never signs in to the server itself."""

    async def run():
        from aiohttp.test_utils import TestServer

        async def deny(request):
            return web.json_response({"error": "session_required"}, status=403)

        app = web.Application()
        app.router.add_post("/share", deny)
        server = TestServer(app)
        await server.start_server()
        try:
            out, err = io.BytesIO(), io.StringIO()
            bridge = ShareBridge(
                str(server.make_url("/share")),
                {},
                server="files",
                out=out,
                err=err,
            )
            await asyncio.to_thread(bridge.send, _msg(id=1, method="initialize", params={}))
            return _lines(out), bridge._helper
        finally:
            await server.close()

    lines, helper = asyncio.run(run())
    assert "HTTP 403" in lines[0]["error"]["message"] and helper is None


def test_large_calls_waiting_for_a_slot_are_bounded_in_bytes(servers, monkeypatch):
    """While the one request slot is held, a large call that would push the bytes held
    by waiting calls past the budget is refused busy (503) without being read or sent;
    the one that fit is sent when the slot frees, and its bytes are given back."""
    from kiro_crew.testing.wait import wait_until

    monkeypatch.setattr(remote_share, "_REQUEST_SLOTS", 1, raising=False)
    monkeypatch.setattr(remote_share, "MAX_HELD_BYTES", 3 * 1024 * 1024, raising=False)
    s = servers()
    holder, holder_out, _ = _runtime(s.share_url)
    _start(holder)
    hold = _msg(id=11, method="tools/call", params={"name": "ask_n", "arguments": {"n": 1}})
    first = threading.Thread(target=holder.send, args=(hold,), daemon=True)
    first.start()
    wait_until(lambda: any(m.get("method") == "elicitation/create" for m in _lines(holder_out)))
    big = "y" * (2 * 1024 * 1024)

    async def burst():
        import aiohttp

        async with aiohttp.ClientSession() as c:
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
            async with c.post(s.share_url, json=init) as r:
                sid = r.headers["Mcp-Session-Id"]
            headers = {"Mcp-Session-Id": sid}

            def call(n):
                params = {"name": "hello", "arguments": {"who": big, "n": n}}
                return {"jsonrpc": "2.0", "id": 20 + n, "method": "tools/call", "params": params}

            from kiro_crew.testing.wait import async_wait_until

            waiting = asyncio.ensure_future(c.post(s.share_url, json=call(1), headers=headers))
            await async_wait_until(
                lambda: s.share.held_bytes > 0, describe=lambda: "the first call holds nothing"
            )
            async with c.post(s.share_url, json=call(2), headers=headers) as refused:
                status = refused.status, await refused.text()
            ask = next(m for m in _lines(holder_out) if m.get("method") == "elicitation/create")
            await asyncio.to_thread(holder.send, _msg(id=ask["id"], result={"action": "ok"}))
            async with await waiting as sent:
                body = await sent.text()
            return status, body

    (code, text), body = asyncio.run_coroutine_threadsafe(burst(), s.loop).result(default_timeout())
    first.join(default_timeout())
    assert code == 503 and "too many large calls" in text
    assert '"id":21' in body and "hello" in body
    assert s.share.held_bytes == 0, "the budget is given back once the call is sent"
    sent_n = [
        r["msg"]["params"].get("arguments", {}).get("n")
        for r in s.upstream.seen
        if isinstance(r["msg"].get("params"), dict)
    ]
    assert 1 in sent_n and 2 not in sent_n, "the refused call was never sent"


def test_ending_a_session_is_never_refused_for_want_of_body_budget(servers):
    """A bodyless DELETE declares no Content-Length; with the budget spent it must still
    end the caller, so that caller's queued calls stop."""
    s = servers()
    bridge, _out, _err = _runtime(s.share_url)
    _start(bridge)
    caller = next(iter(s.share._callers.values()))
    s.share.held_bytes = remote_share.MAX_HELD_BYTES  # every byte reserved
    bridge.close()  # the runtime ends: DELETE of its downstream session
    assert caller.closed and not s.share._callers


def test_an_unreachable_server_is_answered_with_a_json_rpc_error(servers):
    import socket

    s = servers()
    with socket.socket() as probe:  # a loopback port nothing listens on
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    async def client():
        import aiohttp

        return aiohttp.ClientSession()

    s.share = remote_share.SharedRemoteSession(
        f"http://127.0.0.1:{port}/mcp", "files", Tokens(), client
    )
    bridge, out, _err = _runtime(s.share_url)
    bridge.send(_msg(id=1, method="initialize", params={}))
    [answer] = _lines(out)
    assert answer["id"] == 1
    assert "could not be reached" in answer["error"]["message"]


def test_a_bridge_built_before_a_warm_pool_claim_sends_the_claiming_chats_key(monkeypatch):
    """A rekey re-points the token's mapping while the bridge keeps running: each POST and
    the DELETE read the session key when they are sent, never the one at build time."""
    from kiro_crew import kas_share_bridge, session_token_sig
    from kiro_crew.config import loader_locations

    key = {"now": "chat-before"}
    monkeypatch.setattr(loader_locations, "read_local_secret", lambda port: "s3cret")
    monkeypatch.setattr(
        session_token_sig, "session_token_header", lambda token="": {"X-Session-Token": "t"}
    )
    monkeypatch.setattr(session_token_sig, "session_key_from_env_token", lambda: key["now"])
    seen: list[tuple[str, str]] = []

    async def run():
        from aiohttp.test_utils import TestServer

        async def relay(request):
            seen.append((request.method, request.headers.get("X-Session-Key", "")))
            return web.json_response(
                {"jsonrpc": "2.0", "id": 1, "result": {}}, headers={"Mcp-Session-Id": "u1"}
            )

        app = web.Application()
        app.router.add_route("*", "/api/remote-mcp-share", relay)
        server = TestServer(app)
        await server.start_server()
        try:
            doc = {"share": "sh", "share_token": "tok", "port": server.port, "url": "https://x/mcp"}
            bridge = kas_share_bridge.build_bridge(
                doc, server="files", out=io.BytesIO(), err=io.StringIO()
            )
            bridge._opener = urllib.request.build_opener()  # loopback, not the gateway socket
            key["now"] = "chat-claimed"
            await asyncio.to_thread(bridge.send, _msg(id=1, method="initialize", params={}))
            key["now"] = "chat-claimed-again"
            await asyncio.to_thread(bridge.close)
        finally:
            await server.close()

    asyncio.run(run())
    assert seen == [("POST", "chat-claimed"), ("DELETE", "chat-claimed-again")]


class _Clock:
    """A monotonic clock a test moves by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_429_with_retry_after_holds_every_upstream_send_until_it_passes(servers):
    """A hosted server that caps sessions per person answers 429 with
    ``Retry-After: 60``. Runtimes started together each retry their ``initialize`` within
    seconds; none of those may reach the server before 60 s have passed."""
    s = servers(Upstream(limit_initialize=True, limit_retry_after="60"))
    clock = s.share._clock = _Clock()
    first, out, _ = _runtime(s.share_url)
    first.send(_msg(id=1, method="initialize", params={}))
    assert "answered HTTP 429" in _lines(out)[0]["error"]["message"]
    assert len(s.upstream.limited) == 1
    for waited in (1, 3, 30, 59.5):
        clock.now = 1000.0 + waited
        again, out_again, _ = _runtime(s.share_url)
        again.send(_msg(id=1, method="initialize", params={}))
        assert "answered HTTP 429" in _lines(out_again)[0]["error"]["message"]
        assert len(s.upstream.limited) == 1, f"a retry reached the server after {waited} s"
    # Past Retry-After and its jitter (at most a quarter more), the next try is sent.
    s.upstream.limit_initialize = False
    clock.now = 1000.0 + 60 * 1.25 + 1
    late, out_late, _ = _runtime(s.share_url)
    late.send(_msg(id=1, method="initialize", params={}))
    assert "result" in _lines(out_late)[0], _lines(out_late)
    assert len(s.upstream.limited) == 1 and s.upstream.sessions == ["s1"]


def test_a_local_429_tells_the_runtime_how_long_is_left():
    share = remote_share.SharedRemoteSession("https://x/mcp", "files", Tokens(), None)
    clock = share._clock = _Clock()
    share._limited("60")
    clock.now += 20
    with pytest.raises(remote_share._Refused) as refused:
        share._refuse_if_limited()
    left = int(refused.value.headers["Retry-After"])
    assert refused.value.status == 429 and refused.value.local
    assert 40 <= left <= 40 + 15, left


def test_429s_in_a_row_back_off_exponentially_and_a_success_starts_over(monkeypatch):
    """With no Retry-After (or a short one) the hold doubles per 429 in a row, up to the
    cap, never under the server's Retry-After."""
    monkeypatch.setattr(remote_share.random, "uniform", lambda a, b: 0.0)
    share = remote_share.SharedRemoteSession("https://x/mcp", "files", Tokens(), None)
    clock = share._clock = _Clock()
    holds = []
    for _ in range(10):
        share._limited("1")
        holds.append(share._not_before - clock.now)
        clock.now = share._not_before
    first = remote_share.LIMIT_BACKOFF_FIRST_SECS
    assert holds[:4] == [first, first * 2, first * 4, first * 8]
    assert max(holds) == remote_share.LIMIT_BACKOFF_MAX_SECS
    share._limited("120")
    assert share._not_before - clock.now == remote_share.LIMIT_BACKOFF_MAX_SECS
    share._limit_streak = 0  # what a 2xx answer does
    clock.now = share._not_before
    share._limited("60")
    assert share._not_before - clock.now == 60


def test_a_retry_after_that_is_not_seconds_falls_back_to_the_backoff(monkeypatch):
    monkeypatch.setattr(remote_share.random, "uniform", lambda a, b: 0.0)
    for value in ("Wed, 21 Oct 2015 07:28:00 GMT", "", "nan", "-5"):
        share = remote_share.SharedRemoteSession("https://x/mcp", "files", Tokens(), None)
        clock = share._clock = _Clock()
        share._limited(value)
        assert share._not_before - clock.now == remote_share.LIMIT_BACKOFF_FIRST_SECS, value


def test_a_closed_chat_ends_its_session_with_delete(servers):
    """A chat's runtime that closes ends its MCP session. Through the share the
    DELETE ends the runtime's own downstream session (the upstream one stays shared);
    a runtime on its own bridge DELETEs its upstream session itself."""
    from kiro_crew.kas_http_bridge import Bridge

    s = servers()
    shared, _out, _ = _runtime(s.share_url)
    _start(shared)
    assert len(s.share._callers) == 1
    shared.close()
    assert len(s.share._callers) == 0, "the share forgot the closed runtime"
    assert s.upstream.deleted == [], "the shared upstream session stays for other chats"

    out, err = io.BytesIO(), io.StringIO()
    own = Bridge(
        s.upstream_url, {"Authorization": f"Bearer {GOOD}"}, server="files", out=out, err=err
    )
    _start(own)
    own.close()
    assert s.upstream.deleted == ["s2"], s.upstream.deleted


def test_a_long_retry_after_is_never_shortened(monkeypatch):
    monkeypatch.setattr(remote_share.random, "uniform", lambda a, b: 0.0)
    share = remote_share.SharedRemoteSession("https://x/mcp", "files", Tokens(), None)
    clock = share._clock = _Clock()
    share._limited("3600")
    assert share._not_before - clock.now == 3600


def test_during_a_hold_notifications_still_reach_the_server_and_new_requests_do_not(servers):
    """The hold is for new requests only: a notification (a cancellation, a list change)
    or an answer to a server request is still sent, so the server can finish its calls."""
    s = servers()
    bridge, out, _ = _runtime(s.share_url)
    _start(bridge)
    s.share._clock = _Clock()
    s.share._limited("60")
    bridge.send(_msg(method="notifications/roots/list_changed"))
    seen = [m["msg"].get("method") for m in s.upstream.seen]
    assert "notifications/roots/list_changed" in seen, seen
    bridge.send(_msg(id=2, method="tools/list"))
    assert "answered HTTP 429" in _lines(out)[-1]["error"]["message"]
    assert [m["msg"].get("method") for m in s.upstream.seen].count("tools/list") == 0
