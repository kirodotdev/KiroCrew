"""A per-chat copy keeps each server request under the server that asked it.

The copy's server can change under one daemon connection: the daemon answers the copy's
calls in flight "backend gone" and starts another backend at the next frame, whose ids
start again at 1. So the copy hands a session each request under an id of its own and
keeps it under ``(generation, the server's id)``. A new generation voids every request
the last server asked: its client gets a cancel, and an answer that comes anyway reaches
no server. An answer from a session the request was not asked of reaches none either,
and a closed session's requests and calls end at its close.
"""

from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew import kas_mcp_lazy
from kiro_crew.mcp_gateway import backend_liveness, http_front, http_per_chat, per_chat_record
from kiro_crew.mcp_gateway.daemon import replacement
from kiro_crew.testing.wait import async_wait_until, await_until

_GONE = {"code": -32000, "message": "backend gone: exit rc=-9"}


def _ask(server_id: Any, text: str = "?") -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": server_id,
        "method": "elicitation/create",
        "params": {"message": text, "requestedSchema": {"type": "object"}},
    }


def _accept(given: dict[str, Any], answer: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": given["id"], "result": {"action": "accept", "answer": answer}}


class _Virtual:
    """The copy's daemon connection: keeps what is sent; frames from the daemon go on ``events``."""

    def __init__(self) -> None:
        self.closed = False
        self.sent: list[dict[str, Any]] = []
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.waiters: dict[str, Any] = {}

    async def open(self, serve: Any) -> None:
        return None

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg["id"], "result": {}}

    async def send(self, msg: dict[str, Any]) -> None:
        if self.closed:
            raise ConnectionError("the MCP session is closed")
        self.sent.append(msg)

    def close(self) -> None:
        self.closed = True

    def answers(self) -> list[dict[str, Any]]:
        """What reached the server as an answer to one of its own requests."""
        return [m for m in self.sent if "method" not in m]


@pytest.fixture
def copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[http_per_chat.PerChatCopy]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    made = http_per_chat.copy_for("k-gen", "elicit", "rk", lambda: (_Virtual(), None))
    yield made
    for each in list(http_per_chat._COPIES.values()):
        each.close()


def _running(copy: http_per_chat.PerChatCopy) -> _Virtual:
    """Run *copy* on a fresh connection with its relay reading it."""
    virtual = _Virtual()
    copy.virtual = virtual
    copy._new_server("a start")
    copy._pump = asyncio.ensure_future(copy._relay(virtual))
    return virtual


async def _relayed(virtual: _Virtual, session: http_per_chat.PerChatSession) -> None:
    """Return once the relay handled every frame put on *virtual* so far.

    A marker notification goes last and is broadcast; the relay reads in order.
    """
    marker = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"m": id(virtual)}}
    virtual.events.put_nowait(marker)
    await async_wait_until(lambda: marker in list(session.events._queue))  # type: ignore[attr-defined]


def _taken(session: http_per_chat.PerChatSession) -> list[dict[str, Any]]:
    """What *session*'s client read, less the relay markers."""
    out = []
    while not session.events.empty():
        msg = session.events.get_nowait()
        if msg.get("method") != "notifications/message":
            out.append(msg)
    return out


@pytest.mark.asyncio
async def test_a_late_answer_after_the_backend_ended_settles_nothing_of_the_next_server(
    copy: http_per_chat.PerChatCopy,
) -> None:
    """The B04 order: A asked, the server killed, B asked under A's id, A answered late."""
    virtual = _running(copy)
    chat = http_per_chat.PerChatSession(copy, lambda sid: None)
    virtual.events.put_nowait(_ask(1, "A"))
    await _relayed(virtual, chat)
    (question_a,) = _taken(chat)
    # The daemon answers the copy's call in flight: the backend under it ended.
    virtual.events.put_nowait({"jsonrpc": "2.0", "id": "kirocrew-per-chat-7", "error": _GONE})
    virtual.events.put_nowait(_ask(1, "B"))
    await _relayed(virtual, chat)
    cancel, question_b = _taken(chat)
    assert cancel["method"] == "notifications/cancelled"
    assert cancel["params"]["requestId"] == question_a["id"]
    assert question_b["params"]["message"] == "B" and question_b["id"] != question_a["id"]

    await chat.send(_accept(question_a, "late answer meant for A"))
    assert virtual.answers() == []
    await chat.send(_accept(question_b, "answer meant for B"))
    assert virtual.answers() == [
        {"jsonrpc": "2.0", "id": 1, "result": {"action": "accept", "answer": "answer meant for B"}}
    ]
    assert copy._owner_of == {}


