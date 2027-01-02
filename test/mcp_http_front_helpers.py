"""Shared set-up for the loopback MCP front's tests: a held listener and a front on it.

The gateway holds the listening socket (``http_listener``) and hands gatewayd a copy;
here the test process plays both, with a ``dup`` standing for the handed copy.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
from types import SimpleNamespace
from typing import Any, Callable, Optional

import pytest

from kiro_crew.mcp_gateway import (
    http_front,
    http_listener,
    http_per_chat,
    http_rule,
    per_chat_record,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, finished

#: A second front on one held listener is a gatewayd restart on the socket the gateway
#: handed it. Only Linux and macOS hand one (``http_listener.spawn_args``); elsewhere no
#: front ever starts, and a ``dup`` of a listener a stopped front served is no socket.
needs_listener_handoff = pytest.mark.skipif(
    not http_listener.SUPPORTED,
    reason="the listener handoff is Linux/macOS only (http_listener.spawn_args hands none)",
)


def hold(socket_path: str, daemon_pid: int = 0) -> socket.socket:
    """Bind and hold the gateway's listener for *socket_path*, as ``spawn_args`` does."""
    sock = http_listener.bind_listener()
    held = http_listener._Held(sock)
    held.daemon_pid = daemon_pid or os.getpid()
    http_listener._HELD[socket_path] = held
    return sock


async def front_serving(held: socket.socket) -> None:
    """Wait until gatewayd's front serves *held*'s port.

    Its own socket exists before the front starts, and a grant asked for in between is
    answered ``no listener``: the session keeps its stubs.
    """
    port = held.getsockname()[1]
    await async_wait_until(
        lambda: http_front.http_port() == port, describe=lambda: "the front never served"
    )


async def start_front(
    serve: Any,
    socket_path: str = "/sock",
    backend_up: Optional[Callable[[dict[str, Any]], bool]] = None,
    *,
    regrant_pending: bool = False,
) -> int:
    """Start the front on a copy of the listener held for *socket_path* (held now if none).

    The gateway ends a started front's re-grant window once it has granted its live
    sessions again; here that is at once, unless *regrant_pending* keeps it open.
    """
    held = http_listener._HELD.get(socket_path)
    sock = held.sock if held is not None else hold(socket_path)
    port = await http_front.start(serve, sock.dup(), backend_up)
    if not regrant_pending:
        http_front._STATE["regrant_done"] = True
    return port


def script_stands_for_crew(patch: pytest.MonkeyPatch) -> None:
    """Let a test's own script under a Crew name pass as Kiro Crew's server.

    gatewayd judges a server on the front by its launch (``http_front_probes._own_servers``,
    ``test_mcp_http_front_attested.py``), and a script fails that.
    """

    async def by_name(built: dict[str, Any]) -> frozenset[str]:
        return frozenset(built) & http_rule.CREW_NAMES

    patch.setattr(http_front, "_own_servers", by_name)


def release() -> None:
    """Close every held listener."""
    for held in http_listener._HELD.values():
        held.sock.close()
    http_listener._HELD.clear()


async def rpc_answer(resp: Any) -> Any:
    """The JSON-RPC message a POST was answered with, or ``None`` for an empty body.

    The front answers a call it held past ``_CALL_AS_JSON_SECS`` as an event stream whose
    last message is the reply, so a client reads whichever of the two came.
    """
    body = await resp.text()
    if not body:
        return None
    if resp.content_type == "text/event-stream":
        body = [ln[5:] for ln in body.splitlines() if ln.startswith("data:")][-1]
    return json.loads(body)


async def next_message(stream: Any, what: str = "a message on the event stream") -> dict[str, Any]:
    """The next message on an event stream, all under one lost-run bound.

    Keepalives and an event with no data are passed over and extend nothing; a stream that
    ends first fails at once.
    """

    async def read() -> dict[str, Any]:
        while line := await stream.content.readline():
            if line.startswith(b"data:") and line[5:].strip():
                return json.loads(line[5:])
        raise AssertionError(f"the event stream ended before {what}")

    return await finished(read(), what)


