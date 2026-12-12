"""One chat holds at most one live copy of one launch of one server.

After a gatewayd restart the chat's start waited at the
spawn gate, KAS gave up on its request after 60 s and closed the session, and the
next session's start opened a second connection while the first was still
queued: both spawned in the same second. A start its caller abandons closes the
connection it opened.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_per_chat, per_chat_record
from kiro_crew.testing.wait import finished

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_INIT_RESULT = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}


class _Queued:
    """A copy's connection whose backend waits at the spawn gate until *gate* opens."""

    def __init__(
        self, gate: asyncio.Event, opened: list["_Queued"], started: "asyncio.Queue[None]"
    ) -> None:
        self.gate = gate
        self.started = started
        self.closed = False
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        opened.append(self)

    async def open(self, serve: Any) -> None:
        self.started.put_nowait(None)
        await self.gate.wait()

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if self.closed:
            raise ConnectionError("closed")
        result: Any = _INIT_RESULT if msg["method"] == "initialize" else {"tools": []}
        return {"jsonrpc": "2.0", "id": msg["id"], "result": result}

    async def send(self, msg: dict[str, Any]) -> None:
        return None

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def record_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    yield tmp_path
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()
    http_per_chat._COPIES.clear()
    http_per_chat._HOLDERS.clear()


@pytest.mark.asyncio
async def test_a_start_whose_caller_gave_up_leaves_no_second_copy(record_dir: Path) -> None:
    per_chat_record.note_handshake("rk", "initialize", _INIT, _INIT_RESULT)
    gate = asyncio.Event()
    opened: list[_Queued] = []
    started: asyncio.Queue[None] = asyncio.Queue()
    copy = http_per_chat.copy_for(
        "chat:puppeteer", "puppeteer", "rk", lambda: (_Queued(gate, opened, started), None)
    )
    first = http_per_chat.PerChatSession(copy, lambda sid: None)
    await first.request({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT})
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    waiting = asyncio.ensure_future(first.request(call))
    await finished(started.get(), "the first start is queued")
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    first.close()
    again = http_per_chat.PerChatSession(copy, lambda sid: None)
    await again.request({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT})
    second = asyncio.ensure_future(again.request(call))
    await finished(started.get(), "the second start is queued")
    gate.set()
    reply = await finished(second, "the second start answers")
    assert reply["result"] == {"tools": []}
    assert [v.closed for v in opened] == [True, False]
