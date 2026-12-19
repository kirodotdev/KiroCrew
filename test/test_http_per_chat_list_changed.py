"""A changed list reaches every chat on the record, and the engine acts on it.

KAS (``@kiro/agent`` 0.66.117, ``_setupListChangedHandlers``) installs a
``list_changed`` handler for a kind only when the server's handshake says
``capabilities.<kind>.listChanged``; :class:`_Engine` replays that condition. The
handshake is the puppeteer server's own (``{"tools": {}, "resources": {}}``).
"""

from __future__ import annotations

import asyncio
import copy as copy_mod
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_per_chat, per_chat_record

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_SERVER_INIT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {"tools": {}, "resources": {}},
    "serverInfo": {"name": "puppeteer", "version": "0.6.2"},
}
_ONE = {"tools": [{"name": "puppeteer_navigate"}]}
_SEVEN = {"tools": [{"name": f"puppeteer_{n}"} for n in range(7)]}
_RECORD = "rkpuppeteer"


class _Server:
    def __init__(self, log: list[Any], tools: dict[str, Any]) -> None:
        self.log = log
        self.tools = tools
        self.closed = False
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def open(self, serve: Any) -> None:
        self.log.append("open")

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if self.closed:
            raise ConnectionError("closed")
        self.log.append(msg["method"])
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
        if msg["method"] == "initialize":
            reply["result"] = copy_mod.deepcopy(_SERVER_INIT)
        elif msg["method"] == "tools/list":
            reply["result"] = self.tools
        else:
            reply["result"] = {"content": [{"type": "text", "text": "ok"}]}
        return reply

    async def send(self, msg: dict[str, Any]) -> None:
        self.log.append(msg.get("method"))

    def close(self) -> None:
        self.closed = True


class _Engine:
    """One KAS MCP client: acts on ``list_changed`` only when the handshake allows it."""

    def __init__(self, copy: Any) -> None:
        self.session = http_per_chat.PerChatSession(copy, lambda sid: None)
        self.handlers: set[str] = set()
        self.tools: Any = None
        self._ids = 0

    async def ask(self, method: str, params: Any = None) -> dict[str, Any]:
        self._ids += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": self._ids, "method": method}
        if params is not None:
            msg["params"] = params
        return await self.session.request(msg)

    async def start(self) -> dict[str, Any]:
        init = (await self.ask("initialize", _INIT))["result"]
        for kind in ("tools", "prompts", "resources"):
            if (init["capabilities"].get(kind) or {}).get("listChanged"):
                self.handlers.add(f"notifications/{kind}/list_changed")
        await self.session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.tools = (await self.ask("tools/list", {}))["result"]
        return init

    async def drain(self) -> None:
        """Act on the notifications that reached this session's stream."""
        while not self.session.events.empty():
            note = self.session.events.get_nowait()
            if note.get("method") in self.handlers and "tools" in note["method"]:
                self.tools = (await self.ask("tools/list", {}))["result"]


@pytest.fixture
def record_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    yield tmp_path
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()
    http_per_chat._COPIES.clear()
    http_per_chat._HOLDERS.clear()


def _copy(chat: str, log: list[Any], tools: dict[str, Any]) -> Any:
    return http_per_chat.copy_for(
        f"{chat}:puppeteer", "puppeteer", _RECORD, lambda: (_Server(log, tools), None)
    )


def _held() -> tuple[Any, Any]:
    """What gatewayd holds for the record: its handshake and ``tools/list`` answers."""
    return (
        per_chat_record.recorded_handshake(_RECORD, "initialize", _INIT),
        per_chat_record.recorded_list(_RECORD, "tools/list", {}),
    )


def _seed(record_dir: Path) -> tuple[Any, Any]:
    per_chat_record.note_handshake(_RECORD, "initialize", _INIT, _SERVER_INIT)
    per_chat_record.note_list(_RECORD, "tools/list", {}, _ONE)
    return _held()


@pytest.mark.asyncio
async def test_the_handshake_says_list_changed_on_declared_kinds_and_the_record_is_untouched(
    record_dir: Path,
) -> None:
    before = _seed(record_dir)
    init = await _Engine(_copy("idle", [], _ONE)).start()
    assert init["capabilities"] == {
        "tools": {"listChanged": True},
        "resources": {"listChanged": True},
    }
    assert init["serverInfo"] == _SERVER_INIT["serverInfo"]
    assert _held() == before


