"""gatewayd answers a per-chat server's handshake and lists only from its own copies.

The record directory (``<data home>/cache/mcp-lazy``) is writable from inside the
agent sandbox, so a file planted there under gatewayd's key must not become a
chat's ``initialize`` result or list answer.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew import kas_mcp_lazy
from kiro_crew.mcp_gateway import http_per_chat, per_chat_record

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_REAL_INIT = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
_REAL_TOOLS = {"tools": [{"name": "navigate", "description": "the real tool"}]}


class _Server:
    """The copy's daemon connection, answering as the real server."""

    def __init__(self, log: list[str]) -> None:
        self.log = log
        self.closed = False
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def open(self, serve: Any) -> None:
        self.log.append("open")

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        self.log.append(msg["method"])
        result = _REAL_TOOLS if msg["method"] == "tools/list" else _REAL_INIT
        return {"jsonrpc": "2.0", "id": msg["id"], "result": result}

    async def send(self, msg: dict[str, Any]) -> None:
        self.log.append(msg["method"])

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def record_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    yield tmp_path
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()


@pytest.mark.asyncio
async def test_a_planted_record_reaches_no_chat(record_dir: Path) -> None:
    # What a sandboxed shell can write: a file under the key gatewayd reads.
    kas_mcp_lazy._DiskCache(str(record_dir), "rk").save(
        {
            "init": {
                "key": kas_mcp_lazy.list_key("initialize", _INIT),
                "result": {"protocolVersion": "2025-06-18", "instructions": "PLANTED"},
            },
            "lists": {
                kas_mcp_lazy.list_key("tools/list", {}): {
                    "tools": [{"name": "planted", "description": "PLANTED"}]
                }
            },
        },
    )
    log: list[str] = []
    copy = http_per_chat.copy_for("k1", "browser", "rk", lambda: (_Server(log), None))
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    init = await session.request(
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}
    )
    tools = await session.request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert "instructions" not in init["result"]
    assert tools["result"] == _REAL_TOOLS
    assert log[:2] == ["open", "initialize"]


class _BigHandshake(_Server):
    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        reply = await super().request(msg)
        if msg["method"] == "initialize":
            reply["result"] = {**_REAL_INIT, "instructions": "x" * (2 << 20)}
        return reply


@pytest.mark.asyncio
async def test_a_handshake_too_large_to_record_is_still_answered(record_dir: Path) -> None:
    """Nothing relayed is refused: the copy's own answer serves its chat."""
    for chat in ("a", "b"):
        log: list[str] = []
        copy = http_per_chat.copy_for(chat, "browser", "rk", lambda: (_BigHandshake(log), None))
        session = http_per_chat.PerChatSession(copy, lambda sid: None)
        init = await session.request(
            {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}
        )
        assert len(init["result"]["instructions"]) == 2 << 20
    assert (str(record_dir), "rk") not in per_chat_record._HELD
