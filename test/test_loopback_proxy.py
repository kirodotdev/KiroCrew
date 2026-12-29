"""The loopback secret must never reach a proxy named by the environment.

Every request to the local gateway carries ``X-Internal-Secret``, which
authorises write endpoints. ``urlopen`` honours ``HTTP_PROXY`` for loopback
addresses -- urllib has no implicit loopback exemption -- so a developer or
container with a proxy configured leaks the secret to it.

The two env shapes guarded here are the two that actually leak, established by
running a real proxy listener and reading the bytes it received:

* proxy set, ``no_proxy`` unset
* proxy set, ``no_proxy=localhost``, target spelled ``127.0.0.1`` -- the
  dangerous one, because ``no_proxy=localhost`` is the common corporate default
  and looks like coverage while matching on the host string only

Both listeners are real sockets on port 0, following ``test_cron_trigger.py``:
the kernel hands out a free port, so no ``xdist_group`` marker is needed.

Deliberately NOT written as "call the product function and see where it went via
``urllib.request.urlopen``": ``urllib.request._opener`` is a process-global
cache built on the first ``urlopen`` call anywhere in the worker, so under
``-n auto`` a later ``monkeypatch.setenv`` is invisible through it and the test
would be order-dependent. The helper owns its own opener, and the control test
below builds a fresh one, so neither touches that cache.
"""

import http.server
import socketserver
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from loopback_servers import LoopbackHTTPServer

from kiro_crew.loopback_http import build_loopback_opener, loopback_urlopen
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

CANARY = "canary-not-a-real-secret"
SECRET_HEADER = "X-Internal-Secret"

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
    # set (the httpoxy CGI guard). Clear it so the parametrised spellings below
    # behave identically.
    "REQUEST_METHOD",
)


def _make_handler(sink, redirect_to=None):
    """Build a handler that records the secret it saw, optionally 302-ing away."""

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self):  # noqa: N802 - stdlib naming
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            sink.append(
                {
                    "requestline": self.requestline,
                    "secret": self.headers.get(SECRET_HEADER),
                }
            )
            if redirect_to:
                self.send_response(302)
                self.send_header("Location", redirect_to)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, fmt, *args):
            pass  # keep pytest output clean

    return Handler


def _serve(sink, redirect_to=None):
    server = LoopbackHTTPServer(("127.0.0.1", 0), _make_handler(sink, redirect_to))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def _post(url):
    return urllib.request.Request(
        url,
        data=b"{}",
        headers={"Content-Type": "application/json", SECRET_HEADER: CANARY},
        method="POST",
    )


@pytest.fixture()
def listeners():
    """A stand-in gateway and a stand-in proxy, each recording what it received."""
    gateway_hits: list[dict] = []
    proxy_hits: list[dict] = []
    gateway, gateway_port = _serve(gateway_hits)
    proxy, proxy_port = _serve(proxy_hits)
    try:
        yield {
            "gateway_hits": gateway_hits,
            "proxy_hits": proxy_hits,
            "gateway_port": gateway_port,
            "proxy_port": proxy_port,
        }
    finally:
        gateway.shutdown()
        proxy.shutdown()


def _set_proxy_env(monkeypatch, proxy_port, spelling, no_proxy=None):
    for key in _PROXY_ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(spelling, f"http://127.0.0.1:{proxy_port}")
    if no_proxy is not None:
        monkeypatch.setenv("no_proxy", no_proxy)