@pytest.mark.asyncio
async def test_a_start_on_a_new_connection_voids_what_the_last_server_asked(
    copy: http_per_chat.PerChatCopy, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = _running(copy)
    old_relay = copy._pump
    chat = http_per_chat.PerChatSession(copy, lambda sid: None)
    old.events.put_nowait(_ask(1, "A"))
    await _relayed(old, chat)
    (question_a,) = _taken(chat)
    old.close()  # the daemon ended the connection: the copy is not running
    fresh = _Virtual()
    copy._open_virtual = lambda: (fresh, None)
    before = copy.generation
    assert await copy._ensure() is None
    assert copy.virtual is fresh and copy.generation == before + 1
    await async_wait_until(lambda: old_relay is not None and old_relay.done())
    (cancel,) = _taken(chat)
    assert cancel["params"]["requestId"] == question_a["id"]
    await chat.send(_accept(question_a, "late"))
    assert fresh.answers() == [] and old.answers() == []


@pytest.mark.asyncio
async def test_a_server_that_asks_again_under_an_open_id_voids_the_first(
    copy: http_per_chat.PerChatCopy,
) -> None:
    """A backend replaced with no call in flight says nothing; its first ask reuses an id."""
    virtual = _running(copy)
    chat = http_per_chat.PerChatSession(copy, lambda sid: None)
    virtual.events.put_nowait(_ask(1, "A"))
    virtual.events.put_nowait(_ask(1, "B"))
    await _relayed(virtual, chat)
    question_a, cancel, question_b = _taken(chat)
    assert cancel["params"]["requestId"] == question_a["id"] != question_b["id"]
    await chat.send(_accept(question_a, "late"))
    await chat.send(_accept(question_b, "mine"))
    assert [m["result"]["answer"] for m in virtual.answers()] == ["mine"]


@pytest.mark.asyncio
async def test_an_answer_from_a_session_not_asked_reaches_no_server(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _running(copy)
    asked = http_per_chat.PerChatSession(copy, lambda sid: None)
    virtual.events.put_nowait(_ask("s-1"))
    await _relayed(virtual, asked)
    (question,) = _taken(asked)
    other = http_per_chat.PerChatSession(copy, lambda sid: None)
    await other.send(_accept(question, "not mine to give"))
    assert virtual.answers() == []
    await asked.send(_accept(question, "mine"))
    assert [m["id"] for m in virtual.answers()] == ["s-1"]


@pytest.mark.asyncio
async def test_the_servers_cancel_of_its_request_reaches_its_session_alone(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _running(copy)
    asked = http_per_chat.PerChatSession(copy, lambda sid: None)
    virtual.events.put_nowait(_ask("s-1"))
    await _relayed(virtual, asked)
    (question,) = _taken(asked)
    other = http_per_chat.PerChatSession(copy, lambda sid: None)
    cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": "s-1"}}
    virtual.events.put_nowait(cancel)
    await _relayed(virtual, asked)
    (got,) = _taken(asked)
    assert got == dict(cancel, params={"requestId": question["id"]})
    assert _taken(other) == [] and copy._owner_of == {}


@pytest.mark.asyncio
async def test_an_answer_no_request_waits_for_reaches_no_session(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _running(copy)
    chat = http_per_chat.PerChatSession(copy, lambda sid: None)
    virtual.events.put_nowait({"jsonrpc": "2.0", "id": "kirocrew-per-chat-3", "result": {}})
    await _relayed(virtual, chat)
    assert _taken(chat) == []


@pytest.mark.asyncio
async def test_a_close_cancels_its_calls_at_the_server_and_leaves_no_request_open(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _running(copy)
    calls_held = asyncio.Event()
    release = asyncio.Event()

    async def held(msg: dict[str, Any]) -> dict[str, Any]:
        calls_held.set()
        await release.wait()
        return {"jsonrpc": "2.0", "id": msg["id"], "result": {}}

    virtual.request = held  # type: ignore[method-assign]
    chat = http_per_chat.PerChatSession(copy, lambda sid: None)
    call = asyncio.ensure_future(
        chat.request({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {}})
    )
    await await_until(calls_held, what="the call reaching the server")
    (inner,) = chat.outstanding
    virtual.events.put_nowait(_ask("s-1"))
    await _relayed(virtual, chat)
    assert copy._owner_of

    chat.close()
    await async_wait_until(lambda: any(m.get("method") == "ping" for m in virtual.sent))
    await asyncio.gather(*chat._refusals)
    refusal, cancel, ping = virtual.sent
    assert refusal["id"] == "s-1" and refusal["error"]["message"].startswith("not delivered: ")
    assert cancel == {
        "jsonrpc": "2.0",
        "method": "notifications/cancelled",
        "params": {"requestId": inner, "reason": "the MCP session closed"},
    }
    assert copy._owner_of == {} and copy.orphaned == {inner}
    # The server read the cancel: its answer to the ping behind it clears the call.
    virtual.events.put_nowait({"jsonrpc": "2.0", "id": ping["id"], "result": {}})
    await async_wait_until(lambda: not copy.orphaned)
    release.set()
    await call


@pytest.mark.asyncio
async def test_a_question_left_open_by_a_closed_session_no_longer_keeps_the_copy_running(
    copy: http_per_chat.PerChatCopy,
) -> None:
    virtual = _running(copy)
    chat = http_per_chat.PerChatSession(copy, lambda sid: None)
    virtual.events.put_nowait(_ask("s-1"))
    await _relayed(virtual, chat)
    _taken(chat)  # the client read it, then went away without an answer
    # A second past the idle time: adding it to a monotonic reading and taking the
    # reading off again can round below it.
    idle = kas_mcp_lazy.SESSION_IDLE_SECS + 1
    assert not copy.idle_stop_due(copy.last_activity + idle)
    chat.close()
    await asyncio.gather(*chat._refusals)
    assert copy.idle_stop_due(copy.last_activity + idle)


@pytest.mark.parametrize(
    ("message", "lost"),
    [
        ("backend gone: stdout EOF", True),
        ("the MCP server was replaced and its tool set changed (tools differ); retry", True),
        ("backend restarted mid-call, retry: exit rc=1", False),
        ("forward failed: boom", False),
    ],
)
def test_the_daemons_answers_that_end_a_server(message: str, lost: bool) -> None:
    reply = {
        "jsonrpc": "2.0",
        "id": "kirocrew-per-chat-1",
        "error": {"code": -32000, "message": message},
    }
    assert http_per_chat.server_lost(reply) is lost
    assert not http_per_chat.server_lost(dict(reply, error={"code": -32603, "message": message}))


def test_the_ended_server_prefixes_are_the_daemons_own_texts() -> None:
    assert 'f"backend gone: {reason}"' in inspect.getsource(backend_liveness)
    assert '"the MCP server was replaced and its tool set changed (' in inspect.getsource(
        replacement
    )
    gone, replaced = http_per_chat._SERVER_LOST_PREFIXES
    assert (gone, replaced) == (
        "backend gone: ",
        "the MCP server was replaced and its tool set changed (",
    )


async def _pump(per_chat: Any, frames: list[dict[str, Any]]) -> tuple[Any, Any]:
    session = http_front._VirtualSession(SimpleNamespace(sessions={}, opening=set()), "srv", per_chat)  # type: ignore[arg-type]
    waiter: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
    session.waiters[http_front._id_key("kirocrew-per-chat-1")] = waiter
    reader = asyncio.StreamReader()
    reader.feed_data(b"".join(json.dumps(f).encode() + b"\n" for f in frames))
    reader.feed_eof()
    await session._pump(reader)
    return session, waiter


@pytest.mark.asyncio
async def test_a_per_chat_connection_hands_the_relay_the_daemons_ended_answer_too() -> None:
    gone = {"jsonrpc": "2.0", "id": "kirocrew-per-chat-1", "error": _GONE}
    session, waiter = await _pump({"argv": []}, [_ask(1), gone])
    assert waiter.result() == gone
    assert [session.events.get_nowait() for _ in range(2)] == [_ask(1), gone]


@pytest.mark.asyncio
async def test_a_shared_connection_keeps_the_daemons_ended_answer_for_its_caller() -> None:
    gone = {"jsonrpc": "2.0", "id": "kirocrew-per-chat-1", "error": _GONE}
    session, waiter = await _pump(None, [gone])
    assert waiter.result() == gone and session.events.empty()


@pytest.mark.asyncio
async def test_a_per_chat_connection_keeps_any_other_answer_for_its_caller() -> None:
    reply = {"jsonrpc": "2.0", "id": "kirocrew-per-chat-1", "result": {}}
    session, waiter = await _pump({"argv": []}, [reply])
    assert waiter.result() == reply and session.events.empty()
