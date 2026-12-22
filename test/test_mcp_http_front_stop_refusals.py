"""A stopping front answers no request; a live one refuses each as it always has.

From ``begin_stop`` on, gatewayd serves nothing more, and the engine meets a ``401``
with OAuth (whose client registration the front cannot answer) and a ``404`` with a
reset of that server, so a request it will not serve gets its connection closed with
nothing written: the engine reconnects, and the gateway's held listener hands that to
the next daemon. On a daemon that is not stopping every refusal keeps its status.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from typing import Any, Optional

import pytest
from mcp_http_front_helpers import needs_listener_handoff, release, start_front

from kiro_crew.mcp_gateway import http_front
from kiro_crew.testing.wait import finished

TOKEN = "e" * 64


@pytest.fixture(autouse=True)
def _clean(_floor_monkeypatch):
    _floor_monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    yield
    release()
    http_front._GRANTS.clear()


def _grant_frame() -> dict[str, Any]:
    return {
        "type": "http_grant",
        "token": TOKEN,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": "stub-e",
        "caller": {"session_key": "dashboard:chat-e", "session_type": "dashboard"},
        "servers": {"kirocrew-core": [], "kirocrew-cron": []},
    }


def _grant() -> None:
    assert http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())["type"] == (
        "http-granted"
    )


def _live_grant() -> Any:
    return next(iter(http_front._GRANTS.values()))


async def _daemon(reader: Any, writer: Any, identity: Any) -> None:
    await reader.readline()
    writer.write(b'{"type":"registered"}\n')
    await reader.readline()
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" in msg and "method" in msg:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {}}
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()


def _rpc(method: str, rid: Optional[int] = 1) -> bytes:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method, "params": {}}
    if rid is not None:
        msg["id"] = rid
    return json.dumps(msg).encode()


def _request(
    port: int,
    method: str = "POST",
    server: str = "kirocrew-core",
    body: bytes = b"",
    *,
    token: Optional[str] = TOKEN,
    session_id: str = "",
    length: Optional[int] = None,
) -> bytes:
    head = [f"{method} /mcp/{server} HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    if token:
        head.append(f"Authorization: Bearer {token}")
    if session_id:
        head.append(f"Mcp-Session-Id: {session_id}")
    head += ["Content-Type: application/json", "Accept: application/json, text/event-stream"]
    head.append(f"Content-Length: {len(body) if length is None else length}")
    return ("\r\n".join(head) + "\r\n\r\n").encode() + body


async def _status(port: int, data: bytes) -> Optional[int]:
    """The answer's status, or ``None`` when the connection ends with nothing written."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(data)
        line = await finished(reader.readline(), "the status line")
        return int(line.split()[1]) if line else None
    finally:
        writer.close()


@pytest.fixture(params=[False, True], ids=["live", "stopping"])
def stopping(request):
    """Whether the front is past ``begin_stop`` (its flag set, the port kept for reach)."""
    return request.param


def _mark(stopping: bool) -> None:
    # Each refusal site reached with the stop's flag set: in a real stop the port
    # check refuses first, and the sites past it are reached by requests in flight.
    http_front._STATE["stopping"] = stopping


def _expected(stopping: bool, status: int) -> Optional[int]:
    return None if stopping else status


async def _nothing_written(reader: Any) -> None:
    """The connection ends with no byte of an answer."""
    assert await finished(reader.read(), "the connection's end") == b""


@pytest.fixture
def judged(monkeypatch):
    """Set when :func:`http_front._authorized` has judged a request."""
    event = asyncio.Event()
    real = http_front._authorized

    def spy(request: Any) -> Any:
        event.set()
        return real(request)

    monkeypatch.setattr(http_front, "_authorized", spy)
    return event


async def _initialize(port: int, server: str = "kirocrew-core") -> str:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(_request(port, server=server, body=_rpc("initialize")))
        headers = (await finished(reader.readuntil(b"\r\n\r\n"), "the answer")).decode()
    finally:
        writer.close()
    assert headers.split()[1] == "200"
    return next(
        line.split(":", 1)[1].strip()
        for line in headers.split("\r\n")
        if line.lower().startswith("mcp-session-id:")
    )


