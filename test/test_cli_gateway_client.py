"""How CLI commands find, verify and call the running gateway.

The client port lookup (flag, ``KIROCREW_PORT``, ``dashboard.url``, the run marker), the identity
gate that guards the local secret, the loopback address secret-bearing requests use, and the
commands that call the gateway with it: ``logout``, ``status``, ``spawn`` and ``artifact``.
"""

import argparse
import asyncio
import http.client
import io
import json
import os
import socket
import sys
import urllib.error
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from cli_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _doctor_reads_the_warm_probe_cache,
)


class TestLogout:
    """Tests for _logout CLI function."""

    @pytest.fixture(autouse=True)
    def _posix_ownership(self, _floor_monkeypatch):
        # Pin the POSIX branch so the connection-bound ownership proof takes its
        # uid path on every runner; on Windows it would otherwise take the SID
        # path and refuse first. Route the owner-verified secret transport
        # through the stubbed loopback_urlopen so the send works without a real
        # unix socket; the transport's own proof is covered in
        # test_cli_server_more_coverage_client.
        _floor_monkeypatch.setattr("kiro_crew.cli_server.platform_compat.IS_POSIX", True)
        import kiro_crew.cli_server as _cs

        _floor_monkeypatch.setattr(
            _cs,
            "_owner_verified_secret_urlopen",
            lambda req, port, timeout, *, operation="": _cs.loopback_urlopen(req, timeout=timeout),
        )

    def test_logout_success(self, tmp_path, monkeypatch, capsys):
        """Successful logout POSTs the secret to /api/logout and prints success."""
        monkeypatch.setattr(
            "kiro_crew.cli_server.read_local_secret", lambda _port, **_kw: "test-secret"
        )

        from kiro_crew.cli_server import _logout

        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true}'
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        with patch("kiro_crew.cli_server.loopback_urlopen", return_value=mock_resp) as opener:
            _logout(5476)
        req = opener.call_args.args[0]
        assert req.get_method() == "POST"
        assert req.full_url == "http://127.0.0.1:5476/api/logout"
        assert req.get_header("X-local-secret") == "test-secret"
        assert capsys.readouterr().out == "✅ All dashboard sessions revoked.\n"

    def test_logout_link_sends_only_that_link(self, monkeypatch, capsys):
        """``kirocrew logout --link`` names the link in the body; without it the body is empty."""
        monkeypatch.setattr(
            "kiro_crew.cli_server.read_local_secret", lambda _port, **_kw: "test-secret"
        )

        from kiro_crew.cli_server import _logout

        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true, "scope": "link"}'
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        link = "http://127.0.0.1:5476?token=abc.def"
        with patch("kiro_crew.cli_server.loopback_urlopen", return_value=mock_resp) as opener:
            _logout(5476, link)
        assert opener.call_args.args[0].full_url == "http://127.0.0.1:5476/api/logout/link"
        assert json.loads(opener.call_args.args[0].data) == {"link": link}
        assert capsys.readouterr().out == "✅ That link and every session it opened are revoked.\n"

    @pytest.mark.parametrize(
        "status, body",
        [(404, b""), (403, b'{"error": "Token required", "code": "forbidden"}')],
        ids=["router-404", "token-gate-403"],
    )
    def test_an_older_gateway_refuses_the_link_route_and_nothing_is_revoked(
        self, monkeypatch, capsys, status, body
    ):
        """A gateway that predates ``--link`` has no ``/api/logout/link``: its router
        answers 404, or its token gate refuses the unknown path first. Nothing changed."""
        import io

        monkeypatch.setattr(
            "kiro_crew.cli_server.read_local_secret", lambda _port, **_kw: "test-secret"
        )

        from kiro_crew.cli_server import _logout

        refusal = urllib.error.HTTPError(None, status, "refused", {}, io.BytesIO(body))
        with patch("kiro_crew.cli_server.loopback_urlopen", side_effect=refusal):
            with pytest.raises(SystemExit) as exited:
                _logout(5476, "http://127.0.0.1:5476?token=abc.def")
        assert exited.value.code == 1
        out, err = capsys.readouterr()
        assert out == ""
        assert "predates `kirocrew logout --link`, so nothing was revoked" in err
        assert "kirocrew restart" in err

    def test_plain_logout_sends_a_body_with_no_link_key(self, monkeypatch, capsys):
        """No ``--link`` is its own ask: the body names no link, so all sessions end."""
        monkeypatch.setattr(
            "kiro_crew.cli_server.read_local_secret", lambda _port, **_kw: "test-secret"
        )

        from kiro_crew.cli_server import _logout

        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": true}'
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        with patch("kiro_crew.cli_server.loopback_urlopen", return_value=mock_resp) as opener:
            _logout(5476)
        assert json.loads(opener.call_args.args[0].data) == {}
        assert capsys.readouterr().out == "✅ All dashboard sessions revoked.\n"

    @pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
    def test_a_blank_link_is_refused_before_anything_is_sent(self, monkeypatch, capsys, blank):
        """``--link ""`` names no link, so it must NOT widen into the revoke-all.

        The refusal comes before the secret is read and before any connection is
        opened, so nothing reaches the gateway that it could act on.
        """

        def _must_not_read(_port, **_kw):
            raise AssertionError("the blank link must be refused before the secret is read")

        monkeypatch.setattr("kiro_crew.cli_server.read_local_secret", _must_not_read)

        from kiro_crew.cli_server import _logout

        with patch("kiro_crew.cli_server.loopback_urlopen") as opener:
            with pytest.raises(SystemExit) as exited:
                _logout(5476, blank)
        assert exited.value.code == 1
        opener.assert_not_called()
        assert "--link needs a dashboard link or its token" in capsys.readouterr().err

    def test_logout_gateway_not_running(self, tmp_path, monkeypatch):
        """Missing secret file means gateway not running."""
        monkeypatch.setattr("kiro_crew.cli_server.read_local_secret", lambda _port, **_kw: "")

        from kiro_crew.cli_server import _logout

        try:
            _logout(5476)
            assert False, "should have exited"
        except SystemExit as e:
            assert e.code == 1

    def test_logout_http_error(self, tmp_path, monkeypatch, capsys):
        """An HTTP error with no reason in its body keeps the bare status."""
        secret_file = tmp_path / ".local_secret"
        secret_file.write_text("test-secret")
        monkeypatch.setattr(
            "kiro_crew.cli_server.read_local_secret", lambda _port, **_kw: "test-secret"
        )

        from kiro_crew.cli_server import _logout

        with patch(
            "kiro_crew.cli_server.loopback_urlopen",
            side_effect=urllib.error.HTTPError(None, 403, "Forbidden", {}, None),
        ):
            try:
                _logout(5476)
                assert False, "should have exited"
            except SystemExit as e:
                assert e.code == 1
        assert capsys.readouterr().err == "❌ Failed to revoke sessions: HTTP 403\n"

    @staticmethod
    async def _logout_against_the_real_route(monkeypatch, *, server_secret, cli_secret, link=None):
        """Serve the real ``api_logout`` on loopback and run ``kirocrew logout`` at it.

        ``_logout`` blocks, so it runs on a worker thread while this loop serves
        the request; its ``SystemExit`` comes back through the await. Returns the
        exit code, or ``None`` when ``_logout`` returned without exiting.
        """
        from aiohttp import web
        from aiohttp.test_utils import TestServer

        from kiro_crew.cli_server import _logout
        from kiro_crew.dashboard.handlers import core

        monkeypatch.setattr(core, "_sel", MagicMock)
        monkeypatch.setattr(
            "kiro_crew.cli_server.read_local_secret", lambda _port, **_kw: cli_secret
        )
        app = web.Application()
        app["local_secret"] = server_secret
        app.router.add_post("/api/logout", core.api_logout)
        app.router.add_post("/api/logout/link", core.api_logout_link)
        async with TestServer(app, host="127.0.0.1") as server:
            try:
                await asyncio.to_thread(_logout, int(server.port), link)
            except SystemExit as exited:
                return exited.code
        return None

    @pytest.mark.asyncio
    async def test_logout_link_against_the_real_route_names_only_that_link(
        self, monkeypatch, capsys
    ):
        """The route answers ``scope: link``, so the CLI prints the one-link success line."""
        revoke_all = AsyncMock()
        revoke_family = MagicMock(return_value=True)
        monkeypatch.setattr("kiro_crew.dashboard.token_auth.revoke_all_sessions_async", revoke_all)
        monkeypatch.setattr(
            "kiro_crew.dashboard.token_auth_tokens.revoke_token_family", revoke_family
        )
        code = await self._logout_against_the_real_route(
            monkeypatch,
            server_secret="the-secret",
            cli_secret="the-secret",
            link="http://127.0.0.1:5476/?token=abc.def",
        )
        assert code is None
        assert capsys.readouterr().out == "✅ That link and every session it opened are revoked.\n"
        revoke_family.assert_called_once_with("abc.def")
        revoke_all.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unpersisted_revocation_says_the_logout_did_not_happen(
        self, monkeypatch, capsys
    ):
        """The gateway's 500 reason is printed, not only its status."""

        async def _cannot_persist():
            raise OSError("disk full")

        monkeypatch.setattr(
            "kiro_crew.dashboard.token_auth.revoke_all_sessions_async", _cannot_persist
        )
        code = await self._logout_against_the_real_route(
            monkeypatch, server_secret="the-secret", cli_secret="the-secret"
        )
        assert code == 1
        assert capsys.readouterr().err == (
            "❌ Failed to revoke sessions: HTTP 500: could not persist session "
            "revocation; logout not completed\n"
        )

    @pytest.mark.asyncio
    async def test_a_stale_secret_is_named(self, monkeypatch, capsys):
        """A refused secret prints the gateway's reason after the status."""
        revoke = AsyncMock()
        monkeypatch.setattr("kiro_crew.dashboard.token_auth.revoke_all_sessions_async", revoke)
        code = await self._logout_against_the_real_route(
            monkeypatch, server_secret="the-real-one", cli_secret="a-stale-one"
        )
        assert code == 1
        assert capsys.readouterr().err == "❌ Failed to revoke sessions: HTTP 403: invalid secret\n"
        revoke.assert_not_called()

    @staticmethod
    async def _post_logout_body(monkeypatch, body: bytes | None, path: str = "/api/logout/link"):
        """Serve the real logout routes on loopback and POST *body* at *path*.

        The raw body goes straight at the route rather than through ``_logout``,
        because the CLI cannot express a non-string ``link`` and the route has to
        refuse one anyway. Returns ``(status, parsed body)``.
        """
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer

        from kiro_crew.dashboard.handlers import core

        monkeypatch.setattr(core, "_sel", MagicMock)
        app = web.Application()
        app["local_secret"] = "the-secret"
        app.router.add_post("/api/logout", core.api_logout)
        app.router.add_post("/api/logout/link", core.api_logout_link)
        async with TestClient(TestServer(app, host="127.0.0.1")) as client:
            resp = await client.post(path, data=body, headers={"X-Local-Secret": "the-secret"})
            return resp.status, await resp.json()

    @pytest.mark.parametrize("link", ["", "   ", "\t\n", 5, None, ["a"]])
    @pytest.mark.asyncio
    async def test_a_link_key_that_names_nothing_revokes_nothing(self, monkeypatch, link):
        """A supplied-but-unusable ``link`` is a 400 on the link route, never a revoke-all."""
        revoke = AsyncMock()
        monkeypatch.setattr("kiro_crew.dashboard.token_auth.revoke_all_sessions_async", revoke)
        status, body = await self._post_logout_body(
            monkeypatch, json.dumps({"link": link}).encode()
        )
        assert (status, body["code"]) == (400, "invalid_link")
        revoke.assert_not_called()

    @pytest.mark.parametrize(
        "raw_body",
        [b'{"link":"url"', b"[]", b'"url"', b"42", b"null", b"true", b" \t\n", b"\xff"],
        ids=["malformed", "list", "string", "number", "null", "boolean", "whitespace", "encoding"],
    )
    @pytest.mark.asyncio
    async def test_an_invalid_logout_body_revokes_nothing(self, monkeypatch, raw_body):
        """A link route body that names no link is refused; nothing is revoked."""
        revoke_all = AsyncMock()
        revoke_family = MagicMock()
        monkeypatch.setattr("kiro_crew.dashboard.token_auth.revoke_all_sessions_async", revoke_all)
        monkeypatch.setattr(
            "kiro_crew.dashboard.token_auth_tokens.revoke_token_family", revoke_family
        )
        status, body = await self._post_logout_body(monkeypatch, raw_body)
        revoke_all.assert_not_called()
        revoke_family.assert_not_called()
        assert (status, body["code"]) == (400, "invalid_link")

    @pytest.mark.asyncio
    async def test_a_malformed_link_url_revokes_nothing(self, monkeypatch):
        """A URL parser refusal is an invalid link, not an internal server error."""
        revoke_all = AsyncMock()
        revoke_family = MagicMock()
        monkeypatch.setattr("kiro_crew.dashboard.token_auth.revoke_all_sessions_async", revoke_all)
        monkeypatch.setattr(
            "kiro_crew.dashboard.token_auth_tokens.revoke_token_family", revoke_family
        )
        status, body = await self._post_logout_body(
            monkeypatch, b'{"link": "http://[::1/?token=x"}'
        )
        revoke_all.assert_not_called()
        revoke_family.assert_not_called()
        assert (status, body["code"]) == (400, "invalid_link")

    @pytest.mark.parametrize(
        "raw_body",
        [None, b"", b"{}", b'{"other": "value"}'],
        ids=["absent", "empty", "empty-object", "unrelated-key"],
    )
    @pytest.mark.asyncio
    async def test_a_body_with_no_link_key_still_revokes_every_session(self, monkeypatch, raw_body):
        """Plain ``/api/logout`` keeps its meaning whatever the body: end every session."""
        revoke = AsyncMock()
        monkeypatch.setattr("kiro_crew.dashboard.token_auth.revoke_all_sessions_async", revoke)
        status, body = await self._post_logout_body(monkeypatch, raw_body, path="/api/logout")
        assert (status, body) == (200, {"ok": True})
        revoke.assert_awaited_once()

    def test_logout_connection_error(self, tmp_path, monkeypatch):
        """Connection error means gateway not running."""
        secret_file = tmp_path / ".kirocrew" / ".local_secret"
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        secret_file.write_text("test-secret")
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)
        monkeypatch.setattr(
            "kiro_crew.cli_server.read_local_secret", lambda _port, **_kw: "test-secret"
        )

        from kiro_crew.cli_server import _logout

        with patch(
            "kiro_crew.cli_server.loopback_urlopen",
            side_effect=urllib.error.URLError("Connection refused"),
        ):
            try:
                _logout(5476)
                assert False, "should have exited"
            except SystemExit as e:
                assert e.code == 1

    def test_logout_error_response(self, tmp_path, monkeypatch):
        """Error response from gateway is handled."""
        secret_file = tmp_path / ".kirocrew" / ".local_secret"
        secret_file.parent.mkdir(parents=True, exist_ok=True)
        secret_file.write_text("test-secret")
        monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path)

        from kiro_crew.cli_server import _logout

        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"ok": false, "error": "test error"}'
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        with patch("kiro_crew.cli_server.loopback_urlopen", return_value=mock_resp):
            try:
                _logout(5476)
                assert False, "should have exited"
            except SystemExit as e:
                assert e.code == 1