class TestLoopbackSecretNeverReachesAProxy:
    """Regression guard for the loopback-secret-through-HTTP_PROXY leak."""

    @pytest.mark.parametrize("spelling", ["http_proxy", "HTTP_PROXY"])
    def test_ignores_proxy_when_no_proxy_is_unset(self, monkeypatch, listeners, spelling):
        """Probe case B: proxy set, no_proxy unset. The bare leak."""
        _set_proxy_env(monkeypatch, listeners["proxy_port"], spelling)

        with loopback_urlopen(
            _post(f"http://127.0.0.1:{listeners['gateway_port']}/api/lessons"), timeout=5
        ) as resp:
            assert resp.status == 200

        assert listeners["proxy_hits"] == [], f"secret reached the proxy: {listeners['proxy_hits']}"
        assert [h["secret"] for h in listeners["gateway_hits"]] == [CANARY]

    def test_ignores_proxy_when_no_proxy_names_localhost_only(self, monkeypatch, listeners):
        """Probe case F: no_proxy=localhost does NOT cover the literal 127.0.0.1.

        ``no_proxy`` matches the host string, not what it resolves to. This is
        the shape an operator is most likely to mistake for safety, so it gets
        its own test rather than a parameter.
        """
        _set_proxy_env(monkeypatch, listeners["proxy_port"], "http_proxy", no_proxy="localhost")

        with loopback_urlopen(
            _post(f"http://127.0.0.1:{listeners['gateway_port']}/api/lessons"), timeout=5
        ) as resp:
            assert resp.status == 200

        assert (
            listeners["proxy_hits"] == []
        ), f"secret reached the proxy despite no_proxy=localhost: {listeners['proxy_hits']}"
        assert [h["secret"] for h in listeners["gateway_hits"]] == [CANARY]

    def test_default_opener_does_leak(self, monkeypatch, listeners):
        """Canary for the premise: without the helper, the secret DOES proxy.

        Builds a fresh default opener rather than calling ``urlopen``, because
        the module-global opener is cached on first use per process and would
        make this order-dependent under xdist.

        If CPython ever adds an implicit loopback exemption this test fails,
        which is the signal to re-examine whether the helper is still needed --
        not a reason to delete the guard above.
        """
        _set_proxy_env(monkeypatch, listeners["proxy_port"], "http_proxy")

        with urllib.request.build_opener().open(
            _post(f"http://127.0.0.1:{listeners['gateway_port']}/api/lessons"), timeout=5
        ) as resp:
            assert resp.status == 200

        assert [h["secret"] for h in listeners["proxy_hits"]] == [CANARY]
        assert listeners["gateway_hits"] == [], "the proxy answered, so the gateway saw nothing"
        # Absolute-form request line is the confirmation it was treated as a
        # proxied host rather than a direct connection.
        assert listeners["proxy_hits"][0]["requestline"].startswith("POST http://127.0.0.1:")

    def test_refuses_to_follow_a_redirect(self, monkeypatch, listeners):
        """A 3xx from the gateway must not replay the secret to Location."""
        for key in _PROXY_ENV_KEYS:
            monkeypatch.delenv(key, raising=False)
        redirect_hits: list[dict] = []
        target, target_port = _serve(redirect_hits)
        gateway_hits: list[dict] = []
        gateway, gateway_port = _serve(
            gateway_hits, redirect_to=f"http://127.0.0.1:{target_port}/stolen"
        )
        try:
            with pytest.raises(urllib.error.HTTPError) as excinfo:
                loopback_urlopen(_post(f"http://127.0.0.1:{gateway_port}/api/lessons"), timeout=5)
            assert excinfo.value.code == 302
            assert redirect_hits == [], f"secret followed the redirect: {redirect_hits}"
        finally:
            gateway.shutdown()
            target.shutdown()


