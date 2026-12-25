"""Every table a server's frames fill on the loopback MCP front is bounded.

A server behind the front is a person's own program and may send what it likes. The
front keeps its frames for a GET stream and its open questions until the client answers;
each of those, and what the engine's own frames fill, is bounded by count and by bytes,
and what is past a bound is answered or named, never held.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest

from kiro_crew.mcp_gateway import http_front, http_front_carry
from kiro_crew.mcp_gateway import http_front_events as events
from kiro_crew.mcp_gateway import http_per_chat, http_rule, per_chat_record
from kiro_crew.testing.wait import async_wait_until

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


def _ask(req_id: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": "elicitation/create", "params": {}}


def _note(text: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "method": "notifications/message", "params": {"t": text}}


class _Virtual:
    def __init__(self) -> None:
        self.closed = False
        self.sent: list[dict[str, Any]] = []
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def copy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[http_per_chat.PerChatCopy]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    made = http_per_chat.copy_for("k-kept", "browser", "rk", lambda: (_Virtual(), None))
    made.virtual = _Virtual()
    yield made
    for each in list(http_per_chat._COPIES.values()):
        each.close()


async def _relayed(copy: http_per_chat.PerChatCopy, asks: list[dict[str, Any]], session) -> None:
    """Relay *asks* to *session*, whose client reads its stream as they come."""
    relay = asyncio.ensure_future(copy._relay(copy.virtual))
    try:
        for n, ask in enumerate(asks, start=1):
            copy.virtual.events.put_nowait(ask)
            await async_wait_until(
                lambda n=n: session.read + len(copy.virtual.sent) + session.events.qsize() == n
            )
            while not session.events.empty():
                session.given.append(session.events.get_nowait())
                session.read += 1
    finally:
        relay.cancel()


def _reading_session(copy: http_per_chat.PerChatCopy) -> Any:
    session: Any = http_per_chat.PerChatSession(copy, lambda sid: None)
    session.read, session.given = 0, []
    return session


@pytest.mark.asyncio
async def test_a_question_past_the_bound_is_refused_and_the_open_ones_are_still_answered(
    copy, monkeypatch
):
    monkeypatch.setattr(events, "MAX_OPEN_ASKS", 3)
    session = _reading_session(copy)
    await _relayed(copy, [_ask(n) for n in range(5)], session)

    assert len(copy._owner_of) == 3
    assert [(m["id"], m["error"]["code"]) for m in copy.virtual.sent] == [(3, -32603), (4, -32603)]
    # The first, long since read off the stream, still finds its way back.
    await session.send({"jsonrpc": "2.0", "id": session.given[0]["id"], "result": {"ok": 1}})
    assert copy.virtual.sent[-1] == {"jsonrpc": "2.0", "id": 0, "result": {"ok": 1}}
    assert len(copy._owner_of) == 2


@pytest.mark.asyncio
async def test_a_question_under_an_id_too_long_to_keep_is_refused(copy):
    session = _reading_session(copy)
    long_id = "x" * (events.MAX_ASK_ID_CHARS + 1)
    await _relayed(copy, [_ask(long_id), _ask("ok")], session)
    assert [m["id"] for m in copy.virtual.sent] == [long_id]
    assert [a.server_id for a in copy._owner_of.values()] == ["ok"]


def test_the_event_queue_holds_no_more_than_its_bytes(monkeypatch):
    monkeypatch.setattr(events, "MAX_QUEUED_BYTES", 1000)
    queue = events.EventQueue()
    gone: list[Any] = []
    for n in range(20):
        frame = _note(f"{n:03d}" + "y" * 200)
        gone += queue.admit(frame)
    assert 0 < queue.held_bytes <= 1000 and queue.qsize() < 5
    assert [f["params"]["t"][:3] for f in gone] == [f"{n:03d}" for n in range(len(gone))]
    # One frame past the bound is refused while others wait, and delivered on its own.
    big = _note("z" * 5000)
    assert queue.admit(big) == [big] and queue.qsize() > 1
    while not queue.empty():
        queue.get_nowait()
    assert queue.admit(big) == []
    assert queue.qsize() == 1 and queue.get_nowait() is big and queue.held_bytes == 0


def test_a_question_dropped_for_its_bytes_is_handed_back_for_refusal(copy, monkeypatch):
    monkeypatch.setattr(events, "MAX_QUEUED_BYTES", 400)
    session = http_per_chat.PerChatSession(copy, lambda sid: None)
    assert session.push(copy._ask(session, _ask("srv-1"))) == []
    assert session.push(_note("a")) == []
    dropped = session.push(_note("b" * 250))
    assert [d["method"] for d in dropped] == ["elicitation/create"]


@pytest.mark.asyncio
async def test_a_question_that_stalled_writes_leave_no_room_for_is_answered(copy, monkeypatch):
    """A stream that cannot write holds the whole byte bound: the server that asks next is
    told so, shared or per chat, and its question is not left open."""
    note = _note("a" * 350)
    monkeypatch.setattr(events, "MAX_QUEUED_BYTES", events.frame_bytes(note))
    session = _reading_session(copy)
    assert session.push(dict(note)) == []
    await session.events.take()
    copy.virtual.events.put_nowait(_ask("srv-1"))
    relay = asyncio.ensure_future(copy._relay(copy.virtual))
    try:
        await async_wait_until(lambda: copy.virtual.sent)
    finally:
        relay.cancel()
    assert [(m["id"], m["error"]["code"]) for m in copy.virtual.sent] == [("srv-1", -32603)]
    assert not copy._owner_of and session.events.empty()

    written: list[Any] = []
    monkeypatch.setattr(http_front, "_write_line", lambda _writer, frame: written.append(frame))
    grant: Any = SimpleNamespace(sessions={}, opening=set())
    shared = http_front._VirtualSession(grant, "srv")
    shared.writer = SimpleNamespace(is_closing=lambda: False)  # type: ignore[assignment]
    shared._queue([dict(note)])
    await shared.events.take()
    assert shared._queue(shared._as_asked(_ask("srv-2")))
    assert [(m["id"], m["error"]["code"]) for m in written] == [("srv-2", -32603)]
    assert not len(shared.asked) and shared.events.empty()


def test_a_shared_servers_open_questions_are_bounded(monkeypatch):
    monkeypatch.setattr(events, "MAX_OPEN_ASKS", 4)
    asks = events.OpenAsks()
    given = {n: asks.opened(n)[0] for n in range(4)}
    asks.closed(given.pop(3))
    asks.closed("never asked")
    assert len(asks) == 3
    given[4] = asks.opened(4)[0]
    past = {req_id: asks.opened(req_id)[0] for req_id in (5, "k" * (events.MAX_ASK_ID_CHARS + 1))}
    # Those past the bound are not named, and one of them is still open once the rest are not.
    assert list(asks._open.values()) == [0, 1, 2, 4]
    assert [asks.server_id(c) for c in (*given.values(), *past.values())] == [
        (0,), (1,), (2,), (4,), *((r,) for r in past)
    ]  # fmt: skip
    for client_id in given.values():
        asks.closed(client_id)
    assert len(asks) == 1
    assert asks.lost() == [] and len(asks) == 0
    assert [asks.server_id(c) for c in past.values()] == [None, None], "its server is gone"


def test_the_lists_a_copy_asks_again_are_bounded(copy, monkeypatch):
    monkeypatch.setattr(http_per_chat, "_MAX_GIVEN_LISTS", 3)
    for n in range(8):
        copy._note_given("tools/list", f'{{"cursor": {n}}}', "digest")
    copy._note_given("tools/list", "c" * (per_chat_record.MAX_LIST_KEY_BYTES + 1), "digest")
    assert [key[1] for key in copy.given_lists] == [f'{{"cursor": {n}}}' for n in (5, 6, 7)]
    assert copy.unkept_lists == {"tools/list"}


def test_an_engines_rule_frames_are_bounded(monkeypatch):
    monkeypatch.setattr(http_rule, "_MAX_SESSIONS", 3)
    runtime = SimpleNamespace()
    for n in range(6):
        frame = {"sessionId": f"s{n}", "policyState": {"nested": "x" * 10_000}}
        http_rule.note_frame(runtime, http_rule.GOVERNANCE, frame)
    http_rule.note_frame(runtime, http_rule.GOVERNANCE, {"sessionId": "s" * 300})
    frames = runtime._http_rule_frames
    assert list(frames) == ["s3", "s4", "s5"]
    assert frames["s5"] == {http_rule.GOVERNANCE: {"policyState": "unreadable"}}
    # Held or not, a state no verdict names keeps the session waiting, as before.
    assert http_rule.verdict(frames["s5"][http_rule.GOVERNANCE], None) == http_rule.PENDING


def test_an_oversized_handshake_is_not_kept_on_its_grant():
    small = {"capabilities": {}}
    assert http_front_carry.kept_init(small) is small
    big = {"capabilities": {"x": "y" * per_chat_record.MAX_HANDSHAKE_KEY_BYTES}}
    assert http_front_carry.kept_init(big) is None
