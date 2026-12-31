"""The ``Connectivity`` gateway row of ``kirocrew doctor``.

``_doctor_gateway_reachability`` probes ``GET /api/status`` on loopback with a 2 s
deadline. A bare read ``TimeoutError`` means the connection was accepted and the
gateway then stalled, so the row reads busy; a connect-phase failure (a refusal, or
a ``URLError`` wrapping a timeout) reads not running. The 2 s deadline is short
enough that on native Windows a closed-port connect can time out inside the SYN-retry
window, so this row counts only a bare read timeout as busy rather than routing the
connect timeout through the shared ``loopback_http.deadline_expired``.
"""

from __future__ import annotations

import http.server
import threading
import time
import urllib.error
import urllib.request

import pytest
from loopback_servers import LoopbackHTTPServer

from kiro_crew import cli_server, loopback_http, port_resolution
from kiro_crew.doctor_checks import services
from kiro_crew.doctor_checks.services import DashboardBinding
from kiro_crew.service import live_target


def _binding(port: int = 5476) -> DashboardBinding:
    return DashboardBinding(host="127.0.0.1", port=port, creds={}, has_slack=False, local=True)


class TestGatewayRowBusyVsDown:
    def test_read_timeout_reads_busy(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A bare read timeout (connection accepted, gateway stalled) reads busy."""

        def _times_out(*_a: object, **_k: object) -> None:
            raise TimeoutError("read timed out")

        monkeypatch.setattr(loopback_http, "loopback_urlopen", _times_out)
        issues: list[str] = []
        services._doctor_gateway_reachability(_binding(), issues)
        out = capsys.readouterr().out
        assert "gateway:     ⏳ busy (up but did not answer)" in out
        assert "not running" not in out
        assert issues == []

    def test_connection_refused_reads_not_running(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A refused connection reads not running, keeping the restart remedy."""

        def _refused(*_a: object, **_k: object) -> None:
            raise urllib.error.URLError(ConnectionRefusedError("refused"))

        monkeypatch.setattr(loopback_http, "loopback_urlopen", _refused)
        issues: list[str] = []
        services._doctor_gateway_reachability(_binding(), issues)
        out = capsys.readouterr().out
        assert "gateway:     ⏹  not running" in out
        assert "busy" not in out

    def test_connect_phase_timeout_reads_not_running(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """A connect-phase timeout (URLError wrapping one) is the Windows closed-port
        shape at this 2 s deadline, so the row reads not running, not busy."""

        def _connect_timeout(*_a: object, **_k: object) -> None:
            raise urllib.error.URLError(TimeoutError("connect timed out"))

        monkeypatch.setattr(loopback_http, "loopback_urlopen", _connect_timeout)
        issues: list[str] = []
        services._doctor_gateway_reachability(_binding(), issues)
        out = capsys.readouterr().out
        assert "gateway:     ⏹  not running" in out
        assert "busy" not in out


class _Response:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def _gateway_answers(
    monkeypatch: pytest.MonkeyPatch, health: object, probed: list[str] | None = None
) -> None:
    """``/api/status`` refuses the bare request (token auth), as on a real install;
    ``/api/health`` answers ``health`` (bytes, or an exception to raise)."""

    def _urlopen(req: object, timeout: object = None) -> _Response:
        url = getattr(req, "full_url", str(req))
        if probed is not None:
            probed.append(url)
        if url.endswith("/api/status"):
            raise urllib.error.HTTPError(url, 401, "unauthorized", None, None)
        if isinstance(health, BaseException):
            raise health
        assert isinstance(health, bytes)
        return _Response(health)

    monkeypatch.setattr(loopback_http, "loopback_urlopen", _urlopen)


def _select(monkeypatch: pytest.MonkeyPatch, version: str | None) -> None:
    monkeypatch.setattr(live_target, "selected_version", lambda: (version, None))


class TestRunningVersionRow:
    """The ``running:`` row reads the gateway's own version from token-exempt
    ``/api/health`` and compares it with ``live_target.selected_version()``, the
    reading ``kirocrew status`` prints, so the two commands cannot disagree."""

    def test_match_reads_same_as_on_disk(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _select(monkeypatch, "1.2.3")
        probed: list[str] = []
        _gateway_answers(monkeypatch, b'{"ok": true, "version": "1.2.3"}', probed)
        issues: list[str] = []
        services._doctor_gateway_reachability(_binding(), issues)
        out = capsys.readouterr().out
        assert "gateway:     ✅ running (token auth enabled)" in out
        assert "running:     ✅ 1.2.3 (same as on disk)" in out
        assert "http://127.0.0.1:5476/api/health" in probed
        assert issues == []

    def test_the_desktop_and_wheel_spellings_read_same_as_on_disk(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _select(monkeypatch, "0.18.0rc3")
        _gateway_answers(monkeypatch, b'{"ok": true, "version": "0.18.0-rc.3"}')
        issues: list[str] = []
        services._doctor_gateway_reachability(_binding(), issues)
        assert "running:     ✅ 0.18.0-rc.3 (same as on disk)" in capsys.readouterr().out
        assert issues == []

    def test_mismatch_flags_restart_needed(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        _select(monkeypatch, "1.2.4")
        _gateway_answers(monkeypatch, b'{"ok": true, "version": "1.2.3"}')
        issues: list[str] = []
        services._doctor_gateway_reachability(_binding(), issues)
        out = capsys.readouterr().out
        assert "running:     ⚠️  1.2.3, on disk 1.2.4 (restart needed)" in out
        assert "Fix: `kirocrew restart`" in out
        assert issues == ["gateway restart needed (running version differs from on-disk)"]

    @pytest.mark.parametrize(
        "health",
        [
            b'{"ok": true}',
            b'{"ok": true, "version": ""}',
            b'{"ok": true, "version": 7}',
            b"not json",
            urllib.error.URLError("refused"),
        ],
        ids=["no-field", "empty", "not-a-string", "not-json", "unreachable"],
    )
    def test_missing_version_reads_unknown(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        health: object,
    ) -> None:
        _select(monkeypatch, "1.2.3")
        _gateway_answers(monkeypatch, health)
        issues: list[str] = []
        services._doctor_gateway_reachability(_binding(), issues)
        out = capsys.readouterr().out
        assert "running:     ⚠️  gateway version unknown (on disk 1.2.3)" in out
        assert issues == []

    def test_not_running_prints_no_version_row(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        probed: list[str] = []

        def _refused(req: object, timeout: object = None) -> None:
            probed.append(getattr(req, "full_url", str(req)))
            raise urllib.error.URLError(ConnectionRefusedError("refused"))

        monkeypatch.setattr(loopback_http, "loopback_urlopen", _refused)
        services._doctor_gateway_reachability(_binding(), [])
        out = capsys.readouterr().out
        assert "running:" not in out
        assert not any(url.endswith("/api/health") for url in probed)


class TestRelayKeySetRow:
    """The ``relay keys:`` row names the issuer key set the gateway cannot fetch,
    read from the owner ``/api/tunnel/status``, and is silent otherwise."""

    _CHECK = {
        "key_set_url": "https://issuer.example/.well-known/jwks.json",
        "key_set_error": "ClientConnectorError",
        "key_set_error_at": 1700000000.0,
        "key_set_ever_fetched": False,
    }

    def _run(
        self, monkeypatch: pytest.MonkeyPatch, payload: object, reads: list[tuple[int, str]]
    ) -> list[str]:
        _select(monkeypatch, "1.2.3")
        _gateway_answers(monkeypatch, b'{"ok": true, "version": "1.2.3"}')

        def _owner_get(port: int, route: str, *, operation: str) -> object:
            reads.append((port, route))
            return payload

        monkeypatch.setattr(cli_server, "_owner_get", _owner_get)
        issues: list[str] = []
        services._doctor_gateway_reachability(_binding(), issues)
        return issues

    def test_unreachable_key_set_names_the_url_and_the_host_to_allow(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        reads: list[tuple[int, str]] = []
        payload = {"state": "connected", "access_check": dict(self._CHECK)}
        issues = self._run(monkeypatch, payload, reads)
        out = capsys.readouterr().out
        assert reads == [(5476, "tunnel/status")]
        assert (
            "relay keys:  ❌ cannot fetch https://issuer.example/.well-known/jwks.json"
            " (ClientConnectorError)" in out
        )
        assert "allow outbound HTTPS (443)" in out
        assert " issuer.example by name" in out
        assert "gave up after" not in out
        assert issues == ["relay issuer key set unreachable (issuer.example)"]

    def test_a_timed_out_fetch_says_the_path_stalls(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        check = dict(self._CHECK, key_set_error="TimeoutError")
        issues = self._run(monkeypatch, {"access_check": check}, [])
        out = capsys.readouterr().out
        assert "(TimeoutError)" in out
        assert "The fetch gave up after 5 s: the path to it drops or stalls traffic." in out
        assert issues == ["relay issuer key set unreachable (issuer.example)"]

    def test_keys_still_held_from_an_earlier_fetch_narrow_what_is_refused(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        check = dict(self._CHECK, key_set_ever_fetched=True)
        self._run(monkeypatch, {"access_check": check}, [])
        out = capsys.readouterr().out
        assert "signed by a key this Crew does not hold yet are refused" in out
        assert "Requests through the relay are refused" not in out

    @pytest.mark.parametrize(
        "payload",
        [
            None,
            {"state": "connected"},
            {"state": "disabled", "access_check": None},
            {"state": "connected", "access_check": {"key_set_url": 7}},
        ],
        ids=["owner-read-failed", "no-check", "null-check", "malformed-check"],
    )
    def test_no_access_check_prints_no_row(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        payload: object,
    ) -> None:
        issues = self._run(monkeypatch, payload, [])
        assert "relay keys:" not in capsys.readouterr().out
        assert issues == []


def _health_server(version: str, hits: list[str]) -> LoopbackHTTPServer:
    """A loopback listener that answers every GET with ``version`` and records the path."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            hits.append(self.path)
            body = f'{{"ok": true, "version": "{version}"}}'.encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a: object) -> None:
            pass

    server = LoopbackHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_running_version_ignores_a_configured_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    """``no_proxy=localhost`` does not cover the literal ``127.0.0.1``, so a plain
    ``urlopen`` sends the health read to the proxy; the probe must reach the gateway."""
    gateway_hits: list[str] = []
    proxy_hits: list[str] = []
    gateway = _health_server("1.2.3", gateway_hits)
    proxy = _health_server("proxy", proxy_hits)
    try:
        for key in (
            "http_proxy",
            "HTTP_PROXY",
            "all_proxy",
            "ALL_PROXY",
            "NO_PROXY",
            "REQUEST_METHOD",
        ):
            monkeypatch.delenv(key, raising=False)
        monkeypatch.setenv("http_proxy", f"http://127.0.0.1:{proxy.server_address[1]}")
        monkeypatch.setenv("no_proxy", "localhost")
        # A fresh global opener, so the proxy env above is what a plain urlopen would see.
        monkeypatch.setattr(urllib.request, "_opener", None)

        version = services._running_gateway_version(gateway.server_address[1])
    finally:
        gateway.shutdown()
        proxy.shutdown()

    assert proxy_hits == []
    assert version == "1.2.3"
    assert gateway_hits == ["/api/health"]


@pytest.mark.parametrize(
    ("health", "selected", "line"),
    [
        (b'{"ok": true, "version": "1.2.3"}', "1.2.3", "aligned (1.2.3)"),
        (b'{"ok": true, "version": "1.2.3-rc.4"}', "1.2.3rc4", "aligned (1.2.3-rc.4)"),
        (
            b'{"ok": true, "version": "1.2.3"}',
            "1.2.4",
            "version_skew: the gateway runs 1.2.3, 1.2.4 is selected;"
            " restart the gateway to run it",
        ),
        (
            urllib.error.URLError("refused"),
            "1.2.3",
            "unknown (the gateway did not report its version; try `kirocrew doctor`)",
        ),
        (
            b'{"ok": true, "version": "1.2.3"}',
            None,
            "unknown (could not read the selected package's version; check the install)",
        ),
    ],
    ids=["aligned", "aligned-desktop-spelling", "skew", "no-gateway", "selected-unreadable"],
)
def test_bundle_version_alignment(
    monkeypatch: pytest.MonkeyPatch, health: object, selected: str | None, line: str
) -> None:
    """``kirocrew doctor --bundle``'s ``version_alignment:`` line reads the ``running:``
    row's two versions, on the port ``kirocrew status`` resolves; only a skew tries
    the owner read, and one that fails leaves the line without an age."""
    probed: list[str] = []
    owner_reads: list[int] = []
    monkeypatch.setattr(port_resolution, "resolve_client_port", lambda cli_port: 5476)
    monkeypatch.setattr(cli_server, "_owner_status", lambda port: owner_reads.append(port))
    _select(monkeypatch, selected)
    _gateway_answers(monkeypatch, health, probed)
    assert services._bundle_version_alignment() == line
    assert probed == ["http://127.0.0.1:5476/api/health"]
    assert owner_reads == ([5476] if line.startswith("version_skew") else [])


def test_bundle_version_alignment_ages_a_skew_from_the_owner_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A skew the owner sign-in can read carries ``kirocrew status``'s mismatch age."""
    monkeypatch.setattr(port_resolution, "resolve_client_port", lambda cli_port: 5476)
    _select(monkeypatch, "1.2.4")
    _gateway_answers(monkeypatch, b'{"ok": true, "version": "1.2.3"}')
    monkeypatch.setattr(
        cli_server,
        "_owner_status",
        lambda port: {"version": "1.2.3", "start_time": time.time() - 7200},
    )
    line = services._bundle_version_alignment()
    assert line.startswith("version_skew for at least ")
    assert line.endswith(
        ": the gateway runs 1.2.3, 1.2.4 is selected; restart the gateway to run it"
    )
