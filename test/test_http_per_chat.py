"""A per-chat server on the front: no copy until the first call, one copy per chat."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_per_chat, per_chat_record
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_INIT_RESULT = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {"listChanged": True}}}
_OLD_TOOLS = {"tools": [{"name": "navigate"}]}
_NEW_TOOLS = {"tools": [{"name": "navigate"}, {"name": "screenshot"}]}


class _FakeVirtual:
    """The copy's daemon connection, answering as a server would."""

    def __init__(self, log: list[dict[str, Any]], tools: dict[str, Any], fail: str = "") -> None:
        self.log = log
        self.tools = tools
        self.fail = fail
        self.closed = False
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def open(self, serve: Any) -> None:
        self.log.append({"open": True})
        if self.fail:
            raise ConnectionError(self.fail)

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if self.closed:
            raise ConnectionError("the MCP session is closed")
        self.log.append(msg)
        method = msg["method"]
        if method == "initialize":
            return {"jsonrpc": "2.0", "id": msg["id"], "result": _INIT_RESULT}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg["id"], "result": self.tools}
        return {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": [{"text": "ok"}]}}

    async def send(self, msg: dict[str, Any]) -> None:
        self.log.append(msg)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def record_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    yield tmp_path
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()


def _copy(log: list, tools: dict, fail: str = "", key: str = "k1") -> http_per_chat.PerChatCopy:
    return http_per_chat.copy_for(
        key, "browser", "rk", lambda: (_FakeVirtual(log, tools, fail), None)
    )


def _session(copy: http_per_chat.PerChatCopy) -> http_per_chat.PerChatSession:
    return http_per_chat.PerChatSession(copy, lambda sid: None)


def _seed_record() -> None:
    per_chat_record.note_handshake("rk", "initialize", _INIT, _INIT_RESULT)
    per_chat_record.note_list("rk", "tools/list", {}, _OLD_TOOLS)


def _req(i: int, method: str, params: Any = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": i, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


@pytest.mark.asyncio
async def test_an_idle_chat_is_answered_from_the_record_and_starts_nothing(
    record_dir: Path,
) -> None:
    _seed_record()
    log: list = []
    session = _session(_copy(log, _OLD_TOOLS))
    assert (await session.request(_req(0, "initialize", _INIT)))["result"] == _INIT_RESULT
    await session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert (await session.request(_req(1, "tools/list", {})))["result"] == _OLD_TOOLS
    assert (await session.request(_req(2, "ping")))["result"] == {}
    assert log == []


@pytest.mark.asyncio
async def test_the_first_call_starts_the_copy_replays_the_handshake_and_announces_a_change(
    record_dir: Path,
) -> None:
    _seed_record()
    log: list = []
    copy = _copy(log, _NEW_TOOLS)
    session = _session(copy)
    await session.request(_req(0, "initialize", _INIT))
    await session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    await session.request(_req(1, "tools/list", {}))
    reply = await session.request(_req(7, "tools/call", {"name": "navigate", "arguments": {}}))
    assert reply["id"] == 7 and reply["result"]["content"][0]["text"] == "ok"
    methods = [m.get("method", "open") for m in log]
    assert methods == [
        "open",
        "initialize",
        "notifications/initialized",
        "tools/list",
        "tools/call",
    ]
    assert log[1]["params"] == _INIT
    assert session.events.get_nowait() == {
        "jsonrpc": "2.0",
        "method": "notifications/tools/list_changed",
    }
    assert per_chat_record.recorded_list("rk", "tools/list", {}) == _NEW_TOOLS


@pytest.mark.asyncio
async def test_a_reopened_mcp_session_joins_the_same_copy(record_dir: Path) -> None:
    _seed_record()
    log: list = []
    first = _session(_copy(log, _OLD_TOOLS))
    await first.request(_req(0, "initialize", _INIT))
    await first.request(_req(1, "tools/call", {"name": "navigate"}))
    first.close()
    again = _session(_copy(log, _OLD_TOOLS))
    assert again.copy is first.copy
    await again.request(_req(0, "initialize", _INIT))
    await again.request(_req(1, "tools/call", {"name": "navigate"}))
    assert sum(1 for m in log if "open" in m) == 1


@pytest.mark.asyncio
async def test_a_failed_start_names_the_failure_keeps_the_list_and_retries_bounded(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_record()
    log: list = []
    clock = ManualClock(monotonic_start=1000.0)
    clock.install(monkeypatch, http_per_chat)
    session = _session(_copy(log, _OLD_TOOLS, fail="spawn refused"))
    await session.request(_req(0, "initialize", _INIT))
    reply = await session.request(_req(1, "tools/call", {"name": "navigate"}))
    assert "did not start: spawn refused" in reply["error"]["message"]
    assert (await session.request(_req(2, "tools/list", {})))["result"] == _OLD_TOOLS
    again = await session.request(_req(3, "tools/call", {"name": "navigate"}))
    assert "spawn refused" in again["error"]["message"]
    assert sum(1 for m in log if "open" in m) == 1
    clock.advance(1.5)
    await session.request(_req(4, "tools/call", {"name": "navigate"}))
    assert sum(1 for m in log if "open" in m) == 2
    clock.advance(1.5)
    await session.request(_req(5, "tools/call", {"name": "navigate"}))
    assert sum(1 for m in log if "open" in m) == 2


@pytest.mark.asyncio
async def test_with_no_record_the_handshake_starts_the_copy_and_records_it(
    record_dir: Path,
) -> None:
    log: list = []
    session = _session(_copy(log, _OLD_TOOLS))
    assert (await session.request(_req(0, "initialize", _INIT)))["result"] == _INIT_RESULT
    assert per_chat_record.recorded_handshake("rk", "initialize", _INIT) == _INIT_RESULT
    assert [m.get("method", "open") for m in log] == ["open", "initialize"]


class _GatedVirtual(_FakeVirtual):
    """A daemon connection whose step *hold* waits for *gate*."""

    def __init__(
        self, log: list, tools: dict, hold: str, gate: asyncio.Event, began: asyncio.Event
    ):
        super().__init__(log, tools)
        self.hold, self.gate, self.began = hold, gate, began

    async def open(self, serve: Any) -> None:
        if self.hold == "open":
            self.began.set()
            await self.gate.wait()
        await super().open(serve)

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if msg["method"] == self.hold:
            self.began.set()
            await self.gate.wait()
        return await super().request(msg)


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["open", "initialize", "logging/setLevel", "tools/list"])
async def test_a_copy_released_mid_start_closes_what_it_opened_and_keeps_nothing(
    record_dir: Path, hold: str
) -> None:
    _seed_record()
    log: list = []
    gate, began = asyncio.Event(), asyncio.Event()
    made: list[_GatedVirtual] = []

    def open_virtual() -> tuple[_GatedVirtual, None]:
        made.append(_GatedVirtual(log, _NEW_TOOLS, hold, gate, began))
        return made[-1], None

    copy = http_per_chat.copy_for("k-race", "browser", "rk", open_virtual)
    session = _session(copy)
    await session.request(_req(0, "initialize", _INIT))
    await session.request(_req(1, "logging/setLevel", {"level": "info"}))
    await session.request(_req(2, "tools/list", {}))
    call = asyncio.ensure_future(session.request(_req(3, "tools/call", {"name": "navigate"})))
    await await_until(began, what="the held start step")
    http_per_chat.release("k-race", "the-only-holder")
    assert copy.closed
    gate.set()
    reply = await await_until(call, what="the tools/call reply")
    assert "error" in reply
    assert made[0].closed
    assert copy.virtual is None or copy.virtual.closed
    assert copy._pump is None or copy._pump.cancelled() or copy._pump.done()
    assert "k-race" not in http_per_chat._COPIES
    if hold == "tools/list":
        # Released during the list recheck: nothing announced, the record unchanged.
        assert session.events.empty()
        assert per_chat_record.recorded_list("rk", "tools/list", {}) == _OLD_TOOLS


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["open", "initialize", "logging/setLevel"])
async def test_a_release_mid_start_closes_the_connection_being_opened_at_once(
    record_dir: Path, hold: str
) -> None:
    """First layer: ``close()`` reaches the start's connection itself."""
    _seed_record()
    gate, began = asyncio.Event(), asyncio.Event()
    made: list[_GatedVirtual] = []

    def open_virtual() -> tuple[_GatedVirtual, None]:
        made.append(_GatedVirtual([], _NEW_TOOLS, hold, gate, began))
        return made[-1], None

    copy = http_per_chat.copy_for("k-race1", "browser", "rk", open_virtual)
    session = _session(copy)
    await session.request(_req(0, "initialize", _INIT))
    await session.request(_req(1, "logging/setLevel", {"level": "info"}))
    call = asyncio.ensure_future(session.request(_req(3, "tools/call", {"name": "navigate"})))
    await await_until(began, what="the held start step")
    http_per_chat.release("k-race1", "the-only-holder")
    assert made[0].closed
    gate.set()
    await await_until(call, what="the tools/call reply")


class _DeafVirtual(_GatedVirtual):
    """A connection that still answers once closed: only the start's own checks stop it."""

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if msg["method"] == self.hold:
            self.began.set()
            await self.gate.wait()
        self.log.append(msg)
        if msg["method"] == "initialize":
            return {"jsonrpc": "2.0", "id": msg["id"], "result": _INIT_RESULT}
        return {"jsonrpc": "2.0", "id": msg["id"], "result": self.tools}


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["open", "initialize", "logging/setLevel"])
async def test_a_start_its_close_overtook_sends_nothing_more_and_keeps_nothing(
    record_dir: Path, hold: str
) -> None:
    """Second layer: after every await the start checks it was closed."""
    _seed_record()
    log: list = []
    gate, began = asyncio.Event(), asyncio.Event()
    made: list[_DeafVirtual] = []

    def open_virtual() -> tuple[_DeafVirtual, None]:
        made.append(_DeafVirtual(log, _NEW_TOOLS, hold, gate, began))
        return made[-1], None

    copy = http_per_chat.copy_for("k-race2", "browser", "rk", open_virtual)
    session = _session(copy)
    await session.request(_req(0, "initialize", _INIT))
    await session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    await session.request(_req(1, "logging/setLevel", {"level": "info"}))
    call = asyncio.ensure_future(session.request(_req(3, "tools/call", {"name": "navigate"})))
    await await_until(began, what="the held start step")
    sent = len(log)
    http_per_chat.release("k-race2", "the-only-holder")
    gate.set()
    reply = await await_until(call, what="the tools/call reply")
    assert "error" in reply
    # Only the step that was held completes; nothing is sent after it.
    assert len(log) == sent + 1
    assert copy.virtual is None and copy._pump is None