class TestStatus:
    """Tests for _status() HTTP error handling."""

    def _make_args(self, port=5476):
        return argparse.Namespace(port=port)

    def test_status_auth_required(self, capsys):
        """401/403 should report gateway as running with token auth."""
        from kiro_crew.cli_server import _status

        with patch(
            "kiro_crew.cli_server.loopback_urlopen",
            side_effect=urllib.error.HTTPError(
                "http://127.0.0.1:5476/api/status", 403, "Forbidden", {}, None
            ),
        ):
            _status(self._make_args())
        out = capsys.readouterr().out
        assert "running" in out
        assert "token auth" in out

    def test_status_reads_the_stats_as_the_owner_on_a_token_auth_gateway(self, monkeypatch, capsys):
        """A refused bare read is retried with a minted owner token through the peer proof."""
        import kiro_crew.cli_server as cs

        answers = [{"token": "tok"}, {"gateway_rss_mb": 241, "watchdog_rss_max_mb": 4096}]
        sent = []

        def _proven(req, port, timeout, *, operation):
            sent.append((req.full_url, req.get_header("X-local-secret"), operation))
            return io.BytesIO(json.dumps(answers.pop(0)).encode())

        monkeypatch.setattr(cs, "read_local_secret", lambda _port, **_kw: "s3cret")
        monkeypatch.setattr(cs, "_owner_verified_secret_urlopen", _proven)
        with patch(
            "kiro_crew.cli_server.loopback_urlopen",
            side_effect=urllib.error.HTTPError(
                "http://127.0.0.1:5476/api/status", 403, "Forbidden", {}, None
            ),
        ):
            cs._status(self._make_args())
        out = capsys.readouterr().out
        assert "  Memory:      241 MiB rss, session ceiling 4096 MiB" in out
        assert "token auth" not in out
        assert sent == [
            ("http://127.0.0.1:5476/api/token/local?ttl=1m", "s3cret", "gateway_token"),
            ("http://127.0.0.1:5476/api/status?token=tok", None, "gateway_status"),
        ]

    @pytest.mark.parametrize("refusal", ["http-403", "peer-refused"])
    def test_status_keeps_the_token_auth_line_when_the_owner_sign_in_is_refused(
        self, monkeypatch, capsys, refusal
    ):
        """An agent's shell or an unproven peer gets no stats, and the command still exits 0."""
        import kiro_crew.cli_server as cs
        from kiro_crew.cli_server_peer import _GatewayPeerRefused

        def _refuse(req, port, timeout, *, operation):
            if refusal == "peer-refused":
                raise _GatewayPeerRefused("not this install's gateway")
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

        monkeypatch.setattr(cs, "read_local_secret", lambda _port, **_kw: "s3cret")
        monkeypatch.setattr(cs, "_owner_verified_secret_urlopen", _refuse)
        with patch(
            "kiro_crew.cli_server.loopback_urlopen",
            side_effect=urllib.error.HTTPError(
                "http://127.0.0.1:5476/api/status", 403, "Forbidden", {}, None
            ),
        ):
            assert cs._status(self._make_args()) is None
        out = capsys.readouterr().out
        assert "Kiro Crew gateway is running (token auth enabled)." in out
        assert "Memory:" not in out

    def test_status_other_http_error(self, capsys):
        """Non-auth HTTP errors should report gateway as running with code."""
        from kiro_crew.cli_server import _status

        with patch(
            "kiro_crew.cli_server.loopback_urlopen",
            side_effect=urllib.error.HTTPError(
                "http://127.0.0.1:5476/api/status", 500, "Internal Server Error", {}, None
            ),
        ):
            _status(self._make_args())
        out = capsys.readouterr().out
        assert "running" in out
        assert "HTTP 500" in out

    def test_status_connection_refused(self, capsys):
        """Connection refused should report gateway as not running."""
        from kiro_crew.cli_server import _status

        with patch(
            "kiro_crew.cli_server.loopback_urlopen",
            side_effect=urllib.error.URLError("Connection refused"),
        ):
            with pytest.raises(SystemExit) as exc:
                _status(self._make_args())
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert out == "Kiro Crew gateway is not running.\n  Start it with: kirocrew gateway\n"

    @pytest.mark.parametrize(
        "side_effect",
        [
            ConnectionResetError(104, "Connection reset by peer"),
            http.client.RemoteDisconnected("Remote end closed connection without response"),
            urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer")),
            urllib.error.URLError(BrokenPipeError(32, "Broken pipe")),
        ],
        ids=["read-reset", "remote-disconnected", "send-reset", "broken-pipe"],
    )
    def test_status_a_dropped_connection_is_not_reported_as_down(self, side_effect, capsys):
        """A gateway that accepts the connection and then drops it is listening:
        `status` must not say "not running" or exit 1."""
        from kiro_crew.cli_server import _status

        with patch("kiro_crew.cli_server.loopback_urlopen", side_effect=side_effect):
            try:
                _status(self._make_args())
            except SystemExit as exc:
                pytest.fail(f"status exited {exc.code} for a dropped connection")
        out = capsys.readouterr().out
        assert "not running" not in out
        assert "closed the connection without answering" in out

    @pytest.mark.parametrize(
        "side_effect",
        [
            urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
            ConnectionRefusedError(111, "Connection refused"),
        ],
        ids=["wrapped", "bare"],
    )
    def test_status_a_refused_connection_still_exits_one(self, side_effect):
        from kiro_crew.cli_server import _status

        with patch("kiro_crew.cli_server.loopback_urlopen", side_effect=side_effect):
            with pytest.raises(SystemExit) as exc:
                _status(self._make_args())
        assert exc.value.code == 1

    @pytest.mark.parametrize(
        "side_effect",
        [
            urllib.error.HTTPError("http://127.0.0.1:5476/api/status", 403, "Forbidden", {}, None),
            urllib.error.HTTPError("http://127.0.0.1:5476/api/status", 500, "Error", {}, None),
            urllib.error.URLError(TimeoutError("timed out")),
            TimeoutError("timed out"),
            RuntimeError("unexpected"),
        ],
        ids=["auth", "http-error", "connect-timeout", "read-timeout", "unexpected"],
    )
    def test_status_exits_zero_when_a_gateway_answers(self, side_effect):
        """Every state in which something answers the port returns without exiting."""
        from kiro_crew.cli_server import _status

        with patch("kiro_crew.cli_server.loopback_urlopen", side_effect=side_effect):
            assert _status(self._make_args()) is None

    def test_status_timeout_reports_busy_not_down(self, capsys):
        """A URLError-wrapped timeout reads as busy through the shared classifier."""
        from kiro_crew.cli_server import _status

        with patch(
            "kiro_crew.cli_server.loopback_urlopen",
            side_effect=urllib.error.URLError(TimeoutError("timed out")),
        ):
            _status(self._make_args())
        out = capsys.readouterr().out
        assert "busy" in out
        assert "not running" not in out

    def test_status_read_timeout_reports_busy_not_down(self, capsys):
        """A bare TimeoutError (socket read timeout) also reads as busy."""
        from kiro_crew.cli_server import _status

        with patch(
            "kiro_crew.cli_server.loopback_urlopen",
            side_effect=TimeoutError("timed out"),
        ):
            _status(self._make_args())
        out = capsys.readouterr().out
        assert "busy" in out
        assert "not running" not in out

    def test_status_success(self, capsys):
        """200 OK should display stats."""
        from kiro_crew.cli_server import _status

        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps(
            {
                "uptime": "1h 0m",
                "sessions": 2,
                "messages": 10,
                "tool_calls": 5,
                "subagents": 0,
                "crons": 1,
                "lessons": 3,
            }
        ).encode()
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        with patch("kiro_crew.cli_server.loopback_urlopen", return_value=mock_resp):
            _status(self._make_args())
        out = capsys.readouterr().out
        assert "1h 0m" in out
        assert "Sessions" in out or "sessions" in out.lower()

    def test_status_unexpected_exception(self, capsys):
        """Non-network exceptions should report gateway as running with unexpected response."""
        from kiro_crew.cli_server import _status

        with patch("kiro_crew.cli_server.loopback_urlopen", side_effect=RuntimeError("unexpected")):
            _status(self._make_args())
        out = capsys.readouterr().out
        assert "running" in out
        assert "unexpected response" in out

    @pytest.mark.parametrize("body", [b"[]", b"null", b'"ok"', b"42"])
    def test_status_non_object_json_reports_an_unexpected_response(self, capsys, body):
        """Valid JSON that is not an object parses, so it must not reach the ``.get`` reads."""
        import io

        from kiro_crew.cli_server import _status

        raised = None
        with patch("kiro_crew.cli_server.loopback_urlopen", return_value=io.BytesIO(body)):
            try:
                _status(self._make_args())
            except Exception as exc:  # noqa: BLE001 -- the traceback is the defect
                raised = exc
        assert raised is None, repr(raised)
        assert "unexpected response" in capsys.readouterr().out


