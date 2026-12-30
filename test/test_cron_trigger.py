"""Tests for cron trigger feature (shared helper, CLI, MCP tool)."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler
from threading import Thread
from unittest.mock import patch

import pytest
from loopback_servers import LoopbackHTTPServer

from kiro_crew.cron_trigger import trigger_cron_job
from kiro_crew.mcp_cron import _call_tool_inner

# ── Fixtures ──


@pytest.fixture(autouse=True)
def _cron_caller_is_named(named_cron_caller):
    """Every test in this module exercises cron field handling, not authorization.

    ``mcp_cron`` refuses a write from a caller it cannot name, so this states the
    precondition these tests always assumed. See the ``named_cron_caller``
    fixture in ``test/conftest.py``.
    """


class _MockDashboardHandler(BaseHTTPRequestHandler):
    """Minimal mock of the dashboard /api/crons/{id}/run endpoint."""

    secret = "test-secret-123"
    last_request_headers: dict = {}
    # (status, body) sent to an authenticated caller instead of the usual answer.
    forced_response: tuple[int, bytes] | None = None

    def do_POST(self):  # noqa: N802
        _MockDashboardHandler.last_request_headers = dict(self.headers)
        if "/api/crons/" in self.path and self.path.endswith("/run"):
            job_id = self.path.split("/api/crons/")[1].split("/run")[0]
            if self.headers.get("X-Internal-Secret") != self.secret:
                self.send_response(403)
                self.end_headers()
                self.wfile.write(b'{"error":"forbidden"}')
                return
            if _MockDashboardHandler.forced_response is not None:
                status, body = _MockDashboardHandler.forced_response
                self.send_response(status)
                self.end_headers()
                self.wfile.write(body)
                return
            if job_id == "aabbccddee":
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b'{"error":"job not found"}')
                return
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true,"name":"test-job-name"}')
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass


@pytest.fixture()
def mock_dashboard(tmp_path):
    """Start a mock dashboard server and write matching secret file."""
    server = LoopbackHTTPServer(("127.0.0.1", 0), _MockDashboardHandler)
    port = server.server_address[1]
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    secret_path = tmp_path / ".local_secret"
    secret_path.write_text(_MockDashboardHandler.secret)
    _MockDashboardHandler.forced_response = None
    yield port, tmp_path
    _MockDashboardHandler.forced_response = None
    server.shutdown()


# ── Shared Helper Tests ──


class TestTriggerCronJob:
    """Tests for the shared trigger_cron_job helper."""

    def test_success(self, mock_dashboard):
        port, cfg_dir = mock_dashboard
        ok, msg = trigger_cron_job("abc12345", port, cfg_dir / ".local_secret")
        assert ok is True
        assert "test-job-name" in msg
        assert "abc12345" in msg

    def test_not_found(self, mock_dashboard):
        port, cfg_dir = mock_dashboard
        ok, msg = trigger_cron_job("aabbccddee", port, cfg_dir / ".local_secret")
        assert ok is False
        assert "Job not found" in msg

    def test_gateway_unreachable(self, tmp_path):
        secret_path = tmp_path / ".local_secret"
        secret_path.write_text("fake")
        ok, msg = trigger_cron_job("abc12345", 19999, secret_path)
        assert ok is False
        assert "cannot reach gateway" in msg

    def test_slow_gateway_reports_busy(self, tmp_path):
        """A read timeout means the gateway took the trigger but is slow: busy, not unreachable."""
        secret_path = tmp_path / ".local_secret"
        secret_path.write_text("fake")
        with patch(
            "kiro_crew.cron_trigger.loopback_urlopen",
            side_effect=TimeoutError("timed out"),
        ):
            ok, msg = trigger_cron_job("abc12345", 19999, secret_path)
        assert ok is False
        assert "busy" in msg
        assert "the trigger may have run" in msg
        assert "cannot reach gateway" not in msg

    def test_sends_secret_header(self, mock_dashboard):
        port, cfg_dir = mock_dashboard
        trigger_cron_job("abc12345", port, cfg_dir / ".local_secret")
        assert (
            _MockDashboardHandler.last_request_headers.get("X-Internal-Secret") == "test-secret-123"
        )

    def test_wrong_secret_returns_403(self, mock_dashboard, tmp_path):
        port, _ = mock_dashboard
        wrong_secret = tmp_path / ".local_secret"
        wrong_secret.write_text("wrong-secret")
        ok, msg = trigger_cron_job("abc12345", port, wrong_secret)
        assert ok is False
        assert "HTTP 403" in msg

    def test_missing_secret_file(self, mock_dashboard, tmp_path):
        """When .local_secret doesn't exist, request is sent without header (gets 403)."""
        port, _ = mock_dashboard
        missing_path = tmp_path / "nonexistent" / ".local_secret"
        ok, msg = trigger_cron_job("abc12345", port, missing_path)
        assert ok is False
        assert "HTTP 403" in msg

    def test_secret_file_disappears_before_read(self, mock_dashboard, monkeypatch):
        """A concurrent secret cleanup behaves like an already-missing fallback."""
        port, cfg_dir = mock_dashboard
        secret_path = cfg_dir / ".local_secret"
        path_type = type(secret_path)
        original_read_text = path_type.read_text

        def remove_before_read(path, *args, **kwargs):
            if path == secret_path:
                path.unlink()
                raise FileNotFoundError(path)
            return original_read_text(path, *args, **kwargs)

        monkeypatch.setattr(path_type, "read_text", remove_before_read)
        with patch("kiro_crew.cron_trigger.run_marker.read_secret", return_value=None):
            ok, msg = trigger_cron_job("abc12345", port, secret_path)

        assert ok is False
        assert "HTTP 403" in msg

    def test_already_running_409_names_the_reason(self, mock_dashboard):
        """The gateway's 409 reason reaches the user next to the status code."""
        port, cfg_dir = mock_dashboard
        _MockDashboardHandler.forced_response = (409, b'{"error":"job is already running"}')
        ok, msg = trigger_cron_job("abc12345", port, cfg_dir / ".local_secret")
        assert ok is False
        assert msg == "Error: HTTP 409: job is already running"

    def test_403_with_only_a_code_uses_the_code(self, mock_dashboard):
        port, cfg_dir = mock_dashboard
        _MockDashboardHandler.forced_response = (403, b'{"code":"app_scope_denied"}')
        ok, msg = trigger_cron_job("abc12345", port, cfg_dir / ".local_secret")
        assert ok is False
        assert msg == "Error: HTTP 403: app_scope_denied"

    def test_wrong_secret_403_names_the_reason(self, mock_dashboard, tmp_path):
        port, _ = mock_dashboard
        wrong_secret = tmp_path / ".local_secret"
        wrong_secret.write_text("wrong-secret")
        ok, msg = trigger_cron_job("abc12345", port, wrong_secret)
        assert ok is False
        assert msg == "Error: HTTP 403: forbidden"

    @pytest.mark.parametrize(
        "body",
        [
            b"<html><body><h1>409 Conflict</h1></body></html>",
            b"",
            b'["job is already running"]',
            b'{"error": 7}',
            b'{"error": "   "}',
            b'{"error": "' + b"x" * 5000 + b'"}',
        ],
    )
    def test_unusable_body_keeps_the_bare_status(self, mock_dashboard, body):
        """HTML, empty, or non-string bodies are never echoed: the status stands alone."""
        port, cfg_dir = mock_dashboard
        _MockDashboardHandler.forced_response = (409, body)
        ok, msg = trigger_cron_job("abc12345", port, cfg_dir / ".local_secret")
        assert ok is False
        assert msg == "Error: HTTP 409"

    @pytest.mark.parametrize(
        "body",
        [b"<html><body>ok</body></html>", b"", b'["ok"]', b"\xff\xfe"],
        ids=["html", "empty", "json-list", "not-utf8"],
    )
    def test_unreadable_success_answer_is_reported_not_raised(self, mock_dashboard, body):
        """A 200 whose body is not a JSON object fails cleanly and says the job may have run."""
        port, cfg_dir = mock_dashboard
        _MockDashboardHandler.forced_response = (200, body)
        try:
            outcome: object = trigger_cron_job("abc12345", port, cfg_dir / ".local_secret")
        except (ValueError, AttributeError) as exc:
            outcome = f"escaped as {type(exc).__name__}"
        assert outcome == (
            False,
            "Error: gateway returned an unreadable answer; the trigger may have run",
        )

    def test_success_answer_cut_off_mid_read_is_reported_not_raised(self, tmp_path):
        """A 200 whose body breaks while being read is the same unreadable answer."""
        import http.client
        import io

        class _CutOff(io.BytesIO):
            def read(self, *_args):
                raise http.client.IncompleteRead(b'{"ok": tr')

        secret_path = tmp_path / ".local_secret"
        secret_path.write_text("fake")
        with patch("kiro_crew.cron_trigger.loopback_urlopen", return_value=_CutOff()):
            try:
                outcome: object = trigger_cron_job("abc12345", 19999, secret_path)
            except http.client.HTTPException as exc:
                outcome = f"escaped as {type(exc).__name__}"
        assert outcome == (
            False,
            "Error: gateway returned an unreadable answer; the trigger may have run",
        )

    def test_body_cut_off_mid_read_keeps_the_bare_status(self, tmp_path):
        """A body that breaks while being read cannot turn the refusal into a crash."""
        import http.client
        import io
        import urllib.error

        class _BrokenBody(io.BytesIO):
            def read(self, *_args):
                raise http.client.IncompleteRead(b'{"error": "job is')

        secret_path = tmp_path / ".local_secret"
        secret_path.write_text("fake")
        refusal = urllib.error.HTTPError(
            "http://127.0.0.1:1/api/crons/abc12345/run", 409, "Conflict", None, _BrokenBody()
        )
        with patch("kiro_crew.cron_trigger.loopback_urlopen", side_effect=refusal):
            ok, msg = trigger_cron_job("abc12345", 19999, secret_path)
        assert ok is False
        assert msg == "Error: HTTP 409"

    def test_long_reason_is_capped_and_control_chars_dropped(self, mock_dashboard):
        port, cfg_dir = mock_dashboard
        reason = "busy\x1b[31m\nline " + "x" * 500
        _MockDashboardHandler.forced_response = (
            409,
            json.dumps({"error": reason}).encode(),
        )
        ok, msg = trigger_cron_job("abc12345", port, cfg_dir / ".local_secret")
        assert ok is False
        assert msg.startswith("Error: HTTP 409: busy [31m line xxx")
        assert "\x1b" not in msg and "\n" not in msg
        assert msg.endswith("...")
        assert len(msg) == len("Error: HTTP 409: ") + 200

    def test_invalid_job_id_rejected(self, mock_dashboard):
        """Malformed job IDs are rejected before making HTTP request."""
        port, cfg_dir = mock_dashboard
        ok, msg = trigger_cron_job("../evil", port, cfg_dir / ".local_secret")
        assert ok is False
        assert "Invalid job ID format" in msg

    def test_invalid_job_id_slash(self, mock_dashboard):
        port, cfg_dir = mock_dashboard
        ok, msg = trigger_cron_job("abc/../../etc", port, cfg_dir / ".local_secret")
        assert ok is False
        assert "Invalid job ID format" in msg

    def test_invalid_job_id_too_long(self, mock_dashboard):
        port, cfg_dir = mock_dashboard
        ok, msg = trigger_cron_job("a" * 65, port, cfg_dir / ".local_secret")
        assert ok is False
        assert "Invalid job ID format" in msg


