"""A loopback MCP Streamable HTTP server for the remote resource holder's tests.

``rfc-mcp-resource-subscriptions.md`` §4.11. Stateful like a hosted server:
``initialize`` issues an ``Mcp-Session-Id``, notifications go out on the
standalone GET stream only, an ended session answers 404, and every request
must carry the expected bearer. Knobs let a test end a session, throttle, refuse
the GET stream or redirect; :meth:`push` sends ``notifications/resources/updated``.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Optional

from aiohttp import web


@dataclass
class _Session:
    sid: str
    streams: list[asyncio.Queue[Optional[bytes]]] = field(default_factory=list)
    subscribed: set[str] = field(default_factory=set)


class FakeStreamableHttpServer:
    def __init__(self, *, bearer: str = "tok-1", subscribe_capable: bool = True) -> None:
        self.bearer = bearer
        self.subscribe_capable = subscribe_capable
        self.sessions: dict[str, _Session] = {}
        self.ended: set[str] = set()
        #: Every JSON-RPC method seen, in order (``"DELETE"`` for a session end).
        self.calls: list[str] = []
        #: Every Authorization header seen.
        self.auths: list[str] = []
        #: Every (method, uri) of a subscribe or unsubscribe.
        self.subscriptions: list[tuple[str, str]] = []
        #: Client answers to server-initiated requests.
        self.client_answers: list[dict[str, Any]] = []
        self.get_status = 200
        self.throttle: Optional[tuple[int, str]] = None
        self.redirect_to = ""
        self.redirect_hits = 0
        self.answer_as_stream = False
        #: Set a replica-affinity cookie at ``initialize``; a GET without it answers 404.
        self.affinity_cookie = ""
        #: URIs whose ``resources/subscribe`` / ``resources/unsubscribe`` is
        #: answered with a JSON-RPC error.
        self.refuse_uris: set[str] = set()
        self.refuse_unsubscribe: set[str] = set()
        #: Per URI, an event the ``resources/subscribe`` / ``resources/unsubscribe``
        #: answer waits for (recorded on arrival, answered once the test sets it).
        self.hold_subscribe: dict[str, asyncio.Event] = {}
        self.hold_unsubscribe: dict[str, asyncio.Event] = {}
        #: URIs whose ``resources/subscribe`` result is answered under another id.
        self.stale_answer_uris: set[str] = set()
        #: An event a session ``DELETE`` waits for before it is answered.
        self.hold_delete: Optional[asyncio.Event] = None
        #: A (status, Retry-After) a session ``DELETE`` is answered with.
        self.delete_throttle: Optional[tuple[int, str]] = None
        #: Send an update for the URI with the subscribe's own answer: ``True`` ahead
        #: of it in its own event, ``"batch-after"`` after it in one batch event.
        self.update_before_subscribe_answer: bool | str = False
        #: Loop time of every ``initialize``.
        self.initialize_times: list[float] = []
        self._runner: Optional[web.AppRunner] = None
        self.url = ""

    async def start(self) -> "FakeStreamableHttpServer":
        app = web.Application()
        app.router.add_route("POST", "/mcp", self._post)
        app.router.add_route("GET", "/mcp", self._get)
        app.router.add_route("DELETE", "/mcp", self._delete)
        app.router.add_route("*", "/elsewhere", self._elsewhere)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
        self.url = f"http://127.0.0.1:{port}/mcp"
        return self

    async def stop(self) -> None:
        for sid in list(self.sessions):
            self._close_streams(sid)
        if self._runner is not None:
            await self._runner.cleanup()

    # -- test controls -------------------------------------------------------

    @property
    def live_sessions(self) -> list[str]:
        return [sid for sid in self.sessions if sid not in self.ended]

    def end_session(self, sid: Optional[str] = None) -> None:
        """End *sid* (default: every live one) as an idle or lifetime end would."""
        for one in [sid] if sid else self.live_sessions:
            self.ended.add(one)
            self._close_streams(one)

    def push(self, uri: str) -> int:
        """Send an update for *uri* on every live session that subscribed it."""
        frame = {
            "jsonrpc": "2.0",
            "method": "notifications/resources/updated",
            "params": {"uri": uri},
        }
        return self.send(frame, only_subscribed=uri)

    def send(self, frame: dict[str, Any], *, only_subscribed: str = "") -> int:
        data = b"event: message\ndata: " + json.dumps(frame).encode() + b"\n\n"
        sent = 0
        for sid in self.live_sessions:
            session = self.sessions[sid]
            if only_subscribed and only_subscribed not in session.subscribed:
                continue
            for queue in session.streams:
                queue.put_nowait(data)
                sent += 1
        return sent

    def stream_count(self) -> int:
        return sum(len(self.sessions[s].streams) for s in self.live_sessions)

    # -- handlers ------------------------------------------------------------

    def _close_streams(self, sid: str) -> None:
        for queue in self.sessions[sid].streams:
            queue.put_nowait(None)
        self.sessions[sid].streams.clear()

    def _authorized(self, request: web.Request) -> bool:
        header = request.headers.get("Authorization", "")
        self.auths.append(header)
        accepted = self.bearer if isinstance(self.bearer, (set, frozenset)) else {self.bearer}
        return header in {f"Bearer {token}" for token in accepted}

    def _session(self, request: web.Request) -> Optional[_Session]:
        sid = request.headers.get("Mcp-Session-Id", "")
        if not sid or sid in self.ended or sid not in self.sessions:
            return None
        return self.sessions[sid]

    async def _elsewhere(self, request: web.Request) -> web.Response:
        self.redirect_hits += 1
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": {}})

    async def _post(self, request: web.Request) -> web.StreamResponse:
        if self.redirect_to:
            raise web.HTTPTemporaryRedirect(self.redirect_to)
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.throttle is not None:
            status, retry = self.throttle
            return web.json_response(
                {"error": "busy"}, status=status, headers={"Retry-After": retry}
            )
        msg = await request.json()
        method = msg.get("method")
        if method is None:
            self.client_answers.append(msg)
            return web.Response(status=202)
        self.calls.append(method)
        if method == "initialize":
            self.initialize_times.append(asyncio.get_running_loop().time())
            sid = uuid.uuid4().hex
            self.sessions[sid] = _Session(sid)
            caps: dict[str, Any] = {"resources": {"subscribe": self.subscribe_capable}}
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": caps,
                "serverInfo": {"name": "fake"},
            }
            answer = self._answer(msg, result, headers={"Mcp-Session-Id": sid})
            if self.affinity_cookie:
                answer.set_cookie("route", self.affinity_cookie)
            return answer
        session = self._session(request)
        if session is None:
            return web.json_response({"error": "session_not_found"}, status=404)
        if "id" not in msg:
            return web.Response(status=202)
        if method in ("resources/subscribe", "resources/unsubscribe"):
            uri = msg["params"]["uri"]
            self.subscriptions.append((method, uri))
            if method == "resources/subscribe":
                if uri in self.refuse_uris:
                    return web.json_response(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {"code": -32002, "message": "Resource not found"},
                        }
                    )
                if uri in self.stale_answer_uris:
                    return web.json_response({"jsonrpc": "2.0", "id": "stale", "result": {}})
                session.subscribed.add(uri)
                gate = self.hold_subscribe.get(uri)
                if gate is not None:
                    await gate.wait()
                if self.update_before_subscribe_answer:
                    # The update first, then the answer, in one response stream.
                    update = {
                        "jsonrpc": "2.0",
                        "method": "notifications/resources/updated",
                        "params": {"uri": uri},
                    }
                    reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
                    if self.update_before_subscribe_answer == "batch-after":
                        # One event: the answer, then the update, as a JSON-RPC batch.
                        body = b"event: message\ndata: " + json.dumps([reply, update]).encode()
                        return web.Response(body=body + b"\n\n", content_type="text/event-stream")
                    body = b"".join(
                        b"event: message\ndata: " + json.dumps(m).encode() + b"\n\n"
                        for m in (update, reply)
                    )
                    return web.Response(body=body, content_type="text/event-stream")
            else:
                if uri in self.refuse_unsubscribe:
                    return web.json_response(
                        {
                            "jsonrpc": "2.0",
                            "id": msg["id"],
                            "error": {"code": -32603, "message": "cannot unsubscribe"},
                        }
                    )
                session.subscribed.discard(uri)
                gate = self.hold_unsubscribe.get(uri)
                if gate is not None:
                    await gate.wait()
        return self._answer(msg, {})

    def _answer(
        self,
        msg: dict[str, Any],
        result: dict[str, Any],
        *,
        headers: Optional[dict[str, str]] = None,
    ) -> web.Response:
        reply = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        if self.answer_as_stream:
            body = b"event: message\ndata: " + json.dumps(reply).encode() + b"\n\n"
            return web.Response(body=body, content_type="text/event-stream", headers=headers)
        return web.json_response(reply, headers=headers)

    async def _get(self, request: web.Request) -> web.StreamResponse:
        if not self._authorized(request):
            return web.json_response({"error": "unauthorized"}, status=401)
        if self.get_status != 200:
            return web.Response(status=self.get_status)
        session = self._session(request)
        if session is None:
            return web.json_response({"error": "session_not_found"}, status=404)
        if self.affinity_cookie and request.cookies.get("route") != self.affinity_cookie:
            # Another replica: it does not know this session.
            return web.json_response({"error": "session_not_found"}, status=404)
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue()
        session.streams.append(queue)
        try:
            while True:
                data = await queue.get()
                if data is None:
                    break
                await resp.write(data)
        finally:
            if queue in session.streams:
                session.streams.remove(queue)
        return resp

    async def _delete(self, request: web.Request) -> web.Response:
        self.calls.append("DELETE")
        if self.hold_delete is not None:
            await self.hold_delete.wait()
        if self.delete_throttle is not None:
            status, retry = self.delete_throttle
            return web.Response(status=status, headers={"Retry-After": retry})
        session = self._session(request)
        if session is not None:
            self.end_session(session.sid)
        return web.Response(status=204)
