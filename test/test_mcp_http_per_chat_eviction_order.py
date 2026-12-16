"""A per-chat server request pushed out of a full queue: by a broadcast, and in relay order.

``test_mcp_http_queue_eviction`` pins the relay's own ``_deliver`` refusing what a full
``PerChatSession`` queue drops. These pin the two other places that order matters:
``PerChatCopy.broadcast`` refuses what its push drops, and ``PerChatCopy._relay``
records a request's owner BEFORE it delivers it, so a client answer that lands during
the refusal the delivery awaits forgets that owner for good.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_per_chat, per_chat_record
from kiro_crew.testing.wait import await_until

_CAP = http_per_chat._MAX_QUEUED_EVENTS


def _request(req_id: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": "elicitation/create", "params": {}}


def _note(i: int) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": "notifications/message", "params": {"n": i}}


def _key(req_id: str) -> str:
    return json.dumps(req_id, sort_keys=True)


def _errors(frames: list[dict[str, Any]]) -> list[Any]:
    return [f["id"] for f in frames if "error" in f]


class _Virtual:
    """The copy's daemon connection: keeps what is sent; can hold a refusal mid-send."""

    def __init__(self, hold_refusals: bool = False) -> None:
        self.closed = False
        self.sent: list[dict[str, Any]] = []
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.hold_refusals = hold_refusals
        #: Set when a refusal (an error frame) is inside :meth:`send`.
        self.refusing = asyncio.Event()
        #: Set by the test to let that refusal's send return.
        self.release = asyncio.Event()

    async def send(self, msg: dict[str, Any]) -> None:
        if self.closed:
            raise ConnectionError("the MCP session is closed")
        self.sent.append(msg)
        if self.hold_refusals and "error" in msg:
            self.refusing.set()
            await self.release.wait()

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[http_per_chat.PerChatCopy]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    made = http_per_chat.copy_for("k-order", "browser", "rk", lambda: (_Virtual(), None))
    yield made
    for each in list(http_per_chat._COPIES.values()):
        each.close()


@pytest.mark.asyncio
async def test_a_broadcast_that_pushes_out_a_server_request_refuses_it_once_and_forgets_its_owner(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _Virtual()
    copy.virtual = virtual
    full = http_per_chat.PerChatSession(copy, lambda sid: None)
    roomy = http_per_chat.PerChatSession(copy, lambda sid: None)
    copy._owner_of[_key("srv-1")] = full
    full.push(_request("srv-1"))
    for i in range(_CAP - 1):
        full.push(_note(i))
    roomy.push(_note(0))
    assert full.events.full()

    await copy.broadcast(_note(_CAP))

    # Answered once, within the broadcast's own await, with the copy's error code.
    assert _errors(virtual.sent) == ["srv-1"] and len(virtual.sent) == 1
    assert virtual.sent[0]["error"]["code"] == -32603
    assert copy._owner_of == {}
    assert not full._refusals and not roomy._refusals
    # Each session got the notification; the one with room lost nothing.
    assert full.events.qsize() == _CAP
    assert roomy.events.qsize() == 2


@pytest.mark.asyncio
async def test_a_request_answered_during_the_refusal_its_delivery_awaits_leaves_no_owner(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _Virtual(hold_refusals=True)
    copy.virtual = virtual
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    copy._owner_of[_key("srv-1")] = session
    session.push(_request("srv-1"))
    for i in range(_CAP - 1):
        session.push(_note(i))
    virtual.events.put_nowait(_request("srv-2"))

    relay = asyncio.ensure_future(copy._relay(virtual))
    # srv-2's push dropped srv-1, and the relay now awaits srv-1's refusal.
    await await_until(virtual.refusing, what="the refusal of the evicted srv-1")
    assert _errors(virtual.sent) == ["srv-1"]
    # The client read srv-2 and answers it before that refusal returns.
    assert _request("srv-2") in list(session.events._queue)  # type: ignore[attr-defined]
    await session.send({"jsonrpc": "2.0", "id": "srv-2", "result": {}})
    virtual.closed = True  # the relay ends after this one frame
    virtual.release.set()
    await await_until(relay, what="the relay's end")

    assert virtual.sent[-1] == {"jsonrpc": "2.0", "id": "srv-2", "result": {}}
    assert copy._owner_of == {}