# ── Proxy-Leak Regression ──


class _MockProxyHandler(BaseHTTPRequestHandler):
    """Stand-in proxy that records anything urllib routes to it."""

    hits: list[dict] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        _MockProxyHandler.hits.append(
            {"requestline": self.requestline, "secret": self.headers.get("X-Internal-Secret")}
        )
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, format, *args):
        pass


_PROXY_ENV_KEYS = (
    "http_proxy",
    "HTTP_PROXY",
    "https_proxy",
    "HTTPS_PROXY",
    "all_proxy",
    "ALL_PROXY",
    "no_proxy",
    "NO_PROXY",
    # getproxies_environment ignores uppercase HTTP_PROXY when REQUEST_METHOD is
    # set (the httpoxy CGI guard). Clear it so the spelling set below takes
    # effect regardless of how the developer's shell is configured.
    "REQUEST_METHOD",
)


@pytest.fixture()
def mock_proxy():
    """Start a second real listener standing in for an env-configured proxy."""
    _MockProxyHandler.hits = []
    server = LoopbackHTTPServer(("127.0.0.1", 0), _MockProxyHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1], _MockProxyHandler.hits
    server.shutdown()


class TestSecretNeverReachesAProxy:
    """The trigger secret must reach the gateway and never a configured proxy.

    urllib has no implicit loopback exemption, so with ``http_proxy`` set this
    POST is otherwise sent to the proxy in absolute form with the secret header
    attached. Both listeners bind port 0, so the kernel hands out free ports and
    no ``xdist_group`` marker is needed.
    """

    def test_proxy_listener_never_sees_the_secret(self, mock_dashboard, mock_proxy, monkeypatch):
        port, cfg_dir = mock_dashboard
        proxy_port, proxy_hits = mock_proxy
        for key in _PROXY_ENV_KEYS:
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy_port}")
        _MockDashboardHandler.last_request_headers = {}

        ok, msg = trigger_cron_job("abc12345", port, cfg_dir / ".local_secret")

        assert ok is True, msg
        assert proxy_hits == [], f"secret reached the proxy: {proxy_hits}"
        assert (
            _MockDashboardHandler.last_request_headers.get("X-Internal-Secret")
            == _MockDashboardHandler.secret
        )