# -- each refusal site: its status on a live daemon, nothing from a stopping one ----
@pytest.mark.parametrize(
    "site, status, build",
    [
        ("no grant (POST)", 401, lambda p: _request(p, body=_rpc("initialize"), token=None)),
        ("server not granted", 404, lambda p: _request(p, server="other", body=_rpc("ping"))),
        ("body not JSON", 400, lambda p: _request(p, body=b"{")),
        ("not JSON-RPC 2.0", 400, lambda p: _request(p, body=b'{"id": 1}')),
        ("unknown session id", 404, lambda p: _request(p, body=_rpc("ping"), session_id="x")),
        ("no session, not initialize", 404, lambda p: _request(p, body=_rpc("tools/list"))),
        ("no grant (GET)", 401, lambda p: _request(p, "GET", token=None, length=0)),
        ("GET, no such session", 405, lambda p: _request(p, "GET", session_id="x", length=0)),
        ("no grant (DELETE)", 401, lambda p: _request(p, "DELETE", token=None, length=0)),
    ],
)
@pytest.mark.asyncio
async def test_each_refusal_keeps_its_status_and_a_stopping_front_writes_none(
    site, status, build, stopping
):
    port = await start_front(_daemon)
    try:
        _grant()
        _mark(stopping)
        assert await _status(port, build(port)) == _expected(stopping, status), site
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_live_daemon_answers_a_session_of_another_server_404(stopping):
    port = await start_front(_daemon)
    try:
        _grant()
        session_id = await _initialize(port)
        _mark(stopping)
        data = _request(port, server="kirocrew-cron", body=_rpc("ping"), session_id=session_id)
        assert await _status(port, data) == _expected(stopping, 404)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_live_daemon_answers_a_notification_it_cannot_send_404(monkeypatch, stopping):
    port = await start_front(_daemon)
    try:
        _grant()
        session_id = await _initialize(port)
        session = _live_grant().sessions[session_id]

        async def gone(msg: dict[str, Any]) -> None:
            raise ConnectionError("gone")

        monkeypatch.setattr(session, "send", gone)
        _mark(stopping)
        data = _request(port, body=_rpc("notifications/initialized", None), session_id=session_id)
        assert await _status(port, data) == _expected(stopping, 404)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_live_daemon_answers_503_when_the_session_does_not_open(monkeypatch, stopping):
    async def nothing(*args: Any) -> None:
        return None

    monkeypatch.setattr(http_front, "_take_ahead", nothing)
    monkeypatch.setattr(http_front, "_open_virtual", nothing)
    port = await start_front(_daemon)
    try:
        _grant()
        _mark(stopping)
        assert await _status(port, _request(port, body=_rpc("initialize"))) == _expected(
            stopping, 503
        )
    finally:
        await http_front.stop()


async def _revoked_while_reading(
    port: int, judged: asyncio.Event, session_id: str = ""
) -> Optional[int]:
    body = _rpc("initialize")
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        writer.write(_request(port, body=body[:5], session_id=session_id, length=len(body)))
        await finished(judged.wait(), "the request admitted, its body still coming")
        http_front._drop(next(iter(http_front._GRANTS)))
        writer.write(body[5:])
        line = await finished(reader.readline(), "the status line")
        return int(line.split()[1]) if line else None
    finally:
        writer.close()


@pytest.mark.asyncio
async def test_a_live_daemon_answers_401_for_a_grant_revoked_while_the_body_came(judged, stopping):
    port = await start_front(_daemon)
    try:
        _grant()
        _mark(stopping)
        assert await _revoked_while_reading(port, judged) == _expected(stopping, 401)
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_live_daemon_answers_401_for_an_unknown_id_whose_grant_was_revoked(
    judged, stopping
):
    port = await start_front(_daemon)
    try:
        _grant()
        _mark(stopping)
        assert await _revoked_while_reading(port, judged, session_id="x") == _expected(
            stopping, 401
        )
    finally:
        await http_front.stop()


class _Opening:
    """A session that opens only when let go; ``closed`` once closed."""

    def __init__(self) -> None:
        self.closed = False
        self.session_id = "opening"
        self.server = "kirocrew-core"

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def opening(monkeypatch):
    """``_open_virtual`` waits for ``let_go``; ``started`` is set once it waits."""
    started, let_go = asyncio.Event(), asyncio.Event()
    made: list[_Opening] = []

    async def nothing(*args: Any) -> None:
        return None

    async def slow(grant: Any, server: str) -> _Opening:
        started.set()
        await let_go.wait()
        made.append(_Opening())
        return made[-1]

    monkeypatch.setattr(http_front, "_take_ahead", nothing)
    monkeypatch.setattr(http_front, "_open_virtual", slow)
    return started, let_go, made