class TestStatusAgainstAClosedPort:
    """``kirocrew status`` against a port nothing listens on, with a REAL probe.

    A closed port must refuse inside ``_status``'s 3 s deadline, or
    ``loopback_http.deadline_expired`` reads it as busy. Windows SYN-retries ~2 s before
    ``WSAECONNREFUSED``, so the real probe runs on every platform.
    """

    def _closed_port(self) -> int:
        """A loopback port bound then closed, so a connect to it is refused."""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    def test_stopped_gateway_reads_not_running(self, capsys):
        from kiro_crew.cli_server import _status

        port = self._closed_port()
        with pytest.raises(SystemExit) as exc:
            _status(argparse.Namespace(port=port))
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert "Kiro Crew gateway is not running." in out
        assert "busy" not in out


class TestResolveClientPort:
    """Tests for `resolve_client_port` — the port-resolution order used by
    `kirocrew token` / `status` / `logout` / `stop` to find the gateway.

    Resolution order (see cli.resolve_client_port):
      1. explicit --port CLI arg (cli_port != None)
      2. KIROCREW_PORT env var
      3. port explicitly named in dashboard.url in config
      4. the sole live gateway run-marker (see TestResolveClientPortRunMarker)
      5. default 5476
    """

    def test_cli_flag_wins(self, monkeypatch, tmp_path):
        """An explicit --port flag must override env and config."""
        from kiro_crew.cli_server import resolve_client_port

        monkeypatch.setenv("KIROCREW_PORT", "9999")
        mock_cfg = MagicMock()
        mock_cfg.dashboard.url = "http://localhost:8888"
        with patch("kiro_crew.cli_server.KiroCrewConfig.load", return_value=mock_cfg):
            assert resolve_client_port(12345) == 12345

    def test_env_var_used_when_no_cli(self, monkeypatch):
        """KIROCREW_PORT env var wins over config when no --port passed."""
        from kiro_crew.cli_server import resolve_client_port

        monkeypatch.setenv("KIROCREW_PORT", "6777")
        mock_cfg = MagicMock()
        mock_cfg.dashboard.url = "http://localhost:8888"
        with patch("kiro_crew.cli_server.KiroCrewConfig.load", return_value=mock_cfg):
            assert resolve_client_port(None) == 6777

    def test_invalid_env_var_falls_through_to_config(self, monkeypatch):
        """A garbage KIROCREW_PORT must not crash; the helper falls through."""
        from kiro_crew.cli_server import resolve_client_port

        monkeypatch.setenv("KIROCREW_PORT", "not-a-number")
        mock_cfg = MagicMock()
        mock_cfg.dashboard.url = "http://localhost:7778"
        with patch("kiro_crew.cli_server.KiroCrewConfig.load", return_value=mock_cfg):
            assert resolve_client_port(None) == 7778

    def test_config_url_used_when_no_cli_no_env(self, monkeypatch):
        """The port in dashboard.url must be honoured when env is unset."""
        from kiro_crew.cli_server import resolve_client_port

        monkeypatch.delenv("KIROCREW_PORT", raising=False)
        mock_cfg = MagicMock()
        mock_cfg.dashboard.url = "http://localhost:7778"
        with patch("kiro_crew.cli_server.KiroCrewConfig.load", return_value=mock_cfg):
            assert resolve_client_port(None) == 7778

    def test_config_url_hostname_only_falls_through_to_default(self, monkeypatch):
        """A dashboard.url without an explicit port must fall through to 5476."""
        from kiro_crew.cli_server import resolve_client_port

        monkeypatch.delenv("KIROCREW_PORT", raising=False)
        mock_cfg = MagicMock()
        mock_cfg.dashboard.url = "http://my.host.example"
        with (
            patch("kiro_crew.cli_server.KiroCrewConfig.load", return_value=mock_cfg),
            # No gateway advertising itself — isolate from the dev box's markers.
            patch("kiro_crew.cli_server.run_marker.marker_ports", return_value=[]),
        ):
            # A portless URL is not a port choice, so we continue past it; with no
            # live run-marker either, we land on the documented default.
            assert resolve_client_port(None) == 5476

    def test_empty_config_falls_through_to_default(self, monkeypatch):
        """No env, empty dashboard.url → 5476."""
        from kiro_crew.cli_server import resolve_client_port

        monkeypatch.delenv("KIROCREW_PORT", raising=False)
        mock_cfg = MagicMock()
        mock_cfg.dashboard.url = ""
        with patch("kiro_crew.cli_server.KiroCrewConfig.load", return_value=mock_cfg):
            assert resolve_client_port(None) == 5476

    def test_config_load_failure_falls_through_to_default(self, monkeypatch):
        """If config loading raises, the helper must still return a usable port."""
        from kiro_crew.cli_server import resolve_client_port

        monkeypatch.delenv("KIROCREW_PORT", raising=False)
        with patch("kiro_crew.cli_server.KiroCrewConfig.load", side_effect=RuntimeError("boom")):
            assert resolve_client_port(None) == 5476

    def test_cli_flag_zero_is_respected(self, monkeypatch):
        """Port 0 is weird but valid; it must not be coerced to None/default."""
        from kiro_crew.cli_server import resolve_client_port

        monkeypatch.setenv("KIROCREW_PORT", "9999")
        # cli_port=0 is explicit; the helper uses 'is not None' not truthiness.
        assert resolve_client_port(0) == 0