@pytest.mark.asyncio
async def test_a_first_chat_s_handshake_from_its_copy_says_list_changed_too(
    record_dir: Path,
) -> None:
    init = await _Engine(_copy("first", [], _ONE)).start()
    assert init["capabilities"]["tools"] == {"listChanged": True}
    assert per_chat_record.recorded_handshake(_RECORD, "initialize", _INIT) == _SERVER_INIT


@pytest.mark.asyncio
async def test_after_its_start_a_chat_s_own_sessions_are_told_its_list_differs(
    record_dir: Path,
) -> None:
    """The record names fewer tools than the copy answers."""
    _seed(record_dir)
    busy_log: list[Any] = []
    busy = _Engine(_copy("busy", busy_log, _SEVEN))
    await busy.start()
    assert busy.tools == _ONE
    await busy.ask("tools/call", {"name": "puppeteer_navigate", "arguments": {}})
    await busy.drain()
    assert busy.tools == _SEVEN


@pytest.mark.asyncio
async def test_one_chat_s_copy_never_makes_another_chat_re_list(record_dir: Path) -> None:
    """Two running copies whose lists differ: no re-list in the other chat, and it settles."""
    _seed(record_dir)
    a_server, b_server = _Server([], {"tools": [{"name": "a"}]}), _Server(
        [], {"tools": [{"name": "b"}]}
    )
    a = _Engine(http_per_chat.copy_for("A:p", "puppeteer", _RECORD, lambda: (a_server, None)))
    b = _Engine(http_per_chat.copy_for("B:p", "puppeteer", _RECORD, lambda: (b_server, None)))
    await a.start()
    await b.start()
    await a.ask("tools/call", {"name": "a"})
    await b.ask("tools/call", {"name": "b"})
    rounds = 0
    while rounds < 10:
        a_events, b_events = a.session.events.qsize(), b.session.events.qsize()
        await a.drain()
        await b.drain()
        if a_events + b_events == 0:
            break
        rounds += 1
    assert rounds <= 1
    assert a.tools == {"tools": [{"name": "a"}]} and b.tools == {"tools": [{"name": "b"}]}
    assert a.session.events.empty() and b.session.events.empty()


class _Drifting(_Server):
    """A server whose tool list differs on every call (an order or a timestamp)."""

    def __init__(self) -> None:
        super().__init__([], _ONE)
        self.calls = 0

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if msg["method"] == "tools/list":
            self.calls += 1
            self.tools = {"tools": [{"name": f"t{self.calls}"}]}
        return await super().request(msg)


@pytest.mark.asyncio
async def test_a_chat_whose_list_differs_on_every_call_settles(record_dir: Path) -> None:
    _seed(record_dir)
    server = _Drifting()
    engine = _Engine(http_per_chat.copy_for("D:p", "puppeteer", _RECORD, lambda: (server, None)))
    await engine.start()
    await engine.ask("tools/call", {"name": "t", "arguments": {}})
    acted = 0
    while not engine.session.events.empty() and acted < 10:
        note = engine.session.events.get_nowait()
        if note.get("method") in engine.handlers:
            await engine.ask("tools/list", {})
            acted += 1
    assert engine.session.events.empty()
    assert acted <= 1 and server.calls <= 2


@pytest.mark.asyncio
async def test_a_pinned_copy_s_list_answer_leaves_the_record_unchanged(record_dir: Path) -> None:
    _seed(record_dir)
    before = _held()
    engine = _Engine(_copy("P", [], _ONE))
    await engine.start()
    await engine.ask("tools/call", {"name": "puppeteer_navigate", "arguments": {}})
    after_start = _held()
    engine.session.copy.virtual.tools = _SEVEN
    assert (await engine.ask("tools/list", {}))["result"] == _SEVEN
    assert _held() == after_start == before


@pytest.mark.asyncio
async def test_a_recheck_announces_to_this_chat_only(record_dir: Path) -> None:
    """Another chat on the record hears nothing of this chat's recheck."""
    _seed(record_dir)
    other = _Engine(_copy("other", [], _SEVEN))
    await other.start()
    mine = _Engine(_copy("mine", [], _SEVEN))
    await mine.start()
    await mine.ask("tools/call", {"name": "puppeteer_navigate", "arguments": {}})
    assert not mine.session.events.empty()
    assert other.session.events.empty()


@pytest.mark.asyncio
async def test_an_unchanged_answer_announces_nothing(record_dir: Path) -> None:
    """The copy answers as the record did, so no list_changed."""
    _seed(record_dir)
    engine = _Engine(_copy("same", [], _ONE))
    await engine.start()
    await engine.ask("tools/call", {"name": "puppeteer_navigate", "arguments": {}})
    assert engine.session.events.empty()