@pytest.mark.asyncio
async def test_a_live_daemon_answers_401_for_a_grant_revoked_while_its_session_opened(
    opening, stopping
):
    started, let_go, made = opening
    port = await start_front(_daemon)
    try:
        _grant()
        status = asyncio.ensure_future(_status(port, _request(port, body=_rpc("initialize"))))
        await finished(started.wait(), "the session opening")
        _mark(stopping)  # a stop that began while a request it had taken was at work
        http_front._drop(next(iter(http_front._GRANTS)))
        let_go.set()
        assert await finished(status, "the answer") == _expected(stopping, 401)
        assert made[0].closed
    finally:
        await http_front.stop()


# -- a stopping daemon: no answer, the connection closed -----------------------------
@pytest.fixture
def quiet(caplog):
    caplog.set_level(logging.DEBUG)
    yield caplog
    loud = [r for r in caplog.records if r.levelno >= logging.WARNING or r.exc_info]
    assert loud == [], [r.getMessage() for r in loud]


@pytest.mark.asyncio
async def test_the_port_check_refusal_of_a_stopping_daemon_closes_the_connection(
    monkeypatch, quiet
):
    port = await start_front(_daemon)
    _grant()
    from aiohttp import web

    real_stop, in_stop, let_go = web.SockSite.stop, asyncio.Event(), asyncio.Event()

    async def held_open(site: Any) -> None:
        # The listener still accepts while begin_stop awaits its site's stop.
        in_stop.set()
        await let_go.wait()
        await real_stop(site)

    monkeypatch.setattr(web.SockSite, "stop", held_open)
    stopping = asyncio.ensure_future(http_front.begin_stop())
    try:
        await finished(in_stop.wait(), "begin_stop past its port")
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_request(port, body=_rpc("initialize")))
        await _nothing_written(reader)
        writer.close()
    finally:
        let_go.set()
        await finished(stopping, "begin_stop")
        await finished(http_front.stop(), "the stop")


@pytest.mark.asyncio
async def test_a_request_held_in_the_window_is_let_go_unanswered_at_the_stop(monkeypatch, quiet):
    port = await start_front(_daemon, regrant_pending=True)
    http_front._STATE["regrant_until"] = math.inf
    held = asyncio.Event()
    real = http_front._in_regrant_window

    def watched() -> bool:
        waiting = real()
        if waiting:
            held.set()
        return waiting

    monkeypatch.setattr(http_front, "_in_regrant_window", watched)
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_request(port, body=_rpc("initialize")))
        await finished(held.wait(), "the request held")
        await finished(http_front.begin_stop(), "begin_stop")
        await _nothing_written(reader)
        assert http_front.calls_in_flight() == 0
        writer.close()
    finally:
        await finished(http_front.stop(), "the stop")


@pytest.mark.asyncio
async def test_an_initialize_whose_grant_the_stop_dropped_is_let_go_unanswered(opening, quiet):
    started, let_go, made = opening
    port = await start_front(_daemon)
    _grant()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_request(port, body=_rpc("initialize")))
        await finished(started.wait(), "the session opening")
        await finished(http_front.begin_stop(), "begin_stop")
        # What stop() does first: every grant dropped while the session still opens.
        for digest in list(http_front._GRANTS):
            http_front._drop(digest)
        let_go.set()
        await _nothing_written(reader)
        assert made[0].closed
        writer.close()
    finally:
        let_go.set()
        await finished(http_front.stop(), "the stop")


def test_refuse_writes_its_status_unless_stopping():
    class _T:
        closed = False

        def close(self) -> None:
            self.closed = True

    class _R:
        transport = _T()

    http_front._STATE["stopping"] = False
    assert http_front._refuse(_R(), 404).status == 404 and not _R.transport.closed
    http_front._STATE["stopping"] = True
    try:
        http_front._refuse(_R(), 404)
        assert _R.transport.closed
    finally:
        http_front._STATE["stopping"] = False


@needs_listener_handoff
@pytest.mark.asyncio
async def test_the_next_front_started_after_a_stop_refuses_with_its_status_again():
    await start_front(_daemon)
    await finished(http_front.begin_stop(), "begin_stop")
    await finished(http_front.stop(), "the stop")
    port = await start_front(_daemon)
    try:
        _grant()
        assert await _status(port, _request(port, body=_rpc("ping"), token=None)) == 401
    finally:
        await http_front.stop()