class TestResolveClientPortRunMarker:
    """The run-marker fallback in `resolve_client_port` (step 4).

    A gateway on a non-default port advertises itself by writing
    `<data-home>/run/gateway-<port>.bin`. With nothing configured, a client must
    read that marker instead of assuming 5476 — but only when a verified
    Kiro Crew gateway process holds the port, and only when exactly one does.
    """

    @pytest.fixture(autouse=True)
    def _no_env(self, _floor_monkeypatch):
        _floor_monkeypatch.delenv("KIROCREW_PORT", raising=False)

    def _cfg(self, url):
        mock_cfg = MagicMock()
        mock_cfg.dashboard.url = url
        return patch("kiro_crew.cli_server.KiroCrewConfig.load", return_value=mock_cfg)

    def _markers(self, ports):
        return patch("kiro_crew.cli_server.run_marker.marker_ports", return_value=ports)

    def _owned(self, ports):
        """Pretend a verified Kiro Crew gateway listens on each of *ports*."""
        return patch(
            "kiro_crew.cli_server._gateway_owns_port", side_effect=lambda p: p in set(ports)
        )

    def test_sole_owned_marker_used_when_nothing_configured(self):
        """The bug: one gateway on 6776, no config → must not return 5476."""
        from kiro_crew.cli_server import resolve_client_port

        with self._cfg(""), self._markers([6776]), self._owned([6776]):
            assert resolve_client_port(None) == 6776

    def test_portless_config_url_falls_through_to_marker(self):
        """`dashboard.url` without a port is not a port choice — the marker wins.

        parse_dashboard_url() substitutes 5476 for a portless URL, which would
        otherwise short-circuit discovery with a value the user never wrote down.
        """
        from kiro_crew.cli_server import resolve_client_port

        with self._cfg("http://my.host.example"), self._markers([6776]), self._owned([6776]):
            assert resolve_client_port(None) == 6776

    def test_explicit_config_port_beats_marker(self):
        """An explicitly configured port is a user decision; discovery yields."""
        from kiro_crew.cli_server import resolve_client_port

        with self._cfg("http://localhost:7778"), self._markers([6776]), self._owned([6776]):
            assert resolve_client_port(None) == 7778

    def test_env_var_beats_marker(self, monkeypatch):
        from kiro_crew.cli_server import resolve_client_port

        monkeypatch.setenv("KIROCREW_PORT", "6777")
        with self._cfg(""), self._markers([6776]), self._owned([6776]):
            assert resolve_client_port(None) == 6777

    def test_cli_flag_beats_marker(self):
        from kiro_crew.cli_server import resolve_client_port

        with self._markers([6776]) as markers:
            assert resolve_client_port(12345) == 12345
            markers.assert_not_called()  # no lookup cost when the port is explicit

    def test_non_string_config_url_does_not_crash(self):
        """`dashboard.url: 123` must degrade, not raise.

        Core installs may lack jsonschema, so the field can hold any JSON type.
        urlparse raises TypeError (NOT ValueError) on a non-str, which would
        otherwise escape and kill every client command.
        """
        from kiro_crew.cli_server import resolve_client_port

        for bad in (123, ["http://localhost:7778"], {"url": 1}, True):
            with self._cfg(bad), self._markers([6776]), self._owned([6776]):
                assert resolve_client_port(None) == 6776
        # ...and with no marker to fall back on, still the documented default.
        with self._cfg(123), self._markers([]):
            assert resolve_client_port(None) == 5476

    def test_no_marker_falls_through_to_default(self):
        from kiro_crew.cli_server import resolve_client_port

        with self._cfg(""), self._markers([]):
            assert resolve_client_port(None) == 5476

    def test_stale_marker_not_owned_by_gateway_is_ignored(self):
        """A crashed gateway leaves its marker behind, and an unrelated process
        may since have bound that port. Trusting it would hand the local secret
        to that process, so the port must be discarded."""
        from kiro_crew.cli_server import resolve_client_port

        with self._cfg(""), self._markers([6776]), self._owned([]):
            assert resolve_client_port(None) == 5476

    def test_multiple_owned_markers_refuses_to_guess(self, capsys):
        """Two gateways up → no basis to pick; fall back to the documented
        default and tell the user how to disambiguate."""
        from kiro_crew.cli_server import resolve_client_port

        with self._cfg(""), self._markers([6776, 6777]), self._owned([6776, 6777]):
            assert resolve_client_port(None) == 5476
        err = capsys.readouterr().err
        assert "6776" in err and "6777" in err
        assert "--port" in err

    def test_discovery_failure_falls_through_to_default(self):
        """A broken data home must not break client commands."""
        from kiro_crew.cli_server import resolve_client_port

        with (
            self._cfg(""),
            patch(
                "kiro_crew.cli_server.run_marker.marker_ports",
                side_effect=OSError("boom"),
            ),
        ):
            assert resolve_client_port(None) == 5476

    def test_malformed_config_url_still_reaches_marker(self):
        """A typo'd `dashboard.url` must not swallow the discovery step."""
        from kiro_crew.cli_server import resolve_client_port

        with self._cfg("http://[::1"), self._markers([6776]), self._owned([6776]):
            assert resolve_client_port(None) == 6776


