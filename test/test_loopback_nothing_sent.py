"""A loopback request that failed before a byte was written reads as nothing sent, on both transports.

``loopback_http.nothing_sent`` is the one rule: the ``browser`` tool's transport
(``mcp_tools/browser._send_json``) and every other tool's (``mcp_core_parts/
gateway._send``) both read it. ``urllib`` wraps a failed connect and a failed
send in the same ``URLError``, so the connection classes in ``loopback_http`` mark
what fails while connecting; a failure after that stays an unknown outcome.

Each case goes through the real urllib opener. Connect failures that a loopback
host cannot be made to produce on demand, or not without racing other
processes for a port (a refusal, ``EACCES``, ``ENOTSOCK``, a connect timeout),
are raised by the dial itself, the one function the connection calls to
connect; everything after the dial is real.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import socket
import threading
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from kiro_crew import agent_ipc_client, loopback_http, mcp_core
from kiro_crew.browser_harness import op_classes
from kiro_crew.dashboard.handlers import browser_card_ask
from kiro_crew.mcp_tools import browser
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

_HAS_UNIX = hasattr(socket, "AF_UNIX")
_Opener = Callable[..., Any]


@pytest.fixture(autouse=True)
def _shim(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    patch = _floor_monkeypatch
    patch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:chat-1-2")
    patch.setattr(mcp_core, "_vet_browse_governance", lambda _k: None)
    patch.setattr(mcp_core, "_session_key_header_error", lambda _k: None)
    patch.setattr(mcp_core, "_internal_secret", lambda: "test-secret")
    patch.setattr(mcp_core, "_session_token_header", lambda: {})
    # A refusal on the gateway path: no moved gateway to chase, no same-port retry wait.
    patch.setattr(mcp_core, "_replay_target", lambda _base: None)
    patch.setattr(mcp_core, "_REFUSED_RETRY_BACKOFFS", ())


def _tcp() -> _Opener:
    def _open(req: Any, timeout: float, **_kw: Any) -> Any:
        return loopback_http.loopback_urlopen(req, timeout)

    return _open


def _dial_raises(monkeypatch: pytest.MonkeyPatch, exc: BaseException) -> None:
    """The TCP connection's dial raises *exc*, as the OS would at ``connect()``."""

    def _dial(*_a: Any, **_kw: Any) -> socket.socket:
        raise exc

    monkeypatch.setattr(loopback_http, "ascii_host_connection", _dial)


class _Peer:
    """A real loopback listener that takes one request, then does *then* to the connection."""

    def __init__(self, then: Callable[[socket.socket], None]) -> None:
        self._listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._listener.bind(("127.0.0.1", 0))
        self._listener.listen(1)
        self.port = self._listener.getsockname()[1]
        self.received = b""
        self._then = then
        self._stop = threading.Event()
        self._conn: socket.socket | None = None
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        conn, _ = self._listener.accept()
        self._conn = conn
        with conn:
            if self._stop.is_set():
                return
            conn.settimeout(FALLBACK_TIMEOUT_SECS)
            self._then(conn)

    def read_request(self, conn: socket.socket) -> None:
        while b"\r\n\r\n" not in self.received:
            chunk = conn.recv(65536)
            if not chunk:
                return
            self.received += chunk

    def close(self) -> None:
        self._stop.set()
        # Closing a listener does not wake an accept() blocked on it on every OS,
        # so a peer no client ever reached is woken by connecting to it.
        if self._conn is None:
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", self.port)):
                pass

        def _stopped() -> bool:
            # Shutting the accepted connection wakes a recv() still waiting on it.
            if self._conn is not None:
                with contextlib.suppress(OSError):
                    self._conn.shutdown(socket.SHUT_RDWR)
            return not self._thread.is_alive()

        try:
            wait_until(_stopped, describe=lambda: "the peer thread is still running")
        finally:
            self._listener.close()


def _reset(conn: socket.socket) -> None:
    """Close with an RST (``SO_LINGER`` 0) instead of a FIN."""
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")


@pytest.fixture
def reset_after_request() -> Iterator[_Peer]:
    """The gateway read the whole request head, then the connection was reset."""
    peer: _Peer

    def _then(conn: socket.socket) -> None:
        peer.read_request(conn)
        _reset(conn)

    peer = _Peer(_then)
    yield peer
    peer.close()