# ── MCP Tool Tests ──


class TestCronTriggerMCP:
    """Tests for the cron_trigger MCP tool handler."""

    def test_trigger_success(self, mock_dashboard, monkeypatch):
        port, cfg_dir = mock_dashboard
        monkeypatch.setenv("KIROCREW_HOME", str(cfg_dir))
        from kiro_crew import mcp_cron
        from kiro_crew.cron import CronService

        # The ownership gate reads the stored row, so the job has to exist and be
        # owned by this caller. Without that gate it is reachable without either, because an
        # unidentified caller was waved through -- which also meant a nonexistent
        # id could be POSTed to the dashboard.
        svc = CronService(base_dir=cfg_dir)
        job = svc.add_job(
            name="test-job-name",
            message="go",
            every_secs=120,
            session_key="dashboard:conftest-slot",
        )
        with (
            patch.object(mcp_cron, "config_dir", return_value=cfg_dir),
            patch.object(mcp_cron, "resolve_serving_port", lambda: port),
        ):
            result = _call_tool_inner("cron_trigger", {"job_id": job.id})
        assert "test-job-name" in result
        assert job.id in result
        assert "executing now" in result

    def test_trigger_already_running_names_the_reason(self, mock_dashboard, monkeypatch):
        port, cfg_dir = mock_dashboard
        monkeypatch.setenv("KIROCREW_HOME", str(cfg_dir))
        from kiro_crew import mcp_cron
        from kiro_crew.cron import CronService

        svc = CronService(base_dir=cfg_dir)
        job = svc.add_job(
            name="test-job-name",
            message="go",
            every_secs=120,
            session_key="dashboard:conftest-slot",
        )
        _MockDashboardHandler.forced_response = (409, b'{"error":"job is already running"}')
        with (
            patch.object(mcp_cron, "config_dir", return_value=cfg_dir),
            patch.object(mcp_cron, "resolve_serving_port", lambda: port),
        ):
            result = _call_tool_inner("cron_trigger", {"job_id": job.id})
        assert result == "Error: HTTP 409: job is already running"

    def test_trigger_names_the_calling_session(self, mock_dashboard, monkeypatch):
        """The trigger acts for the caller, so it sends that session's key and token."""
        port, cfg_dir = mock_dashboard
        monkeypatch.setenv("KIROCREW_HOME", str(cfg_dir))
        monkeypatch.setenv("KIROCREW_STUB_SESSION_TOKEN", "tok-trigger")
        from kiro_crew import mcp_cron
        from kiro_crew.cron import CronService

        svc = CronService(base_dir=cfg_dir)
        job = svc.add_job(
            name="test-job-name",
            message="go",
            every_secs=120,
            session_key="dashboard:conftest-slot",
        )
        _MockDashboardHandler.last_request_headers = {}
        with (
            patch.object(mcp_cron, "config_dir", return_value=cfg_dir),
            patch.object(mcp_cron, "resolve_serving_port", lambda: port),
        ):
            _call_tool_inner("cron_trigger", {"job_id": job.id})
        headers = _MockDashboardHandler.last_request_headers
        assert headers.get("X-Session-Key") == "dashboard:conftest-slot"
        assert headers.get("X-Session-Token") == "tok-trigger"
        assert headers.get("X-Internal-Secret") == "test-secret-123"

    def test_trigger_invalid_id(self, monkeypatch, tmp_path):
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        from kiro_crew import mcp_cron
        from kiro_crew.config import loader

        orig_port = loader.DASHBOARD_PORT
        loader.DASHBOARD_PORT = 19999
        try:
            with patch.object(mcp_cron, "config_dir", return_value=tmp_path):
                result = _call_tool_inner("cron_trigger", {"job_id": "../../etc"})
        finally:
            loader.DASHBOARD_PORT = orig_port
        assert "Invalid job ID format" in result