class TestGatewayOwnsPort:
    """`_gateway_owns_port` — the identity gate protecting the local secret.

    Three parts, none sufficient alone: the pid recorded in the owner-only
    sidecar, that pid holding the port, and that pid being owned by the calling
    user. An argv-only check would be spoofable by launching a listener as
    `/tmp/kirocrew gateway`.
    """

    def _sidecar(self, pid):
        return patch("kiro_crew.cli_server.run_marker.read_pid", return_value=pid)

    def _listeners(self, pids):
        """The per-pid listener proof answers True only for a pid in *pids*."""
        return patch(
            "kiro_crew.cli_server.platform_compat.process_owns_port_listener",
            side_effect=lambda pid, _port: pid in pids,
        )

    def _owner(self, uid):
        return patch("kiro_crew.cli_server.platform_compat.process_owner_uid", return_value=uid)

    def _me(self):
        return os.getuid() if hasattr(os, "getuid") else 0

    def _posix(self, value=True):
        return patch("kiro_crew.cli_server.platform_compat.IS_POSIX", value)

    def test_true_when_recorded_pid_holds_the_port_and_is_ours(self):
        from kiro_crew.cli_server import _gateway_owns_port

        with (
            self._posix(),
            self._sidecar(4242),
            self._listeners([4242]),
            self._owner(self._me()),
            patch("kiro_crew.cli_server._is_kirocrew_process", return_value=True),
            patch("kiro_crew.cli_server.os.getuid", return_value=self._me(), create=True),
        ):
            assert _gateway_owns_port(6776) is True

    def test_denies_on_non_posix(self):
        """Windows cannot report a process owner, and a home writable by another
        user would let them forge both the marker and the sidecar — so the step
        is skipped rather than trusted on partial evidence. Windows keeps --port
        / KIROCREW_PORT, which is where it was before this fallback existed.
        """
        from kiro_crew.cli_server import _gateway_owns_port

        # Every OTHER precondition is satisfied, so the non-POSIX guard is the
        # only thing that can deny — otherwise this test would pass for the
        # wrong reason (e.g. an unresolvable owner for a fabricated pid).
        with (
            self._posix(False),
            self._sidecar(4242),
            self._listeners([4242]),
            self._owner(self._me()),
            patch("kiro_crew.cli_server._is_kirocrew_process", return_value=True),
            patch("kiro_crew.cli_server.os.getuid", return_value=self._me(), create=True),
        ):
            assert _gateway_owns_port(6776) is False

    def test_false_when_listener_is_not_the_recorded_pid(self):
        """The spoofing case: an unrelated process holds the port and can name
        itself anything, but it is not the pid our own sidecar records."""
        from kiro_crew.cli_server import _gateway_owns_port

        with (
            self._sidecar(4242),
            self._listeners([9999]),
            self._owner(self._me()),
            # Even if its argv is a perfect forgery of a gateway command line.
            patch("kiro_crew.cli_server._is_kirocrew_process", return_value=True),
        ):
            assert _gateway_owns_port(6776) is False

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX uid gate only")
    def test_false_when_pid_is_owned_by_another_user(self):
        """Pid recycling into a *foreign* user's process must not be trusted,
        even though that pid does hold the port."""
        from kiro_crew.cli_server import _gateway_owns_port

        with (
            self._sidecar(4242),
            self._listeners([4242]),
            self._owner(os.getuid() + 1),
            patch("kiro_crew.cli_server._is_kirocrew_process", return_value=True),
        ):
            assert _gateway_owns_port(6776) is False

    @pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX uid gate only")
    def test_false_when_owner_uid_is_unknown_on_posix(self):
        """Cannot determine ownership → deny (fail closed), do not assume ours."""
        from kiro_crew.cli_server import _gateway_owns_port

        with (
            self._sidecar(4242),
            self._listeners([4242]),
            self._owner(None),
            patch("kiro_crew.cli_server._is_kirocrew_process", return_value=True),
        ):
            assert _gateway_owns_port(6776) is False

    def test_false_when_no_pid_recorded(self):
        """No sidecar / unparseable pid → nothing to prove identity with."""
        from kiro_crew.cli_server import _gateway_owns_port

        with self._sidecar(None), self._listeners([4242]):
            assert _gateway_owns_port(6776) is False

    def test_false_when_pid_is_not_a_kirocrew_process(self):
        """Defense in depth kept as the last step, never as the only one."""
        from kiro_crew.cli_server import _gateway_owns_port

        with (
            self._sidecar(4242),
            self._listeners([4242]),
            self._owner(self._me()),
            patch("kiro_crew.cli_server._is_kirocrew_process", return_value=False),
        ):
            assert _gateway_owns_port(6776) is False

    def test_fails_closed_when_no_listener(self):
        from kiro_crew.cli_server import _gateway_owns_port

        with self._sidecar(4242), self._listeners([]):
            assert _gateway_owns_port(6776) is False

    def test_fails_closed_when_the_host_cannot_tell(self):
        """``None`` is "this host cannot make the observation" (no lookup tool,
        an unreadable socket table or descriptor list): it must deny like False."""
        from kiro_crew.cli_server import _gateway_owns_port

        with (
            self._posix(),
            self._sidecar(4242),
            patch(
                "kiro_crew.cli_server.platform_compat.process_owns_port_listener",
                return_value=None,
            ),
            self._owner(self._me()),
            patch("kiro_crew.cli_server._is_kirocrew_process", return_value=True),
            patch("kiro_crew.cli_server.os.getuid", return_value=self._me(), create=True),
        ):
            assert _gateway_owns_port(6776) is False

    def test_fails_closed_when_lookup_raises(self):
        from kiro_crew.cli_server import _gateway_owns_port

        with (
            self._sidecar(4242),
            patch(
                "kiro_crew.cli_server.platform_compat.process_owns_port_listener",
                side_effect=OSError("lookup exploded"),
            ),
        ):
            assert _gateway_owns_port(6776) is False

    def test_proves_the_recorded_pid_without_listing_every_listener(self):
        """The proof asks about the recorded pid only. A system-wide listener
        scan (lsof on POSIX) costs 115-275 ms on a busy host, and a pooled
        control-plane backend runs this proof on every call that posts back."""
        from kiro_crew.cli_server import _gateway_owns_port

        scan = MagicMock(return_value=[4242])
        with (
            self._posix(),
            self._sidecar(4242),
            self._listeners([4242]),
            patch("kiro_crew.cli_server.platform_compat.find_listening_pids", scan),
            self._owner(self._me()),
            patch("kiro_crew.cli_server._is_kirocrew_process", return_value=True),
            patch("kiro_crew.cli_server.os.getuid", return_value=self._me(), create=True),
        ):
            assert _gateway_owns_port(6776) is True
        scan.assert_not_called()


