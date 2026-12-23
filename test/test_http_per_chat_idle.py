"""An idle chat holds no per-chat copy: the session start is answered from the record.

The session-start sequence replayed here is the one KAS sends (``@kiro/agent``
0.66.117, ``syncResourcesAndTools``): ``initialize``, ``notifications/initialized``,
then ``tools/list`` when the server has tools, ``resources/list`` and
``resources/templates/list`` when it has resources, ``prompts/list`` when it has
prompts, each with params ``{}``. The server here has tools and resources and no
resource templates, as the puppeteer server: it answers that list "method not found".
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import mcp_http_front_helpers
import pytest

from kiro_crew import kas_mcp_lazy
from kiro_crew.mcp_gateway import http_per_chat, per_chat_record
from kiro_crew.testing.wait import finished

#: The shared fixture, bound here by name so pytest registers it for this module.
record_dir = mcp_http_front_helpers.record_dir

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_INIT_RESULT = {
    "protocolVersion": "2025-06-18",
    "capabilities": {"tools": {}, "resources": {}},
}
_TOOLS = {"tools": [{"name": "navigate"}, {"name": "evaluate"}]}
_RESOURCES: dict[str, Any] = {"resources": []}
_NOT_FOUND = {"code": -32601, "message": "Method not found"}


class _Server:
    """The copy's daemon connection, answering as the puppeteer server does."""

    def __init__(self, log: list[Any], fail: str = "") -> None:
        self.log = log
        self.fail = fail
        self.closed = False
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def open(self, serve: Any) -> None:
        self.log.append("open")
        if self.fail:
            raise ConnectionError(self.fail)

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        if self.closed:
            raise ConnectionError("the MCP session is closed")
        self.log.append(msg["method"])
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": msg["id"]}
        method = msg["method"]
        if method == "initialize":
            reply["result"] = _INIT_RESULT
        elif method == "tools/list":
            reply["result"] = _TOOLS
        elif method == "resources/list":
            reply["result"] = _RESOURCES
        elif method == "tools/call":
            reply["result"] = {"content": [{"type": "text", "text": "ok"}]}
        else:
            reply["error"] = _NOT_FOUND
        return reply

    async def send(self, msg: dict[str, Any]) -> None:
        self.log.append(msg.get("method"))

    def close(self) -> None:
        self.closed = True


def _copy(chat: str, log: list[Any], server: str = "puppeteer", fail: str = "") -> Any:
    return http_per_chat.copy_for(
        f"{chat}:{server}", server, f"rk{server}", lambda: (_Server(log, fail), None)
    )


