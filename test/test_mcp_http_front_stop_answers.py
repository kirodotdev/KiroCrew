"""A stopping front still takes the answer a call in flight waits for.

A tool that asked its person something (an elicitation) ends only when the answer comes
in, on a request of its own. gatewayd's stop drains the calls in flight, so while a
question is open the front goes on listening and takes that answer, or the call's
cancel, and nothing else; with none open it does not listen, and a client's next
request waits on the gateway's held listener for the next daemon.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any

import aiohttp
import pytest
import pytest_asyncio
from mcp_http_front_helpers import (
    grant_frame,
    needs_listener_handoff,
    registers_name_only,
    release,
    start_front,
)

from kiro_crew.mcp_gateway import http_front, http_front_events, http_front_stop, http_listener
from kiro_crew.testing.wait import async_wait_until, finished

TOKEN = "d" * 64

pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.xdist_group("mcp_gateway"),
    pytest.mark.usefixtures("runtime_fabric_on"),
    needs_listener_handoff,
]


class _Server:
    """A daemon end whose ``ask`` tool answers only once its question is answered."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []
        self.ask_now = asyncio.Event()
        self.ask_now.set()

    async def serve(self, reader: Any, writer: Any, identity: Any) -> None:
        def write(frame: dict[str, Any]) -> None:
            writer.write(json.dumps(frame).encode() + b"\n")

        await reader.readline()
        write({"type": "registered"})
        await reader.readline()
        write({"type": "ready"})
        call = None
        while line := await reader.readline():
            msg = json.loads(line)
            self.seen.append(msg)
            if msg.get("method") == "tools/call":
                call = msg["id"]
                await self.ask_now.wait()
                write({"jsonrpc": "2.0", "id": "q-1", "method": "elicitation/create"})
            elif msg.get("id") == "q-1":
                write({"jsonrpc": "2.0", "id": call, "result": msg["result"]})
            elif "method" in msg and "id" in msg:
                write({"jsonrpc": "2.0", "id": msg["id"], "result": {}})


class _Client:
    """The engine: one MCP session, its stream, and a call waiting for its question."""

    def __init__(self, http: aiohttp.ClientSession, port: int, server: _Server) -> None:
        self.http, self.server = http, server
        self.url = f"http://127.0.0.1:{port}/mcp/kirocrew-core"
        self.headers = {"Authorization": f"Bearer {TOKEN}"}
        self.stream: Any = None
        self.call: Any = None

    async def post(self, msg: dict[str, Any]) -> tuple[int, Any]:
        async with self.http.post(
            self.url, json={"jsonrpc": "2.0", **msg}, headers=self.headers
        ) as resp:
            body = await resp.read()
            if "Mcp-Session-Id" in resp.headers:
                self.headers["Mcp-Session-Id"] = resp.headers["Mcp-Session-Id"]
            return resp.status, json.loads(body) if body else None

    async def begin(self) -> None:
        assert (await self.post({"id": 1, "method": "initialize", "params": {}}))[0] == 200
        self.stream = await self.http.get(self.url, headers=self.headers)
        self.call = asyncio.ensure_future(
            self.post({"id": 2, "method": "tools/call", "params": {"name": "ask"}})
        )
        await async_wait_until(
            lambda: any(m.get("method") == "tools/call" for m in self.server.seen)
        )

    async def question(self) -> dict[str, Any]:
        while True:
            line = await finished(self.stream.content.readline(), "the question")
            if line.startswith(b"data: "):
                return json.loads(line[6:])


@pytest_asyncio.fixture
async def engine(monkeypatch):
    registers_name_only(monkeypatch)
    server = _Server()
    port = await start_front(server.serve)
    frame = grant_frame(
        TOKEN, "stub-d", caller={"session_key": "dashboard:chat-d", "session_type": "dashboard"}
    )
    assert http_front.apply_grant(frame, os.getpid(), os.getpid())["type"] == "http-granted"
    async with aiohttp.ClientSession() as http:
        client = _Client(http, port, server)
        try:
            yield client
        finally:
            await finished(http_front.stop(), "the stop")
            if client.call is not None and not client.call.done():
                client.call.cancel()
            if client.stream is not None:
                client.stream.close()
            release()


def _listening() -> bool:
    return bool(http_front._STATE["runner"].sites)


async def test_an_answer_sent_during_the_drain_reaches_the_call_that_waits_for_it(engine):
    await engine.begin()
    asked = await engine.question()
    await finished(http_front.begin_stop(), "begin_stop")

    status, _ = await finished(
        engine.post({"id": asked["id"], "result": {"action": "accept"}}), "the answer's POST"
    )
    assert status == 202
    status, reply = await finished(engine.call, "the call's own answer")
    assert status == 200 and reply["result"] == {"action": "accept"}
    assert http_front.calls_in_flight() == 0
    await async_wait_until(lambda: not _listening())


