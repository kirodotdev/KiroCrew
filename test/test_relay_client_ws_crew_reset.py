"""A relayed WebSocket whose Crew side goes away mid-read still tells the relay.

When the Crew's web server drops a dashboard socket while the relay has the stream
paused (its heartbeat gives up on the PONG the paused reader never sent), aiohttp's
``receive`` reads the waiting PING, cannot answer it and raises
``ClientConnectionResetError``, a ``ConnectionResetError``. That is the Crew's side
closing, not the host connection, so the relay must still hear a ``ws-close``, or it
keeps the viewer's socket open on a stream the Crew has already forgotten. These
tests count the ``ws-close`` frames the relay hears.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import aiohttp
import pytest
from relay_client_helpers import valid_message

from kiro_crew.relay_client.ingress import _LoopbackWebSocket
from kiro_crew.relay_client.streams import WsStream
from kiro_crew.testing.wait import await_until

pytestmark = pytest.mark.asyncio


class _Msg:
    def __init__(self, type_: aiohttp.WSMsgType, data: Any = None) -> None:
        self.type = type_
        self.data = data
        self.extra = None


class _CrewSocket:
    """Stands in for aiohttp's client socket under the real ``_LoopbackWebSocket``."""

    def __init__(self, ending: str) -> None:
        self._ending = ending
        self._handed = False
        self.close_code: Any = None
        self.closed_with: List[int] = []

    async def receive(self) -> _Msg:
        if not self._handed:
            self._handed = True
            return _Msg(aiohttp.WSMsgType.TEXT, "row 1")
        if self._ending == "reset":
            # What aiohttp raises when it cannot answer a PING it reads
            # after the Crew's side closed.
            self.close_code = 1006
            raise aiohttp.ClientConnectionResetError("Cannot write to closing transport")
        self.close_code = 1000
        return _Msg(aiohttp.WSMsgType.CLOSE, 1000)

    async def send_str(self, data: str) -> None:
        return None

    async def send_bytes(self, data: bytes) -> None:
        return None

    async def close(self, code: int = 1000, message: bytes = b"") -> None:
        self.closed_with.append(code)


class _Ingress:
    def __init__(self, socket: _CrewSocket) -> None:
        self._socket = socket

    async def open_websocket(self, request: Any) -> Any:
        return _LoopbackWebSocket(self._socket)  # type: ignore[arg-type]


async def _run_stream(ending: str, *, host_gone: bool = False) -> List[Dict[str, Any]]:
    sent: List[Dict[str, Any]] = []
    done: List[int] = []

    async def send(frame: Dict[str, Any]) -> None:
        if host_gone:
            raise ConnectionResetError("the relay connection is closed")
        sent.append(frame)

    socket = _CrewSocket(ending)
    stream = WsStream(
        valid_message("frames/ws-upgrade"),
        send=send,
        ingress=_Ingress(socket),  # type: ignore[arg-type]
        on_done=done.append,
        pause_watchdog_seconds=3600.0,
    )
    stream.start()
    await await_until(asyncio.ensure_future(stream.wait()), what="the relayed WebSocket")
    await asyncio.sleep(0)
    assert done == [stream.id]
    assert socket.closed_with == [1000]
    return sent


def _closes(sent: List[Dict[str, Any]]) -> int:
    return sum(1 for f in sent if f["type"] == "ws-close")


async def test_a_crew_side_reset_mid_read_still_sends_one_ws_close() -> None:
    sent = await _run_stream("reset")
    assert [f["type"] for f in sent] == ["ws-frame", "ws-close"]
    assert _closes(sent) == 1
    # 1006 is not a legal code on the wire, so the close carries none.
    assert "code" not in sent[-1]


async def test_a_clean_crew_close_still_sends_one_ws_close() -> None:
    sent = await _run_stream("close")
    assert [f["type"] for f in sent] == ["ws-frame", "ws-close"]
    assert sent[-1].get("code") == 1000


async def test_a_closed_host_connection_still_ends_the_stream_quietly() -> None:
    # The relay connection itself is gone: nothing can be sent, nothing raises.
    sent = await _run_stream("reset", host_gone=True)
    assert sent == []