# ── CLI Tests ──


class TestCronTriggerCLI:
    """Tests for the CLI cron trigger subcommand."""

    def test_cli_subcommand_registered(self, tmp_path, capsys):
        """kirocrew cron trigger is a recognized subcommand with job_id argument."""
        import argparse

        from kiro_crew.cli_commands import _cron

        args = argparse.Namespace(cron_action="trigger", job_id="abc12345")
        from unittest.mock import patch as _patch

        with _patch(
            "kiro_crew.cron_trigger.trigger_cron_job_status",
            return_value=(True, "Triggered job: test-job (abc12345)", None),
        ) as mock_trigger:
            _cron(args)
        assert mock_trigger.call_args[0][0] == "abc12345"
        assert capsys.readouterr().out.strip() == "Triggered job: test-job (abc12345)"

    def test_cli_trigger_success(self, mock_dashboard, capsys):
        """CLI trigger prints success message."""
        import argparse

        from kiro_crew.cli_commands import _cron

        port, cfg_dir = mock_dashboard
        args = argparse.Namespace(cron_action="trigger", job_id="abc12345")

        from unittest.mock import patch as _patch

        with (
            _patch("kiro_crew.cli_commands.config_dir", return_value=cfg_dir),
            _patch(
                "kiro_crew.cli_commands.resolve_client_port_ex",
                lambda _cli: (port, True),
            ),
        ):
            _cron(args)

        captured = capsys.readouterr()
        assert "Triggered job:" in captured.out
        assert "abc12345" in captured.out

    def test_cli_trigger_not_found_exits_nonzero(self, mock_dashboard, capsys):
        """A failed trigger exits 1 so scripts can tell it from success."""
        import argparse

        from kiro_crew.cli_commands import _cron

        port, cfg_dir = mock_dashboard
        args = argparse.Namespace(cron_action="trigger", job_id="aabbccddee")

        with (
            patch("kiro_crew.cli_commands.config_dir", return_value=cfg_dir),
            patch(
                "kiro_crew.cli_commands.resolve_client_port_ex",
                lambda _cli: (port, True),
            ),
        ):
            with pytest.raises(SystemExit) as exc:
                _cron(args)
        assert exc.value.code == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err == "Job not found: aabbccddee\n"

    def test_cli_trigger_already_running_names_reason_and_exits_75(self, mock_dashboard, capsys):
        """A busy job exits 75 (EX_TEMPFAIL), so a script can retry it later."""
        import argparse

        from kiro_crew.cli_commands import _cron

        port, cfg_dir = mock_dashboard
        _MockDashboardHandler.forced_response = (
            409,
            b'{"error":"job is already running","code":"already_running"}',
        )
        args = argparse.Namespace(cron_action="trigger", job_id="abc12345")

        with (
            patch("kiro_crew.cli_commands.config_dir", return_value=cfg_dir),
            patch(
                "kiro_crew.cli_commands.resolve_client_port_ex",
                lambda _cli: (port, True),
            ),
        ):
            with pytest.raises(SystemExit) as exc:
                _cron(args)
        assert exc.value.code == 75
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err == "Error: HTTP 409: job is already running\n"

    def test_cli_trigger_invalid_id(self, capsys, tmp_path):
        """CLI rejects malformed job IDs."""
        import argparse

        from kiro_crew.cli_commands import _cron

        args = argparse.Namespace(cron_action="trigger", job_id="../evil")

        from unittest.mock import patch as _patch

        from kiro_crew.config import loader

        orig_port = loader.DASHBOARD_PORT
        loader.DASHBOARD_PORT = 19999
        try:
            with (
                _patch("kiro_crew.cli_commands.config_dir", return_value=tmp_path),
                pytest.raises(SystemExit) as exc,
            ):
                _cron(args)
        finally:
            loader.DASHBOARD_PORT = orig_port

        assert exc.value.code == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err == "Invalid job ID format: ../evil\n"

    @pytest.mark.parametrize("action", ["pause", "resume"])
    def test_cli_unknown_job_exits_nonzero(self, action, capsys, tmp_path):
        """pause and resume exit 1 on an unknown job id, with the reason on stderr."""
        import argparse

        from kiro_crew.cli_commands import _cron

        args = argparse.Namespace(cron_action=action, job_id="abc12345")

        with (
            patch("kiro_crew.cli_commands.config_dir", return_value=tmp_path),
            pytest.raises(SystemExit) as exc,
        ):
            _cron(args)
        assert exc.value.code == 1
        out = capsys.readouterr()
        assert out.out == ""
        assert out.err == "Job not found: abc12345\n"