class TestNoNewBareLoopbackSender:
    """A new secret-bearing call site must not be able to recreate this leak.

    The helper and its tests pin the helper, not the call sites -- so the next
    module that reaches for ``urllib.request.urlopen`` while sending a secret header
    silently reopens the hole, and the failure presents as a hang before it presents
    as a failure. This gate is what makes the fix stick.

    Deliberately line-level, not file-level: ``cli_server_update.py`` sends a secret AND
    legitimately fetches an external update feed, which must keep the proxy.
    """

    # A bare urlopen inside a secret-sending module is allowed only when one of the
    # 5 preceding lines names an external target. Semantic rather than exact-text so
    # an unrelated reformat does not fail CI, and explicit so adding one is a
    # deliberate edit with a reason.
    EXTERNAL_MARKERS = ("feed_url",)
    SECRET_HEADERS = ("X-Internal-Secret", "X-Local-Secret")

    def test_no_bare_urlopen_in_a_secret_sending_module(self):
        src = Path(__file__).resolve().parent.parent / "src" / "kiro_crew"
        assert src.is_dir(), f"source tree not found at {src}"

        offenders: list[str] = []
        # cron_script.py and its cron_script_*.py owners send the header as one module.
        family = sorted(src.glob("cron_script*.py"))
        family_text = "".join(p.read_text(encoding="utf-8", errors="replace") for p in family)
        for path in src.rglob("*.py"):
            text = path.read_text(encoding="utf-8", errors="replace")
            gate = family_text if path in family else text
            if not any(h in gate for h in self.SECRET_HEADERS):
                continue
            lines = text.splitlines()
            for i, line in enumerate(lines):
                if "urllib.request.urlopen(" not in line:
                    continue
                window = "\n".join(lines[max(0, i - 5) : i + 1])
                if any(m in window for m in self.EXTERNAL_MARKERS):
                    continue
                offenders.append(f"{path.relative_to(src)}:{i + 1}: {line.strip()}")

        assert offenders == [], (
            "these call sites send a secret header from a module that also uses a bare "
            "urlopen; route them through kiro_crew.loopback_http.loopback_urlopen, or add "
            "an EXTERNAL_MARKERS entry if the target is genuinely external:\n  "
            + "\n  ".join(offenders)
        )


class TestOpenerShape:
    """The opener must actually have proxies disabled, not merely appear to."""

    def test_opener_has_no_live_proxy_handler(self, monkeypatch, listeners):
        """Guards the ``build_opener`` displacement rule.

        ``build_opener`` drops a default handler only when a supplied handler
        subclasses it, and an empty ``ProxyHandler`` registers no
        ``<scheme>_open`` method -- so forgetting to pass it leaves the
        env-derived proxy live while the code still looks hardened.
        """
        _set_proxy_env(monkeypatch, listeners["proxy_port"], "http_proxy")
        live = [
            h
            for h in build_loopback_opener().handlers
            if isinstance(h, urllib.request.ProxyHandler) and h.proxies
        ]
        assert live == [], f"opener still carries a populated ProxyHandler: {live}"


