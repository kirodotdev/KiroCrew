"""What the front takes on, a call, a question, an event, a subscription, it also ends.

Each case is one ending of something the front holds between the client and the server: a
stop that arrives while its call waits to be sent, a stream that drops with an event in
hand, a server that dies with a question open, a copy that starts again.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import aiohttp
import pytest
import test_mcp_http_front_rejoin as rj
from mcp_http_front_helpers import start_front
from test_http_per_chat_calls import _call, _copy, _session, servers  # noqa: F401
from test_mcp_gateway_backend_coverage import _make_backend
from test_mcp_http_front_rejoin import OTHER, TOKEN, _front, _headers, _mine, daemon  # noqa: F401

from kiro_crew.mcp_gateway import (
    backend_routing,
    connection_fabric,
    folder_scope,
    http_front,
    http_front_events,
    http_per_chat,
    http_rule,
    per_chat_copy,
    per_chat_record,
)
from kiro_crew.testing.wait import async_wait_until, await_until, finished

pytestmark = [pytest.mark.usefixtures("runtime_fabric_on"), pytest.mark.asyncio]

_STOP = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 7}}


async def _send(port: int, headers: dict[str, str], body: dict[str, Any]) -> int:
    async with aiohttp.ClientSession() as http:
        url = f"http://127.0.0.1:{port}/mcp/fetch"
        async with http.post(url, json=body, headers=headers) as resp:
            return resp.status


def _grant_of(token: str) -> Any:
    return http_front._GRANTS[http_front.token_digest(token)]


# -- a stop that comes while its call still waits -------------------------------
@pytest.mark.parametrize("how", ["cancel", "hard stop"])
async def test_a_stop_during_a_rebuild_withdraws_the_call(daemon, how):  # noqa: F811
    port = await _front(daemon, rj._frame())
    daemon.init_hold = asyncio.Event()
    grant = _grant_of(TOKEN)
    try:
        call = asyncio.ensure_future(rj._post(port, _headers()))
        await async_wait_until(lambda: grant.arriving)
        await finished(daemon.until(lambda: _mine(daemon) and _mine(daemon)[0]["msgs"]), "opened")
        if how == "cancel":
            assert await finished(_send(port, _headers(), _STOP), "the cancel") == 202
        else:
            assert http_front.withdraw_arriving(grant.stub_session_token) == 1
        daemon.init_hold.set()
        status, body = (await finished(call, "the call"))[:2]
        assert status == 200 and body["error"]["message"] == "request cancelled"
        sent = [m.get("method") for m in _mine(daemon)[0]["msgs"]]
        assert "tools/call" not in sent and "notifications/cancelled" not in sent
        assert grant.arriving == {}
    finally:
        await http_front.stop()


async def test_a_stop_while_the_rule_is_pending_withdraws_the_call(daemon):  # noqa: F811
    port = await _front(daemon, seen=True)
    grant = _grant_of(rj.SEEN)
    headers = _headers(rj.SEEN, next(iter(grant.sessions)))
    http_rule._put(grant, http_rule.PENDING)
    try:
        call = asyncio.ensure_future(rj._post(port, headers))
        await async_wait_until(lambda: grant.arriving)
        assert await finished(_send(port, headers, _STOP), "the cancel") == 202
        http_rule._put(grant, http_rule.NOT_IN_FORCE)
        assert (await finished(call, "the call"))[1]["error"]["message"] == "request cancelled"
        assert "tools/call" not in [m.get("method") for m in _mine(daemon, rj.SEEN)[0]["msgs"]]
    finally:
        await http_front.stop()


@pytest.mark.parametrize("names", [("fetch", "git"), ("fetch", "fetch")])
async def test_a_chats_servers_opened_at_once_under_one_id_all_answer(daemon, names):  # noqa: F811
    """KAS opens every server of a chat together and numbers each handshake 0."""
    port = await _front(daemon, rj._frame(regrant=False, servers=("fetch", "git")), seen=False)
    daemon.gate = asyncio.Event()
    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": rj.ENGINE}
    headers = {"Authorization": f"Bearer {TOKEN}"}

    async def opened(name: str) -> tuple[Any, Any]:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/mcp/{name}"
            async with http.post(url, json=init, headers=headers) as resp:
                return await resp.json(), resp.headers.get("Mcp-Session-Id")

    try:
        opens = [asyncio.ensure_future(opened(name)) for name in names]
        await finished(daemon.until(lambda: len(_mine(daemon)) == 2), "both handshakes held")
        # A stop pressed while the chat's servers start leaves it its servers.
        assert http_front.withdraw_arriving(_grant_of(TOKEN).stub_session_token) == 0
        daemon.gate.set()
        answers = [await finished(o, "a handshake") for o in opens]
        assert all("result" in body for body, _sid in answers), answers
        assert len({sid for _body, sid in answers} - {None}) == 2
    finally:
        await http_front.stop()


async def test_a_daemon_stop_gives_no_verdict_to_a_request_waiting_for_one(  # noqa: F811
    daemon, monkeypatch  # noqa: F811
):
    port = await _front(daemon, seen=True)
    grant = _grant_of(rj.SEEN)
    http_rule._put(grant, http_rule.PENDING)
    real, asked = http_rule.held_back, asyncio.Event()

    async def held_back(*args: Any) -> Any:
        asked.set()
        return await real(*args)

    monkeypatch.setattr(http_rule, "held_back", held_back)
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": rj.ENGINE}
    headers = {"Authorization": f"Bearer {rj.SEEN}"}
    waiting = asyncio.ensure_future(_send(port, headers, init))
    await finished(asked.wait(), "the initialize asking for its verdict")
    await http_front.begin_stop()
    await http_front.stop()
    with pytest.raises(aiohttp.ClientError):  # hung up on: the next daemon answers it
        await finished(waiting, "the waiting initialize")


# -- a handshake that never comes ----------------------------------------------
@pytest.mark.parametrize("refused", [True, False], ids=["refused", "unanswered"])
async def test_a_server_that_never_comes_up_costs_the_working_ones_no_session(  # noqa: F811
    daemon,  # noqa: F811
    monkeypatch,
    refused,
):
    monkeypatch.setattr(http_front, "_MAX_SESSIONS_PER_GRANT", 2)
    port = await _front(daemon, rj._frame(regrant=False, servers=("fetch", "git")), seen=False)
    grant = _grant_of(TOKEN)
    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": rj.ENGINE}
    headers = {"Authorization": f"Bearer {TOKEN}"}

    async def opened(name: str) -> tuple[Any, Any]:
        async with aiohttp.ClientSession() as http:
            url = f"http://127.0.0.1:{port}/mcp/{name}"
            async with http.post(url, json=init, headers=headers) as resp:
                return await resp.json(), resp.headers.get("Mcp-Session-Id")

    try:
        working = (await finished(opened("fetch"), "the working server"))[1]
        if refused:
            daemon.init_reply = {"error": {"code": -32603, "message": "not up"}}
        else:
            daemon.init_hold = asyncio.Event()
        for n in range(2 * http_front._session_cap(grant)):
            down = asyncio.ensure_future(opened("git"))
            if refused:
                body, sid = await finished(down, "the refusal")
                assert "error" in body and sid is None
            else:
                await finished(daemon.until(lambda: _asked(daemon) == n + 2), "asked")
                down.cancel()  # its client gives up and asks again
                await asyncio.wait([down])
            assert list(grant.sessions) == [working]
        assert (await rj._post(port, _headers(sid=working)))[0] == 200
        assert len(grant.opening) == (0 if refused else 1), "those hung up on are gone"
    finally:
        await http_front.stop()


async def test_a_server_opened_over_and_over_closes_its_own_sessions(
    daemon, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(http_front, "_MAX_SESSIONS_PER_GRANT", 2)
    port = await _front(daemon, rj._frame(regrant=False, servers=("fetch", "git")), seen=False)
    grant = _grant_of(TOKEN)
    try:
        first = await _opened(port, "fetch")
        others = [await _opened(port, "git") for _ in range(6)]
        assert list(grant.sessions) == [first, *others[-3:]]
    finally:
        await http_front.stop()


def _asked(served: Any) -> int:
    return sum(m.get("method") == "initialize" for c in _mine(served) for m in c["msgs"])


async def _opened(port: int, name: str) -> str:
    init = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": rj.ENGINE}
    async with aiohttp.ClientSession() as http:
        url = f"http://127.0.0.1:{port}/mcp/{name}"
        auth = {"Authorization": f"Bearer {TOKEN}"}
        async with http.post(url, json=init, headers=auth) as resp:
            assert resp.status == 200
            return resp.headers["Mcp-Session-Id"]


# -- an event nobody was given --------------------------------------------------
async def test_an_event_a_dropped_stream_took_goes_to_the_next_stream_first(daemon):  # noqa: F811
    port = await _front(daemon, seen=True)
    grant = _grant_of(rj.SEEN)
    session_id, session = next(iter(grant.sessions.items()))
    headers, url = _headers(rj.SEEN, session_id), f"http://127.0.0.1:{port}/mcp/fetch"
    first = {"jsonrpc": "2.0", "method": "notifications/tools/list_changed"}
    second = {"jsonrpc": "2.0", "method": "notifications/prompts/list_changed"}
    try:
        async with aiohttp.ClientSession() as http:
            dropped = await http.get(url, headers=headers)
            await async_wait_until(lambda: session.getter is not None)
            (handler,) = [
                h for h in http_front._STATE["runner"].server.connections if h._current_request
            ]
            dropped.close()
            await async_wait_until(lambda: handler.transport is None)
            session.events.put_nowait(first)
            await async_wait_until(lambda: session.getter is None)  # the dead stream took it
            session.events.put_nowait(second)
            async with http.get(url, headers=headers) as stream:
                got = b""
                while got.count(b"list_changed") < 2:
                    event = await finished(stream.content.readuntil(b"\n\n"), "an event")
                    assert event, f"the stream ended after {got!r}"
                    got += event
            assert got.index(b"tools/list_changed") < got.index(b"prompts/list_changed")
    finally:
        await http_front.stop()


def _shared() -> tuple[Any, list[dict[str, Any]]]:
    grant = http_front._Grant(None, 1, None, "", {})
    session = http_front._VirtualSession(grant, "srv")
    sent: list[dict[str, Any]] = []

    async def write(frame: dict[str, Any]) -> None:
        sent.append(frame)

    session._write = write  # type: ignore[method-assign]
    return session, sent


def _question(req_id: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "method": "elicitation/create", "params": {}}


async def test_a_frame_that_stalled_writes_leave_no_room_for_is_refused(monkeypatch):
    """Each stalled stream holds the frame it took. With the queue empty behind them, the
    next frame passes the bound: it is refused, and a request is answered to its server."""
    frame = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"t": "x" * 80}}
    size = http_front_events.frame_bytes(frame)
    monkeypatch.setattr(http_front_events, "MAX_QUEUED_BYTES", 2 * size)
    queue = http_front_events.EventQueue()
    assert queue.admit(dict(frame)) == [] == queue.admit(dict(frame))
    stalled = [await queue.take() for _ in range(2)]
    late = _question(7)
    assert queue.admit(late) == [late]
    assert queue.qsize() == 0 and queue.taken_bytes == 2 * size
    queue.written(stalled[0])
    assert queue.admit(late) == [] and queue.qsize() == 1


async def test_a_frame_too_large_for_the_bound_evicts_nothing(monkeypatch):
    """No eviction makes room for it, so the questions that wait keep their places."""
    small = _question(1)
    big = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"t": "x" * 4000}}
    monkeypatch.setattr(http_front_events, "MAX_QUEUED_BYTES", 1000)
    queue = http_front_events.EventQueue()
    assert queue.admit(small) == []
    assert queue.admit(big) == [big] and queue.qsize() == 1
    assert await queue.take() is small
    assert queue.admit(big) == [big]  # a stream still holds the question
    queue.written(small)
    assert queue.admit(big) == [] and queue.qsize() == 1  # alone, it is taken


# -- a shared server's question -------------------------------------------------
@pytest.mark.parametrize("by", ["count", "bytes"])
async def test_frames_given_back_pass_no_bound(monkeypatch, by):
    frame = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"t": "x" * 80}}
    size = http_front_events.frame_bytes(frame)
    monkeypatch.setattr(http_front_events, "MAX_QUEUED_EVENTS", 8 if by == "count" else 100)
    if by == "bytes":
        monkeypatch.setattr(http_front_events, "MAX_QUEUED_BYTES", 8 * size)
    queue = http_front_events.EventQueue()

    def arrives() -> None:
        queue.admit(dict(frame))

    for _ in range(8):
        arrives()
    stalled = [await queue.take() for _ in range(3)]  # three streams nobody reads
    for _ in range(8):
        arrives()
    assert queue.qsize() == 5
    for item in stalled:
        queue.put_back(item)
    assert queue.qsize() == 8 and queue.held_bytes == 8 * size
    assert (queue.taken, queue.taken_bytes) == (0, 0)
    queue.written(await queue.take())
    arrives()
    assert queue.qsize() == 8


async def test_an_answer_to_a_dead_servers_question_never_reaches_the_next_server():
    session, sent = _shared()
    session._queue(session._as_asked(_question(0)))
    old = session.events.get_nowait()
    gone = {"code": -32000, "message": f"{http_per_chat._GONE_PREFIX} (exit 3)"}
    lost = {"jsonrpc": "2.0", "id": 5, "error": gone}
    session.waiters["5"] = asyncio.get_running_loop().create_future()
    reader = asyncio.StreamReader()
    reader.feed_data(http_front.json.dumps(lost).encode() + b"\n")
    pump = asyncio.ensure_future(session._pump(reader))
    await async_wait_until(lambda: session.events.qsize() == 1)
    void = session.events.get_nowait()
    assert (void["method"], void["params"]["requestId"]) == ("notifications/cancelled", old["id"])
    session._queue(session._as_asked(_question(0)))  # the next server numbers from 0 too
    new = session.events.get_nowait()
    assert new["id"] != old["id"]
    await session.send({"jsonrpc": "2.0", "id": old["id"], "result": {"action": "accept"}})
    assert sent == []
    await session.send({"jsonrpc": "2.0", "id": new["id"], "result": {"action": "decline"}})
    assert sent == [{"jsonrpc": "2.0", "id": 0, "result": {"action": "decline"}}]
    pump.cancel()


async def test_a_server_asking_again_under_an_open_id_takes_its_old_question_back():
    session, _sent = _shared()
    first = session._as_asked(_question("q"))[0]["id"]
    cancel, again = session._as_asked(_question("q"))
    assert cancel["params"]["requestId"] == first and again["id"] != first


async def test_a_servers_own_cancel_reaches_the_client_under_the_id_it_knows():
    session, _sent = _shared()
    given = session._as_asked(_question(3))[0]["id"]
    own = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 3}}
    assert [m["params"]["requestId"] for m in session._as_asked(own)] == [given]
    assert session._as_asked(own) == [], "it is told once"


@pytest.mark.parametrize("read", [True, False])
async def test_a_close_answers_a_question_whether_or_not_the_client_read_it(read):
    session, _sent = _shared()
    written: list[Any] = []

    class _Writer:
        def write(self, data: bytes) -> None:
            written.append(http_front.json.loads(data))

        def close(self) -> None:
            written.append("closed")

    session.writer = _Writer()
    session._queue(session._as_asked(_question(8)))
    if read:
        session.events.get_nowait()
    session.close()
    await asyncio.sleep(0)  # the close answers one loop turn later
    assert [m["id"] for m in written[:-1]] == [8] and written[-1] == "closed"


async def test_the_daemon_hands_a_servers_cancel_to_the_stub_it_asked(monkeypatch):
    delivered: list[tuple[str, Any]] = []
    dropped: list[str] = []

    class _Backend:
        pid = 1
        _pending_requests: dict[str, Any] = {}
        _notification_owner = staticmethod(lambda msg: None)
        _record_hazard = staticmethod(dropped.append)

        async def _deliver_to_stub(self, stub: str, msg: Any) -> None:
            delivered.append((stub, msg["params"]["requestId"]))

    backend: Any = _Backend()
    for n in range(connection_fabric._ASKS_KEPT + 1):
        connection_fabric.note_ask(backend, n, f"stub-{n}")

    async def routed(request_id: int) -> None:
        method = "notifications/cancelled"
        msg = {"method": method, "params": {"requestId": request_id}}
        await backend_routing._route_backend_message(backend, msg, msg_id=None, method=method)

    await routed(0)
    assert delivered == [] and len(dropped) == 1, "the oldest went first"
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    await routed(1)
    assert delivered == [] and len(dropped) == 2, "off, main drops it"
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    await routed(1)
    assert delivered == [("stub-1", 1)] and len(dropped) == 2


async def test_an_answered_question_leaves_no_route_and_a_long_id_is_kept_short():
    """1024 answered questions once pushed out the route of the one still open."""
    backend = _make_backend()
    open_id = "q" * 100_000
    connection_fabric.note_ask(backend, open_id, "stub-open")
    for n in range(connection_fabric._ASKS_KEPT + 1):
        connection_fabric.note_ask(backend, n, "stub-1")
        await backend.forward_from_stub("stub-1", {"jsonrpc": "2.0", "id": n, "result": {}})
    [key] = backend._asked_stubs
    assert len(key) <= 64
    cancel = {"method": "notifications/cancelled", "params": {"requestId": open_id}}
    assert connection_fabric.asked_stub(backend, cancel) == "stub-open"


# -- a copy that starts again ---------------------------------------------------
async def test_a_hang_up_during_the_recheck_still_tells_of_a_changed_list(servers):  # noqa: F811
    server, hold = servers[0], asyncio.Event()
    answer = server.request

    async def request(msg: dict[str, Any]) -> Any:
        if msg["method"] == "tools/list":
            await hold.wait()
        return await answer(msg)

    server.request = request
    copy = _copy(servers)
    chat = _session(copy)
    copy._note_given("tools/list", "{}", "digest of another list")
    call = _call(chat, 1, "navigate")
    await async_wait_until(lambda: copy._late is not None)
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    hold.set()
    await async_wait_until(lambda: chat.events.qsize() == 1)
    assert chat.events.get_nowait()["method"] == "notifications/tools/list_changed"


async def test_a_list_past_what_a_copy_keeps_is_announced_after_a_start(  # noqa: F811
    servers, monkeypatch  # noqa: F811
):
    copy = _copy(servers)
    session = _session(copy)
    monkeypatch.setattr(http_per_chat, "_MAX_GIVEN_LISTS", 0)
    copy._note_given("tools/list", "{}", "digest")
    assert "result" in await await_until(_call(session, 1, "navigate"), what="the call")
    await async_wait_until(lambda: session.events.qsize() == 1)
    assert session.events.get_nowait()["method"] == "notifications/tools/list_changed"
    assert copy.unkept_lists == set()


async def test_a_copy_started_again_holds_its_sessions_subscriptions(servers):  # noqa: F811
    first, second = servers
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    for session, uri in ((chat, "page://1"), (agent, "page://1"), (agent, "page://2")):
        ask = {"jsonrpc": "2.0", "id": 1, "method": "resources/subscribe", "params": {"uri": uri}}
        assert "result" in await session.request(ask)
    first.closed = True  # its connection ended for good
    answer = second.request

    async def request(msg: dict[str, Any]) -> Any:
        reply = await answer(msg)
        if (msg.get("params") or {}).get("uri") == "page://2":
            return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32602, "message": "no"}}
        return reply

    second.request = request
    await await_until(_call(chat, 2, "navigate"), what="the call that starts it again")
    await await_until(copy._late, what="the restore")
    asked = [m["params"]["uri"] for m in second.calls("resources/subscribe")]
    assert asked == ["page://1", "page://2"]
    assert {uri: len(held) for uri, held in copy._subscribers.items()} == {"page://1": 2}


async def test_a_restore_that_answers_late_keeps_its_subscribers(  # noqa: F811
    servers, monkeypatch  # noqa: F811
):
    """No answer in time is not a refusal: the server may still take the subscription."""
    first, second = servers
    copy = _copy(servers)
    chat = _session(copy)
    ask = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "resources/subscribe",
        "params": {"uri": "page://1"},
    }
    assert "result" in await chat.request(ask)
    first.closed = True  # its connection ended for good
    asked_at_start = copy._asked_at_start

    async def no_answer_in_time(virtual: Any, msg: dict[str, Any], ask_by: float) -> Any:
        reply = await asked_at_start(virtual, msg, ask_by)
        return None if msg["method"] == "resources/subscribe" else reply

    monkeypatch.setattr(copy, "_asked_at_start", no_answer_in_time)
    await await_until(_call(chat, 2, "navigate"), what="the call that starts it again")
    await await_until(copy._late, what="the restore")
    assert [m["params"]["uri"] for m in second.calls("resources/subscribe")] == ["page://1"]
    assert {uri: len(held) for uri, held in copy._subscribers.items()} == {"page://1": 1}


async def test_a_copy_keeps_its_openers_folder_until_it_ends(  # noqa: F811
    daemon, monkeypatch, tmp_path  # noqa: F811
):
    keys = ("c-shared", "r")
    monkeypatch.setattr(http_front, "_per_chat_keys", lambda name, reg, launch: (*keys, launch))
    monkeypatch.setattr(per_chat_record, "recorded_handshake", lambda *a: {"capabilities": {}})
    port = await start_front(daemon.serve, backend_up=lambda register: True)
    launch = per_chat_copy.parse_launch(dict(rj._LAUNCH))
    pid = os.getpid()
    try:
        for token, key in ((TOKEN, "dashboard:chat-a"), (OTHER, "subagent:x")):
            frame = dict(
                rj._frame(token),
                servers={"git": []},
                per_chat_names=["git"],
                init_params=rj.ENGINE,
                work_dir=str(tmp_path),
                caller={"session_key": key, "session_type": "dashboard"},
            )
            http_front.apply_grant(frame, pid, pid, {"launch": launch, "secret": set()})
        assert (await rj._post(port, _headers(OTHER), server="git"))[0] == 200  # it opens the copy
        http_front.apply_revoke({"stub_session_token": f"stub-{OTHER[:4]}"}, pid, pid)
        assert folder_scope.session_folder("subagent:x") == str(tmp_path)
        http_front._drop(http_front.token_digest(TOKEN))  # the last grant of the copy
        assert folder_scope.session_folder("subagent:x") == ""
    finally:
        await http_front.stop()
        for copy in list(http_per_chat._COPIES.values()):
            copy.close()
        http_per_chat._HOLDERS.clear()
