"""Slack Socket Mode reconnect pacing, client replacement, and socket errors."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from slack_sdk.web import WebClient

from kirocrew_channel_slack.socket_feed import SocketFeed


def _feed(
    tmp_path: Path,
    channel_messages: bool = True,
    log: Callable[..., None] = lambda event, /, **kw: None,
) -> SocketFeed:
    feed = SocketFeed(
        "xapp-test", WebClient(token="xoxb-test"), "UBOT", tmp_path / "j.jsonl", 0, log
    )
    # No Web API until a test gives one: a name lookup then fails and the id stands.
    feed.web = SimpleNamespace()  # type: ignore[assignment]
    # No pause between two backfill calls: the test of the pace sets one.
    feed.pace_s = 0.0
    # Most tests read C1 as a channel a full message subscription delivers.
    if channel_messages:
        feed.full_types, feed.conv_types = {"channel"}, {"C1": "channel"}
    return feed


class _FakeClient:
    """A Socket Mode client that is up or down as the test says."""

    def __init__(self, up: list[bool], fail: Exception | None = None) -> None:
        self.up, self.fail, self.closed = up, fail, False

    def connect(self) -> None:
        if self.fail:
            raise self.fail

    def is_connected(self) -> bool:
        return self.up[0]

    def close(self) -> None:
        self.closed = True


def _down_link(
    tmp_path: Path, fail: Exception | None = None
) -> tuple[SocketFeed, list[float], list[float], list[_FakeClient], list[Any], list[bool]]:
    """A feed whose every new client is down, on a clock the test moves. Returns it
    with the clock, the waits before each reconnect, the clients made, the log and
    the switch that brings the clients up."""
    logs: list[Any] = []
    feed = _feed(tmp_path, log=lambda event, /, **kw: logs.append((event, kw)))
    now, waits, made, up = [1000.0], [], [], [False]

    def pause(secs: float) -> None:
        waits.append(secs)
        now[0] += secs

    def make() -> _FakeClient:
        made.append(_FakeClient(up, fail))
        return made[-1]

    feed._clock, feed._sleep, feed._new_client = (lambda: now[0]), pause, make  # type: ignore
    feed.client = make()  # type: ignore[assignment]
    feed._opened_at = now[0]  # as start() notes it
    return feed, now, waits, made, logs, up


def test_a_link_that_keeps_breaking_is_reopened_ever_more_slowly_and_never_given_up(
    tmp_path: Path,
) -> None:
    feed, now, waits, made, logs, up = _down_link(tmp_path)
    for _ in range(300):
        now[0] += 1  # the watch finds the socket down a second later
        feed._reconnect()
    # Each wait is twice the last, up to the cap: from then on 12 tries an hour.
    assert waits[:7] == [5, 10, 20, 40, 80, 160, 300] and set(waits[6:]) == {300}
    # Never given up: a new client, and one log line, for every try.
    assert len(made) == 1 + 300 and all(old.closed for old in made[1:])
    assert {event for event, _ in logs} == {"socket_reconnect"}
    assert [line["wait_s"] for _, line in logs] == waits
    # The first found the session closed; each later one follows a connect that failed.
    assert [line["cause"] for _, line in logs[:3]] == ["session_dead"] + ["connect_failed"] * 2
    # A try that comes up and stays up a minute ends the row: its break is
    # reopened at once, and the wait after the next short one starts from the beginning.
    up[0] = True
    feed._reconnect()
    assert feed.client is made[-1] and made[0].closed and not made[-1].closed
    up[0] = False
    now[0] += 60
    feed._reconnect()
    assert len(waits) == 301 and logs[-1][1]["wait_s"] == 0.0 and logs[-1][1]["lived_s"] == 60.0
    now[0] += 1
    feed._reconnect()
    assert waits[-1] == 5


def test_a_connect_that_fails_waits_longer_and_keeps_the_client_in_place(tmp_path: Path) -> None:
    feed, now, waits, made, logs, _up = _down_link(tmp_path, OSError("network is unreachable"))
    for _ in range(3):
        now[0] += 1
        feed._reconnect()
    assert waits == [5, 10, 20] and feed.client is made[0] and not made[0].closed
    assert all(new.closed for new in made[1:])
    assert logs.count(("socket_connect_failed", {"error": "OSError"})) == 3


def test_a_slow_first_connect_does_not_count_as_session_life(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    feed, now, waits, _made, logs, _up = _down_link(tmp_path)
    connect = _FakeClient.connect

    def slow_connect(client: _FakeClient) -> None:
        now[0] += 59.0
        connect(client)

    monkeypatch.setattr(_FakeClient, "connect", slow_connect)
    monkeypatch.setattr(feed, "_watch", lambda: None)
    feed.start()
    for thread in threading.enumerate():
        if thread.name == "slack-reconnect":
            thread.join(10)
            assert not thread.is_alive()
    assert feed._opened_at == now[0]
    now[0] += 2.0
    feed._reconnect()
    assert waits == [5.0]
    assert logs[0][1]["lived_s"] == 2.0


@pytest.mark.parametrize("failed", [False, True])
def test_a_slow_connect_does_not_count_as_a_session_that_lasted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    feed, now, waits, _made, _logs, up = _down_link(
        tmp_path, OSError("network is unreachable") if failed else None
    )
    up[0] = not failed
    connect = _FakeClient.connect

    def slow_connect(client: _FakeClient) -> None:
        now[0] += 59.0
        connect(client)

    monkeypatch.setattr(_FakeClient, "connect", slow_connect)
    feed._reconnect()
    assert feed._opened_at == now[0]
    now[0] += 2.0
    feed._reconnect()
    assert waits == [5.0, 10.0]
    assert feed._opened_at == now[0]


def test_the_reconnect_line_says_why_the_session_ended(tmp_path: Path) -> None:
    feed, now, _waits, _made, logs, up = _down_link(tmp_path)
    up[0] = True  # each new client comes up

    def line() -> dict[str, Any]:
        feed._reconnect()
        assert logs[-1][0] == "socket_reconnect"
        return {name: logs[-1][1][name] for name in ("cause", "reason", "lived_s")}

    # Slack's own message, with the one word it gives as its reason.
    now[0] += 7200
    feed._on_raw('{"type": "disconnect", "reason": "refresh_requested", "debug_info": {"x": 1}}')
    assert feed._asked
    assert line() == {"cause": "slack_disconnect", "reason": "refresh_requested", "lived_s": 7200.0}
    # A reason that is not one plain word is left out.
    feed._on_raw(json.dumps({"type": "disconnect", "reason": "see https://example.test/?t=1"}))
    assert line()["reason"] == ""
    # An error on the socket: its type and errno, never its message.
    now[0] += 90
    feed._on_socket_error(BrokenPipeError(32, "what the socket said"))
    assert line() == {"cause": "socket_error", "reason": "BrokenPipeError 32", "lived_s": 90.0}
    # Neither: the watch found the session closed.
    now[0] += 3
    assert line() == {"cause": "session_dead", "reason": "", "lived_s": 3.0}
    assert "what the socket said" not in json.dumps([kw for _, kw in logs], default=str)


def test_slack_s_disconnect_message_brings_a_new_client_before_the_old_is_closed(
    tmp_path: Path,
) -> None:
    feed = _feed(tmp_path)
    old, new = feed.client, _FakeClient([True])
    made, closed = threading.Event(), threading.Event()
    seen: list[bool] = []
    close = old.close

    def close_old() -> None:
        seen.append(feed.client is new)  # the new client is in place first
        close()
        closed.set()

    old.connect = lambda: None  # type: ignore[method-assign]
    old.is_connected = lambda: True  # type: ignore[method-assign]
    old.close = close_old  # type: ignore[method-assign]
    feed._new_client = lambda: made.set() or new  # type: ignore
    feed._sleep = lambda secs: None  # no wait before the reconnect
    feed.start()
    try:
        # As Slack sends it before it ends a connection, through the SDK's own path
        # for a received message: the feed opens the new client, and the SDK's own
        # reconnect for this message does nothing.
        old._on_message('{"type": "disconnect", "reason": "refresh_requested"}')
        assert made.wait(10) and closed.wait(10)
        assert seen == [True] and feed.client is new
    finally:
        feed.stop()
    assert new.closed


def test_a_socket_error_is_logged_with_its_frames_now_and_then(tmp_path: Path) -> None:
    from kirocrew_channel_slack import socket_feed

    logs: list[Any] = []
    feed = _feed(tmp_path, log=lambda event, /, **kw: logs.append((event, kw)))
    now = [1000.0]
    feed._clock = lambda: now[0]
    message = " ".join(["what", "the", "socket", "said"])
    try:
        raise BrokenPipeError(32, message)
    except BrokenPipeError as exc:
        error = exc
    for _ in range(100):
        feed.client._on_error(error)  # the SDK's own path to the listener
    assert len(logs) == 1 and logs[0][0] == "socket_error"
    assert logs[0][1]["error"] == "BrokenPipeError" and logs[0][1]["errno"] == 32
    assert "test_channel_slack_reconnect.py" in "".join(logs[0][1]["trace"])
    assert message not in json.dumps(logs[0][1])  # frames only, never the message
    now[0] += socket_feed.ERROR_TRACE_EVERY_S
    feed.client._on_error(error)
    assert len(logs) == 2 and logs[1][1]["count"] == 101


def _ws_frame(opcode: int, payload: bytes = b"") -> bytes:
    return bytes([0x80 | opcode, len(payload)]) + payload  # payloads here are short


def _ws_read(conn: Any) -> int:
    """Read one frame a client sent (masked) and return its opcode."""

    def exact(count: int) -> bytes:
        data = b""
        while len(data) < count:
            chunk = conn.recv(count - len(data))
            if not chunk:
                raise ConnectionError("closed")
            data += chunk
        return data

    first, second = exact(2)
    size = second & 0x7F
    if size == 126:
        size = int.from_bytes(exact(2), "big")
    exact(4 + size)  # the mask and the payload
    return first & 0x0F


def test_a_session_after_a_real_break_stays_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fake Slack over loopback TLS ends session 1 after one ping and holds
    session 2. On CPython 3.12 the SDK's receive thread keeps the first break as a
    stale ``ssl`` error and reads "no data yet" on session 2 as that error, so a
    client reused for session 2 closes it at once, and every session after it."""
    import socket
    import ssl
    import subprocess

    from slack_sdk.socket_mode import SocketModeClient
    from slack_sdk.socket_mode.builtin import connection as sdk_connection

    from kiro_crew.platform_compat import trusted_system_bin

    openssl = trusted_system_bin("openssl")
    if openssl is None:
        pytest.skip("openssl not available in a trusted system directory")
    cert, key = tmp_path / "cert.pem", tmp_path / "key.pem"
    subprocess.run(
        [openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=127.0.0.1"]
        + ["-days", "1", "-keyout", str(key), "-out", str(cert)],
        check=True,
        capture_output=True,
        cwd=str(tmp_path),
    )
    served = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    served.load_cert_chain(str(cert), str(key))
    trusted = ssl.create_default_context(cafile=str(cert))
    trusted.check_hostname = False  # the certificate names no address
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    sessions: list[int] = []
    held = threading.Event()

    def session(conn: Any, number: int) -> None:
        try:
            request = b""
            while b"\r\n\r\n" not in request:
                request += conn.recv(4096)
            conn.sendall(
                b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                b"Connection: Upgrade\r\nSec-WebSocket-Accept: test-accept\r\n\r\n"
            )
            conn.sendall(_ws_frame(0x1, b'{"type": "hello"}'))
            conn.settimeout(0.3)
            pongs = 0
            while True:
                try:
                    opcode = _ws_read(conn)
                except TimeoutError:
                    if number == 1:
                        # As Slack ends an old connection: one ping, then gone.
                        conn.sendall(_ws_frame(0x9, b"ping"))
                        conn.close()
                        return
                    conn.sendall(_ws_frame(0x9, b"ping"))
                    continue
                if opcode == 0x9:
                    conn.sendall(_ws_frame(0xA))
                elif opcode == 0xA:
                    pongs += 1
                    if pongs == 10:  # ten pings answered, 0.3 s apart: three seconds up
                        held.set()
        except OSError:
            pass  # the client closed it

    def accept_loop() -> None:
        while True:
            try:
                conn, _ = listener.accept()
                sessions.append(len(sessions) + 1)
                tls = served.wrap_socket(conn, server_side=True)
            except OSError:
                return
            threading.Thread(target=session, args=(tls, sessions[-1]), daemon=True).start()

    def tls_socket(
        server_hostname: str, server_port: int, receive_timeout: float, ssl_context: Any, **kw: Any
    ) -> Any:
        # The SDK's own TLS branch, which it takes on port 443 only.
        sock = socket.create_connection((server_hostname, server_port), receive_timeout)
        return ssl_context.wrap_socket(sock, server_hostname=server_hostname)

    monkeypatch.setattr(sdk_connection, "_establish_new_socket_connection", tls_socket)
    # WebSocket accept validation is not what this reconnect test exercises.
    monkeypatch.setattr(sdk_connection, "_validate_sec_websocket_accept", lambda key, headers: True)
    port = listener.getsockname()[1]
    monkeypatch.setattr(
        SocketModeClient, "issue_new_wss_url", lambda self: f"wss://127.0.0.1:{port}/link"
    )
    threading.Thread(target=accept_loop, daemon=True).start()
    feed = SocketFeed(
        "xapp-test", WebClient(token="xoxb-test", ssl=trusted), "UBOT", tmp_path / "j.jsonl", 0
    )
    feed._sleep = lambda secs: None  # type: ignore[assignment]  # no wait before the reconnect
    feed.start()
    try:
        # A minute: a break the SDK meets as a plain end of data, and not as an
        # error, is noticed only by its fifth failed ping, 25 seconds on.
        assert held.wait(60), f"no session was held: {len(sessions)} opened"
        assert feed.client.is_connected() and sessions == [1, 2]
    finally:
        feed.stop()
        listener.close()