async def test_a_question_asked_after_the_stop_began_can_be_answered(engine):
    engine.server.ask_now.clear()
    await engine.begin()
    await finished(http_front.begin_stop(), "begin_stop")
    assert not _listening()  # nothing to answer: a new request waits for the next daemon
    engine.server.ask_now.set()
    asked = await engine.question()
    await async_wait_until(_listening)
    await finished(engine.post({"id": asked["id"], "result": {"n": 1}}), "the answer's POST")
    _, reply = await finished(engine.call, "the call's own answer")
    assert reply["result"] == {"n": 1}


async def test_a_cancel_of_the_waiting_call_is_taken_during_the_drain(engine):
    await engine.begin()
    await engine.question()
    await finished(http_front.begin_stop(), "begin_stop")
    cancel = {"method": "notifications/cancelled", "params": {"requestId": 2}}
    assert (await finished(engine.post(cancel), "the cancel's POST"))[0] == 202
    _, reply = await finished(engine.call, "the call's own answer")
    assert reply["error"]["message"] == "request cancelled"


async def test_a_question_whose_stream_was_cut_is_read_on_a_new_one_during_the_drain(engine):
    await engine.begin()
    asked = await engine.question()
    (grant,) = http_front._GRANTS.values()
    (session,) = grant.sessions.values()
    session.events.put_nowait(asked)  # as given back by a stream cut before it was written
    session.stream = None  # that stream takes nothing more
    session.getter.cancel()
    await finished(http_front.begin_stop(), "begin_stop")
    engine.stream.close()
    engine.stream = await finished(engine.http.get(engine.url, headers=engine.headers), "a stream")
    assert await engine.question() == asked
    await finished(engine.post({"id": asked["id"], "result": {"n": 2}}), "the answer's POST")
    _, reply = await finished(engine.call, "the call's own answer")
    assert reply["result"] == {"n": 2}


async def test_a_session_asked_nothing_opens_no_stream_during_the_drain(engine):
    await engine.begin()
    await engine.question()
    calling = dict(engine.headers)
    del engine.headers["Mcp-Session-Id"]
    assert (await engine.post({"id": 9, "method": "initialize", "params": {}}))[0] == 200
    assert engine.headers["Mcp-Session-Id"] != calling["Mcp-Session-Id"]
    await finished(http_front.begin_stop(), "begin_stop")
    cut = {**calling, "Last-Event-ID": "call:2"}
    for headers in (engine.headers, cut):
        with pytest.raises(aiohttp.ClientConnectionError):
            await finished(engine.http.get(engine.url, headers=headers), "a stream")


async def test_no_new_work_is_taken_while_the_front_listens_for_an_answer(engine):
    await engine.begin()
    await engine.question()
    await finished(http_front.begin_stop(), "begin_stop")
    before = len(engine.server.seen)
    for msg in (
        {"id": 3, "method": "tools/call", "params": {"name": "ask"}},
        {"id": 4, "method": "initialize", "params": {}},
        {"method": "notifications/initialized"},
    ):
        with pytest.raises(aiohttp.ClientConnectionError):
            await finished(engine.post(msg), "a refused request")
    engine.headers["Mcp-Session-Id"] = "unknown"
    with pytest.raises(aiohttp.ClientConnectionError):
        await finished(engine.post({"id": "q-1", "result": {}}), "an answer on no session")
    with pytest.raises(aiohttp.ClientConnectionError):
        await finished(engine.http.get(engine.url, headers=engine.headers), "a new stream")
    assert len(engine.server.seen) == before


async def test_the_front_listens_at_the_depth_the_gateway_reserved(engine, monkeypatch):
    # Starting a site calls listen() again, on the socket the gateway holds too.
    depths: list[int] = []
    real = asyncio.get_running_loop().create_server

    async def create_server(*args: Any, backlog: int, **kwargs: Any) -> Any:
        depths.append(backlog)
        return await real(*args, backlog=backlog, **kwargs)

    monkeypatch.setattr(asyncio.get_running_loop(), "create_server", create_server)
    await engine.begin()
    await engine.question()
    await finished(http_front.begin_stop(), "begin_stop")
    for site in list(http_front._STATE["runner"].sites):
        await site.stop()
    http_front_stop.follow_questions()
    await async_wait_until(_listening)
    assert depths == [http_listener.BACKLOG]


async def test_with_more_questions_than_are_kept_a_stopping_front_still_takes_each_answer(
    engine, monkeypatch
):
    """None is dropped for the bound, and the front listens until the session closes."""
    monkeypatch.setattr(http_front_events, "MAX_OPEN_ASKS", 1)
    await engine.begin()
    (grant,) = http_front._GRANTS.values()
    (session,) = grant.sessions.values()
    asked = await engine.question()  # kept by name
    past, _void = session.asked.opened("past the bound")
    await finished(http_front.begin_stop(), "begin_stop")
    await finished(engine.post({"id": asked["id"], "result": {}}), "the kept one's answer")
    # The kept question is answered; the other may still be, so its way in stays open.
    assert not session.asked._open and session.asked.untracked
    await finished(http_front._STATE["follow"], "the listener's check")
    assert _listening()
    assert (await finished(engine.post({"id": past, "result": {}}), "its answer"))[0] == 202
    session.close()
    assert not session.asked.untracked and len(session.asked) == 0
    await async_wait_until(lambda: not _listening())