@pytest.mark.asyncio
async def test_closing_an_old_copy_keeps_the_copy_that_replaced_it(record_dir: Path) -> None:
    old = _copy([], _OLD_TOOLS, key="k-n2")
    old.close()
    new = _copy([], _OLD_TOOLS, key="k-n2")
    assert new is not old
    old.close()
    assert http_per_chat._COPIES["k-n2"] is new


@pytest.mark.asyncio
async def test_a_cancel_reaches_the_copy_under_the_id_the_copy_runs_the_call_as(
    record_dir: Path,
) -> None:
    _seed_record()
    log: list = []
    gate, began = asyncio.Event(), asyncio.Event()
    copy = http_per_chat.copy_for(
        "k-cancel",
        "browser",
        "rk",
        lambda: (_GatedVirtual(log, _OLD_TOOLS, "tools/call", gate, began), None),
    )
    session = _session(copy)
    await session.request(_req(0, "initialize", _INIT))
    call = asyncio.ensure_future(session.request(_req(7, "tools/call", {"name": "navigate"})))
    await await_until(began, what="the held tools/call")
    (inner,) = session.outstanding
    assert session.outstanding == {inner: 7} and inner != 7
    await session.send(
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}}
    )
    await session.send(
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 99}}
    )
    cancels = [m for m in log if m.get("method") == "notifications/cancelled"]
    assert cancels == [
        {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": inner}}
    ]
    gate.set()
    assert (await await_until(call, what="the tools/call reply"))["id"] == 7