async def name_no_rule(stub_session_token: str, session_id: str = "kas-session") -> None:
    """Name "no organization sandbox rule in force" for a granted session, as a gateway does.

    The engine's governance frame says so before it answers ``session/new``, the start
    binds the session to its grant (``http_rule.bind``), and the gateway sends gatewayd
    the ``http_rule`` frame over the control socket; this waits until it lands.
    """
    runtime = SimpleNamespace()
    frame = {"sessionId": session_id, "isEnterprise": False}
    http_rule.note_frame(runtime, http_rule.GOVERNANCE, frame)
    http_rule.bind(runtime, session_id, stub_session_token)
    await asyncio.gather(*list(http_rule._SENDS))


@pytest.fixture(autouse=True)
def _held_listeners():
    """Close what a test left held; autouse in a module that imports it."""
    yield
    release()


def start_takes_as_long_as_it_needs(patch: pytest.MonkeyPatch) -> None:
    """A copy's start keeps its call until the lists are checked, however slow the host:
    past the product's own budget the call is answered first, and what the start still
    owes the chat comes after it. A test of that budget sets its own."""
    patch.setattr(http_per_chat, "_START_ANSWER_SECS", FALLBACK_TIMEOUT_SECS)


class WindowEnd:
    """The re-grant window's clock and its timer, both in the test's hand.

    ``http_front`` reads a clock that stands still, and each wait of a parked request is
    noted with the bound it was given (:attr:`waits`) and runs out at :meth:`reach` only.
    """

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.clock = ManualClock()
        self.clock.install(patch, http_front)
        self.waits: list[float] = []
        self._over = asyncio.Event()
        patch.setattr(http_front, "asyncio", self)

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)

    async def wait_for(self, waited: Any, timeout: float) -> Any:
        self.waits.append(timeout)
        inner = asyncio.ensure_future(waited)
        over = asyncio.ensure_future(self._over.wait())
        try:
            await asyncio.wait({inner, over}, return_when=asyncio.FIRST_COMPLETED)
            if inner.done():
                return inner.result()
            raise asyncio.TimeoutError
        finally:
            inner.cancel()
            over.cancel()

    async def parked(self, count: int) -> list[float]:
        """The bounds of the first *count* waits, once that many requests are parked."""
        await async_wait_until(lambda: len(self.waits) >= count, describe=lambda: self.waits)
        return self.waits[:count]

    def reach(self, secs: float) -> None:
        """The clock moves by *secs*, and every parked wait's timer fires."""
        self.clock.advance(secs)
        self._over.set()


@pytest.fixture
def record_dir(tmp_path, monkeypatch):
    """The per-chat record folder in *tmp_path*; every copy a test opened is closed."""
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    start_takes_as_long_as_it_needs(monkeypatch)
    yield tmp_path
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()
    http_per_chat._COPIES.clear()
    http_per_chat._HOLDERS.clear()


def registers_name_only(patch: pytest.MonkeyPatch) -> None:
    """A granted server's register frame holds its name alone, so no launch is built."""

    def named(name: str, argv: Any, pid: int, tok: str) -> dict[str, Any]:
        return {"type": "register", "server_name": name}

    patch.setattr(http_front, "_register_for", named)


async def echo_daemon(reader: Any, writer: Any, identity: Any) -> None:
    """gatewayd's side of one front connection: registered, ready, then every request is
    answered with the method it named."""
    assert json.loads(await reader.readline())["type"] == "register"
    writer.write(b'{"type":"registered"}\n')
    assert json.loads(await reader.readline())["type"] == "ensure_backend"
    writer.write(b'{"type":"ready"}\n')
    await writer.drain()
    while line := await reader.readline():
        msg = json.loads(line)
        if "id" in msg and "method" in msg:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": {"m": msg["method"]}}
            writer.write(json.dumps(reply).encode() + b"\n")
            await writer.drain()


def grant_frame(
    token: str, stub_session_token: str, session_key: str = "", **fields: Any
) -> dict[str, Any]:
    """The ``http_grant`` frame a gateway sends for one session of this process's engine:
    ``kirocrew-core`` alone, unless *fields* says otherwise."""
    return {
        "type": "http_grant",
        "token": token,
        "pid": os.getpid(),
        "pid_start_id": None,
        "stub_session_token": stub_session_token,
        "caller": {"session_key": session_key},
        "servers": {"kirocrew-core": []},
        **fields,
    }
