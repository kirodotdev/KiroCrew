"""A recorded grant wakes only the held requests of its own token.

A request held in the re-grant window is parked under its bearer's digest
(``http_front._STATE["held"]``). A grant wakes that token's requests alone; the
pass's end (the marker), the stop and the window's end still let every one go. Each
is judged again by ``_authorized`` at every exit, and leaves the table as it goes.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import time
from test.mcp_http_front_helpers import release, start_front
from typing import Any, Optional

import pytest

from kiro_crew.mcp_gateway import http_front
from kiro_crew.testing.wait import finished

ME = os.getpid()
A, B = "a" * 64, "b" * 64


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


@pytest.fixture
def parked(monkeypatch):
    """Set each time a request is found in the window (it is parked right after)."""
    event = asyncio.Event()
    real = http_front._in_regrant_window

    def watched() -> bool:
        waiting = real()
        if waiting:
            event.set()
        return waiting

    monkeypatch.setattr(http_front, "_in_regrant_window", watched)
    return event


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


def _grant(token: str) -> None:
    frame = {
        "type": "http_grant",
        "token": token,
        "pid": ME,
        "pid_start_id": None,
        "stub_session_token": f"stub-{token[0]}",
        "caller": {"session_key": f"dashboard:chat-{token[0]}", "session_type": "dashboard"},
        "servers": {"kirocrew-core": []},
    }
    assert http_front.apply_grant(frame, ME, ME)["type"] == "http-granted"


def _marker() -> None:
    assert http_front.apply_grant({"regrant_done": True}, ME, ME)["type"] == "http-regrant-done"


async def _open(port: int, token: Optional[str], *, origin: bool = False) -> Any:
    body = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
    head = ["POST /mcp/kirocrew-core HTTP/1.1", f"Host: 127.0.0.1:{port}"]
    if token:
        head.append(f"Authorization: Bearer {token}")
    if origin:
        head.append("Origin: http://example.invalid")
    head += ["Content-Type: application/json", f"Content-Length: {len(body)}"]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(("\r\n".join(head) + "\r\n\r\n").encode() + body)
    return reader, writer


async def _status(conn: Any) -> Optional[int]:
    reader, writer = conn
    try:
        line = await finished(reader.readline(), "the answer")
        return int(line.split()[1]) if line else None
    finally:
        writer.close()


def _waiters(token: str) -> set:
    return http_front._STATE["held"].get(http_front.token_digest(token), set())


async def _front(until: float = math.inf) -> int:
    port = await start_front(_daemon, regrant_pending=True)
    http_front._STATE["regrant_until"] = until
    return port


async def _park(port: int, parked: asyncio.Event, token: Optional[str], **kw: Any) -> Any:
    parked.clear()
    conn = await _open(port, token, **kw)
    await finished(parked.wait(), "the request parked")
    return conn


@pytest.mark.asyncio
async def test_a_grant_of_another_token_wakes_nothing_and_its_own_serves_it(parked):
    port = await _front()
    try:
        conn = await _park(port, parked, A)
        _grant(B)
        [waiter] = _waiters(A)
        assert not waiter.is_set()
        _grant(A)
        assert await _status(conn) == 200
        assert http_front._STATE["held"] == {}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_two_held_requests_of_one_token_both_go(parked):
    port = await _front()
    try:
        first = await _park(port, parked, A)
        second = await _park(port, parked, A)
        assert len(_waiters(A)) == 2
        _grant(A)
        assert [await _status(first), await _status(second)] == [200, 200]
        assert http_front._STATE["held"] == {}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_marker_lets_every_one_go(parked):
    port = await _front()
    try:
        conns = [
            await _park(port, parked, A),
            await _park(port, parked, B),
            await _park(port, parked, None),  # no bearer: held too, under no token
            await _park(port, parked, A, origin=True),
        ]
        _grant(A)  # A's plain request is served; the one with an Origin is refused
        assert await _status(conns[0]) == 200
        _marker()
        assert [await _status(c) for c in conns[1:]] == [401, 401, 401]
        assert http_front._STATE["held"] == {}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_stop_lets_every_one_go(parked):
    port = await _front()
    try:
        conns = [await _park(port, parked, A), await _park(port, parked, B)]
        await finished(http_front.begin_stop(), "begin_stop")
        assert [await _status(c) for c in conns] == [None, None]
        assert http_front._STATE["held"] == {}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_the_windows_end_lets_every_one_go_and_empties_the_table(parked):
    # The product's own bound under test: its 401s are awaited, never timed.
    port = await _front(until=time.monotonic() + 0.5)  # flake-ok: the window's end under test
    try:
        conns = [await _park(port, parked, A), await _park(port, parked, B)]
        assert [await _status(c) for c in conns] == [401, 401]
        assert http_front._STATE["held"] == {}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_grant_recorded_while_the_request_is_parked_is_not_lost(monkeypatch):
    # No window end and no marker: a wake lost here is never made up.
    port = await _front()
    real = http_front._in_regrant_window
    granted: list[bool] = []

    def grant_on_first_look() -> bool:
        # The grant lands between the request's first check and its wait.
        waiting = real()
        if waiting and not granted:
            granted.append(True)
            _grant(A)
        return waiting

    monkeypatch.setattr(http_front, "_in_regrant_window", grant_on_first_look)
    try:
        assert await _status(await _open(port, A)) == 200
        assert granted and http_front._STATE["held"] == {}
    finally:
        await http_front.stop()


class _Content:
    def is_eof(self) -> bool:
        return True


class _Request:
    def __init__(self, token: str) -> None:
        self.headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1:1"}
        self.content, self.transport = _Content(), None


@pytest.mark.asyncio
async def test_a_request_that_leaves_while_parked_leaves_nothing(parked):
    await _front()
    try:
        hold = asyncio.ensure_future(http_front._authorized_or_held(_Request(A)))
        await finished(parked.wait(), "the request parked")
        assert len(_waiters(A)) == 1
        hold.cancel()  # its handler ended (a hang-up the runner cancels, or the stop's cleanup)
        with pytest.raises(asyncio.CancelledError):
            await hold
        assert http_front._STATE["held"] == {}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_client_that_hangs_up_is_released_with_the_rest(parked):
    port = await _front()
    try:
        reader, writer = await _park(port, parked, A)
        writer.close()  # not seen while held: its connection reads nothing
        assert len(_waiters(A)) == 1
        _marker()
        await finished(_until_empty(), "the table empty after the marker")
    finally:
        await http_front.stop()


async def _until_empty() -> None:
    while http_front._STATE["held"]:
        await asyncio.sleep(0)  # flake-ok: yields to the woken handler, bounded by finished


@pytest.mark.asyncio
async def test_a_request_its_grant_does_not_admit_waits_again_after_the_wake(parked, monkeypatch):
    port = await _front()
    judged: list[Any] = []
    real = http_front._authorized

    def spy(request: Any) -> Any:
        judged.append(request)
        return real(request)

    monkeypatch.setattr(http_front, "_authorized", spy)
    try:
        refused = await _park(port, parked, A, origin=True)
        before = len(judged)
        _grant(A)  # wakes it; the Origin header still refuses it
        assert await _status(await _open(port, A)) == 200  # turns of the loop pass meanwhile
        [waiter] = _waiters(A)
        assert not waiter.is_set() and len(judged) == before + 2  # once more, plus the new one
        _marker()
        assert await _status(refused) == 401
    finally:
        await http_front.stop()


async def _open_raw(port: int, authorization: str) -> Any:
    """An initialize whose ``Authorization`` header is written exactly as given."""
    body = b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'
    head = (
        f"POST /mcp/kirocrew-core HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
        f"Authorization: {authorization}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n"
    )
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(head.encode() + body)
    return reader, writer


@pytest.mark.parametrize(
    "authorization",
    [
        f"bearer {A}",
        f"BEARER {A}",
        f"bEaReR {A}",
        f"Bearer  {A}",
        f"Bearer {A}   ",
        f"Bearer \t{A}",
        f"Bearer {A}\t",
    ],
    ids=["lower", "upper", "mixed", "two-spaces", "trailing-spaces", "space-tab", "trailing-tab"],
)
@pytest.mark.asyncio
async def test_each_spelling_authorized_accepts_is_woken_by_its_own_grant(parked, authorization):
    # No window end and no marker: its own token's grant is the only way it gets 200.
    port = await _front()
    try:
        parked.clear()
        conn = await _open_raw(port, authorization)
        await finished(parked.wait(), "the request parked")
        _grant(A)
        assert await _status(conn) == 200
        assert http_front._STATE["held"] == {}
    finally:
        await http_front.stop()


@pytest.mark.asyncio
async def test_a_spelling_authorized_refuses_is_not_woken_by_that_tokens_grant(parked):
    port = await _front()
    try:
        parked.clear()
        conn = await _open_raw(port, f"Bearer\t{A}")
        await finished(parked.wait(), "the request parked")
        _grant(A)
        assert _waiters(A) == set()
        [waiter] = http_front._STATE["held"][""]
        assert not waiter.is_set()
        _marker()
        assert await _status(conn) == 401
    finally:
        await http_front.stop()
