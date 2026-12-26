"""Wire-contract tests: each method against a stub Gateway that answers with
the shapes, methods and paths the real routes use.

The stub records every request so a test can assert what went over the wire
(method, path, query, body, cookie) rather than only what came back.
"""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from kirocrew_client import GATEWAY_CONFIG_KEYS, KiroCrewClient, KiroCrewError, WsEvent
from kirocrew_client.client import _auth_cookie_name, _compute_backoff
from kirocrew_client.errors import ErrorCode
from kirocrew_client.ws_client import compute_reconnect_delay


class StubGateway:
    """A tiny aiohttp app answering like the Gateway's routes."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.responses: dict[tuple[str, str], Any] = {}
        self.statuses: list[int] = []  # consumed one per request when non-empty
        # Optional per-status JSON error bodies, keyed by status code. When a
        # popped status has an entry here it is returned verbatim instead of the
        # generic ``{"error": ...}`` body, so a test can assert on a code field
        # like ``context_not_queued``.
        self.status_bodies: dict[int, Any] = {}
        # Optional per-status response headers, such as a ``Retry-After``.
        self.status_headers: dict[int, dict[str, str]] = {}
        self.break_stream = False
        self.omit_stream_done = False
        self.chat_response: dict[str, Any] | None = None
        self.app = web.Application()
        self.app.router.add_route("*", "/api/ws", self._ws)
        self.app.router.add_route("*", "/{tail:.*}", self._any)
        self.ws_frames: list[dict[str, Any]] = []
        self.ws_cookies: list[str] = []
        self.ws_origins: list[str] = []
        self.server: TestServer | None = None

    async def _any(self, request: web.Request) -> web.StreamResponse:
        body: Any = None
        ctype = request.headers.get("Content-Type", "")
        if ctype.startswith("multipart/"):
            reader = await request.multipart()
            field = await reader.next()
            body = {
                "field": getattr(field, "name", None),
                "filename": getattr(field, "filename", None),
                "bytes": await field.read() if field is not None else b"",  # type: ignore[union-attr]
            }
        elif request.can_read_body:
            raw = await request.read()
            body = json.loads(raw) if raw else None
        self.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "raw_path": request.raw_path,
                "query": dict(request.query),
                "body": body,
                "cookie": request.headers.get("Cookie", ""),
                "app_secret": request.headers.get("X-App-Secret", ""),
            }
        )
        if self.statuses:
            status = self.statuses.pop(0)
            if status >= 400:
                body = self.status_bodies.get(status, {"error": f"status {status}"})
                return web.json_response(
                    body, status=status, headers=self.status_headers.get(status)
                )
        if request.method == "POST" and request.path == "/api/chat":
            if self.chat_response is not None:
                return web.json_response(self.chat_response)
            return await self._sse(request)
        payload = self.responses.get((request.method, request.path), {"ok": True})
        return web.json_response(payload)

    async def _sse(self, request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse()
        resp.content_type = "text/event-stream"
        await resp.prepare(request)
        for chunk in ({"cls": "text", "text": "hel"}, {"cls": "text", "text": "lo"}):
            await resp.write(f"data: {json.dumps(chunk)}\n\n".encode())
            if self.break_stream:
                transport = request.transport
                assert transport is not None
                transport.close()
                return resp
        if not self.omit_stream_done:
            await resp.write(b"data: [DONE]\n\n")
        return resp

    async def _ws(self, request: web.Request) -> web.StreamResponse:
        origin = request.headers.get("Origin", "")
        self.ws_origins.append(origin)
        if origin != f"{request.scheme}://{request.host}":
            return web.json_response({"error": "cross-origin WebSocket rejected"}, status=403)
        self.ws_cookies.append(request.headers.get("Cookie", ""))
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        for frame in self.ws_frames:
            await ws.send_str(json.dumps(frame))
        await ws.close()
        return ws

    @property
    def last(self) -> dict[str, Any]:
        return self.requests[-1]


@pytest.fixture
async def gw():
    stub = StubGateway()
    server = TestServer(stub.app, host="127.0.0.1")
    await server.start_server()
    stub.server = server
    yield stub
    await server.close()


def _client(gw: StubGateway, **kw: Any) -> KiroCrewClient:
    assert gw.server is not None
    kw.setdefault("max_retries", 0)
    return KiroCrewClient(base_url=str(gw.server.make_url("")).rstrip("/"), **kw)


class TestBackoff:
    def test_http_large_attempt_saturates_without_exponentiating(self):
        assert _compute_backoff(5000, 1.0) == 30.0

    def test_websocket_large_attempt_saturates_without_exponentiating(self):
        assert compute_reconnect_delay(5000, 1.0, 30.0) == 30.0


class TestAuthCookie:
    def test_cookie_is_keyed_by_the_dialled_port(self):
        assert _auth_cookie_name("http://localhost:5476") == "mc_token_5476"
        assert _auth_cookie_name("https://crew.example.com") == "mc_token_443"
        assert _auth_cookie_name("http://crew.example.com/") == "mc_token_80"

    async def test_token_is_sent_under_the_port_scoped_name(self, gw):
        async with _client(gw, token="tok") as mc:
            await mc.get_status()
        port = gw.server.port
        assert gw.last["cookie"] == f"mc_token_{port}=tok"

    async def test_cookie_port_override_applies_to_http_and_websocket(self, gw):
        mc = _client(gw, token="tok", cookie_port=7777)
        async with mc:
            await mc.get_status()
            assert gw.last["cookie"] == "mc_token_7777=tok"

            ws = mc.create_ws(reconnect_base_delay=10)
            disconnected = asyncio.Event()
            ws.on_connection_change(
                lambda connected, _reconnect: disconnected.set() if not connected else None
            )
            await ws.connect()
            await asyncio.wait_for(disconnected.wait(), timeout=2)
            await ws.disconnect()

        assert gw.ws_cookies == ["mc_token_7777=tok"]

    async def test_refresh_does_not_spend_the_only_attempt(self, gw):
        # max_retries=0 used to exhaust on the refresh and raise "Request failed".
        gw.statuses = [401]
        gw.responses[("GET", "/api/status")] = {"version": "x"}

        async def refresh() -> str:
            return "fresh"

        async with _client(gw, token="stale", on_auth_expired=refresh) as mc:
            assert await mc.get_status() == {"version": "x"}
        assert gw.last["cookie"].endswith("=fresh")

    async def test_explicit_app_secret_authenticates_and_refreshes(self, gw, monkeypatch, tmp_path):
        # A self-managed app holds the secret its registration returned: no
        # env pair and no file in the app's folder.
        monkeypatch.delenv("KIROCREW_PROXY_SECRET", raising=False)
        monkeypatch.delenv("KIROCREW_APP_NAME", raising=False)
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        token_route = ("POST", "/api/apps/a/token")
        gw.responses[token_route] = {"token": "t1"}

        async with _client(gw, app_name="a", app_secret="s") as mc:
            assert await mc.authenticate() is True
            assert (gw.last["method"], gw.last["path"]) == token_route
            assert gw.last["app_secret"] == "s"
            assert mc.token == "t1"

            gw.statuses = [401]
            gw.responses[token_route] = {"token": "t2"}
            await mc.get_status()

        refresh, retried = gw.requests[-2], gw.requests[-1]
        assert (refresh["method"], refresh["path"]) == token_route
        assert refresh["app_secret"] == "s"
        assert (retried["method"], retried["path"]) == ("GET", "/api/status")
        assert retried["cookie"].endswith("=t2")


class TestContextNotQueued:
    """A full pending-context queue answers 429 ``context_not_queued``. It is not
    transient (only a turn drains the queue), so the client must fail fast on it
    instead of retrying, and a full queue must not block an unrelated send."""

    _FULL = {
        "error": "pending context could not be queued for this session",
        "code": "context_not_queued",
    }

    async def test_context_not_queued_is_not_retried(self, gw):
        gw.statuses = [429]
        gw.status_bodies = {429: self._FULL}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.inject_context("slot-1", "c", source="s")
        assert exc.value.code == ErrorCode.CONTEXT_NOT_QUEUED
        assert len(gw.requests) == 1, "a full queue must fail fast, not retry"

    async def test_a_plain_429_is_still_retried(self, gw):
        # Guard the carve-out boundary: a 429 without the code stays retryable.
        gw.statuses = [429]
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            await mc.ack_all_notifications()
        assert len(gw.requests) == 2

    async def test_flush_drops_a_full_queue_entry_without_raising(self, gw):
        gw.statuses = [429]
        gw.status_bodies = {429: self._FULL}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            await mc.inject_context(None, "a", source="s")
            dropped = await mc.flush_pending_context("slot-1")
        assert dropped == 1, "the refused entry is counted as dropped"
        assert mc.pending_context_count == 0, "a full-queue entry is dropped, not re-buffered"

    async def test_flush_still_re_buffers_a_transient_failure(self, gw):
        # A plain 429 (no code) is transient — with no retries left it is put
        # back and raised, exactly as before, so a retry can resend it.
        gw.statuses = [429]
        async with _client(gw, max_retries=0) as mc:
            await mc.inject_context(None, "a", source="s")
            with pytest.raises(KiroCrewError) as exc:
                await mc.flush_pending_context("slot-1")
        assert exc.value.code == ErrorCode.RATE_LIMITED
        assert mc.pending_context_count == 1

    async def test_full_queue_does_not_block_an_unrelated_send(self, gw):
        # send_message flushes the default slot's buffer first; a full queue
        # must not stop the /api/chat POST, since only that turn drains the queue.
        gw.statuses = [429]  # the one /context flush post is refused
        gw.status_bodies = {429: self._FULL}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            mc.set_default_slot("slot-1")
            await mc.inject_context(None, "ctx", source="s")
            await mc.send_message("slot-1", "hello")  # must not raise
            assert mc.last_flush_dropped == 1, "the dropped entry is reported to the caller"
            await mc.send_message("slot-1", "again")  # nothing buffered this time
            assert mc.last_flush_dropped == 0, "each send reports only its own drops"
        posts = [r for r in gw.requests if r["method"] == "POST"]
        assert any(r["path"] == "/api/chat" for r in posts), "the turn send went through"
        assert mc.pending_context_count == 0


class TestContextSourceCap:
    """The pending-context route answers 429 ``capacity_reached`` when the entry's
    source already holds the per-source maximum. Only a turn drains that bucket,
    so on that route the client fails fast and the flush drops the entry; the
    same code from another route stays retryable."""

    _SOURCE_FULL = {
        "error": "too many pending context entries from this source",
        "code": "capacity_reached",
    }

    async def test_source_cap_on_the_context_route_is_not_retried(self, gw):
        gw.statuses = [429]
        gw.status_bodies = {429: self._SOURCE_FULL}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.inject_context("slot-1", "c", source="s")
        assert exc.value.code == ErrorCode.RATE_LIMITED
        assert len(gw.requests) == 1, "a full source bucket must fail fast, not retry"

    async def test_capacity_reached_on_another_route_is_still_retried(self, gw):
        gw.statuses = [429]
        gw.status_bodies = {429: self._SOURCE_FULL}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            await mc.spawn("t")
        assert [r["path"] for r in gw.requests] == ["/api/spawn", "/api/spawn"]

    async def test_full_source_bucket_does_not_block_the_send(self, gw):
        gw.statuses = [429]  # the one /context flush post is refused
        gw.status_bodies = {429: self._SOURCE_FULL}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            mc.set_default_slot("slot-1")
            await mc.inject_context(None, "ctx", source="s")
            await mc.send_message("slot-1", "hello")  # must not raise
            assert mc.last_flush_dropped == 1, "the dropped entry is reported to the caller"
        paths = [r["path"] for r in gw.requests if r["method"] == "POST"]
        assert paths == ["/api/chat/slots/slot-1/context", "/api/chat"]
        assert mc.pending_context_count == 0


class TestContextSecretShaped:
    """A credential-shaped pending-context payload answers 400
    ``context_secret_shaped``. The same bytes are refused on every attempt, so a
    buffered entry the Gateway refused this way is dropped rather than re-buffered,
    and it must not block an unrelated send."""

    _REFUSED = {
        "error": "pending context must not carry credentials",
        "code": "context_secret_shaped",
    }

    async def test_refusal_has_its_own_code_and_is_not_retried(self, gw):
        gw.statuses = [400]
        gw.status_bodies = {400: self._REFUSED}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.inject_context("slot-1", "c", source="s")
        assert exc.value.code == ErrorCode.CONTEXT_SECRET_SHAPED
        assert len(gw.requests) == 1

    async def test_a_plain_400_keeps_the_validation_code(self, gw):
        gw.statuses = [400]
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.inject_context("slot-1", "c", source="s")
        assert exc.value.code == ErrorCode.VALIDATION_ERROR

    async def test_flush_drops_a_refused_entry_without_raising(self, gw):
        gw.statuses = [400]
        gw.status_bodies = {400: self._REFUSED}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            await mc.inject_context(None, "a", source="s")
            dropped = await mc.flush_pending_context("slot-1")
        assert dropped == 1
        assert mc.pending_context_count == 0, "a refused entry is dropped, not re-buffered"

    async def test_refused_entry_does_not_block_an_unrelated_send(self, gw):
        gw.statuses = [400]  # the one /context flush post is refused
        gw.status_bodies = {400: self._REFUSED}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            mc.set_default_slot("slot-1")
            await mc.inject_context(None, "ctx", source="s")
            await mc.send_message("slot-1", "hello")  # must not raise
            assert mc.last_flush_dropped == 1, "the refused entry is reported to the caller"
        posts = [r for r in gw.requests if r["method"] == "POST"]
        assert any(r["path"] == "/api/chat" for r in posts), "the turn send went through"
        assert mc.pending_context_count == 0

    async def test_drops_before_a_transient_failure_are_still_reported(self, gw):
        # The first entry is refused for good and dropped; the second hits a
        # plain 429 with no retries left, so the flush raises. The drop that
        # happened before the raise must still be visible.
        gw.statuses = [400, 429]
        gw.status_bodies = {400: self._REFUSED}
        async with _client(gw, max_retries=0) as mc:
            mc.set_default_slot("slot-1")
            await mc.inject_context(None, "secret-shaped", source="s")
            await mc.inject_context(None, "ok", source="s")
            with pytest.raises(KiroCrewError) as exc:
                await mc.send_message("slot-1", "hello")
            assert exc.value.code == ErrorCode.RATE_LIMITED
            assert mc.last_flush_dropped == 1
            assert mc.pending_context_count == 1, "the transient entry is re-buffered"


class TestRequestRetries:
    async def test_post_503_is_not_retried(self, gw):
        gw.statuses = [503]
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.ack_all_notifications()
        assert exc.value.code == ErrorCode.SERVER_ERROR
        assert len(gw.requests) == 1

    async def test_get_503_is_retried(self, gw):
        gw.statuses = [503]
        gw.responses[("GET", "/api/status")] = {"version": "ok"}
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            assert await mc.get_status() == {"version": "ok"}
        assert len(gw.requests) == 2

    async def test_post_429_is_retried(self, gw):
        gw.statuses = [429]
        async with _client(gw, max_retries=3, retry_base_delay=0) as mc:
            await mc.ack_all_notifications()
        assert len(gw.requests) == 2

    async def test_post_transport_failure_is_not_retried(self, monkeypatch):
        class FailingRequest:
            async def __aenter__(self):
                raise aiohttp.ClientConnectionError("connection lost")

            async def __aexit__(self, exc_type, exc, tb):
                return None

        class FailingSession:
            def __init__(self):
                self.calls = 0

            def request(self, *args, **kwargs):
                self.calls += 1
                return FailingRequest()

        session = FailingSession()
        mc = KiroCrewClient(max_retries=3, retry_base_delay=0)
        monkeypatch.setattr(mc, "_ensure_session", lambda: session)
        with pytest.raises(KiroCrewError) as exc:
            await mc._post("/api/chat", {"message": "hi"})
        assert exc.value.code == ErrorCode.NETWORK_ERROR
        assert session.calls == 1


class TestShapeFixes:
    async def test_list_wrappers_unwrap_the_gateway_envelope(self, gw):
        gw.responses[("GET", "/api/spawn")] = {"agents": [{"id": "a"}]}
        gw.responses[("GET", "/api/crons")] = {"jobs": [{"id": "j"}], "server_tz": "UTC"}
        gw.responses[("GET", "/api/lessons")] = {"lessons": [{"rule": "r"}], "total": 1}
        gw.responses[("GET", "/api/mcp")] = [{"name": "m"}]
        async with _client(gw) as mc:
            assert await mc.list_subagents() == [{"id": "a"}]
            assert await mc.list_crons() == [{"id": "j"}]
            assert await mc.list_lessons() == [{"rule": "r"}]
            assert await mc.list_mcp_servers() == [{"name": "m"}]

    async def test_missing_list_wrapper_key_is_a_server_error(self, gw):
        gw.responses[("GET", "/api/models")] = {"renamed_models": []}
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.list_models()
        assert exc.value.code == ErrorCode.SERVER_ERROR
        assert str(exc.value) == "unexpected response shape: missing 'models'"

    async def test_update_cron_uses_patch(self, gw):
        async with _client(gw) as mc:
            await mc.update_cron("j/1", enabled=False)
        assert gw.last["method"] == "PATCH"
        assert gw.last["raw_path"] == "/api/crons/j%2F1"
        assert gw.last["body"] == {"enabled": False}

    async def test_memory_search_sends_limit_and_reads_results(self, gw):
        gw.responses[("GET", "/api/memory/episodic/search")] = {"results": [{"id": 1}]}
        async with _client(gw) as mc:
            assert await mc.memory_search("q x", top_k=5) == [{"id": 1}]
        assert gw.last["query"] == {"q": "q x", "limit": "5"}


class TestSlots:
    async def test_history_stop_edit_resend(self, gw):
        async with _client(gw) as mc:
            await mc.get_slot_history("s1", limit=10)
            assert gw.last["query"] == {"limit": "10"}
            await mc.stop_slot("s1", force=True)
            assert (gw.last["path"], gw.last["query"]) == (
                "/api/chat/slots/s1/stop",
                {"force": "true"},
            )
            await mc.edit_resend("s1", "new", index=3)
            assert gw.last["path"] == "/api/chat/slots/s1/edit-resend"
            assert gw.last["body"] == {"content": "new", "index": 3}

    async def test_slot_ids_are_path_escaped(self, gw):
        async with _client(gw) as mc:
            await mc.stop_slot("a/b?c")
        # Unescaped, "a/b?c" would hit /api/chat/slots/a/b with query "c/stop".
        assert gw.last["raw_path"] == "/api/chat/slots/a%2Fb%3Fc/stop"

    async def test_history_rejects_nonpositive_limit(self, gw):
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.get_slot_history("s1", limit=0)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR
        assert gw.requests == []


class TestStreamChat:
    async def test_yields_chunks_until_done(self, gw):
        async with _client(gw) as mc:
            chunks = [c async for c in mc.stream_chat("s1", "hi")]
        assert [c["text"] for c in chunks] == ["hel", "lo"]
        assert gw.last["body"] == {"message": "hi", "slot": "s1"}

    async def test_yields_queued_json_receipt_once(self, gw):
        gw.chat_response = {"ok": True, "queued": True}
        async with _client(gw) as mc:
            chunks = [c async for c in mc.stream_chat("s1", "hi")]
        assert chunks == [{"ok": True, "queued": True}]

    async def test_yields_steered_json_receipt_once(self, gw):
        gw.chat_response = {"ok": True, "steered": True}
        async with _client(gw) as mc:
            chunks = [c async for c in mc.stream_chat("s1", "hi")]
        assert chunks == [{"ok": True, "steered": True}]

    async def test_error_status_raises_before_yielding(self, gw):
        gw.statuses = [404]
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError) as exc:
                async for _ in mc.stream_chat("nope", "hi"):
                    pytest.fail("yielded on an error response")
        assert exc.value.code == ErrorCode.NOT_FOUND

    async def test_connection_failure_is_a_network_error(self, unused_tcp_port):
        mc = KiroCrewClient(
            base_url=f"http://127.0.0.1:{unused_tcp_port}",
            max_retries=0,
        )
        async with mc:
            with pytest.raises(KiroCrewError) as exc:
                async for _ in mc.stream_chat("s1", "hi"):
                    pytest.fail("yielded without a connection")
        assert exc.value.code == ErrorCode.NETWORK_ERROR
        assert isinstance(exc.value.__cause__, aiohttp.ClientError)

    async def test_midstream_disconnect_is_a_network_error(self, gw):
        gw.break_stream = True
        chunks = []
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError) as exc:
                async for chunk in mc.stream_chat("s1", "hi"):
                    chunks.append(chunk)
        assert chunks == [{"cls": "text", "text": "hel"}]
        assert exc.value.code == ErrorCode.NETWORK_ERROR
        assert isinstance(exc.value.__cause__, aiohttp.ClientError)

    async def test_clean_close_without_done_is_a_network_error(self, gw):
        gw.omit_stream_done = True
        chunks = []
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError) as exc:
                async for chunk in mc.stream_chat("s1", "hi"):
                    chunks.append(chunk)
        assert [chunk["text"] for chunk in chunks] == ["hel", "lo"]
        assert exc.value.code == ErrorCode.NETWORK_ERROR
        assert "[DONE]" in str(exc.value)

    async def test_auth_refusal_refreshes_once_before_streaming(self, gw):
        gw.statuses = [401]
        refreshes = 0

        async def refresh() -> str:
            nonlocal refreshes
            refreshes += 1
            return "fresh"

        async with _client(gw, token="stale", on_auth_expired=refresh) as mc:
            chunks = [c async for c in mc.stream_chat("s1", "hi")]

        assert [c["text"] for c in chunks] == ["hel", "lo"]
        assert refreshes == 1
        assert [request["cookie"] for request in gw.requests] == [
            f"mc_token_{gw.server.port}=stale",
            f"mc_token_{gw.server.port}=fresh",
        ]


class TestNotificationsAndApprovals:
    async def test_ack_one_needs_ts_and_ack_all_has_its_own_route(self, gw):
        async with _client(gw) as mc:
            await mc.ack_notification("123.4")
            assert (gw.last["path"], gw.last["body"]) == ("/api/notifications/ack", {"ts": "123.4"})
            await mc.ack_all_notifications()
            assert gw.last["path"] == "/api/notifications/ack-all"
            with pytest.raises(KiroCrewError):
                await mc.ack_notification("")

    async def test_global_resolve_maps_aliases_and_rejects_trust(self, gw):
        async with _client(gw) as mc:
            await mc.resolve_approval("r1", "rejected")
            assert gw.last["path"] == "/api/approvals/r1/reject"
            await mc.resolve_approval("r1", "approved")
            assert gw.last["path"] == "/api/approvals/r1/approve"
            await mc.resolve_approval("r1", "reject_once")
            assert gw.last["path"] == "/api/approvals/r1/reject_once"
            n = len(gw.requests)
            with pytest.raises(KiroCrewError):
                await mc.resolve_approval("r1", "trust")
            assert len(gw.requests) == n

    async def test_slot_resolve_passes_action_through(self, gw):
        async with _client(gw) as mc:
            await mc.resolve_approval("r1", "trust_reads", slot_id="s1")
        assert gw.last["path"] == "/api/chat/slots/s1/approve"
        assert gw.last["body"] == {"action": "trust_reads", "request_id": "r1"}

    @pytest.mark.parametrize(
        ("action", "sent"),
        [
            (None, "approved"),
            ("approve", "approved"),
            ("approved", "approved"),
            ("reject", "rejected"),
            ("rejected", "rejected"),
        ],
    )
    async def test_slot_resolve_sends_the_slot_route_spelling(self, gw, action, sent):
        # The slot route turns any unrecognised action into a denial, so the
        # default "approve" must go over the wire as "approved".
        async with _client(gw) as mc:
            if action is None:
                await mc.resolve_approval("r1", slot_id="s1")
            else:
                await mc.resolve_approval("r1", action, slot_id="s1")
        assert gw.last["path"] == "/api/chat/slots/s1/approve"
        assert gw.last["body"] == {"action": sent, "request_id": "r1"}

    @pytest.mark.parametrize(
        ("action", "pattern"),
        [
            ("trust_command", "python -m pytest"),
            ("trust_base", "python *"),
        ],
    )
    async def test_slot_trust_sends_server_validation_pattern(self, gw, action, pattern):
        async with _client(gw) as mc:
            await mc.resolve_approval("r1", action, slot_id="s1", pattern=pattern)
        assert gw.last["path"] == "/api/chat/slots/s1/approve"
        assert gw.last["body"] == {
            "action": action,
            "request_id": "r1",
            "pattern": pattern,
        }

    @pytest.mark.parametrize("action", ["trust_command", "trust_base"])
    async def test_slot_trust_requires_pattern_before_request(self, gw, action):
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.resolve_approval("r1", action, slot_id="s1")
        assert exc.value.code == ErrorCode.VALIDATION_ERROR
        assert gw.requests == []

    async def test_slot_resolve_rejects_unknown_action_before_request(self, gw):
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.resolve_approval("r1", "typo", slot_id="s1")
        assert exc.value.code == ErrorCode.VALIDATION_ERROR
        assert gw.requests == []

    async def test_request_mid_sends_the_native_target_on_the_slot_route(self, gw):
        async with _client(gw) as mc:
            await mc.resolve_approval("r1", "trust", slot_id="s1", request_mid="m-1")
        assert gw.last["path"] == "/api/chat/slots/s1/approve"
        assert gw.last["body"] == {
            "action": "trust",
            "request_id": "r1",
            "origin": "native",
            "request_mid": "m-1",
        }

    @pytest.mark.parametrize(("slot", "action"), [("dashboard:s1", "approve"), ("", "reject_once")])
    async def test_instance_sends_the_coordinator_target_in_the_query(self, gw, slot, action):
        # The record's own slot is part of the target, empty for a slotless one,
        # and it names no slot route.
        async with _client(gw) as mc:
            await mc.resolve_approval("r1", action, slot, instance="i-1")
        assert gw.last["path"] == f"/api/approvals/r1/{action}"
        assert gw.last["query"] == {"origin": "coordinator", "slot": slot, "instance": "i-1"}

    @pytest.mark.parametrize(
        ("kwargs", "reason"),
        [
            ({"slot_id": "s1", "request_mid": "m-1", "instance": "i-1"}, "not both"),
            ({"request_mid": "m-1"}, "needs slot_id"),
            ({"slot_id": "s1", "instance": "i-1", "action": "trust"}, "with an instance"),
        ],
    )
    async def test_an_unsendable_target_is_refused_before_request(self, gw, kwargs, reason):
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError, match=reason) as exc:
                await mc.resolve_approval("r1", **kwargs)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR
        assert gw.requests == []

    async def test_set_slot_scoped_approval_mode(self, gw):
        async with _client(gw) as mc:
            await mc.set_approval_mode("trust_reads", slot_id="s1")
        assert (gw.last["path"], gw.last["body"]) == (
            "/api/chat/mode",
            {"mode": "trust_reads", "slot": "s1"},
        )

    async def test_normal_mode_accepts_slot_scope(self, gw):
        async with _client(gw) as mc:
            await mc.set_approval_mode("normal", slot_id="s1")
        assert (gw.last["path"], gw.last["body"]) == (
            "/api/chat/mode",
            {"mode": "normal", "slot": "s1"},
        )

    async def test_yolo_mode_rejects_slot_scope_before_request(self, gw):
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.set_approval_mode("yolo", slot_id="s1")
        assert exc.value.code == ErrorCode.VALIDATION_ERROR
        assert gw.requests == []

    async def test_set_approval_mode_rejects_unknown_mode_before_request(self, gw):
        async with _client(gw) as mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.set_approval_mode("typo", slot_id="s1")
        assert exc.value.code == ErrorCode.VALIDATION_ERROR
        assert gw.requests == []


class TestModelsConfigStt:
    async def test_list_models_accepts_bare_or_wrapped(self, gw):
        async with _client(gw) as mc:
            gw.responses[("GET", "/api/models")] = [{"model_id": "auto"}]
            assert await mc.list_models() == [{"model_id": "auto"}]
            gw.responses[("GET", "/api/models")] = {"models": [{"model_id": "x"}]}
            assert await mc.list_models() == [{"model_id": "x"}]

    async def test_config_key_is_validated_before_any_request(self, gw):
        async with _client(gw) as mc:
            await mc.get_gateway_config("stt")
            assert gw.last["path"] == "/api/config/stt"
            with pytest.raises(KiroCrewError):
                await mc.set_gateway_config("../settings", {})
        assert len(gw.requests) == 1
        assert "default-agent" in GATEWAY_CONFIG_KEYS

    async def test_transcribe_sends_the_audio_field(self, gw):
        gw.responses[("POST", "/api/stt/transcribe")] = {"text": "hello"}
        async with _client(gw, token="tok") as mc:
            assert (
                await mc.transcribe(b"RIFF", filename="a.wav", content_type="audio/wav") == "hello"
            )
        assert gw.last["body"] == {"field": "audio", "filename": "a.wav", "bytes": b"RIFF"}
        assert gw.last["cookie"].endswith("=tok")

    async def test_transcribe_connection_failure_is_a_network_error(self, unused_tcp_port):
        mc = KiroCrewClient(
            base_url=f"http://127.0.0.1:{unused_tcp_port}",
            max_retries=0,
        )
        async with mc:
            with pytest.raises(KiroCrewError) as exc:
                await mc.transcribe(b"RIFF")
        assert exc.value.code == ErrorCode.NETWORK_ERROR
        assert isinstance(exc.value.__cause__, aiohttp.ClientError)

    async def test_transcribe_refreshes_once_after_auth_refusal(self, gw):
        gw.statuses = [401]
        gw.responses[("POST", "/api/stt/transcribe")] = {"text": "hello"}
        refreshes = 0

        async def refresh() -> str:
            nonlocal refreshes
            refreshes += 1
            return "fresh"

        async with _client(gw, token="stale", on_auth_expired=refresh) as mc:
            assert await mc.transcribe(b"RIFF") == "hello"

        assert refreshes == 1
        assert [request["cookie"] for request in gw.requests] == [
            f"mc_token_{gw.server.port}=stale",
            f"mc_token_{gw.server.port}=fresh",
        ]


class TestWebSocket:
    def test_slot_title_key_routes_only_to_the_matching_slot(self):
        ws = KiroCrewClient().create_ws()
        events: list[WsEvent] = []
        unrelated: list[WsEvent] = []
        ws.on_slot("s1", "slot_title", events.append)
        ws.on_slot("s1", "member_projection", unrelated.append)

        ws._dispatch({"type": "slot_title", "data": {"key": "s1", "title": "one"}})
        ws._dispatch({"type": "slot_title", "data": {"key": "s2", "title": "two"}})
        ws._dispatch({"type": "member_projection", "data": {"key": "s1"}})

        assert [event.data["title"] for event in events] == ["one"]
        assert unrelated == []

    async def test_dispatches_typed_and_slot_events_with_auth_cookie(self, gw):
        gw.ws_frames = [
            {"type": "chat_chunk", "data": {"slot": "s1", "text": "a"}},
            {"type": "chat_chunk", "data": {"slot": "s2", "text": "b"}},
            {"type": "notification", "data": "plain"},
        ]
        mc = _client(gw, token="tok")
        ws = mc.create_ws(reconnect_base_delay=10)
        typed: list[WsEvent] = []
        slot: list[WsEvent] = []
        states: list[tuple[bool, bool]] = []
        ws.on("chat_chunk", typed.append)
        ws.on_slot("s1", "chat_chunk", slot.append)
        ws.on("notification", typed.append)
        ws.on_connection_change(lambda c, r: states.append((c, r)))
        await ws.connect()
        for _ in range(100):
            if (False, False) in states:
                break
            await asyncio.sleep(0.02)
        await ws.disconnect()
        await mc.close()

        assert [e.data.get("text") for e in typed[:2]] == ["a", "b"]
        assert typed[2].data == {"value": "plain"}
        assert [e.data["text"] for e in slot] == ["a"]
        assert states[:2] == [(True, False), (False, False)]
        assert gw.ws_cookies == [f"mc_token_{gw.server.port}=tok"]
        assert gw.ws_origins == [f"http://127.0.0.1:{gw.server.port}"]

    @pytest.mark.parametrize("origin", [None, "http://wrong.example"])
    async def test_stub_rejects_missing_or_wrong_origin(self, gw, origin):
        assert gw.server is not None
        kwargs = {"origin": origin} if origin is not None else {}
        async with aiohttp.ClientSession() as session:
            with pytest.raises(aiohttp.WSServerHandshakeError) as exc:
                await session.ws_connect(gw.server.make_url("/api/ws"), **kwargs)
        assert exc.value.status == 403

    def test_ws_url_follows_the_base_url_scheme(self):
        assert KiroCrewClient(base_url="https://h.example:8443", token="t").create_ws()._ws_url == (
            "wss://h.example:8443/api/ws"
        )
        assert KiroCrewClient(base_url="http://localhost:5476").create_ws()._ws_url == (
            "ws://localhost:5476/api/ws"
        )

    def test_explicit_origin_overrides_the_client_default(self):
        ws = KiroCrewClient().create_ws(origin="https://x.example")
        assert ws._origin == "https://x.example"

    def test_explicit_header_provider_overrides_the_client_default(self):
        get_headers = lambda: {"X-Test": "caller"}  # noqa: E731
        ws = KiroCrewClient(token="client-token").create_ws(get_headers=get_headers)
        assert ws._get_headers is get_headers
        assert ws._get_headers() == {"X-Test": "caller"}

    def test_raw_message_alias_is_not_exposed(self):
        ws = KiroCrewClient().create_ws()
        assert not hasattr(ws, "on_raw_message")
        assert not hasattr(ws, "_raw_msg_listeners")


class TestAppTokenExchangeBackoff:
    """A refused app secret exchange holds the next one.

    An app whose secret went stale must not exchange on every 401, because the
    Gateway writes a security event row for each refusal. The client waits the
    refusal's ``Retry-After``, and at least 1 s doubling to 30 s, before it asks again.
    """

    _TOKEN_PATH = "/api/apps/notes/token"

    @pytest.fixture
    def clock(self, monkeypatch) -> list[float]:
        from kirocrew_client import client as client_mod

        now = [1000.0]
        monkeypatch.setattr(client_mod, "_exchange_holds", {})
        monkeypatch.setattr(client_mod, "_now", lambda: now[0])
        monkeypatch.setenv("KIROCREW_APP_NAME", "notes")
        monkeypatch.setenv("KIROCREW_PROXY_SECRET", "stale")
        return now

    async def test_retry_after_holds_the_next_exchange(self, gw, clock):
        gw.statuses = [429]
        gw.status_headers = {429: {"Retry-After": "60"}}
        gw.responses[("POST", self._TOKEN_PATH)] = {"token": "fresh"}
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
            clock[0] += 59
            with pytest.raises(KiroCrewError) as exc:
                await mc._auto_refresh_token()
            assert exc.value.code == ErrorCode.RATE_LIMITED
            assert "next attempt in 1s" in str(exc.value)
            assert len(gw.requests) == 1, "inside the hold no request is sent"
            clock[0] += 1
            assert await mc.authenticate() is True
            assert mc.token == "fresh"
        assert [r["path"] for r in gw.requests] == [self._TOKEN_PATH] * 2

    async def test_refusals_back_off_until_the_hold_is_idle(self, gw, clock):
        from kirocrew_client import client as client_mod

        gw.statuses = [403, 403, 403, 403, 403]
        gw.responses[("POST", self._TOKEN_PATH)] = {"token": "fresh"}
        async with _client(gw, app_name="notes") as mc:
            holds = []
            for _ in range(3):
                assert await mc.authenticate() is False
                [hold] = client_mod._exchange_holds.values()
                holds.append(hold.not_before - clock[0])
                clock[0] += holds[-1]
            assert holds == [1.0, 2.0, 4.0]
            assert await mc.authenticate() is False
            [hold] = client_mod._exchange_holds.values()
            assert hold.not_before - clock[0] == 8.0
            clock[0] = hold.not_before + client_mod._EXCHANGE_HOLD_IDLE
            assert await mc.authenticate() is False
            [hold] = client_mod._exchange_holds.values()
            assert hold.not_before - clock[0] == 1.0, "an idle hold kept its backoff"

    async def test_a_delayed_grant_keeps_a_newer_hold(self, clock):
        """Two exchanges in flight: a grant that arrives after a refusal keeps its hold."""
        from kirocrew_client import client as client_mod

        first_arrived = asyncio.Event()
        answer_first = asyncio.Event()
        seen: list[str] = []

        async def token(_request: web.Request) -> web.Response:
            if not seen:
                seen.append("first")
                first_arrived.set()
                await asyncio.wait_for(answer_first.wait(), timeout=10)
                return web.json_response({"token": "fresh"})
            seen.append("second")
            return web.json_response(
                {"error": "invalid secret"}, status=403, headers={"Retry-After": "60"}
            )

        app = web.Application()
        app.router.add_post(self._TOKEN_PATH, token)
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        try:
            base = str(server.make_url("")).rstrip("/")
            first = asyncio.ensure_future(client_mod._exchange_app_token(base, "notes", "stale"))
            await asyncio.wait_for(first_arrived.wait(), timeout=10)
            # Bounded: a second exchange that stalls fails here, and ``finally`` then
            # releases the first handler.
            with pytest.raises(KiroCrewError) as refused:
                await asyncio.wait_for(
                    client_mod._exchange_app_token(base, "notes", "stale"), timeout=10
                )
            assert refused.value.status == 403
            answer_first.set()
            assert await asyncio.wait_for(first, timeout=10) == "fresh"
            clock[0] += 59
            with pytest.raises(KiroCrewError) as held:
                await client_mod._exchange_app_token(base, "notes", "stale")
            assert held.value.code == ErrorCode.RATE_LIMITED, "the late grant cleared the hold"
        finally:
            answer_first.set()
            await server.close()
        assert seen == ["first", "second"]

    async def test_a_server_error_holds_nothing(self, gw, clock):
        from kirocrew_client import client as client_mod

        gw.statuses = [503]
        gw.responses[("POST", self._TOKEN_PATH)] = {"token": "fresh"}
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
            assert client_mod._exchange_holds == {}, "a 5xx says nothing about the secret"
            assert await mc.authenticate() is True
        assert [r["path"] for r in gw.requests] == [self._TOKEN_PATH] * 2

    async def test_a_new_client_shares_the_hold_and_a_new_secret_skips_it(
        self, gw, clock, monkeypatch
    ):
        gw.statuses = [403]
        gw.responses[("POST", self._TOKEN_PATH)] = {"token": "fresh"}
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
        assert len(gw.requests) == 1

        monkeypatch.setenv("KIROCREW_PROXY_SECRET", "rotated")
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is True
        assert len(gw.requests) == 2

    async def test_a_retired_secret_hold_is_forgotten_at_the_next_refusal(
        self, gw, clock, monkeypatch
    ):
        """A replaced secret's idle hold does not stay, and a grant changes no hold."""
        from kirocrew_client import client as client_mod

        gw.statuses = [403, 403, 200, 403]
        gw.responses[("POST", self._TOKEN_PATH)] = {"token": "fresh"}
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
        base = str(gw.server.make_url("")).rstrip("/")
        stale = client_mod._exchange_key(base, "notes", "stale")
        assert list(client_mod._exchange_holds) == [stale]
        monkeypatch.setenv("KIROCREW_PROXY_SECRET", "rotated")
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
        assert len(client_mod._exchange_holds) == 2

        clock[0] += 2 * client_mod._EXCHANGE_MAX_WAIT
        monkeypatch.setenv("KIROCREW_PROXY_SECRET", "rotated-again")
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is True
        assert client_mod._exchange_holds == {}, "an idle retired hold stayed after a grant"

        monkeypatch.setenv("KIROCREW_PROXY_SECRET", "rotated-a-third-time")
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
        third = client_mod._exchange_key(base, "notes", "rotated-a-third-time")
        assert list(client_mod._exchange_holds) == [third]

    async def test_a_retired_secret_hold_goes_while_its_replacement_is_refused(
        self, gw, clock, monkeypatch
    ):
        """A replacement that is refused again keeps a hold that is not idle, and the
        retired secret's idle hold must still go at that refusal."""
        from kirocrew_client import client as client_mod

        gw.statuses = [403, 403, 403]
        gw.status_headers = {403: {"Retry-After": "60"}}
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
        base = str(gw.server.make_url("")).rstrip("/")
        holds = client_mod._exchange_holds
        stale = client_mod._exchange_key(base, "notes", "stale")
        rotated = client_mod._exchange_key(base, "notes", "rotated")
        clock[0] = holds[stale].not_before + client_mod._EXCHANGE_HOLD_IDLE - 60
        monkeypatch.setenv("KIROCREW_PROXY_SECRET", "rotated")
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
        assert set(holds) == {stale, rotated}

        clock[0] = holds[rotated].not_before
        assert clock[0] - holds[stale].not_before >= client_mod._EXCHANGE_HOLD_IDLE
        async with _client(gw, app_name="notes") as mc:
            assert await mc.authenticate() is False
        assert len(gw.requests) == 3
        assert list(holds) == [rotated], "the retired secret's idle hold stayed"

    async def test_refusals_on_two_threads_forget_an_idle_hold_once(self, clock, monkeypatch):
        """Clients on two event-loop threads share the holds, so one waits for the other.

        The first refusal's prune snapshots the table, then lets a refusal on another
        thread run. That refusal must wait for the lock and must not remove the idle
        hold between the snapshot and the first refusal's own removal.
        """
        from kirocrew_client import client as client_mod

        class Refused:
            """A session whose every exchange is a 403 with ``Retry-After: 60``."""

            ok = False
            status = 403
            headers = {"Retry-After": "60"}

            async def __aenter__(self) -> Refused:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

            def post(self, *_args: object, **_kwargs: object) -> Refused:
                return self

        moved_on = threading.Event()

        class WatchedLock:
            """The table lock, which tells the test when another thread waits for it."""

            def __init__(self) -> None:
                self._lock = threading.Lock()

            def __enter__(self) -> None:
                if not self._lock.acquire(blocking=False):
                    moved_on.set()
                    self._lock.acquire()

            def __exit__(self, *_exc: object) -> None:
                self._lock.release()

        rival: list[BaseException] = []

        def refuse_on_another_loop() -> None:
            try:
                asyncio.run(client_mod._exchange_app_token("gw", "notes", "other"))
            except BaseException as exc:  # noqa: BLE001 - the test reads its type
                rival.append(exc)
            finally:
                moved_on.set()

        other = threading.Thread(target=refuse_on_another_loop, daemon=True)
        snapped: list[bool] = []

        class Holds(dict):
            """The hold table. Its first snapshot lets the other thread run."""

            def items(self):  # type: ignore[override]
                taken = list(super().items())
                if not snapped:
                    snapped.append(True)
                    other.start()
                    assert moved_on.wait(timeout=10), "the other thread neither ran nor waited"
                return taken

        retired = client_mod._exchange_key("gw", "notes", "retired")
        holds = Holds(
            {retired: client_mod._ExchangeHold(1, clock[0] - 2 * client_mod._EXCHANGE_MAX_WAIT)}
        )
        monkeypatch.setattr(client_mod, "_exchange_holds", holds)
        monkeypatch.setattr(client_mod, "_exchange_holds_lock", WatchedLock(), raising=False)
        monkeypatch.setattr(client_mod.aiohttp, "ClientSession", Refused)

        with pytest.raises(KiroCrewError) as refused:
            await client_mod._exchange_app_token("gw", "notes", "stale")
        other.join(timeout=10)
        assert not other.is_alive()
        assert refused.value.status == 403
        [error] = rival
        assert isinstance(error, KiroCrewError) and error.status == 403, repr(error)
        assert set(holds) == {
            client_mod._exchange_key("gw", "notes", "stale"),
            client_mod._exchange_key("gw", "notes", "other"),
        }

    def test_the_hold_table_is_bounded_and_drops_the_earliest_deadline(self, clock, monkeypatch):
        from kirocrew_client import client as client_mod

        monkeypatch.setattr(client_mod, "_EXCHANGE_MAX_HOLDS", 2)
        for name, wait in (("a", 50.0), ("b", 10.0), ("c", 30.0)):
            client_mod._hold_for(("gw", name, "x")).not_before = clock[0] + wait
        assert sorted(k[1] for k in client_mod._exchange_holds) == ["a", "c"]

    async def test_a_request_refused_inside_the_hold_sends_no_exchange(self, gw, clock):
        gw.statuses = [401, 429, 401]
        gw.status_headers = {429: {"Retry-After": "60"}}
        async with _client(gw, app_name="notes") as mc:
            for _ in range(2):
                with pytest.raises(KiroCrewError) as exc:
                    await mc.get_status()
                assert exc.value.code == ErrorCode.AUTH_EXPIRED
        assert [r["path"] for r in gw.requests] == [
            "/api/status",
            self._TOKEN_PATH,
            "/api/status",
        ]

    async def test_a_late_refusal_keeps_the_longer_hold(self, clock):
        """Two exchanges in flight: a 403 that arrives after a 429 must not shorten it."""
        from kirocrew_client import client as client_mod

        first_arrived = asyncio.Event()
        answer_first = asyncio.Event()
        seen: list[str] = []

        async def token(_request: web.Request) -> web.Response:
            if not seen:
                seen.append("first")
                first_arrived.set()
                await asyncio.wait_for(answer_first.wait(), timeout=10)
                return web.json_response({"error": "invalid secret"}, status=403)
            seen.append("second")
            return web.json_response(
                {"error": "invalid secret"}, status=429, headers={"Retry-After": "60"}
            )

        app = web.Application()
        app.router.add_post(self._TOKEN_PATH, token)
        server = TestServer(app, host="127.0.0.1")
        await server.start_server()
        try:
            base = str(server.make_url("")).rstrip("/")
            first = asyncio.ensure_future(client_mod._exchange_app_token(base, "notes", "stale"))
            await asyncio.wait_for(first_arrived.wait(), timeout=10)
            # Bounded: a second exchange that stalls fails here, and ``finally`` then
            # releases the first handler.
            with pytest.raises(KiroCrewError) as second:
                await asyncio.wait_for(
                    client_mod._exchange_app_token(base, "notes", "stale"), timeout=10
                )
            # A sent exchange fails with the same code for every status.
            assert (second.value.status, second.value.code) == (429, ErrorCode.AUTH_EXPIRED)
            answer_first.set()
            with pytest.raises(KiroCrewError) as late:
                await asyncio.wait_for(first, timeout=10)
            assert late.value.status == 403
        finally:
            answer_first.set()
            await server.close()
        assert seen == ["first", "second"]
        [hold] = client_mod._exchange_holds.values()
        assert hold.not_before - clock[0] == 60.0, "the late 403 shortened the 429's hold"

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (None, 0.0),
            ("", 0.0),
            ("60", 60.0),
            ("1.5", 1.5),
            ("86400", 300.0),
            ("-1", 0.0),
            ("inf", 0.0),
            ("nan", 0.0),
            ("soon", 0.0),
            # Only delta-seconds are read, so an HTTP date is no wait.
            ("Wed, 21 Oct 2015 07:28:00 GMT", 0.0),
        ],
    )
    def test_retry_after_is_read_as_bounded_seconds(self, raw, expected):
        from kirocrew_client import client as client_mod

        assert client_mod._retry_after_secs(raw) == expected