class TestCliLoopbackAddress:
    """Secret-bearing CLI requests must be pinned to the verified endpoint.

    `localhost` can resolve to `::1` first on a dual-stack host, and the listener
    verification cannot distinguish an IPv6 squatter from the real IPv4 gateway,
    so a name-based URL could deliver `X-Local-Secret` to another local user's
    socket.
    """

    def test_cli_requests_use_the_loopback_literal(self, monkeypatch):
        import inspect

        from kiro_crew import cli_server

        monkeypatch.delenv("KIROCREW_BOUND_HOST", raising=False)
        assert cli_server.loopback_dial_host(6776) == "127.0.0.1"
        src = "".join(
            inspect.getsource(sys.modules[m]) for m in ("kiro_crew.cli_server", *cli_server._OWNERS)
        )
        # No CLI->gateway request may be built from the hostname.
        assert "http://localhost:{port}" not in src
        for fn in (cli_server._token, cli_server._logout, cli_server._print_token_url):
            body = inspect.getsource(fn)
            if "http://" in body:
                assert "loopback_url_host(port)" in body, fn.__name__

    def test_printed_browser_url_still_uses_the_canonical_host(self):
        """The URL handed to the browser must NOT be switched to 127.0.0.1 —
        the SPA's per-origin localStorage is keyed on `localhost`."""
        import inspect

        from kiro_crew import cli_server

        # The URL printing lives in _emit_session_urls, which _token calls. Inspect the
        # function that actually owns the invariant, and assert the call still happens,
        # so this stays a real check rather than passing on an empty search.
        body = inspect.getsource(cli_server._emit_session_urls)
        assert "resolve_dashboard_host(local_only=True)" in body
        assert 'print(f"http://{host}:{port}?token={token}")' in body
        assert "_emit_session_urls(" in inspect.getsource(cli_server._token)


