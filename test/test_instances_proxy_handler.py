"""``api_instances_proxy``: the policy gates and the redaction of peer replies."""

from __future__ import annotations

import contextlib
import json
import types

import pytest
from body_stream_helpers import BodyStreamPayload
from instances_helpers import _body, _enable, _FakeReq, _State
from redaction_structured_cases import ALNUM, synth

_ROOM_POST = "api/channels/ch-1/messages"

# UTF-7 spells `t` as `+AHQ-`, so a crew decoding this with the declared charset
# reads a `thread_id` that `json.loads` on the raw bytes never sees.
_UTF7_JSON = "application/json; charset=utf-7"
_UTF7_THREAD_REPLY = b'{"content":"hi","+AHQ-hread_id":"m1"}'


def _json_bytes(obj) -> bytes:
    return json.dumps(obj).encode()


class TestProxyHandlerPolicy:
    """api_instances_proxy — the policy gates in front of the carrier.

    The streaming pump itself needs a real transport (StreamResponse.prepare),
    so it is exercised live against a connected peer; every DECISION the
    handler makes before the pump is covered here.
    """

    def _req(self, tmp_path, monkeypatch, *, path, method="GET", manager="stub", enabled=True):
        _enable(tmp_path, monkeypatch, enabled=enabled)
        # The proxy requires the positively-identified OWNER (same bar as
        # federated search); the fake request has no real token subject, so
        # satisfy the gate explicitly. The deny path has its own test below.
        from kiro_crew.dashboard.handlers import source_providers as sp

        monkeypatch.setattr(sp, "is_owner_dashboard_request", lambda r: True)
        from kiro_crew.instances.registry import InstancesRegistry

        reg = InstancesRegistry(path=tmp_path / "instances.json")
        state = _State(reg, manager if manager != "stub" else object())
        req = _FakeReq(state, match={"id": "cd-1", "path": path})
        req.method = method
        return req

    @pytest.mark.asyncio
    async def test_client_disconnect_midstream_does_not_write_after_reset(
        self, tmp_path, monkeypatch
    ):
        """A browser that drops mid-stream must not produce a SECOND write.

        After `ConnectionResetError` the handler returns; a `write_eof()` on the dead
        transport would raise again and crash the request.
        """
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        writes: list[str] = []

        class _Resp:
            def __init__(self):
                self.headers: dict = {}

            async def prepare(self, request):
                return None

            async def write(self, chunk):
                writes.append("write")
                raise ConnectionResetError("client went away")

            async def write_eof(self):
                writes.append("write_eof")  # must never happen after the reset
                raise ConnectionResetError("transport is gone")

        async def _chunks():
            yield b"data: hello\n\n"

        class _Mgr:
            @contextlib.asynccontextmanager
            async def proxy_request(self, iid, method, path, **kwargs):
                yield types.SimpleNamespace(
                    status=200,
                    headers={"Content-Type": "text/event-stream"},
                    content=types.SimpleNamespace(iter_any=_chunks),
                )

        from kiro_crew.dashboard import handlers_instances as hi

        req = self._req(tmp_path, monkeypatch, path="api/chat/stream", manager=_Mgr())
        req.body_exists = False
        monkeypatch.setattr(hi.web, "StreamResponse", lambda **kw: _Resp())
        # Must not raise: the disconnect is terminal, not a crash.
        await api_instances_proxy(req)
        assert writes == ["write"]  # no write_eof on the dead transport

    @pytest.mark.asyncio
    async def test_a_read_the_crew_does_not_answer_while_this_hub_restarts_it(
        self, tmp_path, monkeypatch
    ):
        """A GET gets ``proxy_peer_restarting`` in the hub's own restart window.

        A write keeps the 502: no answer does not prove the crew never acted on it.
        """
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy
        from kiro_crew.instances.ssh_tunnel_manager import ProxyRequestError

        class _Mgr:
            @contextlib.asynccontextmanager
            async def proxy_request(self, iid, method, path, **kwargs):
                raise ProxyRequestError(
                    "proxy_peer_unreachable", "peer did not answer (ClientOSError)", http_status=502
                )
                yield  # pragma: no cover

            def restart_in_progress(self, iid):
                return iid == "cd-1"

        answers = []
        for method in ("GET", "POST"):
            req = self._req(
                tmp_path, monkeypatch, path="api/chat/folders", method=method, manager=_Mgr()
            )
            req.body_exists = False
            resp = await api_instances_proxy(req)
            answers.append((method, resp.status, _body(resp)["code"]))

        assert answers == [
            ("GET", 503, "proxy_peer_restarting"),
            ("POST", 502, "proxy_peer_unreachable"),
        ]

    @pytest.mark.asyncio
    async def test_non_owner_identity_is_refused(self, tmp_path, monkeypatch):
        """A Slack-minted dashboard identity passes _guard but must NOT reach
        the peer: the proxy executes with the owner's manager-held credential."""
        from kiro_crew.dashboard.handlers import source_providers as sp
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path="api/chat/slots")
        monkeypatch.setattr(sp, "is_owner_dashboard_request", lambda r: False)
        monkeypatch.setattr(sp, "stale_owner_session_response", lambda r: None)
        resp = await api_instances_proxy(req)
        assert resp.status == 403
        assert _body(resp)["code"] == "owner_only"

    @pytest.mark.asyncio
    async def test_disabled_feature_is_403(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path="api/chat/slots", enabled=False)
        resp = await api_instances_proxy(req)
        assert resp.status == 403

    @pytest.mark.asyncio
    async def test_traversal_is_refused_before_any_url_is_built(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path="api/../etc/passwd")
        resp = await api_instances_proxy(req)
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_non_api_path_is_refused(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path="assets/main.js")
        resp = await api_instances_proxy(req)
        assert resp.status == 400
        assert _body(resp)["code"] == "proxy_path_denied"

    @pytest.mark.asyncio
    async def test_peer_instances_plane_is_refused_no_chaining(self, tmp_path, monkeypatch):
        """The allowlist subsumes the old explicit deny: `api/instances` is not
        an allowed prefix, so one hub still cannot chain through a peer into a
        third machine's SSH control plane."""
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path="api/instances/other/proxy/api/status")
        resp = await api_instances_proxy(req)
        assert resp.status == 400
        assert _body(resp)["code"] == "proxy_path_denied"

    @pytest.mark.asyncio
    async def test_peer_token_route_is_refused_with_denied_shape(self, tmp_path, monkeypatch):
        """A peer's credential-minting route must never be proxied: its JSON
        reply passes the content-type gate, so a deny-only policy would carry
        a minted peer token back through the hub in-band. The allowlist is the
        no-remote-credential-on-hub invariant, pinned here rather than in prose."""
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path="api/token/local")
        resp = await api_instances_proxy(req)
        assert resp.status == 400
        assert _body(resp)["code"] == "proxy_path_denied"

    @pytest.mark.parametrize(
        "raw",
        [
            "api/token/local",  # GET /api/token/local mints a dashboard token
            "api/apps/someapp/token",  # POST /api/apps/{name}/token
            "api/webhooks/tokens",  # POST /api/webhooks/tokens
            "api/status",  # harmless, but not part of the chat surface either
            "api",  # the bare prefix names no endpoint
            "api/chatx/slots",  # allowed prefix must match whole segments
        ],
    )
    def test_paths_outside_the_chat_allowlist_are_refused(self, raw):
        """The vet policy is a positive prefix allowlist (`api/chat` today):
        anything the feature never asked for is refused by default instead of
        proxied silently — including every future sensitive peer endpoint."""
        from kiro_crew.dashboard.handlers_instances import (
            _PROXY_PATH_DENIED_REASON,
            _proxy_canonical_path,
        )

        path, reason = _proxy_canonical_path(raw, "GET")
        assert path == ""
        assert reason == _PROXY_PATH_DENIED_REASON

    def test_a_segment_with_a_trailing_newline_is_refused(self):
        from kiro_crew.dashboard.handlers_instances import _proxy_canonical_path

        path, reason = _proxy_canonical_path("api/chat/abc%0a", "GET")
        assert path == ""
        assert reason == "illegal character in path segment"

    def test_bare_chat_prefix_itself_is_forwarded(self):
        """`POST /api/chat` is the primary send route the feature rides on —
        the prefix itself must pass, not only paths strictly beneath it."""
        from kiro_crew.dashboard.handlers_instances import _proxy_canonical_path

        assert _proxy_canonical_path("api/chat", "GET") == ("api/chat", "")
        assert _proxy_canonical_path("/api/chat/", "GET") == ("api/chat", "")

    def test_event_stream_prefix_is_forwarded(self):
        """`GET /api/stream` is the out-of-turn half of the chat view: the peer's
        own SSE broadcast, carrying session-list and slot-state changes while the
        per-turn reply streams back from `api/chat`. It is a leaf endpoint, so
        the bare prefix is the whole surface this row grants."""
        from kiro_crew.dashboard.handlers_instances import _proxy_canonical_path

        assert _proxy_canonical_path("api/stream", "GET") == ("api/stream", "")
        assert _proxy_canonical_path("/api/stream/", "GET") == ("api/stream", "")

    @pytest.mark.parametrize(
        "raw",
        [
            "api/ws",  # the SSE sibling: an upgrade cannot cross this proxy
            "api/ws/stt",
            "api/streaming",  # whole-segment match, not a string prefix
            "api/stream-x",
            "api/file-stream",  # a DIFFERENT endpoint that merely ends in stream
        ],
    )
    def test_stream_row_does_not_admit_its_neighbours(self, raw):
        """The row is `("api", "stream")` — whole segments, nothing adjacent.

        `api/ws` is the one to keep refused on purpose: it is the same event bus
        over WebSocket, and admitting it would require a `101 Switching
        Protocols` to pass the reply content-type gate that exists to stop a peer
        serving active content onto the authenticated hub origin.
        """
        from kiro_crew.dashboard.handlers_instances import (
            _PROXY_PATH_DENIED_REASON,
            _proxy_canonical_path,
        )

        path, reason = _proxy_canonical_path(raw, "GET")
        assert path == ""
        assert reason == _PROXY_PATH_DENIED_REASON

    def test_allowlist_constant_is_pinned_exactly(self):
        """Widening the proxied surface must be a REVIEWED act: this pins the
        constant's exact value, so adding a row fails here until the test is
        updated alongside it. The shape floor (every row >= 2 segments, rooted
        at `api`) guards the fail-open edits an exact pin alone would also
        catch — kept separate so the failure message names the broken
        invariant."""
        from kiro_crew.dashboard.handlers_instances import _PROXY_ALLOWED_PREFIXES

        assert _PROXY_ALLOWED_PREFIXES == (("api", "chat"), ("api", "stream"))
        for prefix in _PROXY_ALLOWED_PREFIXES:
            # An empty row prefix-matches EVERYTHING and a one-segment row
            # restores the whole peer /api/ surface; both must be impossible.
            assert len(prefix) >= 2
            assert prefix[0] == "api"
            assert all(isinstance(seg, str) and seg for seg in prefix)
        # The rooms are three exact (method, shape) rows, never a prefix grant
        # under `api/channels`: list, read and post, nothing else.
        from kiro_crew.dashboard.handlers_instances import (
            _PROXY_ALLOWED_ROUTES,
            _PROXY_ROUTE_RESERVED_SEGMENTS,
        )

        assert _PROXY_ALLOWED_ROUTES == (
            ("GET", ("api", "channels")),
            ("GET", ("api", "channels", "*")),
            ("POST", ("api", "channels", "*", "messages")),
            # The crew's Smart notification inbox: its read, the answers it names, and
            # taking an item off it.
            ("GET", ("api", "notifications", "inbox")),
            ("POST", ("api", "notifications", "inbox", "dismiss")),
            ("POST", ("api", "notifications", "ack")),
            ("POST", ("api", "notifications", "mute")),
            ("DELETE", ("api", "notifications")),
            ("POST", ("api", "ask-question", "*", "answer")),
            ("POST", ("api", "approvals", "*", "approve")),
            ("POST", ("api", "approvals", "*", "reject_once")),
            ("POST", ("api", "crons", "*", "ack")),
        )
        # The crew's fixed siblings of the room id, which `*` never stands for.
        assert _PROXY_ROUTE_RESERVED_SEGMENTS == ("presets",)

    def test_malformed_allowlist_row_fails_closed(self, monkeypatch):
        """Even if a bad edit ships an empty or one-segment row, the vet must
        not widen: rows shallower than two segments are ignored, so the
        policy degrades to refusing more, never to forwarding more."""
        from kiro_crew.dashboard import handlers_instances as hi

        monkeypatch.setattr(hi, "_PROXY_ALLOWED_PREFIXES", ((), ("api",)))
        path, reason = hi._proxy_canonical_path("api/token/local", "GET")
        assert path == ""
        assert reason

    @pytest.mark.parametrize(
        "raw",
        [
            "api/%2e%2e/api/instances/x",  # one layer: the router already decoded one
            "api/%252e%252e/api/instances/x",  # two layers
            "api/%25252e%25252e/api/instances/x",  # three
            "api/..%2fapi%2finstances/x",  # encoded separator, raw dots
            "api/%2e%2e%2fapi%2finstances/x",  # both encoded
        ],
    )
    def test_encoded_traversal_cannot_reach_the_control_plane(self, raw):
        """Every encoding depth resolves to the SAME refusal.

        The path is decoded to a fixed point before vetting, since the peer resolves the
        fully-decoded form (`%252e%252e` -> `..`). Parametrized over depth for that reason.
        """
        from kiro_crew.dashboard.handlers_instances import _proxy_canonical_path

        path, reason = _proxy_canonical_path(raw, "GET")
        assert path == ""
        assert reason

    def test_canonical_path_is_rebuilt_from_vetted_segments(self):
        """The forwarded path is constructed, not merely approved: a caller
        cannot get one string past the policy and a different one onto the
        wire."""
        from kiro_crew.dashboard.handlers_instances import _proxy_canonical_path

        assert _proxy_canonical_path("/api/chat/slots/", "GET") == ("api/chat/slots", "")
        assert _proxy_canonical_path("api/%63hat/slots", "GET") == ("api/chat/slots", "")
        # `instances` only matters as the FIRST segment under api/ — a session
        # or resource that merely contains the word is still reachable.
        assert _proxy_canonical_path("api/chat/instances", "GET") == ("api/chat/instances", "")

    @pytest.mark.parametrize(
        "raw,expect",
        [
            ("api//chat", "empty path segment"),
            ("api/chat%00/x", "illegal character in path segment"),
            ("api/ch at/x", "illegal character in path segment"),
            ("api/%zz/x", "malformed percent-encoding in path"),
            ("api/.../x", "path traversal"),
        ],
    )
    def test_only_plainly_named_segments_are_forwarded(self, raw, expect):
        from kiro_crew.dashboard.handlers_instances import _proxy_canonical_path

        path, reason = _proxy_canonical_path(raw, "GET")
        assert path == ""
        assert reason == expect

    @pytest.mark.asyncio
    async def test_disallowed_method_is_405(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path="api/chat/slots", method="OPTIONS")
        resp = await api_instances_proxy(req)
        assert resp.status == 405

    @pytest.mark.asyncio
    async def test_missing_manager_is_503(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path="api/chat/slots", manager=None)
        resp = await api_instances_proxy(req)
        assert resp.status == 503

    @pytest.mark.asyncio
    async def test_hub_token_is_stripped_from_forwarded_query(self, tmp_path, monkeypatch):
        """The browser's ?token= is the HUB's credential — it must never
        cross the tunnel (a peer receiving it holds a replayable credential
        for this gateway)."""
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        captured: dict = {}

        class _Mgr:
            @contextlib.asynccontextmanager
            async def proxy_request(self, iid, method, path, **kwargs):
                captured.update(kwargs)
                # Refused content type short-circuits before StreamResponse.prepare,
                # so the handler stays testable without a real transport.
                yield types.SimpleNamespace(status=200, headers={"Content-Type": "text/html"})

        req = self._req(tmp_path, monkeypatch, path="api/chat/slots", manager=_Mgr())
        req.query = {"token": "HUB_SECRET", "limit": "5"}
        req.body_exists = False
        resp = await api_instances_proxy(req)
        assert captured["params"] == {"limit": "5"}  # token stripped
        # ... and the HTML reply was refused (content-type gate).
        assert resp.status == 502
        assert _body(resp)["code"] == "proxy_content_type_refused"

    @pytest.mark.asyncio
    async def test_error_bodies_carry_machine_readable_codes(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path="assets/x.js")
        assert _body(await api_instances_proxy(req))["code"] == "proxy_path_denied"
        req = self._req(tmp_path, monkeypatch, path="api/chat/slots", method="OPTIONS")
        assert _body(await api_instances_proxy(req))["code"] == "proxy_method_not_allowed"
        req = self._req(tmp_path, monkeypatch, path="api/chat/slots", manager=None)
        assert _body(await api_instances_proxy(req))["code"] == "instances_manager_unavailable"

    # The hub's view of a crew's rooms: the three exact rows admit their own
    # method on their own shape and nothing else. A request that passes the path
    # fence reaches the manager check, so with no manager it answers 503; one the
    # fence refuses answers 400 `proxy_path_denied` before that.
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method,raw,admitted",
        [
            ("GET", "api/channels", True),
            ("GET", "api/channels/ch-1", True),
            ("POST", "api/channels/ch-1/messages", True),
            ("DELETE", "api/channels/ch-1", False),
            ("POST", "api/channels", False),
            ("PUT", "api/channels/ch-1/messages", False),
            ("GET", "api/channels/ch-1/messages", False),
            ("PATCH", "api/channels/ch-1", False),
            ("POST", "api/channels/ch-1", False),
            # The existing prefix rows keep admitting every method they admit today.
            *(
                (m, p, True)
                for p in ("api/chat", "api/chat/slots", "api/stream")
                for m in ("GET", "POST", "PUT", "PATCH", "DELETE")
            ),
        ],
    )
    async def test_room_rows_admit_their_own_method_only(
        self, tmp_path, monkeypatch, method, raw, admitted
    ):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        req = self._req(tmp_path, monkeypatch, path=raw, method=method, manager=None)
        resp = await api_instances_proxy(req)
        if admitted:
            assert resp.status == 503, _body(resp)
        else:
            assert resp.status == 400
            assert _body(resp)["code"] == "proxy_path_denied"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "method,raw",
        [
            ("POST", "api/channels"),
            ("DELETE", "api/channels/ch-1"),
            ("POST", "api/channels/ch-1/clear-context"),
            ("POST", "api/channels/ch-1/agents"),
            ("PATCH", "api/channels/ch-1/agents/a-1"),
            ("DELETE", "api/channels/ch-1/agents/a-1"),
            ("POST", "api/channels/ch-1/agents/a-1/wake"),
            ("POST", "api/channels/ch-1/agents/a-1/approve"),
            ("POST", "api/channels/weixin/qr/start"),
            ("POST", "api/channels/whatsapp/qr/start"),
            ("GET", "api/channels/weixin/qr/status"),
            ("GET", "api/channels/whatsapp/qr/status"),
            ("POST", "api/channels/whatsapp/unlink"),
            # A fixed sibling of the room id, not a room read.
            ("GET", "api/channels/presets"),
            # An encoded separator decodes into an extra segment, so the shape no
            # longer matches: `*` is one vetted segment, never several.
            ("POST", "api/channels/x%2Fagents"),
            ("POST", "api/channels/x%2Fagents/messages"),
        ],
    )
    async def test_every_other_room_route_stays_on_the_crew(
        self, tmp_path, monkeypatch, method, raw
    ):
        """Closing a room, member changes, a room approval and the WhatsApp and
        Weixin setup routes are refused, with the reason naming every row."""
        from kiro_crew.dashboard.handlers_instances import (
            _PROXY_PATH_DENIED_REASON,
            api_instances_proxy,
        )

        req = self._req(tmp_path, monkeypatch, path=raw, method=method, manager=None)
        resp = await api_instances_proxy(req)
        assert resp.status == 400
        body = _body(resp)
        assert body["code"] == "proxy_path_denied"
        assert body["error"] == _PROXY_PATH_DENIED_REASON
        for row in ("GET api/channels", "GET api/channels/*", "POST api/channels/*/messages"):
            assert row in body["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "raw,content_type,body,forwarded",
        [
            (_ROOM_POST, "", _json_bytes({"content": "hi", "thread_id": "m1"}), None),
            (_ROOM_POST, "", _json_bytes(["hi"]), None),
            (
                _ROOM_POST,
                "",
                _json_bytes({"content": "hi"}),
                (_json_bytes({"content": "hi"}), "application/json"),
            ),
            (
                _ROOM_POST,
                "",
                _json_bytes({"content": "hi", "thread_id": None}),
                (_json_bytes({"content": "hi", "thread_id": None}), "application/json"),
            ),
            # A UTF-7 thread reply goes on only as the object the hub vetted.
            (
                _ROOM_POST,
                _UTF7_JSON,
                _UTF7_THREAD_REPLY,
                (_json_bytes({"content": "hi", "+AHQ-hread_id": "m1"}), "application/json"),
            ),
            # Only the room post is vetted: a chat body and its content type are
            # forwarded as they are.
            (
                "api/chat/slots",
                "",
                _json_bytes({"content": "hi", "thread_id": "m1"}),
                (_json_bytes({"content": "hi", "thread_id": "m1"}), ""),
            ),
            (
                "api/chat/slots",
                _UTF7_JSON,
                _UTF7_THREAD_REPLY,
                (_UTF7_THREAD_REPLY, _UTF7_JSON),
            ),
        ],
    )
    async def test_a_room_post_through_the_proxy_is_top_level_only(
        self, tmp_path, monkeypatch, raw, content_type, body, forwarded
    ):
        """A thread reply is outside the hub's room scope, so a room post whose
        body names a ``thread_id`` (or cannot be read for one) never reaches the
        crew; a top-level post is forwarded as the object the hub vetted, as
        ``application/json``, never as the client's bytes under its charset."""
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        sent: list = []

        class _Mgr:
            @contextlib.asynccontextmanager
            async def proxy_request(self, iid, method, path, **kwargs):
                sent.append((method, path, kwargs["data"], kwargs["content_type"]))
                # Refused content type short-circuits before StreamResponse.prepare.
                yield types.SimpleNamespace(status=200, headers={"Content-Type": "text/html"})

        req = self._req(tmp_path, monkeypatch, path=raw, method="POST", manager=_Mgr())
        if content_type:
            req.headers = {"Content-Type": content_type}
        req.body_exists = True
        req.content = BodyStreamPayload(body)
        resp = await api_instances_proxy(req)
        if forwarded is not None:
            assert sent == [("POST", raw, *forwarded)]
        else:
            assert sent == []
            assert resp.status == 400
            assert _body(resp)["code"] == "proxy_thread_reply_denied"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["approve", "reject_once"])
    @pytest.mark.parametrize(
        "query,forwarded",
        [
            ({"origin": "coordinator", "slot": "s1", "instance": "i1"}, True),
            ({"origin": "coordinator", "slot": "", "instance": "i1"}, True),
            ({}, False),
            ({"origin": "native", "slot": "s1", "instance": "i1"}, False),
            ({"origin": "coordinator", "instance": "i1"}, False),
            ({"origin": "coordinator", "slot": "s1", "instance": ""}, False),
        ],
    )
    async def test_a_proxied_approval_covers_the_one_named_call(
        self, tmp_path, monkeypatch, action, query, forwarded
    ):
        """The crew reads a session-wide yes from the body, so the body is never the
        client's; without a target the id could name a later request."""
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        sent: list = []

        class _Mgr:
            @contextlib.asynccontextmanager
            async def proxy_request(self, iid, method, path, **kwargs):
                sent.append((method, path, kwargs["params"], kwargs["data"]))
                yield types.SimpleNamespace(status=200, headers={"Content-Type": "text/html"})

        raw = f"api/approvals/a1/{action}"
        req = self._req(tmp_path, monkeypatch, path=raw, method="POST", manager=_Mgr())
        req.query = query
        req.body_exists = True
        req.content = BodyStreamPayload(_json_bytes({"scope": "session"}))
        resp = await api_instances_proxy(req)
        if forwarded:
            assert sent == [("POST", raw, query, b"{}")]
        else:
            assert sent == []
            assert resp.status == 400
            assert _body(resp)["code"] == "proxy_approval_denied"

    @pytest.mark.asyncio
    async def test_exact_rows_reach_only_the_room_and_inbox_handlers(self, tmp_path, monkeypatch):
        """Walk the LIVE dashboard router: every registered route whose method and
        path the exact rows admit is a room read/post or an inbox answer handler, so a
        route added later under one of the shapes fails here until it is decided."""
        # The router build the pane-route-class pins walk (`_live_routes` there).
        from test_dashboard_server_startup_coverage import _dashboard

        from kiro_crew.dashboard import server
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        live_tmp = tmp_path / "live"
        live_tmp.mkdir()
        monkeypatch.delenv("KIROCREW_DEV_MODE", raising=False)
        monkeypatch.setattr(server, "_DIST_DIR", live_tmp / "no-dist")
        handlers: dict[tuple[str, str], str] = {}
        async with _dashboard(live_tmp, monkeypatch) as (runner, _state, _spies):
            for route in runner.app.router.routes():
                if route.resource is None or route.method in ("HEAD", "OPTIONS", "*"):
                    continue
                handlers[(route.method, route.resource.canonical)] = getattr(
                    route.handler, "__name__", ""
                )
        proxy_tmp = tmp_path / "proxy"
        proxy_tmp.mkdir()
        admitted: dict[str, str] = {}
        for (method, canonical), name in sorted(handlers.items()):
            # One sample segment per path variable: the shape a browser call takes.
            # One handler decides every approval action, so its sample is one the rows admit.
            samples = {"{action}": "approve"}
            sample = "/".join(
                samples.get(seg, "x1") if seg.startswith("{") else seg
                for seg in canonical.strip("/").split("/")
            )
            if sample.split("/")[:2] in (["api", "chat"], ["api", "stream"]):
                continue  # the prefix rows, pinned above
            req = self._req(proxy_tmp, monkeypatch, path=sample, method=method, manager=None)
            if (await api_instances_proxy(req)).status != 400:
                admitted[f"{method} {canonical}"] = name
        assert set(admitted.values()) == {
            "api_channels_list",
            "api_channel_get",
            "api_channel_post",
            # The crew's Smart notification inbox and what answers it.
            "_lazy_notification_inbox",
            "api_notification_inbox_dismiss",
            "api_notification_mute",
            "api_notification_ack",
            "api_notification_delete",
            "api_ask_question_answer",
            "api_approval_resolve",
            "api_cron_ack",
        }, admitted


