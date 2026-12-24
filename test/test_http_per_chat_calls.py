"""A per-chat copy keeps each call its session's: its cancel, its progress, its questions.

A chat and its sub-agent share one copy of a per-chat server, each on an MCP session of
its own. A call belongs to its session from the moment it arrives, so a cancel or a
close while the copy still starts withdraws it; its progress and the requests its
server sends for it reach that session alone. What the chat was told (its lists, its
log level) is what a copy started again is checked against and given.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from mcp_http_front_helpers import start_takes_as_long_as_it_needs

from kiro_crew.mcp_gateway import (
    backend_routing,
    http_front_events,
    http_per_chat,
    per_chat_copy,
    per_chat_record,
)
from kiro_crew.testing.wait import async_wait_until, await_until, finished

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("runtime_fabric_on")]

_INIT = {"protocolVersion": "2025-06-18", "capabilities": {}}


class _Server:
    """The copy's daemon connection: answers at once, or once released for ``hold``."""

    def __init__(self) -> None:
        self.closed = False
        self.sent: list[dict[str, Any]] = []
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.waiters: dict[str, Any] = {}
        self.opening = asyncio.Event()
        self.may_open = asyncio.Event()
        self.may_open.set()
        self.release = asyncio.Event()
        self.tools = [{"name": "navigate"}]
        self.request_callers = http_front_events.CopyCalls()

    async def open(self, serve: Any) -> None:
        self.opening.set()
        await self.may_open.wait()

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        self.sent.append(msg)
        self.waiters[f'"{msg["id"]}"'] = True
        try:
            if (msg.get("params") or {}).get("name") == "hold":
                await self.release.wait()
            result = {"tools": self.tools} if msg["method"] == "tools/list" else {}
            return {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        finally:
            del self.waiters[f'"{msg["id"]}"']

    async def send(self, msg: dict[str, Any]) -> None:
        self.sent.append(msg)

    def close(self) -> None:
        self.closed = True

    def calls(self, method: str = "tools/call") -> list[dict[str, Any]]:
        return [m for m in self.sent if m.get("method") == method]


@pytest.fixture
def servers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[_Server]]:
    monkeypatch.setattr(per_chat_record, "record_dir", lambda: str(tmp_path))
    start_takes_as_long_as_it_needs(monkeypatch)
    yield [_Server(), _Server()]
    for copy in list(http_per_chat._COPIES.values()):
        copy.close()


def _copy(servers: list[_Server]) -> http_per_chat.PerChatCopy:
    started = iter(servers)
    copy = http_per_chat.copy_for("k-calls", "browser", "rk", lambda: (next(started), None))
    copy.init_request = {"jsonrpc": "2.0", "method": "initialize", "params": _INIT}
    return copy


def _session(copy: http_per_chat.PerChatCopy) -> http_per_chat.PerChatSession:
    return http_per_chat.PerChatSession(copy, lambda sid: None)


def _call(session: Any, req_id: Any, name: str, token: Any = None) -> "asyncio.Task[Any]":
    params: dict[str, Any] = {"name": name}
    if token is not None:
        params["_meta"] = {"progressToken": token, "other": 1}
    msg = {"jsonrpc": "2.0", "id": req_id, "method": "tools/call", "params": params}
    return asyncio.ensure_future(session.request(msg))


def _cancel(req_id: Any) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "method": "notifications/cancelled",
        "params": {"requestId": req_id},
    }


@pytest.mark.parametrize("how", ["cancel", "close"])
async def test_a_call_ended_while_the_copy_starts_never_reaches_the_server(servers, how):
    server = servers[0]
    server.may_open.clear()
    copy = _copy(servers)
    session, other = _session(copy), _session(copy)
    call = _call(session, 7, "navigate")
    await await_until(server.opening, what="the copy's start")
    if how == "cancel":
        await session.send(_cancel(7))
    else:
        session.close()
    server.may_open.set()
    reply = await await_until(call, what="the ended call's answer")
    assert reply["error"]["message"] == "request cancelled"
    assert (await await_until(_call(other, 1, "navigate"), what="the next call"))["result"] == {}
    # Only the other session's call ran, and nothing is taken for a call still running.
    assert len(server.calls()) == 1 and not copy.orphaned
    assert not server.calls("notifications/cancelled")