# ── Tool Definition Tests ──


class TestCronTriggerToolDefinition:
    """Verify cron_trigger appears in tool list with correct schema."""

    def test_tool_listed(self):
        from kiro_crew.mcp_cron import _list_tools

        tools = _list_tools()
        names = [t["name"] for t in tools]
        assert "cron_trigger" in names

    def test_tool_schema(self):
        from kiro_crew.mcp_cron import _list_tools

        tools = _list_tools()
        trigger = next(t for t in tools if t["name"] == "cron_trigger")
        assert "job_id" in trigger["inputSchema"]["properties"]
        assert "job_id" in trigger["inputSchema"]["required"]


class TestCronTriggerCLIInAgentShell:
    """``kirocrew cron trigger`` from an agent's sandboxed shell names its own session."""

    def _run(self, monkeypatch, *, sandboxed: bool, windows: bool = False):
        import argparse
        from unittest.mock import patch as _patch

        from kiro_crew.cli_commands import _cron

        monkeypatch.setattr("kiro_crew.sandbox_launch_mark.launched_in_sandbox", lambda: sandboxed)
        monkeypatch.setattr("kiro_crew.platform_compat.IS_WINDOWS", windows)
        monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:alice")
        args = argparse.Namespace(cron_action="trigger", job_id="abc12345")
        with _patch(
            "kiro_crew.cron_trigger.trigger_cron_job_status",
            return_value=(True, "Triggered job: t (abc12345)", None),
        ) as mock_trigger:
            _cron(args)
        return mock_trigger.call_args

    def test_agent_shell_names_its_session_over_the_socket(self, monkeypatch):
        call = self._run(monkeypatch, sandboxed=True)
        assert call.kwargs["identity_headers"]["X-Session-Key"] == "dashboard:alice"
        assert call.kwargs["via_socket"] is True

    def test_a_windows_agent_shell_keeps_the_tcp_call(self, monkeypatch):
        """Windows has no gateway socket and no per-session hold: socket-only is unreachable."""
        call = self._run(monkeypatch, sandboxed=True, windows=True)
        assert call.kwargs.get("identity_headers") is None
        assert not call.kwargs.get("via_socket")

    def test_host_terminal_names_nothing(self, monkeypatch):
        call = self._run(monkeypatch, sandboxed=False)
        assert call.kwargs.get("identity_headers") is None
        assert not call.kwargs.get("via_socket")