class TestSpawnCliAuth:
    """``kirocrew spawn`` attaches X-Internal-Secret on every gateway call.

    Without it a non-loopback ``dashboard.url`` makes token_auth_middleware answer 403,
    which reads as ``"gateway not running"``.
    """

    def test_internal_secret_reads_local_secret_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "abc123"
        )

        from kiro_crew.cli_commands import _internal_secret

        assert _internal_secret(5476) == "abc123"

    def test_internal_secret_returns_empty_when_missing(self, tmp_path, monkeypatch):
        monkeypatch.setattr("kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "")

        from kiro_crew.cli_commands import _internal_secret

        assert _internal_secret(5476) == ""

    def test_spawn_list_sends_internal_secret_header(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(
            "kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "test-secret-xyz"
        )

        captured: list[urllib.request.Request] = []
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"agents": []}'
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        def fake_urlopen(req: urllib.request.Request, *_args: object) -> MagicMock:
            captured.append(req)
            return mock_resp

        monkeypatch.setattr("kiro_crew.cli_commands._gateway_send", fake_urlopen)

        from kiro_crew.cli_commands import _spawn

        args = argparse.Namespace(spawn_action="list", port=5476)
        _spawn(args)

        assert len(captured) == 1
        req = captured[0]
        assert req.full_url == "http://127.0.0.1:5476/api/spawn?queued=1"
        headers_lower = {k.lower(): v for k, v in dict(req.headers).items()}
        assert headers_lower["x-internal-secret"] == "test-secret-xyz"

    def test_spawn_run_sends_internal_secret_header(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr(
            "kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "run-secret-abc"
        )

        captured: list[urllib.request.Request] = []
        mock_resp = MagicMock()
        mock_resp.read.return_value = b'{"id": "agent-1", "task": "hi"}'
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)

        def fake_urlopen(req: urllib.request.Request, *_args: object) -> MagicMock:
            captured.append(req)
            return mock_resp

        monkeypatch.setattr("kiro_crew.cli_commands._gateway_send", fake_urlopen)

        from kiro_crew.cli_commands import _spawn_run

        args = argparse.Namespace(task="do thing", fire_and_forget=True, port=5476)
        _spawn_run(args, "http://localhost:5476")

        assert len(captured) == 1
        req = captured[0]
        assert req.full_url == "http://localhost:5476/api/spawn"
        assert req.data == b'{"task": "do thing"}'
        headers_lower = {k.lower(): v for k, v in dict(req.headers).items()}
        assert headers_lower["x-internal-secret"] == "run-secret-abc"
        assert headers_lower["content-type"] == "application/json"

    def test_spawn_list_403_prints_token_required(self, tmp_path, monkeypatch, capsys):
        """A bare 403 from the gateway is reported, not masked as 'not running'."""
        monkeypatch.setattr("kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "")

        def fake_urlopen(*_args: object, **_kwargs: object) -> None:
            raise urllib.error.HTTPError(
                "http://localhost:5476/api/spawn",
                403,
                "Forbidden",
                hdrs=None,  # type: ignore[arg-type]
                fp=None,
            )

        monkeypatch.setattr("kiro_crew.cli_commands._gateway_send", fake_urlopen)

        from kiro_crew.cli_commands import _spawn

        args = argparse.Namespace(spawn_action="list", port=5476)
        with pytest.raises(SystemExit) as excinfo:
            _spawn(args)
        assert excinfo.value.code == 1
        out = capsys.readouterr().err
        assert "Error" in out
        assert "gateway not running" not in out

    def test_spawn_list_timeout_reports_busy(self, monkeypatch, capsys):
        """A read timeout on spawn list reads as busy, not 'not running'."""
        monkeypatch.setattr("kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "s")
        monkeypatch.setattr(
            "kiro_crew.cli_commands._gateway_send",
            lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError("timed out")),
        )

        from kiro_crew.cli_commands import _spawn

        with pytest.raises(SystemExit) as excinfo:
            _spawn(argparse.Namespace(spawn_action="list", port=5476))
        assert excinfo.value.code == 1
        out = capsys.readouterr().err
        assert "busy" in out
        assert "gateway not running" not in out

    def test_spawn_run_timeout_reports_busy_and_points_at_list(self, monkeypatch, capsys):
        """A spawn-run timeout reports busy and points at `spawn list`, not a blind re-run."""
        monkeypatch.setattr("kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "s")
        monkeypatch.setattr(
            "kiro_crew.cli_commands._gateway_send",
            lambda *_a, **_k: (_ for _ in ()).throw(
                urllib.error.URLError(TimeoutError("timed out"))
            ),
        )

        from kiro_crew.cli_commands import _spawn_run

        args = argparse.Namespace(task="do thing", fire_and_forget=True, port=5476)
        with pytest.raises(SystemExit) as excinfo:
            _spawn_run(args, "http://localhost:5476")
        assert excinfo.value.code == 1
        out = capsys.readouterr().err
        assert "busy" in out
        assert "spawn list" in out
        assert "gateway not running" not in out

    def test_spawn_run_poll_timeout_reports_busy(self, monkeypatch, capsys):
        """A result poll that times out reads as busy, not as a lost gateway."""
        monkeypatch.setattr("kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "s")
        monkeypatch.setattr(
            "kiro_crew.cli_commands._time",
            SimpleNamespace(sleep=lambda _s: None, monotonic=lambda: 0.0),
        )
        started = MagicMock()
        started.read.return_value = b'{"id": "agent-1", "task": "hi"}'
        started.__enter__ = MagicMock(return_value=started)
        started.__exit__ = MagicMock(return_value=False)

        def fake_send(req: urllib.request.Request, *_a: object) -> MagicMock:
            if req.get_method() == "POST":
                return started
            raise TimeoutError("timed out")

        monkeypatch.setattr("kiro_crew.cli_commands._gateway_send", fake_send)

        from kiro_crew.cli_commands import _spawn_run

        args = argparse.Namespace(task="do thing", fire_and_forget=False, port=5476)
        with pytest.raises(SystemExit) as excinfo:
            _spawn_run(args, "http://localhost:5476")
        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "gateway on port 5476 is up but did not answer in time (busy)" in err
        assert "spawn list" in err
        assert "lost connection" not in err

    def _run_until_done(self, monkeypatch, capsys, done_status: dict) -> None:
        """Drive a blocking ``spawn run`` whose poll returns ``done_status`` once."""
        monkeypatch.setattr("kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "s")
        monkeypatch.setattr(
            "kiro_crew.cli_commands._time",
            SimpleNamespace(sleep=lambda _s: None, monotonic=lambda: 0.0),
        )
        started = MagicMock()
        started.read.return_value = b'{"id": "agent-1", "task": "hi"}'
        started.__enter__ = MagicMock(return_value=started)
        started.__exit__ = MagicMock(return_value=False)
        polled = MagicMock()
        polled.read.return_value = json.dumps(done_status).encode()
        polled.__enter__ = MagicMock(return_value=polled)
        polled.__exit__ = MagicMock(return_value=False)

        def fake_send(req: urllib.request.Request, *_a: object) -> MagicMock:
            return started if req.get_method() == "POST" else polled

        monkeypatch.setattr("kiro_crew.cli_commands._gateway_send", fake_send)
        from kiro_crew.cli_commands import _spawn_run

        _spawn_run(
            argparse.Namespace(task="do thing", fire_and_forget=False, port=5476),
            "http://localhost:5476",
        )

    def test_spawn_run_stopped_exits_nonzero(self, monkeypatch, capsys):
        """A user-stopped run (outcome=stopped, empty error) must not read as success."""
        with pytest.raises(SystemExit) as excinfo:
            self._run_until_done(
                monkeypatch,
                capsys,
                {"done": True, "outcome": "stopped", "error": "", "result": "partial"},
            )
        assert excinfo.value.code == 1
        captured = capsys.readouterr()
        assert "Stopped" in captured.err

    def test_spawn_run_completed_exits_zero(self, monkeypatch, capsys):
        """A completed run prints its result and returns (exit 0): back-compat."""
        self._run_until_done(
            monkeypatch,
            capsys,
            {"done": True, "outcome": "completed", "error": "", "result": "the answer"},
        )
        assert "the answer" in capsys.readouterr().out

    def test_spawn_run_no_outcome_no_error_exits_zero(self, monkeypatch, capsys):
        """An older gateway that sends no outcome and no error still exits 0."""
        self._run_until_done(
            monkeypatch,
            capsys,
            {"done": True, "result": "the answer"},
        )
        assert "the answer" in capsys.readouterr().out

    def test_spawn_run_error_exits_nonzero(self, monkeypatch, capsys):
        """A run that ended with an error exits 1 and reports the error."""
        with pytest.raises(SystemExit) as excinfo:
            self._run_until_done(
                monkeypatch,
                capsys,
                {"done": True, "outcome": "failed", "error": "boom", "result": ""},
            )
        assert excinfo.value.code == 1
        assert "boom" in capsys.readouterr().err

    def _list_rows(self, monkeypatch, capsys, payload: dict) -> str:
        """Run ``spawn list`` against a canned gateway answer and return stdout."""
        monkeypatch.setattr("kiro_crew.cli_commands.read_local_secret", lambda _port, **_kw: "s")
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps(payload).encode()
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        monkeypatch.setattr("kiro_crew.cli_commands._gateway_send", lambda _req, *_a: mock_resp)

        from kiro_crew.cli_commands import _spawn

        _spawn(argparse.Namespace(spawn_action="list", port=5476))
        return capsys.readouterr().out

    def test_spawn_list_queued_row_prints_no_terminal_controls(self, monkeypatch, capsys):
        """A queued spawn's id and task are agent-authored: no live escape, no forged row."""
        esc = "\x1b"
        out = self._list_rows(
            monkeypatch,
            capsys,
            {
                "agents": [],
                "queued": [
                    {
                        "id": f"q{esc}[2Jid",
                        "task": f"do it{esc}]0;pwned\x07\n  ✅ forged-row  done",
                    }
                ],
            },
        )
        assert esc not in out
        assert "\x07" not in out
        assert len(out.strip().splitlines()) == 1
        assert "forged-row" in out  # kept as visible text, on the SAME line

    def test_spawn_list_running_row_prints_no_terminal_controls(self, monkeypatch, capsys):
        """The running-agent rows share the queued rows' rule."""
        esc = "\x1b"
        out = self._list_rows(
            monkeypatch,
            capsys,
            {
                "agents": [
                    {"id": f"a{esc}[31m1", "task": f"t{esc}[2K\r\n  ✅ forged  done", "done": False}
                ],
                "queued": [],
            },
        )
        assert esc not in out
        assert "\r" not in out
        assert len(out.strip().splitlines()) == 1

    def test_spawn_list_failed_run_is_not_shown_as_success(self, monkeypatch, capsys):
        """A finished run whose outcome is failed shows the failure and its error."""
        out = self._list_rows(
            monkeypatch,
            capsys,
            {
                "agents": [
                    {
                        "id": "a1",
                        "task": "Reply PONG",
                        "done": True,
                        "outcome": "failed",
                        "error": "not signed in",
                    }
                ]
            },
        )
        assert "✅" not in out
        assert "❌" in out
        assert "failed" in out
        assert "not signed in" in out

    def test_spawn_list_stopped_run_is_not_shown_as_success(self, monkeypatch, capsys):
        """A user-stopped run carries no error, and is still not a success."""
        out = self._list_rows(
            monkeypatch,
            capsys,
            {
                "agents": [
                    {
                        "id": "a1",
                        "task": "Reply PONG",
                        "done": True,
                        "outcome": "stopped",
                        "error": "",
                        "stopped": True,
                    }
                ]
            },
        )
        assert "✅" not in out
        assert "⏹" in out
        assert "stopped" in out

    def test_spawn_list_unknown_outcome_is_not_shown_as_success(self, monkeypatch, capsys):
        """An outcome this client does not know never falls back to the success icon."""
        out = self._list_rows(
            monkeypatch,
            capsys,
            {"agents": [{"id": "a1", "task": "t", "done": True, "outcome": "timed_out"}]},
        )
        assert "✅" not in out
        assert "❌" in out
        assert "timed_out" in out

    def test_spawn_list_completed_run_is_shown_as_success(self, monkeypatch, capsys):
        """A completed run keeps the success icon and no note."""
        out = self._list_rows(
            monkeypatch,
            capsys,
            {
                "agents": [
                    {
                        "id": "a1",
                        "task": "Reply PONG",
                        "done": True,
                        "outcome": "completed",
                        "error": "",
                    }
                ]
            },
        )
        assert out == "  ✅ a1  Reply PONG\n"

    def test_spawn_list_failed_error_prints_no_terminal_controls(self, monkeypatch, capsys):
        """A failed run's error is agent-influenced: no live escape, no forged row."""
        esc = "\x1b"
        out = self._list_rows(
            monkeypatch,
            capsys,
            {
                "agents": [
                    {
                        "id": "a1",
                        "task": "t",
                        "done": True,
                        "outcome": "failed",
                        "error": f"boom{esc}]0;x\x07\n  ✅ forged",
                    }
                ]
            },
        )
        assert esc not in out
        assert "\x07" not in out
        assert len(out.strip().splitlines()) == 1
        assert "forged" in out  # kept as visible text, on the SAME line


class TestGatewayApiClientPort:
    """``spawn`` and ``artifact`` find the gateway the way ``status`` does.

    With nothing configured and one gateway on a non-default port, the run
    marker names that port; both commands must call it rather than 5476.
    """

    def _called_urls(
        self,
        monkeypatch: pytest.MonkeyPatch,
        argv: list[str],
        body: bytes,
        *,
        config_url: str = "",
        env_port: str | None = None,
    ) -> list:
        """Run *argv* with one gateway on 6776 and return each call as ``"<port> <url>"``."""
        monkeypatch.delenv("KIROCREW_BOUND_PORT", raising=False)
        if env_port is None:
            monkeypatch.delenv("KIROCREW_PORT", raising=False)
        else:
            monkeypatch.setenv("KIROCREW_PORT", env_port)
        mock_cfg = MagicMock()
        mock_cfg.dashboard.url = config_url
        monkeypatch.setattr(
            "kiro_crew.cli_server.KiroCrewConfig.load", MagicMock(return_value=mock_cfg)
        )
        monkeypatch.setattr("kiro_crew.cli_server.run_marker.marker_ports", lambda: [6776])
        monkeypatch.setattr("kiro_crew.cli_server._gateway_owns_port", lambda p: p == 6776)
        monkeypatch.setattr("kiro_crew.cli_commands.read_local_secret", lambda _p, **_kw: "s")
        urls: list[str] = []
        resp = MagicMock()
        resp.read.return_value = body
        resp.__enter__ = MagicMock(return_value=resp)
        resp.__exit__ = MagicMock(return_value=False)

        def fake_send(req: urllib.request.Request, port: int, *_a: object) -> MagicMock:
            urls.append(f"{port} {req.full_url}")
            return resp

        monkeypatch.setattr("kiro_crew.cli_commands._gateway_send", fake_send)
        monkeypatch.setattr(sys, "argv", ["kirocrew", *argv])
        from kiro_crew import cli

        cli.main()
        return urls

    def test_spawn_list_calls_the_marker_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        urls = self._called_urls(monkeypatch, ["spawn", "list"], b'{"agents": []}')
        assert urls == ["6776 http://127.0.0.1:6776/api/spawn?queued=1"]

    def test_spawn_port_flag_still_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        urls = self._called_urls(
            monkeypatch, ["spawn", "--port", "7001", "list"], b'{"agents": []}'
        )
        assert urls == ["7001 http://127.0.0.1:7001/api/spawn?queued=1"]

    def test_spawn_honours_the_configured_dashboard_port(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        urls = self._called_urls(
            monkeypatch, ["spawn", "list"], b'{"agents": []}', config_url="http://localhost:7778"
        )
        assert urls == ["7778 http://127.0.0.1:7778/api/spawn?queued=1"]

    def test_artifact_list_calls_the_marker_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        urls = self._called_urls(monkeypatch, ["artifact", "list"], b'{"artifacts": []}')
        assert urls == ["6776 http://127.0.0.1:6776/api/artifacts"]

    def test_artifact_honours_kirocrew_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        urls = self._called_urls(
            monkeypatch, ["artifact", "list"], b'{"artifacts": []}', env_port="6900"
        )
        assert urls == ["6900 http://127.0.0.1:6900/api/artifacts"]


class TestArtifactCli:
    """CLI-side coverage for security-critical paths in `_artifact`.

    The bulk of artifact behavior is exercised via the HTTP handler tests; this
    class focuses on the CLI's own gates (e.g. `is_sensitive_path()` refusal on
    `--content-file`).
    """

    def test_save_parses_an_explicit_slug(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # A subparser that never declared the flag exits at parse time, so this
        # pins the whole argv -> namespace -> command hop rather than the
        # forwarding alone.
        seen: dict[str, object] = {}
        from kiro_crew import cli

        monkeypatch.setattr(
            "kiro_crew.cli_commands._artifact",
            lambda args: seen.update(slug=args.slug, name=args.name),
        )
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "kirocrew",
                "artifact",
                "save",
                "--name",
                "Run Summary",
                "--slug",
                "chosen-by-hand",
                "--content",
                "body",
            ],
        )
        cli.main()
        assert seen == {"slug": "chosen-by-hand", "name": "Run Summary"}

    def test_save_refuses_sensitive_content_file(
        self, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # AUTOSDE security-controls: --content-file must be gated by
        # is_sensitive_path() before Path.read_text(encoding="utf-8") so a user (or script)
        # cannot exfiltrate ~/.aws/credentials by piping it into an artifact.
        from kiro_crew.cli_commands import _artifact

        monkeypatch.setattr("kiro_crew.cli_commands.is_sensitive_path", lambda _p: True)
        # Surface any HTTP call as a fatal so we can prove the function exited
        # at the security check, not at the network layer.
        monkeypatch.setattr(
            "kiro_crew.cli_commands._gateway_send",
            lambda *_a, **_kw: pytest.fail("_artifact must refuse before opening any HTTP request"),
        )

        args = argparse.Namespace(
            artifact_action="save",
            name="x",
            kind="widget",
            content=None,
            content_file="/tmp/should-be-refused",
            description="",
            tags=None,
        )
        with pytest.raises(SystemExit) as excinfo:
            _artifact(args)
        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "refusing to read sensitive path" in err

    @pytest.mark.parametrize(
        ("action", "advice"),
        [
            ("list", "try again"),
            ("save", "artifact list` before re-running"),
            ("update", "artifact list` before re-running"),
            ("delete", "artifact list` before re-running"),
        ],
    )
    def test_timeout_reports_busy(
        self,
        action: str,
        advice: str,
        capsys: pytest.CaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A gateway that took the request and never answered is busy, not a bare timeout.

        A read only asks for a retry; a write may land after the client gives up,
        so it points at ``artifact list`` instead of a blind re-run.
        """
        err = self._artifact_error(action, TimeoutError("timed out"), capsys, monkeypatch)
        assert "gateway on port 5476 is up but did not answer in time (busy)" in err
        assert advice in err

    @pytest.mark.parametrize("action", ["list", "show", "save", "update", "delete", "versions"])
    def test_refused_connection_reports_gateway_not_running(
        self, action: str, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A refused connection means no gateway: say so, not urllib's text, and not busy."""
        refused = urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))
        err = self._artifact_error(action, refused, capsys, monkeypatch)
        assert "gateway not running (cannot reach dashboard on port 5476)" in err
        assert "urlopen" not in err
        assert "busy" not in err

    def test_other_connection_failure_keeps_its_own_error(
        self, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Only a refused connection reads as not running; another failure keeps its text."""
        reset = urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer"))
        err = self._artifact_error("list", reset, capsys, monkeypatch)
        assert "Connection reset by peer" in err
        assert "gateway not running" not in err

    def _artifact_error(
        self,
        action: str,
        exc: Exception,
        capsys: pytest.CaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> str:
        """Run ``artifact <action>`` against a send that raises *exc*; return stderr."""
        from kiro_crew.cli_commands import _artifact

        monkeypatch.setattr("kiro_crew.cli_commands._client_port", lambda _p: 5476)
        monkeypatch.setattr("kiro_crew.cli_commands.read_local_secret", lambda _p, **_kw: "s")
        monkeypatch.setattr(
            "kiro_crew.cli_commands._gateway_send", lambda *_a, **_k: (_ for _ in ()).throw(exc)
        )
        args = argparse.Namespace(
            artifact_action=action,
            slug="x",
            name="x",
            content="body",
            content_file=None,
            tags=None,
            kind=None,
            description=None,
        )
        with pytest.raises(SystemExit) as excinfo:
            _artifact(args)
        assert excinfo.value.code == 1
        return capsys.readouterr().err

    def test_update_refuses_sensitive_content_file(
        self, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from kiro_crew.cli_commands import _artifact

        monkeypatch.setattr("kiro_crew.cli_commands.is_sensitive_path", lambda _p: True)
        monkeypatch.setattr(
            "kiro_crew.cli_commands._gateway_send",
            lambda *_a, **_kw: pytest.fail("_artifact must refuse before opening any HTTP request"),
        )

        args = argparse.Namespace(
            artifact_action="update",
            slug="x",
            content=None,
            content_file="/tmp/should-be-refused",
            name=None,
            description=None,
            tags=None,
        )
        with pytest.raises(SystemExit) as excinfo:
            _artifact(args)
        assert excinfo.value.code == 1
        err = capsys.readouterr().err
        assert "refusing to read sensitive path" in err