async def test_progress_reaches_the_session_that_asked_for_it_under_its_own_token(servers):
    server = servers[0]
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    calls = [_call(chat, 1, "hold", token=5), _call(agent, 1, "hold", token=5)]
    await async_wait_until(lambda: len(server.calls()) == 2)
    tokens = [m["params"]["_meta"]["progressToken"] for m in server.calls()]
    assert len(set(tokens)) == 2 and server.calls()[0]["params"]["_meta"]["other"] == 1
    for token in (tokens[1], "never-asked"):
        params = {"progressToken": token, "progress": 1}
        server.events.put_nowait(
            {"jsonrpc": "2.0", "method": "notifications/progress", "params": params}
        )
    server.events.put_nowait({"jsonrpc": "2.0", "method": "notifications/message"})
    await async_wait_until(lambda: chat.events.qsize() == 1 and agent.events.qsize() == 2)
    assert agent.events.get_nowait()["params"] == {"progressToken": 5, "progress": 1}
    server.release.set()
    for call in calls:
        await await_until(call, what="a held call")
    assert copy._progress_to == {}


async def test_a_harness_token_goes_up_as_it_is_unless_a_call_holds_it(servers):
    """An approval names the call by it, and two chats may still pick the same one."""
    server = servers[0]
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    calls = [_call(chat, 1, "hold", token="tooluse_a"), _call(agent, 1, "hold", token="tooluse_a")]
    await async_wait_until(lambda: len(server.calls()) == 2)
    first, second = [m["params"]["_meta"]["progressToken"] for m in server.calls()]
    assert first == "tooluse_a" and second != first
    params = {"progressToken": second, "progress": 1}
    server.events.put_nowait(
        {"jsonrpc": "2.0", "method": "notifications/progress", "params": params}
    )
    await async_wait_until(lambda: agent.events.qsize() == 1)
    assert agent.events.get_nowait()["params"]["progressToken"] == "tooluse_a"
    assert chat.events.empty()
    server.release.set()
    for call in calls:
        await await_until(call, what="a held call")
    assert copy._progress_to == {}


async def test_a_call_sent_again_under_an_id_in_flight_runs_once(servers):
    server = servers[0]
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    first = _call(chat, 1, "hold")
    await async_wait_until(lambda: len(server.calls()) == 1)
    again = await await_until(_call(chat, 1, "hold"), what="the repeat")
    assert again["error"]["code"] == -32600 and len(server.calls()) == 1
    other = _call(agent, 1, "hold")  # another session's ids are its own
    await async_wait_until(lambda: len(server.calls()) == 2)
    server.release.set()
    for call in (first, other):
        assert "result" in await await_until(call, what="a held call")
    assert "result" in await await_until(_call(chat, 1, "navigate"), what="the id, free again")


_LISTEN_ID = "io.modelcontextprotocol/subscriptionId"


@pytest.mark.parametrize(
    ("meta_key", "method"),
    [
        (_LISTEN_ID, "notifications/resources/updated"),
        (_LISTEN_ID, "notifications/tools/list_changed"),
        ("relatedRequestId", "notifications/message"),
    ],
)
async def test_a_notification_naming_a_call_reaches_its_session_alone_under_its_own_id(
    servers, meta_key, method
):
    server = servers[0]
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    assert "result" in await chat.request(_resource("subscribe", "page://1"))
    calls = [_call(chat, 1, "hold"), _call(agent, "l:0", "hold")]
    await async_wait_until(lambda: len(server.calls()) == 2)
    inner = server.calls()[1]["id"]
    for named in (inner, "kirocrew-per-chat-999"):  # the second names a call that ended
        params = {"uri": "page://1", "_meta": {meta_key: named, "k": 1}}
        server.events.put_nowait({"jsonrpc": "2.0", "method": method, "params": params})
    server.events.put_nowait({"jsonrpc": "2.0", "method": "notifications/message"})
    late = 1 if method.endswith("list_changed") else 0  # of the server, whoever listens
    await async_wait_until(lambda: agent.events.qsize() == 2 + late)
    assert agent.events.get_nowait()["params"]["_meta"] == {meta_key: "l:0", "k": 1}
    assert chat.events.qsize() == 1 + late
    server.release.set()
    for call in calls:
        await await_until(call, what="a held call")