class TestProxyRedactsPeerReplies:
    """The window renders peer text straight from the proxy, so the proxy is
    the read-path redaction point: a credential the peer emits never reaches
    the browser, in a JSON body or in an SSE frame."""

    # A synthetic Google API key by its published format; it starts with "A" so
    # ``\u0041`` can spell its first character. A bare 40-character AWS-shaped
    # run is no credential by itself.
    SECRET = "AIza" + synth(35, ALNUM, 11)

    def _req(self, tmp_path, monkeypatch, *, path, chunks, content_type):
        _enable(tmp_path, monkeypatch)
        from kiro_crew.dashboard.handlers import source_providers as sp

        monkeypatch.setattr(sp, "is_owner_dashboard_request", lambda r: True)
        from kiro_crew.instances.registry import InstancesRegistry

        async def _iter():
            for c in chunks:
                yield c

        class _Mgr:
            @contextlib.asynccontextmanager
            async def proxy_request(self, iid, method, path, **kwargs):
                yield types.SimpleNamespace(
                    status=200,
                    headers={"Content-Type": content_type},
                    content=types.SimpleNamespace(iter_any=_iter),
                )

        reg = InstancesRegistry(path=tmp_path / "instances.json")
        req = _FakeReq(_State(reg, _Mgr()), match={"id": "cd-1", "path": path})
        req.method = "GET"
        req.body_exists = False
        return req

    def test_every_forwarded_content_type_has_a_redaction_path(self):
        """The proxy redacts JSON and SSE only, so it may forward nothing else:
        a third allowed type would reach the window unredacted."""
        from kiro_crew.dashboard.handlers_instances import _PROXY_RESP_ALLOW_CONTENT_TYPES

        assert _PROXY_RESP_ALLOW_CONTENT_TYPES == frozenset(
            {"application/json", "text/event-stream"}
        )

    @pytest.mark.asyncio
    async def test_json_body_strings_are_redacted(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        doc = {"messages": [{"role": "assistant", "content": f"key {self.SECRET} here"}]}
        raw = json.dumps(doc).encode()
        # Split mid-secret: the proxy must redact the whole document, not chunks.
        req = self._req(
            tmp_path,
            monkeypatch,
            path="api/chat/slots/s1",
            chunks=[raw[:20], raw[20:]],
            content_type="application/json",
        )
        resp = await api_instances_proxy(req)
        assert resp.status == 200
        assert self.SECRET not in resp.body.decode()
        assert _body(resp)["messages"][0]["role"] == "assistant"

    @pytest.mark.asyncio
    async def test_json_escape_cannot_hide_a_secret(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        hidden = '{"content": "\\u0041' + self.SECRET[1:] + '"}'
        req = self._req(
            tmp_path,
            monkeypatch,
            path="api/chat/slots/s1",
            chunks=[hidden.encode()],
            content_type="application/json",
        )
        resp = await api_instances_proxy(req)
        assert self.SECRET not in json.dumps(_body(resp))

    @pytest.mark.asyncio
    async def test_too_deeply_nested_json_is_refused_not_forwarded(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        deep = (b"[" * 200_000) + b'"' + self.SECRET.encode() + b'"' + (b"]" * 200_000)
        req = self._req(
            tmp_path,
            monkeypatch,
            path="api/chat/slots/s1",
            chunks=[deep],
            content_type="application/json",
        )
        resp = await api_instances_proxy(req)
        assert resp.status == 502
        assert _body(resp)["code"] == "proxy_reply_unredactable"

    @pytest.mark.asyncio
    async def test_a_leading_bom_cannot_hide_an_escaped_secret(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        body = '\ufeff{"content": "\\u0041' + self.SECRET[1:] + '"}'
        req = self._req(
            tmp_path,
            monkeypatch,
            path="api/chat/slots/s1",
            chunks=[body.encode()],
            content_type="application/json",
        )
        resp = await api_instances_proxy(req)
        assert self.SECRET not in json.dumps(_body(resp))

    @pytest.mark.asyncio
    async def test_json_python_cannot_decode_is_refused_not_forwarded(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard.handlers_instances import api_instances_proxy

        body = '{"n": ' + "9" * 5000 + ', "content": "\\u0041' + self.SECRET[1:] + '"}'
        req = self._req(
            tmp_path,
            monkeypatch,
            path="api/chat/slots/s1",
            chunks=[body.encode()],
            content_type="application/json",
        )
        resp = await api_instances_proxy(req)
        assert resp.status == 502
        assert _body(resp)["code"] == "proxy_reply_unredactable"

    @pytest.mark.asyncio
    async def test_oversized_json_is_refused_not_forwarded(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import handlers_instances as hi

        monkeypatch.setattr(hi, "PROXY_REDACT_BUFFER_MAX_BYTES", 16)
        req = self._req(
            tmp_path,
            monkeypatch,
            path="api/chat/slots/s1",
            chunks=[b'{"content": "' + self.SECRET.encode() + b'"}'],
            content_type="application/json",
        )
        resp = await hi.api_instances_proxy(req)
        assert resp.status == 502
        assert _body(resp)["code"] == "proxy_reply_too_large"

    @pytest.mark.asyncio
    async def test_sse_frames_are_redacted_across_chunk_splits(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import handlers_instances as hi

        writes: list[bytes] = []

        class _Resp:
            def __init__(self):
                self.headers: dict = {}

            async def prepare(self, request):
                return None

            async def write(self, chunk):
                writes.append(bytes(chunk))

            async def write_eof(self):
                return None

        frame = json.dumps({"slot": "s1", "content": f"token {self.SECRET}"})
        stream = f"event: chat_message\ndata: {frame}\n\nevent: dashboard\ndata: {{}}\n\n".encode()
        cut = stream.index(self.SECRET.encode()) + 4
        req = self._req(
            tmp_path,
            monkeypatch,
            path="api/stream",
            chunks=[stream[:cut], stream[cut:]],
            content_type="text/event-stream",
        )
        monkeypatch.setattr(hi.web, "StreamResponse", lambda **kw: _Resp())
        await hi.api_instances_proxy(req)
        out = b"".join(writes).decode()
        assert self.SECRET not in out
        # Framing survives: both events, each still a parseable data line.
        events = [e for e in out.split("\n\n") if e]
        assert [e.splitlines()[0] for e in events] == ["event: chat_message", "event: dashboard"]
        assert json.loads(events[0].splitlines()[1][len("data: ") :])["slot"] == "s1"


class TestRedactSseEvent:
    """The browser joins an event's data lines before parsing, so redaction
    must see the joined payload, whatever the line ending."""

    SECRET = "AIza" + synth(35, ALNUM, 11)

    def test_secret_split_over_data_lines_behind_an_escape_is_redacted(self):
        from kiro_crew.dashboard.handlers_instances import _redact_sse_event

        event = (
            'event: chat_message\ndata: {"slot": "s1",\ndata: "content": "\\u0041'
            + self.SECRET[1:]
            + '"}'
        ).encode()
        out = _redact_sse_event(event).decode()
        payload = "\n".join(
            line[len("data: ") :] for line in out.split("\n") if line.startswith("data:")
        )
        assert self.SECRET not in json.dumps(json.loads(payload))
        assert json.loads(payload)["slot"] == "s1"

    @pytest.mark.asyncio
    async def test_a_bom_split_across_chunks_is_stripped(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import handlers_instances as hi

        writes: list[bytes] = []

        class _Resp:
            def __init__(self):
                self.headers: dict = {}

            async def prepare(self, request):
                return None

            async def write(self, chunk):
                writes.append(bytes(chunk))

            async def write_eof(self):
                return None

        payload = ('data: {"c": "\\u0041' + self.SECRET[1:] + '"}\n\n').encode()
        stream = b"\xef\xbb\xbf" + payload
        req = TestProxyRedactsPeerReplies()._req(
            tmp_path,
            monkeypatch,
            path="api/stream",
            chunks=[stream[:1], stream[1:2], stream[2:]],
            content_type="text/event-stream",
        )
        monkeypatch.setattr(hi.web, "StreamResponse", lambda **kw: _Resp())
        await hi.api_instances_proxy(req)
        out = b"".join(writes).decode()
        data = [line[len("data: ") :] for line in out.split("\n") if line.startswith("data:")]
        assert self.SECRET not in json.dumps(json.loads("\n".join(data)))

    @pytest.mark.asyncio
    async def test_cr_line_ends_are_framed_before_redaction(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import handlers_instances as hi

        writes: list[bytes] = []

        class _Resp:
            def __init__(self):
                self.headers: dict = {}

            async def prepare(self, request):
                return None

            async def write(self, chunk):
                writes.append(bytes(chunk))

            async def write_eof(self):
                return None

        stream = ('data: {"a":\rdata: "\\u0041' + self.SECRET[1:] + '"}\r\r').encode()
        req = TestProxyRedactsPeerReplies()._req(
            tmp_path,
            monkeypatch,
            path="api/stream",
            chunks=[stream[:14], stream[14:]],
            content_type="text/event-stream",
        )
        monkeypatch.setattr(hi.web, "StreamResponse", lambda **kw: _Resp())
        await hi.api_instances_proxy(req)
        out = b"".join(writes).decode()
        data = [line[len("data: ") :] for line in out.split("\n") if line.startswith("data:")]
        assert self.SECRET not in json.dumps(json.loads("\n".join(data)))

    @pytest.mark.asyncio
    async def test_a_completed_event_over_the_cap_is_dropped(self, tmp_path, monkeypatch):
        from kiro_crew.dashboard import handlers_instances as hi

        writes: list[bytes] = []

        class _Resp:
            def __init__(self):
                self.headers: dict = {}

            async def prepare(self, request):
                return None

            async def write(self, chunk):
                writes.append(bytes(chunk))

            async def write_eof(self):
                return None

        monkeypatch.setattr(hi, "PROXY_REDACT_BUFFER_MAX_BYTES", 32)
        big = ('data: "' + "x" * 64 + '"\n\n').encode()
        req = TestProxyRedactsPeerReplies()._req(
            tmp_path,
            monkeypatch,
            path="api/stream",
            chunks=[b'data: "ok"\n\n' + big],
            content_type="text/event-stream",
        )
        monkeypatch.setattr(hi.web, "StreamResponse", lambda **kw: _Resp())
        await hi.api_instances_proxy(req)
        out = b"".join(writes).decode()
        assert '"ok"' in out
        assert "x" * 64 not in out