def _req(i: int, method: str, params: Any = None) -> dict[str, Any]:
    msg: dict[str, Any] = {"jsonrpc": "2.0", "id": i, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


async def _session_start(copy: Any) -> list[dict[str, Any]]:
    """KAS's session start on one server; the replies it got."""
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    replies = [await session.request(_req(0, "initialize", _INIT))]
    await session.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    for i, method in enumerate(("tools/list", "resources/list", "resources/templates/list"), 1):
        replies.append(await session.request(_req(i, method, {})))
    return replies


def _after_idle() -> float:
    return time.monotonic() + kas_mcp_lazy.SESSION_IDLE_SECS + 1


@pytest.mark.asyncio
async def test_a_first_chat_s_copy_started_for_the_lists_ends_once_idle_and_records_every_list(
    record_dir: Path,
) -> None:
    log: list[Any] = []
    copy = _copy("chatA", log)
    replies = await _session_start(copy)
    assert replies[1]["result"] == _TOOLS
    assert replies[3]["error"]["code"] == -32601
    assert copy.running
    last = copy.last_activity
    assert http_per_chat.stop_idle_copies(last) == 0
    assert http_per_chat.stop_idle_copies(last + kas_mcp_lazy.SESSION_IDLE_SECS) == 1
    assert not copy.running
    assert per_chat_record.recorded_list("rkpuppeteer", "tools/list", {}) == _TOOLS
    assert per_chat_record.recorded_list("rkpuppeteer", "resources/list", {}) == _RESOURCES
    assert per_chat_record.recorded_unsupported("rkpuppeteer", "resources/templates/list", {})


@pytest.mark.asyncio
async def test_a_second_chat_s_session_start_starts_nothing(record_dir: Path) -> None:
    await _session_start(_copy("chatA", []))
    http_per_chat.stop_idle_copies(_after_idle())
    log: list[Any] = []
    replies = await _session_start(_copy("chatB", log))
    assert log == []
    assert replies[0]["result"] == http_per_chat.announced_handshake(_INIT_RESULT)
    assert replies[1]["result"] == _TOOLS
    assert replies[2]["result"] == _RESOURCES
    assert replies[3]["error"]["code"] == -32601


@pytest.mark.asyncio
async def test_an_idle_chat_with_eleven_per_chat_servers_holds_no_copy(record_dir: Path) -> None:
    servers = [f"s{n}" for n in range(11)]
    for server in servers:
        await _session_start(_copy("first", [], server))
    http_per_chat.stop_idle_copies(_after_idle())
    log: list[Any] = []
    copies = [_copy("idle", log, server) for server in servers]
    for copy in copies:
        await _session_start(copy)
    assert log == []
    assert not any(copy.running for copy in copies)


@pytest.mark.asyncio
async def test_a_failed_start_keeps_a_recorded_server_listed_and_fails_the_call(
    record_dir: Path,
) -> None:
    await _session_start(_copy("first", []))
    http_per_chat.stop_idle_copies(_after_idle())
    log: list[Any] = []
    copy = _copy("broken", log, fail="backend gone: exit rc=1")
    replies = await _session_start(copy)
    assert log == []
    assert replies[1]["result"] == _TOOLS
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    reply = await session.request(_req(9, "tools/call", {"name": "navigate", "arguments": {}}))
    assert log == ["open"]
    assert "did not start" in reply["error"]["message"]


@pytest.mark.asyncio
async def test_a_copy_that_served_a_tool_call_is_not_stopped_for_being_idle(
    record_dir: Path,
) -> None:
    copy = _copy("chatA", [])
    await _session_start(copy)
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    await session.request(_req(9, "tools/call", {"name": "navigate", "arguments": {}}))
    assert http_per_chat.stop_idle_copies(_after_idle()) == 0
    assert copy.running


@pytest.mark.asyncio
async def test_the_idle_sweep_never_ends_a_copy_during_a_call_s_start(record_dir: Path) -> None:
    """The sweep ran between the call's arrival and its pin."""
    await _session_start(_copy("first", []))
    http_per_chat.stop_idle_copies(_after_idle())
    gate = asyncio.Event()
    asked: asyncio.Queue[None] = asyncio.Queue()

    class _SlowList(_Server):
        async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
            if msg["method"] == "tools/list":
                asked.put_nowait(None)
                await gate.wait()
            return await super().request(msg)

    log: list[Any] = []
    copy = http_per_chat.copy_for(
        "chatS:puppeteer", "puppeteer", "rkpuppeteer", lambda: (_SlowList(log), None)
    )
    await _session_start(copy)
    copy.last_activity = time.monotonic() - 3600
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    call = asyncio.ensure_future(
        session.request(_req(9, "tools/call", {"name": "navigate", "arguments": {}}))
    )
    await finished(asked.get(), "the start's recheck is in flight")
    assert http_per_chat.stop_idle_copies(_after_idle()) == 0
    gate.set()
    reply = await finished(call, "the call answers")
    assert reply["result"]["content"][0]["text"] == "ok"


@pytest.mark.asyncio
async def test_a_call_whose_copy_is_gone_after_its_start_answers_ended_mid_call(
    record_dir: Path,
) -> None:
    log: list[Any] = []
    copy = _copy("chatG", log)
    await _session_start(copy)
    copy.virtual.close()

    async def _gone(*_args: Any) -> None:
        copy.virtual = None
        return None

    copy._ensure = _gone  # type: ignore[method-assign]
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    reply = await session.request(_req(9, "tools/call", {"name": "navigate", "arguments": {}}))
    assert "ended mid-call" in reply["error"]["message"]


@pytest.mark.asyncio
async def test_a_copy_that_outlived_its_first_grant_restarts_on_a_live_one(
    record_dir: Path,
) -> None:
    """The restart takes the requesting session's own grant."""
    made: list[str] = []

    def _opener(grant: str) -> Any:
        def open_virtual() -> Any:
            made.append(grant)
            return _Server([]), None

        return open_virtual

    copy = http_per_chat.copy_for("chatN:puppeteer", "puppeteer", "rkn3", _opener("first"))
    first = http_per_chat.PerChatSession(copy, lambda sid: None, _opener("first"))
    await first.request(_req(0, "initialize", _INIT))
    assert http_per_chat.stop_idle_copies(_after_idle()) == 1
    first.close()
    second = http_per_chat.PerChatSession(copy, lambda sid: None, _opener("sub-agent"))
    await second.request(_req(0, "initialize", _INIT))
    await second.request(_req(9, "tools/call", {"name": "navigate", "arguments": {}}))
    assert made == ["first", "sub-agent"]


@pytest.mark.asyncio
async def test_a_copy_still_asking_its_lists_again_is_not_idle(record_dir: Path) -> None:
    copy = _copy("chatA", [])
    await _session_start(copy)
    release = asyncio.Event()
    copy._late = asyncio.ensure_future(release.wait())
    assert http_per_chat.stop_idle_copies(_after_idle()) == 0
    release.set()
    await finished(copy._late, "the recheck")
    assert http_per_chat.stop_idle_copies(_after_idle()) == 1


@pytest.mark.asyncio
async def test_an_empty_list_of_a_server_with_no_tools_is_asked_again(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No call would ever start its copy, so the record would say empty for good."""
    monkeypatch.setitem(_INIT_RESULT, "capabilities", {"resources": {}})
    copy = _copy("chatA", [])
    await _session_start(copy)
    http_per_chat.stop_idle_copies(_after_idle())
    monkeypatch.setitem(_RESOURCES, "resources", [{"uri": "file:///new", "name": "new"}])
    log: list[Any] = []
    session = http_per_chat.PerChatSession(_copy("chatB", log), lambda sid: None)
    await session.request(_req(0, "initialize", _INIT))
    assert log == []
    reply = await session.request(_req(1, "resources/list", {}))
    assert "open" in log and reply["result"]["resources"][0]["name"] == "new"