async def test_an_update_after_its_last_subscriber_left_reaches_no_session(servers):
    server = servers[0]
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    assert "result" in await chat.request(_resource("subscribe", "page://1"))
    chat.close()
    updated = {"method": "notifications/resources/updated", "params": {"uri": "page://1"}}
    server.events.put_nowait({"jsonrpc": "2.0", **updated})
    server.events.put_nowait({"jsonrpc": "2.0", "method": "notifications/message"})
    await async_wait_until(lambda: agent.events.qsize() == 1)
    assert agent.events.get_nowait()["method"] == "notifications/message"


@pytest.mark.parametrize("per_chat", [True, False])
async def test_the_daemon_names_a_notifications_call_by_the_id_its_copy_sent(monkeypatch, per_chat):
    backend: Any = SimpleNamespace(
        _pending_requests={"gw-1-9": SimpleNamespace(stub_uuid="u", original_id="copy-3")}
    )
    monkeypatch.setattr(per_chat_copy, "launch_of", lambda b: object() if per_chat else None)
    note = {"method": "notifications/message", "params": {"_meta": {"relatedRequestId": "gw-1-9"}}}
    named = per_chat_copy.names_the_copys_call(backend, note)
    want = "copy-3" if per_chat else "gw-1-9"
    assert named["params"]["_meta"]["relatedRequestId"] == want
    assert per_chat_copy.names_the_copys_call(backend, {"method": "x"}) == {"method": "x"}


async def test_a_request_named_by_the_copys_id_reaches_the_session_whose_call_it_is(servers):
    server = servers[0]
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    calls = [_call(chat, 1, "hold"), _call(agent, 1, "hold")]
    await async_wait_until(lambda: len(server.calls()) == 2)
    params = {"_meta": {"relatedRequestId": server.calls()[1]["id"]}}
    ask = {"jsonrpc": "2.0", "id": "q", "method": "elicitation/create", "params": params}
    server.events.put_nowait(ask)
    await async_wait_until(lambda: agent.events.qsize() == 1)
    assert chat.events.empty() and len(copy._owner_of) == 1
    # Its client knows the call by its own id for it.
    given = agent.events.get_nowait()
    assert given["params"]["_meta"] == {"relatedRequestId": 1}
    server.release.set()
    for call in calls:
        await await_until(call, what="a held call")


@pytest.mark.parametrize("per_chat", [True, False])
async def test_the_daemon_names_a_call_by_the_id_its_copy_sent_it_under(monkeypatch, per_chat):
    delivered: list[tuple[str, dict[str, Any]]] = []

    async def deliver(stub: str, msg: dict[str, Any]) -> None:
        delivered.append((stub, msg))

    backend: Any = SimpleNamespace(
        _pending_requests={"gw-1-9": SimpleNamespace(stub_uuid="u", original_id="copy-3")},
        _deliver_to_stub=deliver,
    )
    monkeypatch.setattr(per_chat_copy, "launch_of", lambda b: object() if per_chat else None)
    params = {"_meta": {"relatedRequestId": "gw-1-9"}, "message": "?"}
    ask = {"jsonrpc": "2.0", "id": 1, "method": "elicitation/create", "params": params}
    await backend_routing._route_backend_message(
        backend, ask, msg_id=1, method="elicitation/create"
    )
    ((stub, msg),) = delivered
    assert stub == "u" and msg["params"]["message"] == "?"
    assert msg["params"]["_meta"]["relatedRequestId"] == ("copy-3" if per_chat else "gw-1-9")
    assert params["_meta"] == {"relatedRequestId": "gw-1-9"}


async def test_a_copy_started_again_is_checked_against_what_a_running_one_answered(servers):
    first, second = servers
    copy = _copy(servers)
    session = _session(copy)
    # Nothing on record: the first copy itself answers the list and takes the level.
    level = {"level": "debug"}
    for n, (method, params) in enumerate([("tools/list", {}), ("logging/setLevel", level)]):
        msg = {"jsonrpc": "2.0", "id": n, "method": method, "params": params}
        if method == "logging/setLevel":
            assert copy.running
        assert "result" in await session.request(msg)
    assert copy.stop_if_idle(copy.last_activity + 10**6)
    second.tools = [{"name": "navigate"}, {"name": "click"}]
    await await_until(_call(session, 9, "navigate"), what="the call that starts it again")
    assert [m["params"] for m in second.calls("logging/setLevel")] == [level]
    assert len(second.calls("tools/list")) == 1
    changed = [await finished(session.events.get(), "the changed list's notification")]
    changed += [session.events.get_nowait() for _ in range(session.events.qsize())]
    assert [m["method"] for m in changed] == ["notifications/tools/list_changed"]


