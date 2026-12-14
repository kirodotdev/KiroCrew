"""A restarted daemon holds a request no grant admits until the gateway has granted again.

A restarted gatewayd knows no grant until the gateway grants each live session again,
while every KAS session keeps its token; a connect that meets ``401`` in between is
dropped by the engine for the whole session. Inside that window a request waits for
its grant, the end of the gateway's pass, the window's end or the stop, and is judged
again each time: nothing is served without a live grant.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
from typing import Any

import aiohttp
import pytest
from mcp_http_front_helpers import release, start_front

from kiro_crew.mcp_gateway import http_front, http_session
from kiro_crew.testing.wait import finished

TOKEN = "c" * 64
OTHER = "d" * 64


@pytest.fixture(autouse=True)
def _clean():
    yield
    release()
    http_front._GRANTS.clear()


def _grant_frame(token: str = TOKEN) -> dict[str, Any]:
    return {
        "type": "http_grant",
        "token": token,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": f"stub-{token[:4]}",
        "caller": {"session_key": "dashboard:chat-a", "session_type": "dashboard"},
        "servers": {"kirocrew-core": []},
    }


async def _daemon(reader: Any, writer: Any, identity: Any) -> None:
    """The stub handler's answers: registered, ready, then one reply per request."""
    await reader.readline()
    writer.write(b'{"type":"registered"}\n')
    await reader.readline()
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" in msg and "method" in msg:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {"m": msg["method"]}}
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()


@pytest.fixture
def held(monkeypatch):
    """Set each time a request is found waiting in the re-grant window."""
    event = asyncio.Event()
    real = http_front._in_regrant_window

    def watched() -> bool:
        waiting = real()
        if waiting:
            event.set()
        return waiting

    monkeypatch.setattr(http_front, "_in_regrant_window", watched)
    monkeypatch.setattr(
        http_front,
        "_register_for",
        lambda name, argv, pid, tok: {"type": "register", "server_name": name},
    )
    return event


async def _initialize(port: int, token: str = TOKEN) -> tuple[int, Any]:
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}
    auth = {"Authorization": f"Bearer {token}"}
    async with aiohttp.ClientSession() as http:
        url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
        async with http.post(url, json=init, headers=auth) as resp:
            body = await resp.json() if resp.status == 200 else None
            return resp.status, body


async def _front_in_window() -> int:
    port = await start_front(_daemon, regrant_pending=True)
    # The window never ends on its own here: only a grant, the pass's end or the stop.
    http_front._STATE["regrant_until"] = math.inf
    return port


@pytest.mark.asyncio
async def test_a_held_request_is_served_once_its_grant_arrives(held):
    port = await _front_in_window()
    try:
        call = asyncio.ensure_future(_initialize(port))
        await finished(held.wait(), "the request waits in the window")
        assert http_front.calls_in_flight() == 0
        http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())
        status, body = await finished(call, "the held request")
        assert status == 200 and body["result"] == {"m": "initialize"}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_grant_for_another_token_admits_nothing_and_the_pass_end_answers_401(held):
    port = await _front_in_window()
    try:
        call = asyncio.ensure_future(_initialize(port))
        await finished(held.wait(), "the request waits in the window")
        http_front.apply_grant(_grant_frame(OTHER), os.getpid(), os.getpid())
        # Another token's grant does not wake it (test_mcp_http_front_held_wake.py).
        [waiter] = http_front._STATE["held"][http_front.token_digest(TOKEN)]
        assert not waiter.is_set() and not call.done()
        # Only the owning gateway may end the pass: any other peer is refused.
        refused = http_front.apply_grant({"regrant_done": True}, os.getpid() + 1, os.getpid())
        assert refused == {"type": "http-refused", "reason": "not the owner"}
        assert not call.done()
        done = http_front.apply_grant({"regrant_done": True}, os.getpid(), os.getpid())
        assert done == {"type": "http-regrant-done"}
        status, _ = await finished(call, "the request after the pass")
        assert status == 401
    finally:
        await http_front.stop()


def _head(port: int, length: int, token: str = TOKEN) -> bytes:
    return (
        f"POST /mcp/kirocrew-core HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Authorization: Bearer {token}\r\nContent-Type: application/json\r\n"
        f"Accept: application/json, text/event-stream\r\n"
        f"Content-Length: {length}\r\n\r\n"
    ).encode()


