"""Two calls with one JSON-RPC id on one virtual session (a client retry while the first
is held): the second is refused at once, the first keeps its own answer, which arrives
through the session's real reader (``_pump``), and ``close()`` fails every waiter."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from kiro_crew.mcp_gateway import http_front
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import await_until


def _session() -> tuple[http_front._VirtualSession, asyncio.StreamReader, list]:
    grant = SimpleNamespace(
        caller=None,
        pid=UNALLOCATABLE_PID,
        stub_session_token="t",
        pid_start_id=None,
        sessions={},
        opening=set(),
    )
    session = http_front._VirtualSession(grant, "srv")  # type: ignore[arg-type]
    written: list = []

    async def _write(frame, asker=None):
        written.append(frame)

    session._write = _write  # type: ignore[method-assign]
    reader = asyncio.StreamReader()
    session.tasks.append(asyncio.ensure_future(session._pump(reader)))
    return session, reader, written


def _call(req_id) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": {}}


def _answer(reader: asyncio.StreamReader, req_id, tag: str) -> None:
    reader.feed_data(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": {"tag": tag}}).encode())
    reader.feed_data(b"\n")


@pytest.mark.asyncio
async def test_a_reused_live_id_is_refused_and_the_first_call_keeps_its_answer():
    session, reader, written = _session()
    first = asyncio.ensure_future(session.request(_call(7)))
    await asyncio.sleep(0)  # one loop pass: the first call's waiter is stored
    refused = await await_until(
        asyncio.ensure_future(session.request(_call(7))), what="the refusal"
    )
    assert refused["id"] == 7 and refused["error"]["code"] == -32600
    assert len(written) == 1  # the refused call never reached the server
    _answer(reader, 7, "first")
    assert (await await_until(first, what="the first answer"))["result"] == {"tag": "first"}
    assert session.waiters == {} and session.events.empty()
    again = asyncio.ensure_future(session.request(_call(7)))  # free again once answered
    await asyncio.sleep(0)
    _answer(reader, 7, "again")
    assert (await await_until(again, what="the second answer"))["result"] == {"tag": "again"}
    session.close()


@pytest.mark.asyncio
async def test_close_fails_every_waiter():
    session, _reader, _written = _session()
    calls = [asyncio.ensure_future(session.request(_call(i))) for i in (1, 2)]
    await asyncio.sleep(0)
    refused = await await_until(
        asyncio.ensure_future(session.request(_call(1))), what="the refusal"
    )
    assert "error" in refused
    session.close()
    for call in calls:
        with pytest.raises(ConnectionError):
            await await_until(call, what="a waiter close() fails")


@pytest.mark.asyncio
async def test_a_same_id_call_in_the_answer_step_keeps_its_own_waiter():
    """The window: ``_pump`` hands A its answer and frees the id; B (same id) runs before A
    resumes and registers its own waiter. A's ``finally`` must leave B's waiter alone."""
    session, reader, written = _session()
    first = asyncio.ensure_future(session.request(_call(7)))
    await asyncio.sleep(0)  # A's waiter is stored
    _answer(reader, 7, "A")  # the pump's next step answers A
    second = asyncio.ensure_future(session.request(_call(7)))  # B's first step runs after it
    assert (await await_until(first, what="A's answer"))["result"] == {"tag": "A"}
    assert len(written) == 2  # B was let in once A's waiter left
    assert http_front._id_key(7) in session.waiters  # B still waits for its own answer
    _answer(reader, 7, "B")
    assert (await await_until(second, what="B's answer"))["result"] == {"tag": "B"}
    assert session.waiters == {} and session.events.empty()
    session.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", ["hung-up", "cancelled"])
@pytest.mark.parametrize("late_first", [True, False])
async def test_a_retry_under_the_same_id_never_gets_the_first_calls_answer(ended, late_first):
    """The server still works on a call its client left; the retry goes under its own name."""
    session, reader, written = _session()
    first = asyncio.ensure_future(session.request(_call(7)))
    await asyncio.sleep(0)
    if ended == "hung-up":
        first.cancel()
        await asyncio.wait({first})
    else:
        cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled"}
        await session.send({**cancel, "params": {"requestId": 7}})
    retry = asyncio.ensure_future(session.request(_call(7)))  # before the first one's cleanup
    await asyncio.sleep(0)
    name = written[-1]["id"]
    assert name != 7
    refused = await session.request(_call(7))
    assert refused["error"]["code"] == -32600, "one call under an id at a time"
    order = [(7, "first"), (name, "retry")]
    for sent_id, tag in order if late_first else reversed(order):
        _answer(reader, sent_id, tag)
    answer = await await_until(retry, what="the retry's answer")
    assert (answer["id"], answer["result"]) == (7, {"tag": "retry"})
    if ended == "cancelled":
        assert (await await_until(first, what="the cancelled call"))["error"]["message"]
    session.close()


@pytest.mark.asyncio
async def test_a_cancel_of_the_retry_names_it_as_the_server_knows_it():
    session, _reader, written = _session()
    first = asyncio.ensure_future(session.request(_call(7)))
    await asyncio.sleep(0)
    first.cancel()
    await asyncio.wait({first})
    retry = asyncio.ensure_future(session.request(_call(7)))
    await asyncio.sleep(0)
    name = written[-1]["id"]
    cancel = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}}
    await session.send(cancel)
    assert written[-1]["params"]["requestId"] == name
    assert (await await_until(retry, what="the retry's end"))["error"]["message"]
    session.close()


@pytest.mark.asyncio
async def test_a_session_keeps_a_long_id_at_a_fixed_size_and_still_matches_its_late_answer():
    """The client picks the id, and what is owed under it outlives the call."""
    session, reader, written = _session()
    long_id = "x" * 50_000
    first = asyncio.ensure_future(session.request(_call(long_id)))
    await asyncio.sleep(0)
    await session.send(_cancel(long_id))
    assert "error" in await await_until(first, what="the cancelled call")
    assert len(session.names._owed) == 1
    assert max(map(len, session.names._owed)) < 200
    again = asyncio.ensure_future(session.request(_call(long_id)))
    await asyncio.sleep(0)
    assert written[-1]["id"] != long_id  # under a name of its own while one is owed
    _answer(reader, long_id, "late")
    _answer(reader, written[-1]["id"], "again")
    assert (await await_until(again, what="the retry"))["result"] == {"tag": "again"}
    assert not session.names._owed
    session.close()


@pytest.mark.asyncio
async def test_a_cancel_of_no_call_in_flight_is_not_kept():
    """Such cancels would push out what is owed to calls that were really sent."""
    session, _reader, written = _session()
    for n in range(3):
        await session.send(_cancel(f"never-sent-{n}"))
    assert not session.names._owed and len(written) == 3
    session.close()


def _cancel(req_id) -> dict:
    params = {"requestId": req_id}
    return {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": params}