def test_a_socket_only_trigger_never_falls_back_to_tcp(tmp_path, monkeypatch):
    """The agent-shell trigger carries its session token: with no gateway socket it is
    unreachable, and nothing is sent over TCP."""
    from kiro_crew import cron_trigger

    sent: list[str] = []
    monkeypatch.setattr(
        cron_trigger,
        "loopback_urlopen",
        lambda *a, **k: sent.append("tcp") or (_ for _ in ()).throw(AssertionError("tcp")),
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.urls.dashboard_socket_path", lambda port: str(tmp_path / "absent.sock")
    )
    ok, msg, status = cron_trigger.trigger_cron_job_status(
        "abc12345",
        1,
        tmp_path / "secret",
        identity_headers={"X-Session-Key": "dashboard:alice", "X-Session-Token": "t"},
        via_socket=True,
    )
    assert (ok, status, sent) == (False, None, [])
    assert "cannot reach gateway" in msg


@pytest.mark.parametrize(
    "body,expected",
    [
        ({"error": "job is already running", "code": "already_running"}, 409),
        ({"error": "cron store busy, please retry", "code": "cron_store_busy"}, None),
        ({"error": "the gateway is restarting", "code": "restarting"}, None),
    ],
)
def test_only_the_already_running_409_reads_as_already_running(
    tmp_path, monkeypatch, body, expected
):
    """A busy store or a restart answers 409 too; only the running job's 409 maps to
    ALREADY_RUNNING_STATUS, so `kirocrew cron trigger` exits 75 only for that one."""
    import io as _io
    import json as _json
    import urllib.error as _ue

    from kiro_crew import cron_trigger

    def refuse(req, *a, **k):
        raise _ue.HTTPError(
            req.full_url, 409, "Conflict", {}, _io.BytesIO(_json.dumps(body).encode())
        )

    monkeypatch.setattr(cron_trigger, "loopback_urlopen", refuse)
    ok, msg, status = cron_trigger.trigger_cron_job_status("abc12345", 1, tmp_path / "secret")
    assert (ok, status) == (False, expected)
    assert body["error"] in msg