@pytest.fixture
def reset_mid_body() -> Iterator[_Peer]:
    """The gateway read part of the request, then reset the connection while it was sent."""
    peer: _Peer

    def _then(conn: socket.socket) -> None:
        peer.received = conn.recv(1024)
        _reset(conn)

    peer = _Peer(_then)
    yield peer
    peer.close()


# --- the two transports -------------------------------------------------------------


def _via_browser(opener: _Opener, monkeypatch: pytest.MonkeyPatch, port: int) -> bool:
    """Whether the browser tool reads the failure as a lost answer (outcome unknown)."""
    monkeypatch.setattr(mcp_core, "_api_urlopen", opener)
    monkeypatch.setattr(mcp_core, "_api_base", lambda: f"http://127.0.0.1:{port}")
    status, payload = browser._post_command("k", "click", {}, "", FALLBACK_TIMEOUT_SECS)
    assert status is None
    return browser._lost_reply(status, payload)


def _via_gateway(opener: _Opener, monkeypatch: pytest.MonkeyPatch, port: int) -> bool:
    """Whether ``gateway._send`` marks the failure ``transport_error`` (outcome unknown)."""
    monkeypatch.setattr(mcp_core, "_api_urlopen", opener)
    monkeypatch.setattr(mcp_core, "_resolve_api_target", lambda: (f"http://127.0.0.1:{port}", ""))
    out = mcp_core._send(
        "/api/spawn",
        data=json.dumps({"task": "t"}).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
        timeout=FALLBACK_TIMEOUT_SECS,
        mark_transport_error=True,
    )
    assert "error" in out
    return out.get("transport_error") is True


_TRANSPORTS = {"browser": _via_browser, "gateway": _via_gateway}
transport = pytest.mark.parametrize("via", sorted(_TRANSPORTS))


# --- nothing sent -------------------------------------------------------------------


@transport
def test_a_refused_connect_is_nothing_sent(via: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _dial_raises(monkeypatch, ConnectionRefusedError(errno.ECONNREFUSED, "refused"))
    assert _TRANSPORTS[via](_tcp(), monkeypatch, 9) is False


@pytest.mark.skipif(not _HAS_UNIX, reason="no AF_UNIX on this platform")
@transport
def test_a_missing_socket_is_nothing_sent(
    via: str, monkeypatch: pytest.MonkeyPatch, short_sock_dir: Any
) -> None:
    missing = os.path.join(str(short_sock_dir), "gone.sock")

    def _open(req: Any, timeout: float, **_kw: Any) -> Any:
        return loopback_http.unix_socket_urlopen(req, timeout, socket_path=missing)

    assert _TRANSPORTS[via](_open, monkeypatch, 9) is False


@pytest.mark.skipif(not _HAS_UNIX, reason="no AF_UNIX on this platform")
@transport
def test_socket_allocation_failure_is_nothing_sent(
    via: str, monkeypatch: pytest.MonkeyPatch, short_sock_dir: Any
) -> None:
    socket_path = os.path.join(str(short_sock_dir), "agent.sock")

    def _allocate(*_a: Any, **_kw: Any) -> socket.socket:
        raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))

    monkeypatch.setattr(loopback_http.socket, "socket", _allocate)

    def _open(req: Any, timeout: float, **_kw: Any) -> Any:
        return loopback_http.unix_socket_urlopen(req, timeout, socket_path=socket_path)

    assert _TRANSPORTS[via](_open, monkeypatch, 9) is False