@pytest.mark.asyncio
async def test_a_request_whose_body_is_still_coming_is_held_and_served_once_granted(held):
    # How the request's bytes arrive does not decide whether it waits for its grant.
    body = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "initialize", "params": {}})
    port = await _front_in_window()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_head(port, len(body)) + body[:5].encode())
        await finished(held.wait(), "the half-sent request waits in the window")
        http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())
        writer.write(body[5:].encode())
        status, answer = await finished(_response(reader), "the half-sent request's answer")
        writer.close()
        assert status == 200 and _answer_id(answer) == 7
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_held_request_whose_body_is_still_coming_holds_no_more_than_a_whole_one(
    held, judged
):
    """An unknown token's 4 MiB POST, held: its connection reads nothing more, so what it
    holds is aiohttp's read-ahead before the hold, which a whole small body held already."""
    size = 4 * 1024 * 1024
    port = await _front_in_window()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_head(port, size, OTHER) + b"x" * size)
        await finished(held.wait(), "the large request waits in the window")
        request = judged[-1]
        assert not request.transport.is_reading()
        assert request.content.total_bytes <= 256 * 1024
        http_front.apply_grant({"regrant_done": True}, os.getpid(), os.getpid())
        status = await finished(reader.readline(), "the large request's answer")
        writer.close()
        assert status.split()[1] == b"401"
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_window_ends_at_the_gateways_grant_timeout(held, monkeypatch):
    # The bound is one grant frame's timeout, counted from the front's start.
    monkeypatch.setattr(
        http_session, "_GRANT_TIMEOUT_SECS", 0.3
    )  # flake-ok: the bound under test; its 401 is awaited, never timed
    port = await start_front(_daemon, regrant_pending=True)
    try:
        status, _ = await finished(_initialize(port), "the request at the window's end")
        assert status == 401
        assert held.is_set()
    finally:
        await http_front.stop()


@pytest.mark.parametrize("method, served", [("GET", 405), ("DELETE", 200)])
@pytest.mark.asyncio
async def test_a_held_get_or_delete_is_served_once_its_grant_arrives(held, method, served):
    port = await _front_in_window()
    headers = {"Authorization": f"Bearer {TOKEN}", "Mcp-Session-Id": "none-such"}
    try:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
            call = asyncio.ensure_future(http.request(method, url, headers=headers))
            await finished(held.wait(), f"the {method} waits in the window")
            http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())
            resp = await finished(call, f"the held {method}")
            assert resp.status == served
            resp.release()
    finally:
        await http_front.stop()


def _post(port: int, rid: int, token: str = TOKEN) -> bytes:
    body = json.dumps({"jsonrpc": "2.0", "id": rid, "method": "initialize", "params": {}})
    return (
        f"POST /mcp/kirocrew-core HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Authorization: Bearer {token}\r\nContent-Type: application/json\r\n"
        f"Accept: application/json, text/event-stream\r\n"
        f"Content-Length: {len(body)}\r\n\r\n{body}"
    ).encode()


async def _response(reader: Any) -> tuple[int, bytes]:
    """One HTTP/1.1 response off a raw connection: its status and body."""
    status = int((await reader.readline()).split()[1])
    length, chunked = 0, False
    while (line := await reader.readline()) not in (b"\r\n", b""):
        name, _, value = line.decode().partition(":")
        if name.lower() == "content-length":
            length = int(value)
        chunked |= name.lower() == "transfer-encoding" and "chunked" in value
    if not chunked:
        return status, await reader.readexactly(length)
    body = b""
    while size := int((await reader.readline()).strip(), 16):
        body += await reader.readexactly(size)
        await reader.readline()
    await reader.readline()
    return status, body


def _answer_id(body: bytes) -> Any:
    """The JSON-RPC id of a plain JSON or a one-event stream answer."""
    text = body.decode()
    if text.lstrip().startswith("{"):
        return json.loads(text)["id"]
    data = [line[5:] for line in text.splitlines() if line.startswith("data:")]
    return json.loads(data[-1])["id"]


@pytest.fixture
def judged(monkeypatch):
    """Every request :func:`http_front._authorized` judged, in order."""
    seen: list[Any] = []
    real = http_front._authorized

    def spy(request: Any) -> Any:
        seen.append(request)
        return real(request)

    monkeypatch.setattr(http_front, "_authorized", spy)
    return seen


@pytest.mark.parametrize("end", ["grant", "401"])
@pytest.mark.asyncio
async def test_a_held_connection_reads_nothing_and_serves_its_next_request(held, judged, end):
    port = await _front_in_window()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_post(port, 1))
        await finished(held.wait(), "the request waits in the window")
        transport = judged[-1].transport
        assert not transport.is_reading()
        if end == "grant":
            http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())
        else:
            http_front.apply_grant({"regrant_done": True}, os.getpid(), os.getpid())
        status, _ = await finished(_response(reader), "the held request's answer")
        assert status == (200 if end == "grant" else 401)
        assert transport.is_reading()
        http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())
        writer.write(_post(port, 2))
        status, body = await finished(_response(reader), "the next request's answer")
        assert status == 200 and _answer_id(body) == 2
        writer.close()
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_request_pipelined_behind_a_held_one_is_answered_after_it(held, judged):
    port = await _front_in_window()
    try:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(_post(port, 1) + _post(port, 2))
        await finished(held.wait(), "the first request waits in the window")
        # Only the first request was judged (twice: before and once parked).
        assert {id(r) for r in judged} == {id(judged[0])}
        assert not judged[0].transport.is_reading()
        http_front.apply_grant(_grant_frame(), os.getpid(), os.getpid())
        answers = [await finished(_response(reader), f"answer {n}") for n in (1, 2)]
        assert [status for status, _ in answers] == [200, 200]
        assert [_answer_id(body) for _, body in answers] == [1, 2]
        writer.close()
    finally:
        await http_front.stop()


