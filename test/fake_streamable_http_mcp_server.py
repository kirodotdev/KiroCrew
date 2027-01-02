"""A loopback MCP Streamable HTTP server for the remote resource holder's tests.

``rfc-mcp-resource-subscriptions.md`` §4.11. Stateful like a hosted server:
``initialize`` issues an ``Mcp-Session-Id``, notifications go out on the
standalone GET stream only, an ended session answers 404, and every request
must carry the expected bearer. Knobs let a test end a session, throttle, refuse
the GET stream or redirect; :meth:`push` sends ``notifications/resources/updated``.
"""

from __future__ import annotations

import asyncio
import contextlib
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
    #: Open ``events/stream`` requests: id -> (name, arguments, queue).
    event_streams: dict[Any, tuple[str, dict[str, Any], asyncio.Queue[Optional[bytes]]]] = field(
        default_factory=dict
    )


#: The SEP-3415 extension key.
EVENTS_EXTENSION = "io.modelcontextprotocol/events"
#: The longest a held ``events/poll`` answer waits for its test to release it.
POLL_HOLD_MAX_SECS = 30.0


class FakeStreamableHttpServer:
    def __init__(
        self,
        *,
        bearer: str = "tok-1",
        subscribe_capable: bool = True,
        events_capable: bool = False,
    ) -> None:
        self.bearer = bearer
        self.subscribe_capable = subscribe_capable
        #: Declare SEP-3415 events and answer ``events/list`` and ``events/stream``.
        self.events_capable = events_capable
        #: What ``events/list`` answers.
        self.event_types: list[dict[str, Any]] = [
            {"name": "files.comment.changed", "delivery": ["push", "poll"]},
            {"name": "files.document.edited", "delivery": ["push"]},
            {"name": "files.poll.only", "delivery": ["poll"]},
        ]
        #: Every event emitted: (name, arguments, eventId). Its cursor is ``c.<index>``,
        #: and a stream given that cursor replays from that event on (at least once).
        self.event_log: list[tuple[str, dict[str, Any], str]] = []
        #: The params of every ``events/stream`` request.
        self.stream_requests: list[dict[str, Any]] = []
        #: The ``requestId`` of every ``notifications/cancelled``.
        self.cancelled: list[Any] = []
        #: Answer the next ``events/stream``'s ``active`` with ``truncated: true``.
        self.truncate_next = False
        #: The ``Mcp-Name`` header of every ``events/stream`` request.
        self.stream_names: list[str] = []
        #: Answer this many ``events/stream`` requests with 429 before serving any.
        self.stream_throttle = 0
        #: End each new stream before ``active``.
        self.close_before_active = False
        #: Refuse each ``events/stream`` with a JSON body sent in two parts.
        self.refuse_fragmented = False
        #: Send ``terminated`` with this reason right after each ``active``.
        self.terminate_on_open = ""
        #: Answer every ``events/stream`` with HTTP 403.
        self.forbid_streams = False
        #: Answer every ``events/stream`` with HTTP 400 and a JSON-RPC parameter error.
        self.bad_request_streams = False
        #: With ``bad_request_streams``, pad the 400 body past the client's answer cap.
        self.huge_bad_request_streams = False
        #: Answer every ``events/list`` with HTTP 403.
        self.forbid_events_list = False
        #: An event each ``events/list`` answer waits for (the test sets it).
        self.hold_events_list: Optional[asyncio.Event] = None
        #: Added to each event's ``data`` beside its arguments: text only the server wrote.
        self.event_data: dict[str, Any] = {}
        #: The params and ``Mcp-Name`` header of every ``events/poll`` request.
        self.poll_requests: list[dict[str, Any]] = []
        self.poll_names: list[str] = []
        #: ``nextPollMs`` in each poll answer; None leaves it out.
        self.poll_next_ms: Optional[Any] = None
        #: The most events one poll answer carries; past it the answer says ``hasMore``.
        self.poll_page_size = 100
        #: Events before this index are gone: a cursor before it is answered from here on
        #: with ``truncated: true``.
        self.poll_dropped_before = 0
        #: JSON-RPC errors the next polls are answered with, first one first.
        self.poll_errors: list[dict[str, Any]] = []
        #: Refuse a poll whose cursor is in this set (an expired cursor).
        self.poll_refused_cursors: set[str] = set()
        #: An event each ``events/poll`` answer waits for (the test sets it).
        self.hold_poll: Optional[asyncio.Event] = None
        #: Per ``json.dumps(arguments)``, an event that poll's answer waits for.
        self.hold_poll_args: dict[str, asyncio.Event] = {}
        #: Answer every ``events/poll`` with this HTTP status (0: answer it).
        self.poll_http_status = 0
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

    def event_stream_count(self) -> int:
        return sum(len(self.sessions[s].event_streams) for s in self.live_sessions)

    def emit_event(self, name: str, arguments: dict[str, Any], event_id: str = "") -> int:
        """Log one event and send it on every open stream of *name* with *arguments*."""
        event_id = event_id or f"ev-{len(self.event_log)}"
        self.event_log.append((name, arguments, event_id))
        frame = self._event_frame(len(self.event_log) - 1)
        sent = 0
        for sid in self.live_sessions:
            for stream_name, args, queue in self.sessions[sid].event_streams.values():
                if stream_name == name and args == arguments:
                    queue.put_nowait(_sse(frame))
                    sent += 1
        return sent

    def close_event_streams(self, arguments: Optional[dict[str, Any]] = None) -> None:
        """Drop every open event stream (or those with *arguments*) without a frame."""
        for sid in self.live_sessions:
            for _name, args, queue in self.sessions[sid].event_streams.values():
                if arguments is None or args == arguments:
                    queue.put_nowait(None)

    def terminate_events(self, reason: str, arguments: Optional[dict[str, Any]] = None) -> None:
        """End every open event stream (or those with *arguments*) with ``terminated``."""
        frame = {
            "jsonrpc": "2.0",
            "method": "notifications/events/terminated",
            "params": {
                "error": {"code": -32024, "message": "Forbidden", "data": {"reason": reason}}
            },
        }
        for sid in self.live_sessions:
            for _name, args, queue in self.sessions[sid].event_streams.values():
                if arguments is None or args == arguments:
                    queue.put_nowait(_sse(frame))
                    queue.put_nowait(None)

    def _event_frame(self, index: int) -> dict[str, Any]:
        name, args, event_id = self.event_log[index]
        return {
            "jsonrpc": "2.0",
            "method": "notifications/events/event",
            "params": {
                "eventId": event_id,
                "name": name,
                "timestamp": "2026-12-24T00:00:00Z",
                "data": {**args, **self.event_data},
                "cursor": f"c.{index}",
            },
        }

    async def _event_stream(
        self, request: web.Request, session: _Session, msg: dict[str, Any]
    ) -> web.StreamResponse:
        params = msg.get("params") or {}
        self.stream_requests.append(params)
        self.stream_names.append(request.headers.get("Mcp-Name", ""))
        if self.stream_throttle > 0:
            self.stream_throttle -= 1
            return web.json_response({"error": "busy"}, status=429, headers={"Retry-After": "0"})
        name, args = params.get("name"), params.get("arguments") or {}
        if self.refuse_fragmented:
            # A JSON-RPC refusal whose body arrives in two reads.
            body = json.dumps(
                {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32602, "message": "nope"}}
            ).encode()
            frag = web.StreamResponse(headers={"Content-Type": "application/json"})
            await frag.prepare(request)
            await frag.write(body[:10])
            await asyncio.sleep(0.05)
            await frag.write(body[10:])
            await frag.write_eof()
            return frag
        if not any(t["name"] == name for t in self.event_types):
            return web.json_response(
                {
                    "jsonrpc": "2.0",
                    "id": msg["id"],
                    "error": {"code": -32602, "message": "NotFound"},
                }
            )
        cursor = params.get("cursor")
        replay: list[int] = []
        if isinstance(cursor, str) and cursor.startswith("c."):
            start = int(cursor[2:])
            replay = [
                i
                for i in range(start, len(self.event_log))
                if self.event_log[i][:2] == (name, args)
            ]
        push_cursor = name == "files.comment.changed"
        active_cursor = (cursor or f"c.{len(self.event_log)}") if push_cursor else None
        truncated, self.truncate_next = self.truncate_next, False
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        queue: asyncio.Queue[Optional[bytes]] = asyncio.Queue()
        session.event_streams[msg["id"]] = (name, args, queue)
        active = {
            "jsonrpc": "2.0",
            "method": "notifications/events/active",
            "params": {"cursor": active_cursor, "truncated": truncated, "heartbeatMs": 30000},
        }
        try:
            if self.close_before_active:
                return resp
            await resp.write(_sse(active))
            if self.terminate_on_open:
                ended = {
                    "jsonrpc": "2.0",
                    "method": "notifications/events/terminated",
                    "params": {
                        "error": {"code": -32024, "data": {"reason": self.terminate_on_open}}
                    },
                }
                await resp.write(_sse(ended))
                return resp
            for index in replay:
                await resp.write(_sse(self._event_frame(index)))
            while True:
                data = await queue.get()
                if data is None:
                    break
                await resp.write(data)
        finally:
            session.event_streams.pop(msg["id"], None)
        return resp

    async def _event_poll(self, request: web.Request, msg: dict[str, Any]) -> web.Response:
        """One ``events/poll`` page of the log for (name, arguments), from its cursor
        (``c.<index>``: the next index to read; ``null`` starts from now)."""
        params = msg.get("params") or {}
        self.poll_requests.append(params)
        self.poll_names.append(request.headers.get("Mcp-Name", ""))
        if self.poll_http_status:
            return web.Response(status=self.poll_http_status)
        name, args = params.get("name"), params.get("arguments") or {}
        if self.poll_errors:  # a queued error is answered at once, ahead of any hold
            error = self.poll_errors.pop(0)
            return web.json_response({"jsonrpc": "2.0", "id": msg["id"], "error": error})
        for gate in (self.hold_poll, self.hold_poll_args.get(json.dumps(args))):
            if gate is not None:
                # Bounded: a test that fails before it releases the gate leaves no handler.
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(gate.wait(), POLL_HOLD_MAX_SECS)
        cursor = params.get("cursor")
        if not any(t["name"] == name for t in self.event_types):
            error = {"code": -32602, "message": "NotFound"}
            return web.json_response({"jsonrpc": "2.0", "id": msg["id"], "error": error})
        if isinstance(cursor, str) and cursor in self.poll_refused_cursors:
            error = {"code": -32602, "message": "cursor expired", "data": {"reason": "cursor"}}
            return web.json_response({"jsonrpc": "2.0", "id": msg["id"], "error": error})
        truncated = False
        if isinstance(cursor, str) and cursor.startswith("c."):
            start = int(cursor[2:])
            if start < self.poll_dropped_before:
                start, truncated = self.poll_dropped_before, True
        else:
            start = len(self.event_log)
        indexes = [
            i for i in range(start, len(self.event_log)) if self.event_log[i][:2] == (name, args)
        ]
        page, more = indexes[: self.poll_page_size], indexes[self.poll_page_size :]
        end = page[-1] + 1 if page else len(self.event_log)
        events = [self._event_frame(i)["params"] for i in page]
        result: dict[str, Any] = {
            "resultType": "complete",
            "events": events,
            "cursor": f"c.{end}",
            "hasMore": bool(more),
            "truncated": truncated,
        }
        if self.poll_next_ms is not None:
            result["nextPollMs"] = self.poll_next_ms
        return self._answer(msg, result)

    def log_event(self, name: str, arguments: dict[str, Any], event_id: str = "") -> str:
        """Log one event for polls only (no stream is sent it); its id."""
        event_id = event_id or f"ev-{len(self.event_log)}"
        self.event_log.append((name, arguments, event_id))
        return event_id

    # -- handlers ------------------------------------------------------------

    def _close_streams(self, sid: str) -> None:
        for queue in self.sessions[sid].streams:
            queue.put_nowait(None)
        self.sessions[sid].streams.clear()
        for _name, _args, queue in self.sessions[sid].event_streams.values():
            queue.put_nowait(None)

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
            if self.events_capable:
                caps["extensions"] = {EVENTS_EXTENSION: {"listChanged": False}}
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
            if method == "notifications/cancelled":
                req_id = (msg.get("params") or {}).get("requestId")
                self.cancelled.append(req_id)
                stream = session.event_streams.get(req_id)
                if stream is not None:
                    stream[2].put_nowait(None)
            return web.Response(status=202)
        if self.events_capable and method == "events/list":
            if self.forbid_events_list:
                return web.Response(status=403)
            if self.hold_events_list is not None:
                await self.hold_events_list.wait()
            return self._answer(msg, {"resultType": "complete", "events": self.event_types})
        if self.events_capable and method == "events/poll":
            return await self._event_poll(request, msg)
        if self.events_capable and method == "events/stream":
            if self.forbid_streams:
                self.stream_requests.append(msg.get("params") or {})
                return web.Response(status=403)
            if self.bad_request_streams:
                self.stream_requests.append(msg.get("params") or {})
                error = {"code": -32602, "message": "bad event arguments"}
                if self.huge_bad_request_streams:
                    return web.Response(status=400, text="x" * (1 << 20))
                return web.json_response(
                    {"jsonrpc": "2.0", "id": msg.get("id"), "error": error}, status=400
                )
            return await self._event_stream(request, session, msg)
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


def _sse(frame: dict[str, Any]) -> bytes:
    return b"event: message\ndata: " + json.dumps(frame).encode() + b"\n\n"