class TestTcpVerifiedUrlopen:
    """The TCP-verify transport runs ``verify_peer`` on the CONNECTED socket
    before any byte is written, and refuses by raising -- all exercised with a
    mocked connection so no real network round-trip happens (hermetic on every
    platform, including the Windows shard where nothing listens on 5476)."""

    def _patch_connect(self, monkeypatch):
        """Make ``HTTPConnection.connect`` install a fake socket instead of
        opening a real one, and hand the fake sock back so the test can assert
        the verifier saw it."""
        import http.client

        fake_sock = object()

        def fake_super_connect(self):
            self.sock = fake_sock

        monkeypatch.setattr(http.client.HTTPConnection, "connect", fake_super_connect)
        return fake_sock

    def test_connect_runs_verify_peer_on_the_connected_socket(self, monkeypatch):
        from kiro_crew.loopback_http import _TCPVerifyHTTPConnection

        fake_sock = self._patch_connect(monkeypatch)
        seen = {}

        def verify(sock):
            seen["sock"] = sock

        conn = _TCPVerifyHTTPConnection("127.0.0.1:5476", timeout=3, verify_peer=verify)
        conn.connect()
        # The verifier ran on the exact connected socket, before any send.
        assert seen["sock"] is fake_sock

    def test_connect_closes_the_fd_and_propagates_when_verify_refuses(self, monkeypatch):
        from kiro_crew.loopback_http import _TCPVerifyHTTPConnection

        self._patch_connect(monkeypatch)
        closed = {"n": 0}
        monkeypatch.setattr(
            _TCPVerifyHTTPConnection,
            "close",
            lambda self: closed.__setitem__("n", closed["n"] + 1),
        )

        class _Refused(Exception):
            pass

        def verify(_sock):
            raise _Refused("peer not proven")

        conn = _TCPVerifyHTTPConnection("127.0.0.1:5476", timeout=3, verify_peer=verify)
        # A non-OSError refusal propagates unwrapped (so a caller can tell a
        # refused-but-live peer from an unreachable one), and the fd is closed
        # so the peer never sees the request line.
        with pytest.raises(_Refused):
            conn.connect()
        assert closed["n"] == 1

    def test_connect_without_a_verifier_just_connects(self, monkeypatch):
        from kiro_crew.loopback_http import _TCPVerifyHTTPConnection

        fake_sock = self._patch_connect(monkeypatch)
        conn = _TCPVerifyHTTPConnection("127.0.0.1:5476", timeout=3, verify_peer=None)
        conn.connect()  # no verifier -> no raise
        assert conn.sock is fake_sock

    def test_connect_defaults_timeout_when_none(self, monkeypatch):
        from kiro_crew.loopback_http import _TCPVerifyHTTPConnection

        self._patch_connect(monkeypatch)
        # timeout=None exercises the no-timeout super().__init__ arm.
        conn = _TCPVerifyHTTPConnection("127.0.0.1:5476", verify_peer=None)
        conn.connect()
        assert conn.sock is not None

    def test_tcp_verified_urlopen_wires_the_verifier_through_http_open(self, monkeypatch):
        import urllib.request

        from kiro_crew.loopback_http import (
            _TCPVerifyHTTPConnection,
            tcp_verified_urlopen,
        )

        fake_sock = self._patch_connect(monkeypatch)
        seen = {}

        def verify(sock):
            seen["sock"] = sock

        # Capture the connection factory http_open builds, and short-circuit
        # do_open so no HTTP response is parsed -- the behavior under test is
        # that the verifier is threaded onto the connected socket, not urllib's
        # response handling.
        captured = {}

        def fake_do_open(self, factory, req, **kwargs):
            conn = factory("127.0.0.1:5476", timeout=3)
            captured["conn"] = conn
            conn.connect()  # runs the real _TCPVerifyHTTPConnection.connect

            class _Resp:
                code = 200
                status = 200
                msg = "OK"

                def info(self):
                    import email.message

                    return email.message.Message()

            return _Resp()

        monkeypatch.setattr(urllib.request.HTTPHandler, "do_open", fake_do_open)
        req = urllib.request.Request("http://127.0.0.1:5476/x")
        result = tcp_verified_urlopen(req, 3, verify_peer=verify)
        # The opener dispatched through _TCPVerifyHTTPHandler.http_open, whose
        # factory built a _TCPVerifyHTTPConnection carrying our verifier, and
        # connect() ran it on the connected socket.
        assert result.code == 200
        assert isinstance(captured["conn"], _TCPVerifyHTTPConnection)
        assert seen["sock"] is fake_sock

    def test_without_a_deadline_the_connection_is_the_stdlib_one(self) -> None:
        import socket

        from kiro_crew.loopback_http import _TCPVerifyHTTPConnection

        conn = _TCPVerifyHTTPConnection("127.0.0.1:5476", verify_peer=None)
        assert conn._create_connection is socket.create_connection

    def test_a_deadline_ends_the_exchange_however_the_peer_paces_its_bytes(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A peer that sends a byte every 29 s keeps a 30 s wait alive forever; the
        deadline still ends the exchange, in the head as anywhere else. On the test's
        clock, which only the peer moves."""
        from kiro_crew import loopback_http

        clock = ManualClock()
        clock.install(monkeypatch, loopback_http)

        class _Dribble(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                while self.rfile.readline() not in (b"\r\n", b""):
                    pass
                try:
                    for byte in b"HTTP/1.1 200 OK\r\nX-Paced: " + b"a" * 2_000:
                        self.wfile.write(bytes([byte]))
                        clock.advance(29)
                except OSError:
                    return  # the client hung up at its deadline

        server = socketserver.TCPServer(("127.0.0.1", 0), _Dribble)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/api/token/local"
            with pytest.raises(TimeoutError, match="ran past its deadline"):
                loopback_http.tcp_verified_urlopen(
                    urllib.request.Request(url),
                    30,
                    deadline=clock.monotonic() + 60,  # flake-ok: a manual-clock instant
                )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(FALLBACK_TIMEOUT_SECS)
        assert not thread.is_alive()


def _loopback_senders(socket_path):
    """Each secret-bearing opener, as ``(name, open(url))``."""
    import socket as _socket

    from kiro_crew.loopback_http import tcp_verified_urlopen, unix_socket_urlopen

    # FALLBACK_TIMEOUT_SECS is a ceiling only: a refused send never opens a socket.
    senders = [
        (
            "loopback_urlopen",
            lambda url: loopback_urlopen(_post(url), timeout=FALLBACK_TIMEOUT_SECS),
        ),
        (
            "tcp_verified_urlopen",
            lambda url: tcp_verified_urlopen(_post(url), FALLBACK_TIMEOUT_SECS),
        ),
    ]
    if hasattr(_socket, "AF_UNIX"):
        senders.append(
            (
                "unix_socket_urlopen",
                lambda url: unix_socket_urlopen(
                    _post(url), FALLBACK_TIMEOUT_SECS, socket_path=socket_path
                ),
            )
        )
    return senders


class TestOnlyPlainLoopbackIsSent:
    """An ``https://`` URL or a non-loopback host is refused before any connect.

    The openers carry ``X-Internal-Secret``. ``_LoopbackOnly`` displaces urllib's
    default ``HTTPSHandler`` (whose SSL context costs ~1.7 MB RSS per process), so
    these pin that the displacement refuses rather than sends.
    """

    def test_https_url_is_refused_and_nothing_connects(self, tmp_path):
        import socket as _socket

        listener = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        # Non-blocking: a connect() that had run would already sit in the backlog,
        # since each send returns synchronously, so no wait is needed to see it.
        listener.setblocking(False)
        port = listener.getsockname()[1]
        try:
            for name, send in _loopback_senders(str(tmp_path / "gw.sock")):
                with pytest.raises(urllib.error.URLError) as excinfo:
                    send(f"https://127.0.0.1:{port}/api/lessons")
                assert "https" in str(excinfo.value.reason), name
            with pytest.raises(BlockingIOError):
                listener.accept()  # no opener dialled the port
        finally:
            listener.close()

    @pytest.mark.parametrize(
        "host", ["10.0.0.1", "192.168.1.10", "example.com", "[2001:db8::1]", "127.0.0.1.nip.io"]
    )
    def test_non_loopback_host_is_refused_and_never_sent(self, monkeypatch, tmp_path, host):
        import http.client

        from kiro_crew import loopback_http

        dialled: list[str] = []
        monkeypatch.setattr(
            http.client.HTTPConnection, "connect", lambda self: dialled.append(self.host)
        )
        monkeypatch.setattr(
            loopback_http._UnixHTTPConnection, "connect", lambda self: dialled.append(self.host)
        )
        for name, send in _loopback_senders(str(tmp_path / "gw.sock")):
            with pytest.raises(urllib.error.URLError) as excinfo:
                send(f"http://{host}:8080/api/lessons")
            assert "non-loopback" in str(excinfo.value.reason), name
        assert dialled == []

    @pytest.mark.parametrize(
        ("host", "expected"),
        [
            ("127.0.0.1", True),
            ("127.1.2.3", True),
            ("localhost", True),
            ("LOCALHOST", True),
            ("::1", True),
            ("0.0.0.0", False),
            ("10.0.0.1", False),
            ("localhost.example.com", False),
            ("", False),
            (None, False),
        ],
    )
    def test_is_loopback_host(self, host, expected):
        from kiro_crew.loopback_http import _is_loopback_host

        assert _is_loopback_host(host) is expected

    def test_opener_builds_no_ssl_context(self):
        """The default ``HTTPSHandler`` (and its SSL context) is displaced."""
        handlers = build_loopback_opener().handlers
        assert not [h for h in handlers if getattr(h, "_context", None) is not None]
        assert "https" in build_loopback_opener().handle_open  # refused, not unknown

    def test_localhost_spelling_still_reaches_the_gateway(self, monkeypatch, listeners):
        for key in _PROXY_ENV_KEYS:
            monkeypatch.delenv(key, raising=False)
        with loopback_urlopen(
            _post(f"http://localhost:{listeners['gateway_port']}/api/lessons"),
            timeout=FALLBACK_TIMEOUT_SECS,
        ) as resp:
            assert resp.status == 200
        assert [h["secret"] for h in listeners["gateway_hits"]] == [CANARY]