async def test_a_server_that_never_answers_its_log_level_or_a_list_holds_no_call(
    servers, monkeypatch
):
    server = servers[0]
    copy = _copy(servers)
    session = _session(copy)
    copy.log_level = "debug"
    copy._note_given("tools/list", "{}", "digest")
    monkeypatch.setattr(http_per_chat, "_START_ANSWER_SECS", 0)
    answer = server.request

    async def request(msg: dict[str, Any]) -> Any:
        if msg["method"] in ("logging/setLevel", "tools/list"):
            await asyncio.Event().wait()
        return await answer(msg)

    monkeypatch.setattr(server, "request", request)
    assert (await await_until(_call(session, 1, "navigate"), what="the call"))["result"] == {}


def _resource(method: str, uri: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": f"resources/{method}", "params": {"uri": uri}}


async def test_a_subscription_two_sessions_hold_ends_with_the_last_of_them(servers):
    server = servers[0]
    copy = _copy(servers)
    chat, agent, third = _session(copy), _session(copy), _session(copy)
    for session in (chat, agent):
        assert "result" in await session.request(_resource("subscribe", "page://1"))
    assert "result" in await chat.request(_resource("unsubscribe", "page://1"))
    assert server.calls("resources/unsubscribe") == []
    updated = {"method": "notifications/resources/updated", "params": {"uri": "page://1"}}
    server.events.put_nowait({"jsonrpc": "2.0", **updated})
    await async_wait_until(lambda: agent.events.qsize() == 1)
    assert chat.events.empty() and third.events.empty()
    agent.close()  # the last holder: the server is told
    await async_wait_until(lambda: len(server.calls("resources/unsubscribe")) == 1)
    assert copy._subscribers == {} and not copy.orphaned


async def test_a_refused_subscription_is_not_kept_and_their_number_is_bounded(servers, monkeypatch):
    copy = _copy(servers)
    chat = _session(copy)
    monkeypatch.setattr(http_per_chat, "_RESOURCE_SUBSCRIPTIONS_MAX_PER_STUB", 2)
    for n in range(4):
        await chat.request(_resource("subscribe", f"page://{n}"))
    assert list(copy._subscribers) == ["page://0", "page://1"]
    await chat.request(_resource("unsubscribe", "page://1"))
    answer = servers[0].request

    async def refuse(msg: dict[str, Any]) -> Any:
        reply = await answer(msg)
        return {"jsonrpc": "2.0", "id": reply["id"], "error": {"code": -32602, "message": "no"}}

    monkeypatch.setattr(servers[0], "request", refuse)
    await chat.request(_resource("subscribe", "page://9"))
    assert list(copy._subscribers) == ["page://0"]
    # A refused unsubscribe leaves the last holder subscribed, as the server does.
    await chat.request(_resource("unsubscribe", "page://0"))
    assert list(copy._subscribers) == ["page://0"]
    # So does a refused repeat of the subscribe it already holds.
    await chat.request(_resource("subscribe", "page://0"))
    assert list(copy._subscribers) == ["page://0"]


async def test_a_call_whose_client_hung_up_is_still_the_sessions_to_stop(servers):
    server = servers[0]
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    chat.stub_session_token = "stub-chat"
    hung = [_call(chat, n, "hold") for n in (1, 2)]
    await async_wait_until(lambda: len(server.calls()) == 2)
    for call in hung:
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call
    first, second = (m["id"] for m in server.calls())
    # The first answers late: it reaches no session and leaves the chat.
    server.events.put_nowait({"jsonrpc": "2.0", "id": first, "result": {}})
    await async_wait_until(lambda: first not in chat.outstanding)
    assert await http_per_chat.abort_session_calls("stub-chat", set()) == 1
    assert [c["params"]["requestId"] for c in server.calls("notifications/cancelled")] == [second]
    assert not chat.outstanding and not copy._left
    assert agent.events.empty() and chat.events.empty()


async def test_a_question_for_an_ended_call_reaches_no_other_session(servers):
    server = servers[0]
    copy = _copy(servers)
    gone, chat = _session(copy), _session(copy)
    call = _call(gone, 1, "hold")
    await async_wait_until(lambda: len(server.calls()) == 1)
    gone.close()
    await async_wait_until(lambda: len(server.calls("ping")) == 1)
    server.events.put_nowait({"jsonrpc": "2.0", "id": server.calls("ping")[0]["id"], "result": {}})
    await async_wait_until(lambda: not copy.orphaned)
    params = {"_meta": {"relatedRequestId": server.calls()[0]["id"]}}
    ask = {"jsonrpc": "2.0", "id": "late", "method": "elicitation/create", "params": params}
    server.events.put_nowait(ask)
    await async_wait_until(lambda: any(m.get("id") == "late" for m in server.sent))
    assert chat.events.empty() and "error" in server.sent[-1]
    server.release.set()
    await await_until(call, what="the closed session's call")


async def test_a_hard_stop_cancels_the_stopped_sessions_calls_and_no_others(servers):
    server = servers[0]
    server.stub_uuid = "conn-1"  # type: ignore[attr-defined]
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    chat.stub_session_token, agent.stub_session_token = "stub-chat", "stub-agent"
    calls = [_call(chat, 1, "hold"), _call(agent, 1, "hold")]
    await async_wait_until(lambda: len(server.calls()) == 2)
    # The connection is the chat's: it opened it. The abort's sweep must not take it whole.
    stubs = {"conn-1", "conn-other"}
    assert await http_per_chat.abort_session_calls("stub-chat", stubs) == 1
    assert stubs == {"conn-other"}
    cancels = server.calls("notifications/cancelled")
    assert [c["params"]["requestId"] for c in cancels] == [server.calls()[0]["id"]]
    server.release.set()
    for call in calls:
        await await_until(call, what="a held call")


async def test_an_empty_tool_list_is_never_answered_from_the_record(servers):
    # With no tool to call, no call would start the copy, and a tool added later would
    # never show.
    first, second = servers
    first.tools = []
    copy = _copy(servers)
    session = _session(copy)
    listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    assert (await session.request(listing))["result"] == {"tools": []}
    assert copy.stop_if_idle(copy.last_activity + 10**6)
    assert (await session.request(listing))["result"] == {"tools": second.tools}
    # A list with something in it is answered with no copy running.
    assert copy.stop_if_idle(copy.last_activity + 10**6)
    assert (await session.request(listing))["result"] == {"tools": second.tools}
    assert not copy.running


async def test_lists_a_slow_start_left_unanswered_are_checked_behind_the_call(servers, monkeypatch):
    server = servers[0]
    copy = _copy(servers)
    session = _session(copy)
    copy.log_level = "debug"
    copy._note_given("prompts/list", "{}", "digest")
    copy._note_given("tools/list", "{}", "digest")
    monkeypatch.setattr(http_per_chat, "_START_ANSWER_SECS", 0)  # the level took all of it
    assert (await await_until(_call(session, 1, "navigate"), what="the call"))["result"] == {}
    await async_wait_until(lambda: session.events.qsize() == 2)
    told = [session.events.get_nowait()["method"] for _ in range(2)]
    assert told == ["notifications/prompts/list_changed", "notifications/tools/list_changed"]
    assert len(server.calls("tools/list")) == 1


async def test_a_closed_copy_checks_no_list_behind_a_call(servers, monkeypatch):
    copy = _copy(servers)
    answer, asked = servers[0].request, asyncio.Event()

    async def request(msg: dict[str, Any]) -> Any:
        if msg["method"] == "tools/list":
            asked.set()
            await asyncio.Event().wait()
        return await answer(msg)

    monkeypatch.setattr(servers[0], "request", request)
    session = _session(copy)
    copy._note_given("tools/list", "{}", "digest")
    monkeypatch.setattr(http_per_chat, "_START_ANSWER_SECS", 0)
    await await_until(_call(session, 1, "navigate"), what="the call")
    late = copy._late
    assert late is not None
    await await_until(asked, what="the late list request")
    copy.close()
    await finished(asyncio.wait([late]), "the late start's end")
    assert late.cancelled()
    assert session.events.empty()


class _Scripted(_Server):
    """A server whose answer to a request naming a key of ``script`` the test decides."""

    def __init__(self) -> None:
        super().__init__()
        self.script: dict[str, Any] = {}

    async def request(self, msg: dict[str, Any]) -> dict[str, Any]:
        reply = await super().request(msg)
        step = self.script.get((msg.get("params") or {}).get("uri") or msg["method"])
        return reply if step is None else await step(msg, reply)


def _no_answer(*_: Any) -> Any:
    return asyncio.Event().wait()


async def _an_error(msg: dict[str, Any], _reply: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": "busy"}}


async def test_a_subscription_granted_after_its_client_cancelled_it_is_given_back(servers):
    server = _Scripted()
    copy = _copy([server])
    chat, agent = _session(copy), _session(copy)
    cancelled = asyncio.Event()

    async def cancel_first(msg: dict[str, Any], _reply: Any) -> dict[str, Any]:
        await cancelled.wait()  # as ``_VirtualSession.send`` ends the wait
        return {"jsonrpc": "2.0", "id": msg["id"], "error": http_front_events.CANCELLED}

    server.script["page://1"] = cancel_first
    asked = asyncio.ensure_future(chat.request(_resource("subscribe", "page://1")))
    await async_wait_until(lambda: len(server.calls("resources/subscribe")) == 1)
    cancelled.set()
    assert "error" in await await_until(asked, what="the cancelled subscribe")
    (sent,) = server.calls("resources/subscribe")
    server.events.put_nowait({"jsonrpc": "2.0", "id": sent["id"], "result": {}})
    await async_wait_until(lambda: len(server.calls("resources/unsubscribe")) == 1)
    assert copy._subscribing == {} and copy._subscribers == {}

    # Granted late too, but another session asked for it meanwhile: its subscription stays.
    asked = asyncio.ensure_future(chat.request(_resource("subscribe", "page://1")))
    await await_until(asked, what="the second cancelled subscribe")
    del server.script["page://1"]
    assert "result" in await agent.request(_resource("subscribe", "page://1"))
    late = server.calls("resources/subscribe")[1]["id"]
    server.events.put_nowait({"jsonrpc": "2.0", "id": late, "result": {}})
    await async_wait_until(lambda: copy._subscribing == {})
    server.events.put_nowait({"jsonrpc": "2.0", "method": "notifications/message"})
    await async_wait_until(lambda: agent.events.qsize() == 1)  # the relay is past the late one
    assert len(server.calls("resources/unsubscribe")) == 1


@pytest.mark.parametrize("late", ["refused", "taken"])
async def test_a_subscribe_its_client_hung_up_on_holds_only_what_the_server_took(servers, late):
    """Two subscribes of one session whose client left both: a refusal of the first ends
    nothing while the second is open, and of the second too it ends the hold."""
    server = _Scripted()
    copy = _copy([server])
    chat, agent = _session(copy), _session(copy)
    server.script["page://1"] = _no_answer
    for sent in (1, 2):
        asked = asyncio.ensure_future(chat.request(_resource("subscribe", "page://1")))
        await async_wait_until(lambda: len(server.calls("resources/subscribe")) == sent)
        asked.cancel()
        await asyncio.gather(asked, return_exceptions=True)
    first, second = (c["id"] for c in server.calls("resources/subscribe"))
    del server.script["page://1"]
    assert "result" in await agent.request(_resource("subscribe", "page://1"))

    refused = {"error": {"code": -32603, "message": "busy"}}
    server.events.put_nowait({"jsonrpc": "2.0", "id": first, **refused})
    await async_wait_until(lambda: first not in copy._subscribing)
    assert set(copy._subscribers["page://1"]) == {chat, agent}
    answer = refused if late == "refused" else {"result": {}}
    server.events.put_nowait({"jsonrpc": "2.0", "id": second, **answer})
    updated = {"method": "notifications/resources/updated", "params": {"uri": "page://1"}}
    server.events.put_nowait({"jsonrpc": "2.0", **updated})
    await async_wait_until(lambda: agent.events.qsize() == 1)
    assert chat.events.qsize() == (0 if late == "refused" else 1)
    assert server.calls("resources/unsubscribe") == []


async def test_a_session_that_subscribes_as_the_last_holder_closes_keeps_its_subscription(servers):
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    assert "result" in await chat.request(_resource("subscribe", "page://1"))
    chat.close()  # its unsubscribe is written from a task, behind the subscribe below
    assert "result" in await agent.request(_resource("subscribe", "page://1"))
    await asyncio.gather(*copy._closing)
    assert servers[0].calls("resources/unsubscribe") == []


async def test_a_restart_subscribes_nothing_whose_last_holder_left_meanwhile(servers):
    first, again = servers[0], _Scripted()
    copy = _copy([first, again])
    chat, gone = _session(copy), _session(copy)
    assert "result" in await chat.request(_resource("subscribe", "page://1"))
    assert "result" in await gone.request(_resource("subscribe", "page://2"))
    assert "result" in await gone.request(_resource("subscribe", "page://3"))

    async def leave(_msg: dict[str, Any], reply: dict[str, Any]) -> dict[str, Any]:
        gone.close()
        return reply

    again.script["page://1"] = leave
    first.close()
    await await_until(_call(chat, 9, "navigate"), what="the call that starts it again")
    assert copy._late is not None
    await await_until(copy._late, what="the restore")
    assert [m["params"]["uri"] for m in again.calls("resources/subscribe")] == ["page://1"]


async def test_a_restored_subscription_whose_holder_left_before_its_grant_is_given_back(servers):
    first, again = servers[0], _Scripted()
    copy = _copy([first, again])
    chat, gone = _session(copy), _session(copy)
    await chat.request(_resource("subscribe", "page://1"))
    await gone.request(_resource("subscribe", "page://2"))

    async def leave(_msg: dict[str, Any], reply: dict[str, Any]) -> dict[str, Any]:
        del again.script["page://2"]
        # Its unsubscribe, written ahead of this subscribe, is answered only now.
        copy._subscription_answered(gone, _resource("unsubscribe", "page://2"), True)
        return reply

    again.script["page://2"] = leave
    first.close()
    await await_until(_call(chat, 9, "navigate"), what="the call that starts it again")
    assert copy._late is not None
    await await_until(copy._late, what="the restore")
    asked = [m["method"] for m in again.sent if (m.get("params") or {}).get("uri") == "page://2"]
    assert asked == ["resources/subscribe", "resources/unsubscribe"]
    assert list(copy._subscribers) == ["page://1"]


@pytest.mark.parametrize("answer", [_no_answer, _an_error])
async def test_a_list_the_copy_does_not_answer_for_is_announced(servers, monkeypatch, answer):
    server = _Scripted()
    server.script["tools/list"] = answer
    copy = _copy([server])
    session = _session(copy)
    copy._note_given("tools/list", "{}", "digest")
    monkeypatch.setattr(http_per_chat, "_START_ANSWER_SECS", 0)
    if answer is _no_answer:
        monkeypatch.setattr(http_per_chat, "_LATE_ANSWER_SECS", 0)
    assert (await await_until(_call(session, 1, "navigate"), what="the call"))["result"] == {}
    await async_wait_until(lambda: session.events.qsize() == 1)
    assert session.events.get_nowait()["method"] == "notifications/tools/list_changed"
    assert copy.given_lists == {("tools/list", "{}"): "digest"}  # compared again next start


async def test_a_list_another_session_asked_meanwhile_does_not_hide_the_change(servers):
    server = _Scripted()
    copy = _copy([server])
    chat, agent = _session(copy), _session(copy)
    copy._note_given("tools/list", "{}", "digest")

    async def ask_live(_msg: dict[str, Any], reply: dict[str, Any]) -> dict[str, Any]:
        del server.script["tools/list"]
        listing = {"jsonrpc": "2.0", "id": 5, "method": "tools/list", "params": {}}
        assert (await agent.request(listing))["result"] == reply["result"]
        return reply

    server.script["tools/list"] = ask_live
    await await_until(_call(chat, 1, "navigate"), what="the call")
    assert chat.events.get_nowait()["method"] == "notifications/tools/list_changed"


async def test_a_closed_session_starts_registers_and_sends_nothing(servers):
    copy = _copy(servers)
    gone, chat = _session(copy), _session(copy)
    gone.close()
    # Its DELETE was answered while this request still waited on the front.
    for msg in (_resource("subscribe", "page://1"), _resource("read", "page://1")):
        assert "error" in await gone.request(msg)
    assert not servers[0].opening.is_set()
    assert "result" in await chat.request(_resource("subscribe", "page://1"))
    assert "error" in await gone.request(_resource("subscribe", "page://1"))
    with pytest.raises(ConnectionError):
        await gone.send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
    assert copy._subscribers == {"page://1": {chat: True}} and not gone.outstanding
    assert "result" in await chat.request(_resource("unsubscribe", "page://1"))
    assert len(servers[0].calls("resources/unsubscribe")) == 1


async def test_a_session_that_closes_before_its_resend_is_not_run_again(servers):
    server = _Scripted()
    copy = _copy([server])
    chat = _session(copy)

    async def replaced(msg: dict[str, Any], _reply: Any) -> dict[str, Any]:
        chat.close()
        server.request_callers.note_not_run(msg["id"])
        message = http_per_chat.NOT_RUN_PREFIX + "exit rc=-9"
        return {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32000, "message": message}}

    server.script["tools/call"] = replaced
    assert "error" in await await_until(_call(chat, 1, "navigate"), what="the call")
    assert len(server.calls()) == 1


@pytest.mark.parametrize("how", ["cancelled", "hung up"])
async def test_a_call_its_client_left_still_settles_what_it_did(servers, how):
    """The daemon finishes an unsubscribe, and a tool may have run, whoever left."""
    server = _Scripted()
    copy = _copy([server])
    chat = _session(copy)
    told: list[bool] = []
    assert "result" in await chat.request(_resource("subscribe", "page://1"))
    chat.stateful = False
    chat.on_state_changed = lambda: told.append(chat.stateful)
    asked = asyncio.Event()

    async def left(msg: dict[str, Any], _reply: Any) -> dict[str, Any]:
        asked.set()
        if how == "hung up":
            await asyncio.Event().wait()
        return {"jsonrpc": "2.0", "id": msg["id"], "error": http_front_events.CANCELLED}

    server.script["page://1"] = left
    ending = asyncio.ensure_future(chat.request(_resource("unsubscribe", "page://1")))
    await await_until(asked, what="the unsubscribe at the server")
    if how == "hung up":
        ending.cancel()
    await asyncio.wait([ending])
    assert copy._subscribers == {} and chat.stateful and told == [True]


async def test_an_update_naming_the_call_that_made_it_reaches_its_subscribers(servers):
    server = servers[0]
    copy = _copy(servers)
    chat, agent = _session(copy), _session(copy)
    assert "result" in await chat.request(_resource("subscribe", "page://1"))
    params = {"uri": "page://1", "_meta": {"relatedRequestId": "gw-1-9"}}
    updated = {"jsonrpc": "2.0", "method": "notifications/resources/updated", "params": params}
    server.events.put_nowait(updated)
    server.events.put_nowait({"jsonrpc": "2.0", "method": "notifications/message"})
    await async_wait_until(lambda: agent.events.qsize() == 1)
    assert [chat.events.get_nowait()["method"] for _ in range(chat.events.qsize())] == [
        "notifications/resources/updated",
        "notifications/message",
    ]


@pytest.mark.parametrize("slow", ["tools/list", "resources/subscribe"])
async def test_a_slow_answer_holds_no_subscription_back_after_a_start(servers, monkeypatch, slow):
    first, second = servers
    copy = _copy(servers)
    chat = _session(copy)
    await chat.request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    for n in (1, 2):
        assert "result" in await chat.request(_resource("subscribe", f"page://{n}"))
    first.close()
    answer = second.request

    async def request(msg: dict[str, Any]) -> Any:
        reply = await answer(msg)
        if msg["method"] == slow:
            await second.release.wait()
        return reply

    monkeypatch.setattr(second, "request", request)
    call = _call(chat, 2, "navigate")
    await async_wait_until(lambda: len(second.calls("resources/subscribe")) == 2)
    second.release.set()
    await await_until(call, what="the call")  # answered: its server's state is gone


@pytest.mark.parametrize("pad", [0, per_chat_record.MAX_ANSWER_BYTES])
async def test_a_running_copy_answers_a_handshake_from_its_own_server(servers, monkeypatch, pad):
    """Not from the record another chat's copy wrote since, and it keeps no huge one itself."""
    server = servers[0]
    copy = _copy(servers)
    own = {"capabilities": {"tools": {}, "resources": {}}, "instructions": "x" * pad}
    answer = server.request

    async def request(msg: dict[str, Any]) -> Any:
        reply = await answer(msg)
        return dict(reply, result=own) if msg["method"] == "initialize" else reply

    monkeypatch.setattr(server, "request", request)
    assert (await _call(_session(copy), 1, "navigate"))["result"] == {}
    per_chat_record.note_handshake("rk", "initialize", _INIT, {"capabilities": {}})
    again = {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": _INIT}
    result = (await _session(copy).request(again))["result"]
    assert "resources" in result["capabilities"] and len(result["instructions"]) == pad
    assert (own in vars(copy).values()) is (pad == 0)