class _Transport:
    def __init__(self, reading: bool = True, closing: bool = False) -> None:
        self.reading, self.closing, self.calls = reading, closing, []

    def is_reading(self) -> bool:
        return self.reading

    def is_closing(self) -> bool:
        return self.closing

    def pause_reading(self) -> None:
        self.calls.append("pause")
        self.reading = False

    def resume_reading(self) -> None:
        self.calls.append("resume")
        self.reading = True


class _Request:
    def __init__(self, transport: _Transport) -> None:
        self.headers: dict[str, str] = {}
        self.transport = transport


@pytest.mark.parametrize(
    "state, calls",
    [
        ({}, ["pause", "resume"]),
        # aiohttp paused it for its own reason (a full queue, a body past high water).
        ({"reading": False}, []),
        # Closing: nothing to resume.
        ({"closing": True}, ["pause"]),
    ],
)
@pytest.mark.asyncio
async def test_a_cancelled_hold_leaves_only_what_aiohttp_paused(held, state, calls):
    transport = _Transport(**state)
    await _front_in_window()
    try:
        hold = asyncio.ensure_future(http_front._authorized_or_held(_Request(transport)))
        await finished(held.wait(), "the request waits in the window")
        hold.cancel()
        with pytest.raises(asyncio.CancelledError):
            await hold
        assert transport.calls == calls
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_outside_the_window_an_unknown_token_gets_401_without_waiting(held):
    port = await start_front(_daemon)
    try:
        status, _ = await finished(_initialize(port), "the request")
        assert status == 401
        assert not held.is_set()
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_stop_lets_a_held_request_go_at_once(held):
    port = await _front_in_window()
    try:
        call = asyncio.ensure_future(_initialize(port))
        await finished(held.wait(), "the request waits in the window")
        await http_front.begin_stop()
        assert http_front.calls_in_flight() == 0
        # Unanswered: its connection closed (test_mcp_http_front_stop_refusals.py).
        with pytest.raises(aiohttp.ServerDisconnectedError):
            await finished(call, "the request at the stop")
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_gateway_ends_the_window_once_per_daemon_and_again_after_a_refusal(
    monkeypatch,
):
    sent: list[dict[str, Any]] = []
    answers = [{"type": "http-refused", "reason": "no listener"}, {"type": "http-regrant-done"}]

    async def ask(socket_path: str, frame: dict[str, Any]) -> Any:
        sent.append(frame)
        return answers.pop(0)

    monkeypatch.setattr(http_session, "_ask", ask)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda path: 4242)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda path: 1)
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})
    for _ in range(3):
        assert await http_session.regrant_after_restart("/sock-x", 4242) == 0
    # Refused (the front not started yet): told again on the next ping, then never.
    assert sent == [{"type": "http_grant", "regrant_done": True}] * 2
    assert http_session._PASS_TOLD == {"/sock-x": 4242}


@pytest.mark.parametrize(
    "answer, logged",
    [
        (
            {"type": "http-refused", "reason": "x\nFORGED line", "token": "secret"},
            "('http-refused', 'x\\nFORGED line')",
        ),
        (["x\nFORGED"], "('list', None)"),
        (OSError("x\nFORGED"), "('OSError', None)"),
    ],
)
@pytest.mark.asyncio
async def test_a_refused_re_grant_end_logs_its_type_and_reason_only(
    monkeypatch, caplog, answer, logged
):
    async def ask(socket_path: str, frame: dict[str, Any]) -> Any:
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(http_session, "_ask", ask)
    monkeypatch.setattr(http_session.http_listener, "serving_daemon", lambda path: 4242)
    monkeypatch.setattr(http_session.http_listener, "held_port", lambda path: 1)
    monkeypatch.setattr(http_session, "_PASS_TOLD", {})
    with caplog.at_level(logging.INFO, logger=http_session.logger.name):
        await http_session.regrant_after_restart("/sock-x", 4242)
    lines = [r.getMessage() for r in caplog.records if "re-grant end" in r.getMessage()]
    assert lines == [f"http MCP re-grant end not taken {logged}; retried next ping"]


@pytest.mark.asyncio
async def test_only_an_http_granted_answer_is_a_grant(monkeypatch):
    # A refusal that happens to carry a port (or the marker's own answer) grants nothing.
    replies = [
        {"type": "http-refused", "port": 4321, "daemon_pid": 7, "served": ["kirocrew-core"]},
        {"type": "http-regrant-done", "port": 4321},
        {"port": 4321, "daemon_pid": 7},
    ]

    async def ask(socket_path: str, frame: dict[str, Any]) -> Any:
        return replies.pop(0)

    monkeypatch.setattr(http_session, "_ask", ask)
    for _ in range(3):
        assert await http_session._grant("/sock-x", _grant_frame()) == (0, 0, [], [])