@pytest.mark.skipif(not _HAS_UNIX, reason="no AF_UNIX on this platform")
@transport
def test_a_listener_that_is_not_the_gateway_is_nothing_sent(
    via: str, monkeypatch: pytest.MonkeyPatch, short_sock_dir: Any
) -> None:
    path = os.path.join(str(short_sock_dir), "agent.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(path)
        listener.listen(1)
        # The listener is this test process; the pickup names another gateway pid.
        monkeypatch.setattr(agent_ipc_client, "_gateway_pid", os.getpid() + 1)

        def _open(req: Any, timeout: float, **_kw: Any) -> Any:
            return agent_ipc_client.open_with_capability(
                req, timeout, capability="c" * 64, socket_path=path
            )

        assert _TRANSPORTS[via](_open, monkeypatch, 9) is False


@pytest.mark.parametrize(
    "exc",
    [
        PermissionError(errno.EACCES, os.strerror(errno.EACCES)),
        OSError(errno.ENOTSOCK, os.strerror(errno.ENOTSOCK)),
        TimeoutError("timed out"),
    ],
    ids=["EACCES", "ENOTSOCK", "connect-timeout"],
)
@transport
def test_any_other_failure_while_connecting_is_nothing_sent(
    via: str, exc: BaseException, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dial_raises(monkeypatch, exc)
    assert _TRANSPORTS[via](_tcp(), monkeypatch, 9) is False


def test_a_nothing_sent_failure_is_not_reported_as_a_refused_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``refused`` lets the CLI write around a gateway it found not listening; a stalled one is not that."""
    _dial_raises(monkeypatch, TimeoutError("timed out"))
    monkeypatch.setattr(mcp_core, "_api_urlopen", _tcp())
    monkeypatch.setattr(mcp_core, "_resolve_api_target", lambda: ("http://127.0.0.1:9", ""))
    out = mcp_core._send("/api/x", headers={}, mark_transport_error=True)
    assert "transport_error" not in out
    assert "refused" not in out


def test_the_browser_tool_reads_a_connect_timeout_as_down(monkeypatch: pytest.MonkeyPatch) -> None:
    _dial_raises(monkeypatch, TimeoutError("timed out"))
    monkeypatch.setattr(mcp_core, "_api_urlopen", _tcp())
    monkeypatch.setattr(mcp_core, "_api_base", lambda: "http://127.0.0.1:9")
    out = browser.browser("browser", {"op": "click", "args": {"ref": "e3"}})
    assert isinstance(out, str)
    assert "is Kiro Crew running?" in out
    assert "outcome is unknown" not in out


# --- outcome unknown ----------------------------------------------------------------


@transport
def test_a_reset_after_the_request_was_read_is_an_unknown_outcome(
    via: str, monkeypatch: pytest.MonkeyPatch, reset_after_request: _Peer
) -> None:
    port = reset_after_request.port
    assert _TRANSPORTS[via](_tcp(), monkeypatch, port) is True
    assert reset_after_request.received.startswith(b"POST ")


@transport
def test_a_reset_while_the_request_was_written_is_an_unknown_outcome(
    via: str, monkeypatch: pytest.MonkeyPatch, reset_mid_body: _Peer
) -> None:
    """A partial write: part of the request reached the gateway before the send failed."""
    big = json.dumps({"pad": "x" * (32 << 20)}).encode()
    real_request = urllib.request.Request

    def _big_request(url: str, data: Any = None, **kw: Any) -> urllib.request.Request:
        return real_request(url, data=big, **kw)

    monkeypatch.setattr(urllib.request, "Request", _big_request)
    port = reset_mid_body.port
    assert _TRANSPORTS[via](_tcp(), monkeypatch, port) is True
    assert reset_mid_body.received.startswith(b"POST ")


@transport
def test_a_failure_after_connect_is_not_marked_as_one_while_connecting(
    via: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A send timeout is the same ``URLError(TimeoutError)`` shape as a connect timeout."""

    class _SendTimesOut(socket.socket):
        def sendall(self, data: Any, flags: int = 0) -> None:
            raise TimeoutError("timed out")

    peer = _Peer(lambda conn: None)
    real_dial = loopback_http.ascii_host_connection

    def _dial(*a: Any, **kw: Any) -> socket.socket:
        connected = real_dial(*a, **kw)
        return _SendTimesOut(fileno=connected.detach())

    monkeypatch.setattr(loopback_http, "ascii_host_connection", _dial)
    try:
        assert _TRANSPORTS[via](_tcp(), monkeypatch, peer.port) is True
    finally:
        peer.close()


# --- one card-op set ----------------------------------------------------------------


def test_the_browser_tool_and_the_card_read_one_card_op_set() -> None:
    card_ops = op_classes.CARD_OPS
    assert card_ops, "no card op is named"
    assert browser_card_ask.OPS is card_ops
    assert browser.CARD_OPS is card_ops
