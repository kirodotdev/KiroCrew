"""A per-chat copy hands a server's own request only to the session it belongs to.

The copy's sessions share one daemon connection, so the backend sees one stub and hands
every server request to it; the copy then picks the session. The server's
``relatedRequestId`` names the backend's id for a call (``gw-<pid>-<n>``), which the copy
never sees, so a request goes to the only live session, or to the one live session
whose calls are every request in flight; otherwise the server gets -32601.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_per_chat, per_chat_record
from kiro_crew.testing.wait import await_until

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "kas"}}
_INIT_RESULT = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
_TOOLS = {"tools": [{"name": "navigate"}, {"name": "hold"}]}


class _HeldVirtual:
    """The copy's daemon connection: a backend that renames each request, as a pooled one does.

    ``waiters`` is keyed as ``http_front._VirtualSession`` keys it. A ``hold`` call
    waits on ``release`` so it stays in flight.
    """

    def __init__(self, sent: list[dict[str, Any]]) -> None:
        self.sent = sent
        self.closed = False
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.waiters: dict[str, Any] = {}
        #: The copy's request id -> the id the backend sent it to the server under.
        self.backend_id: dict[Any, str] = {}
        self.release = asyncio.Event()
        #: Set when a ``hold`` call reaches the server.
        self.held = asyncio.Event()
        #: Set when a server request is answered here or handed to a session.
        self.outcome = asyncio.Event()
        self._seq = 0

    async def open(self, serve: Any) -> None:
        return None

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        key = json.dumps(msg["id"], sort_keys=True)
        self._seq += 1
        self.backend_id[msg["id"]] = f"gw-4242-{self._seq}"
        self.waiters[key] = True
        try:
            method = msg["method"]
            if method == "initialize":
                return {"jsonrpc": "2.0", "id": msg["id"], "result": _INIT_RESULT}
            if method == "tools/list":
                return {"jsonrpc": "2.0", "id": msg["id"], "result": _TOOLS}
            if (msg.get("params") or {}).get("name") == "hold":
                self.held.set()
                await self.release.wait()
            return {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": []}}
        finally:
            self.waiters.pop(key, None)

    async def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)
        if str(msg.get("id", "")).startswith("srv-"):
            self.outcome.set()

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def record_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    per_chat_record.note_handshake("rk", "initialize", _INIT, _INIT_RESULT)
    per_chat_record.note_list("rk", "tools/list", {}, _TOOLS)
    yield tmp_path
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()


async def _started(
    sent: list, monkeypatch: pytest.MonkeyPatch
) -> tuple[http_per_chat.PerChatCopy, _HeldVirtual]:
    virtual = _HeldVirtual(sent)
    push = http_per_chat.PerChatSession.push

    def signalled_push(self: http_per_chat.PerChatSession, msg: dict[str, Any]) -> None:
        push(self, msg)
        if "method" in msg and "id" in msg:
            virtual.outcome.set()

    monkeypatch.setattr(http_per_chat.PerChatSession, "push", signalled_push)
    copy = http_per_chat.copy_for("k-owner", "browser", "rk", lambda: (virtual, None))
    return copy, virtual


def _session(copy: http_per_chat.PerChatCopy) -> http_per_chat.PerChatSession:
    return http_per_chat.PerChatSession(copy, lambda sid: None)


async def _call(session: http_per_chat.PerChatSession, i: int, tool: str) -> dict[str, Any]:
    return await session.request(
        {"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": tool}}
    )


def _server_request(related: Any = None) -> dict[str, Any]:
    params: dict[str, Any] = {}
    if related is not None:
        params["_meta"] = {"relatedRequestId": related}
    return {"jsonrpc": "2.0", "id": "srv-1", "method": "roots/list", "params": params}


async def _hold(session: http_per_chat.PerChatSession, virtual: _HeldVirtual) -> asyncio.Task:
    """*session* makes a ``hold`` call that stays in flight; its backend id is known."""
    virtual.held.clear()
    task = asyncio.ensure_future(_call(session, 9 + len(virtual.waiters), "hold"))
    await await_until(virtual.held, what="the hold call reaching the server")
    return task


def _refusals(sent: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [m for m in sent if m.get("id") == "srv-1" and "error" in m]


def _only_cancels(sent: list[dict[str, Any]]) -> bool:
    """Whether the server was sent nothing but the closed session's call's cancel."""
    return [m.get("method") for m in sent] == ["notifications/cancelled"]


@pytest.mark.asyncio
async def test_a_request_for_one_sessions_call_reaches_that_session_not_the_newest(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    copy, virtual = await _started(sent, monkeypatch)
    x = _session(copy)
    await _call(x, 1, "navigate")
    held = await _hold(x, virtual)
    y = _session(copy)
    (inner,) = x.outstanding
    virtual.events.put_nowait(_server_request(virtual.backend_id[inner]))
    await await_until(virtual.outcome, what="the server request's outcome")
    virtual.outcome.clear()
    assert x.events.get_nowait()["id"] == "srv-1"
    assert y.events.empty() and _refusals(sent) == []
    virtual.release.set()
    await held


@pytest.mark.asyncio
async def test_two_live_sessions_and_no_way_to_tell_refuse_the_server(
    record_dir: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    copy, virtual = await _started(sent, monkeypatch)
    x = _session(copy)
    await _call(x, 1, "navigate")
    y = _session(copy)
    virtual.events.put_nowait(_server_request())
    await await_until(virtual.outcome, what="the server request's outcome")
    virtual.outcome.clear()
    assert x.events.empty() and y.events.empty()
    (refusal,) = _refusals(sent)
    assert refusal["jsonrpc"] == "2.0" and refusal["error"]["code"] == -32601
    assert refusal["error"]["message"].startswith("not delivered: ")
    assert (
        sum(
            r.name == "kiro_crew.mcp_gateway.http_per_chat" and "refused" in r.getMessage()
            for r in caplog.records
        )
        == 1
    )
    # A related id while both sessions have calls in flight cannot be told either.
    held_x = await _hold(x, virtual)
    held_y = await _hold(y, virtual)
    (inner,) = x.outstanding
    virtual.events.put_nowait(_server_request(virtual.backend_id[inner]))
    await await_until(virtual.outcome, what="the server request's outcome")
    virtual.outcome.clear()
    assert x.events.empty() and y.events.empty()
    virtual.release.set()
    await held_x
    await held_y


@pytest.mark.asyncio
async def test_a_request_naming_no_call_is_refused_while_one_of_two_sessions_has_a_call(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    copy, virtual = await _started(sent, monkeypatch)
    x = _session(copy)
    await _call(x, 1, "navigate")
    held = await _hold(x, virtual)
    y = _session(copy)
    virtual.events.put_nowait(_server_request())
    await await_until(virtual.outcome, what="the server request's outcome")
    assert x.events.empty() and y.events.empty()
    assert len(_refusals(sent)) == 1
    virtual.release.set()
    await held


@pytest.mark.asyncio
async def test_a_call_no_live_session_made_still_in_flight_keeps_the_request_refused(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    copy, virtual = await _started(sent, monkeypatch)
    w = _session(copy)
    await _call(w, 1, "navigate")
    held_w = await _hold(w, virtual)
    x = _session(copy)
    held_x = await _hold(x, virtual)
    w.close()
    y = _session(copy)
    (inner,) = x.outstanding
    virtual.events.put_nowait(_server_request(virtual.backend_id[inner]))
    await await_until(virtual.outcome, what="the server request's outcome")
    assert x.events.empty() and y.events.empty()
    assert len(_refusals(sent)) == 1
    virtual.release.set()
    await held_w
    await held_x


@pytest.mark.asyncio
async def test_the_only_live_session_still_gets_a_server_request(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    copy, virtual = await _started(sent, monkeypatch)
    x = _session(copy)
    await _call(x, 1, "navigate")
    virtual.events.put_nowait(_server_request())
    await await_until(virtual.outcome, what="the first request's outcome")
    virtual.outcome.clear()
    virtual.events.put_nowait(dict(_server_request("gw-4242-999"), id="srv-2"))
    await await_until(virtual.outcome, what="the second request's outcome")
    assert [x.events.get_nowait()["id"] for _ in range(2)] == ["srv-1", "srv-2"]
    assert sent == []


@pytest.mark.asyncio
async def test_a_closed_session_is_never_chosen(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    copy, virtual = await _started(sent, monkeypatch)
    x = _session(copy)
    await _call(x, 1, "navigate")
    held = await _hold(x, virtual)
    y = _session(copy)
    z = _session(copy)
    (inner,) = x.outstanding
    x.close()
    virtual.events.put_nowait(_server_request(virtual.backend_id[inner]))
    await await_until(virtual.outcome, what="the server request's outcome")
    virtual.outcome.clear()
    assert x.events.empty() and y.events.empty() and z.events.empty()
    assert len(_refusals(sent)) == 1
    virtual.release.set()
    await held


async def _closed_x_and_live_y(
    sent: list, monkeypatch: pytest.MonkeyPatch
) -> tuple[_HeldVirtual, http_per_chat.PerChatSession, asyncio.Task, str]:
    """X closes with a call still at the server; Y, a new session of the chat, is the only live one.

    X's close sends the server a cancel of that call (``PerChatSession._cancel_outstanding``),
    which this server has not acted on: the call is still in flight.
    """
    copy, virtual = await _started(sent, monkeypatch)
    x = _session(copy)
    await _call(x, 1, "navigate")
    held = await _hold(x, virtual)
    (inner,) = x.outstanding
    x.close()
    y = _session(copy)
    return virtual, y, held, virtual.backend_id[inner]


@pytest.mark.asyncio
async def test_a_request_for_a_closed_sessions_call_is_refused_to_the_only_live_one(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    virtual, y, held, x_backend_id = await _closed_x_and_live_y(sent, monkeypatch)
    virtual.events.put_nowait(_server_request(x_backend_id))
    await await_until(virtual.outcome, what="the server request's outcome")
    assert y.events.empty() and len(_refusals(sent)) == 1
    virtual.release.set()
    await held


@pytest.mark.asyncio
async def test_with_a_closed_sessions_call_in_flight_a_request_naming_no_call_still_goes(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    virtual, y, held, _ = await _closed_x_and_live_y(sent, monkeypatch)
    virtual.events.put_nowait(_server_request())
    await await_until(virtual.outcome, what="the server request's outcome")
    assert y.events.get_nowait()["id"] == "srv-1" and _only_cancels(sent)
    virtual.release.set()
    await held


@pytest.mark.asyncio
async def test_once_the_closed_sessions_call_is_answered_the_only_live_one_gets_requests(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    virtual, y, held, x_backend_id = await _closed_x_and_live_y(sent, monkeypatch)
    virtual.release.set()
    await held
    virtual.events.put_nowait(_server_request(x_backend_id))
    await await_until(virtual.outcome, what="the server request's outcome")
    assert y.events.get_nowait()["id"] == "srv-1" and _only_cancels(sent)


@pytest.mark.asyncio
async def test_the_only_live_session_gets_a_request_naming_its_own_call(
    record_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list = []
    copy, virtual = await _started(sent, monkeypatch)
    y = _session(copy)
    await _call(y, 1, "navigate")
    held = await _hold(y, virtual)
    (inner,) = y.outstanding
    virtual.events.put_nowait(_server_request(virtual.backend_id[inner]))
    await await_until(virtual.outcome, what="the server request's outcome")
    assert y.events.get_nowait()["id"] == "srv-1" and sent == []
    virtual.release.set()
    await held
