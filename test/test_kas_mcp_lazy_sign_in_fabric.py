"""A mid-session MCP sign-in on an engine two chats of one pool share, switch on.

With the runtime fabric on, chats share one KAS engine by default, keyed to one trust
scope (``chat_runtime_sharing_fabric.ChatRuntimeKey``). Two chats that both hold an
OAuth-gated remote server are then common, and when the authorization server forgets
its tokens the engine opens a mid-session sign-in (``_kiro/openExternalUrl`` with
``serverName``, ``oauthCompletion: 'notification'``) that names no session. Main's rule
(``kas_mcp_lazy_sign_in.lone_holder``) refuses it because more than one session holds
the server, so the chat that needs it gets no card and its tool call fails. These tests
pin that, switch on, the link goes to a holder whose turn is running when every lease
on the engine is in one pool (the chat a dashboard shows first, else the oldest running
turn; a re-sent link of one flow stays with the session it first went to), on a Shared
Crew gateway as on one person's, that the shapes the placement does not prove one pool
keep main's refusal, that main's unseen session and child session refusals are lifted
there, and that with the switch off nothing changes.
"""

from __future__ import annotations

import asyncio
import json
import sys
from types import ModuleType, SimpleNamespace

import pytest

from kiro_crew import runtime_ownership
from kiro_crew.acp import (
    kas_mcp_apps,
    kas_mcp_lazy_sign_in_fabric,
    kas_mcp_open_calls_fabric,
)
from kiro_crew.acp.chat_runtime_sharing_fabric import POOL_PRINCIPAL, ChatRuntimeKey
from kiro_crew.acp.kas_mcp_lazy_sign_in import REPLACES_LINK, settle_mid_session_sign_in
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    METHOD_KAS_MCP_STATUS,
    METHOD_MCP_OAUTH_REQUEST,
    METHOD_MCP_SERVER_INIT_FAILURE,
    METHOD_MCP_SERVER_INITIALIZED,
    JsonRpcMessage,
)
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import async_wait_until

_URL = "https://auth.example.com/authorize?state=lazy-1"
#: The engines' pids, which no live process can own.
_PIDS = unallocatable_pids(3)
_TWO_HOLD = "more than one session may hold that MCP server"
_FABRIC = "kiro_crew.acp.kas_mcp_lazy_sign_in_fabric"


def _runtime(*holders: tuple[str, list[str]]) -> AcpRuntime:
    """A live KAS runtime with one registered session per (session id, servers it holds)."""
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._process = SimpleNamespace(returncode=None, pid=_PIDS[0])
    for session_id, servers in holders:
        runtime._session_queues[session_id] = asyncio.Queue()
        runtime._open_mcp_report(session_id, [{"name": name} for name in servers])
        runtime._fold_mcp_frame(
            session_id,
            JsonRpcMessage(
                method=METHOD_KAS_MCP_STATUS,
                params={
                    "sessionId": session_id,
                    "servers": [{"name": name, "status": "connected"} for name in servers],
                },
            ),
        )
    return runtime


def _turn_running(runtime: AcpRuntime, session_id: str, req_id: int) -> None:
    """The engine was sent *session_id*'s prompt and has not answered it yet."""
    runtime._routed_requests[req_id] = session_id
    runtime._prompt_request_ids.add(req_id)


def _turn_answered(runtime: AcpRuntime, req_id: int) -> None:
    """The engine answered the prompt *req_id*: its session's turn ended."""
    runtime._routed_requests.pop(req_id, None)
    runtime._prompt_request_ids.discard(req_id)


def _calls(
    runtime: AcpRuntime,
    session_id: str,
    call_id: str = "call-1",
    *,
    status: str = "in_progress",
    kind: str = "tool_call",
    server: str = "remote",
) -> None:
    """The engine announced (or updated) a call of *session_id*'s turn to *server*."""
    kas_mcp_open_calls_fabric.note_frame(
        runtime,
        session_id,
        {
            "sessionId": session_id,
            "update": {
                "sessionUpdate": kind,
                "toolCallId": call_id,
                "status": status,
                "_meta": {"kiro": {"serverName": server, "toolOrigin": "client"}},
            },
        },
    )


def _dashboard_chat(runtime: AcpRuntime, session_id: str) -> list[JsonRpcMessage]:
    """*session_id* is shown in a dashboard chat: its turn admission installed the
    session's consent hook (``_watch_mcp_consent_between_turns``). The hook draws
    a link only while no turn reads the queue, as the provider's does."""
    drawn: list[JsonRpcMessage] = []

    def hook(frame: JsonRpcMessage) -> bool:
        if runtime.session_prompt_unanswered(session_id):
            return False
        drawn.append(frame)
        return True

    runtime.set_mcp_consent_hook(session_id, hook)
    return drawn


def _key(pool: str = POOL_PRINCIPAL) -> ChatRuntimeKey:
    return ChatRuntimeKey.build(
        work_dir=None,
        agent="",
        sandbox_mode="workspace",
        extra_env=None,
        acp_backend=ACP_BACKEND_KAS,
        tool_search=None,
        memory_mode="persistent",
        mcp_gateway_overlay=None,
        mcp_gateway_socket=None,
        trust_scope=(pool, "", ""),
    )


async def _place(
    monkeypatch, runtime: AcpRuntime, *placements: tuple[object, str]
) -> FabricRuntimeOwnership:
    """Take one lease per (key, session key) on *runtime* in a fresh fabric table."""
    table = FabricRuntimeOwnership()
    monkeypatch.setattr(runtime_ownership, "table", lambda: table)

    async def spawn() -> AcpRuntime:
        return runtime

    for key, session_key in placements:
        placed = await table.acquire(key, session_key, spawn, cap=8)
        assert placed.runtime is runtime
    return table


async def _new_chat(table: runtime_ownership.RuntimeOwnership, key: object) -> tuple[bool, object]:
    """Place a new chat with *key*: (whether it joined a live engine, the engine it got)."""
    fresh = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    fresh._process = SimpleNamespace(returncode=None, pid=_PIDS[1])

    async def spawn() -> AcpRuntime:
        return fresh

    placed = await table.acquire(key, "dashboard:chat-3", spawn, cap=8)
    return placed.joined, placed.runtime


def _answers(runtime: AcpRuntime, monkeypatch) -> list[tuple]:
    answers: list[tuple] = []

    async def send_response(request_id, result):
        answers.append(("result", request_id, result))

    async def send_error(request_id, code, message):
        answers.append(("error", request_id, message))

    monkeypatch.setattr(runtime, "send_response", send_response)
    monkeypatch.setattr(runtime, "send_error", send_error)
    return answers


def _lazy(flow: str = "flow-1", url: str = _URL) -> dict:
    return {
        "url": url,
        "serverName": "remote",
        "oauthCompletion": "notification",
        "oauthFlowId": flow,
    }


def _frames(runtime: AcpRuntime, session_id: str) -> list[JsonRpcMessage]:
    queue = runtime._session_queues[session_id]
    return [queue.get_nowait() for _ in range(queue.qsize())]


def _shared_crew(monkeypatch, on: bool) -> None:
    from kiro_crew.shared_crew import preview

    monkeypatch.setattr(preview, "preview_enabled", lambda: on)


async def _two_chats_one_running(monkeypatch, key: object = None) -> AcpRuntime:
    """chat-1 (s1) is idle and chat-2 (s2) runs a turn; both hold ``remote``."""
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    key = _key() if key is None else key
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    _turn_running(runtime, "s2", 41)
    return runtime


async def _shown(runtime: AcpRuntime, monkeypatch, flow: str) -> None:
    """The engine opened *flow* for ``remote`` and its link reached a chat."""
    replies = _answers(runtime, monkeypatch)
    await runtime._answer_open_external_url(5, _lazy(flow))
    assert replies == [("result", 5, {"success": True})]


# ── switch on ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_running_chat_gets_the_link_on_an_engine_one_pool_shares(
    runtime_fabric_on, monkeypatch
):
    """The real-machine failure: the AS restarted, chat-2's call met the 401, chat-1
    (idle) holds the same server. Main refuses; on, chat-2 is shown the link."""
    _shared_crew(monkeypatch, True)
    runtime = await _two_chats_one_running(monkeypatch)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    assert _frames(runtime, "s1") == []
    [frame] = _frames(runtime, "s2")
    assert frame.method == METHOD_MCP_OAUTH_REQUEST
    assert frame.params == {
        "sessionId": "s2",
        "serverName": "remote",
        "oauthUrl": _URL,
        REPLACES_LINK: True,
    }
    assert runtime._mcp_reports()["s2"].payload()["awaiting_auth"] == ["remote"]

    await settle_mid_session_sign_in(
        runtime, {"serverName": "remote", "success": True, "oauthFlowId": "flow-1"}
    )

    assert [f.method for f in _frames(runtime, "s2")] == [METHOD_MCP_SERVER_INITIALIZED]
    assert _frames(runtime, "s1") == []


@pytest.mark.asyncio
async def test_the_pool_of_a_gateway_only_its_owner_reaches_relaxes(runtime_fabric_on, monkeypatch):
    """Shared Crew off: every lease is the owner's, in the one pool."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch, _key(POOL_PRINCIPAL))
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    assert [f.params["sessionId"] for f in _frames(runtime, "s2")] == ["s2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("shared_crew", [True, None], ids=["shared-crew-on", "unreadable"])
async def test_a_pool_other_people_may_reach_relaxes_too(
    runtime_fabric_on, monkeypatch, shared_crew
):
    """Shared Crew on, or its switch unreadable: the team gateway relaxes as one person's
    does, because the owner and every teammate share one pool. The switch is not read."""
    from kiro_crew.shared_crew import preview

    if shared_crew is None:

        def unreadable() -> bool:
            raise OSError("keystone unreadable")

        monkeypatch.setattr(preview, "preview_enabled", unreadable)
    else:
        _shared_crew(monkeypatch, shared_crew)
    runtime = await _two_chats_one_running(monkeypatch, _key(POOL_PRINCIPAL))
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    assert _frames(runtime, "s1") == []
    assert [f.params["sessionId"] for f in _frames(runtime, "s2")] == ["s2"]


@pytest.mark.asyncio
async def test_two_people_on_one_engine_get_the_link_on_a_team_gateway(
    runtime_fabric_on, monkeypatch
):
    """The owner's idle chat and a teammate's running chat lease one engine in the one
    pool: the teammate's chat, whose turn met the 401, is shown the link."""
    _shared_crew(monkeypatch, True)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    await _place(
        monkeypatch,
        runtime,
        (_key(), "dashboard:chat-1-1790000000"),
        (_key(), "dashboard:chat-2-1790000001"),
    )
    _turn_running(runtime, "s2", 41)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    assert _frames(runtime, "s1") == []
    assert [f.params["sessionId"] for f in _frames(runtime, "s2")] == ["s2"]


@pytest.mark.asyncio
async def test_two_scopes_on_one_engine_keep_mains_refusal(runtime_fabric_on, monkeypatch):
    """A pool lease beside a start placed alone (a scope of its own) proves no one pool."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    await _place(
        monkeypatch,
        runtime,
        (_key(), "dashboard:chat-1"),
        (_key("gen-alone-2"), "dashboard:chat-2"),
    )
    _turn_running(runtime, "s2", 41)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_an_engine_not_placed_by_sharing_keeps_mains_refusal(runtime_fabric_on, monkeypatch):
    """A registration lease (keyed by the runtime itself) or no lease proves no scope."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    _turn_running(runtime, "s2", 41)
    replies = _answers(runtime, monkeypatch)
    await _place(monkeypatch, runtime)  # an empty table: no lease names this engine

    await runtime._answer_open_external_url(5, _lazy())

    await _place(monkeypatch, runtime, (runtime, "dashboard:chat-1"))
    await runtime._answer_open_external_url(6, _lazy())

    assert replies == [("error", 5, _TWO_HOLD), ("error", 6, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_no_running_holder_keeps_mains_refusal(runtime_fabric_on, monkeypatch):
    """No turn runs (a view's call between turns): no holder is known to need the link."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_of_two_running_holders_the_oldest_turn_gets_the_link(runtime_fabric_on, monkeypatch):
    """A conductor's workers, all in one pool, run at once: the link is not refused.

    No dashboard chat shows either session, so the turn the engine was sent first
    gets it, whatever order the sessions registered in, and the same state picks the
    same session every time. A second open flow is another chat's connection, so it goes
    to the holder of the next turn, and the fourth, with every holder shown one, goes to
    the first again, marked to replace the card shown before it. A link that names no flow
    may be a re-send of the first and passes nobody over."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]), ("s3", ["remote"]))
    key = _key()
    await _place(
        monkeypatch,
        runtime,
        (key, "work:item-1"),
        (key, "work:item-2"),
        (key, "work:item-3"),
    )
    _turn_running(runtime, "s3", 43)
    _turn_running(runtime, "s2", 41)
    _turn_running(runtime, "s1", 42)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy("flow-1"))
    await runtime._answer_open_external_url(6, _lazy("flow-2"))
    await runtime._answer_open_external_url(7, _lazy("flow-3"))
    await runtime._answer_open_external_url(8, _lazy("flow-4"))
    no_flow = {k: v for k, v in _lazy().items() if k != "oauthFlowId"}
    await runtime._answer_open_external_url(9, no_flow)

    assert replies == [("result", n, {"success": True}) for n in range(5, 10)]
    shown = {sid: _frames(runtime, sid) for sid in ("s1", "s2", "s3")}
    assert {sid: len(frames) for sid, frames in shown.items()} == {"s1": 1, "s2": 3, "s3": 1}
    assert [f.params.get("replacesLink") for f in shown["s2"]] == [True] * 3


@pytest.mark.asyncio
async def test_an_ended_sign_in_no_longer_passes_its_holder_over(runtime_fabric_on, monkeypatch):
    """The first holder's sign-in is over, so its next one is shown there again."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "work:item-1"), (key, "work:item-2"))
    _turn_running(runtime, "s1", 41)
    _turn_running(runtime, "s2", 42)
    _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy("flow-1"))
    await settle_mid_session_sign_in(
        runtime, {"serverName": "remote", "success": True, "oauthFlowId": "flow-1"}
    )
    await runtime._answer_open_external_url(6, _lazy("flow-2"))

    assert _frames(runtime, "s2") == []


async def _two_running_chats(monkeypatch) -> AcpRuntime:
    """Two dashboard chats run a turn and hold ``remote``; main's rule cannot tell them apart.
    chat-1's turn is a person's and older, so every tie goes to it."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    for n, session_id in enumerate(("s1", "s2"), 41):
        _turn_running(runtime, session_id, n)
        _dashboard_chat(runtime, session_id)
        kas_mcp_lazy_sign_in_fabric.note_turn(runtime, session_id, person=session_id == "s1")
    return runtime


def _shown_in(runtime: AcpRuntime) -> dict[str, int]:
    return {sid: len(_frames(runtime, sid)) for sid in runtime._session_queues}


@pytest.mark.asyncio
@pytest.mark.parametrize("caller", ["s1", "s2"])
async def test_the_chat_that_called_gets_the_link_not_another_running_one(
    runtime_fabric_on, monkeypatch, caller
):
    """Each chat has a connection of its own: the other's card would leave the call held."""
    runtime = await _two_running_chats(monkeypatch)
    other = {"s1": "s2", "s2": "s1"}[caller]
    _calls(runtime, other, server="another")
    _calls(runtime, caller)

    await _shown(runtime, monkeypatch, "flow-1")

    assert _shown_in(runtime) == {caller: 1, other: 0}
    assert not kas_mcp_lazy_sign_in_fabric.might_wait(runtime, other, caller, "remote")


@pytest.mark.asyncio
async def test_the_reader_loop_gives_the_link_to_the_session_whose_call_it_read(
    runtime_fabric_on, monkeypatch
):
    """The engine's own stream: chat-2's call is announced, then the link names no session."""
    runtime = await _two_running_chats(monkeypatch)
    replies = _answers(runtime, monkeypatch)
    stdout = asyncio.StreamReader()
    runtime._process = SimpleNamespace(returncode=None, pid=_PIDS[0], stdout=stdout)
    call = {
        "sessionUpdate": "tool_call",
        "toolCallId": "call-1",
        "title": "@remote/echo",
        "status": "pending",
        "_meta": {"kiro": {"serverName": "remote", "toolOrigin": "client"}},
    }
    for frame in (
        {"method": "session/update", "params": {"sessionId": "s2", "update": call}},
        {"id": 5, "method": "_kiro/openExternalUrl", "params": _lazy()},
    ):
        stdout.feed_data(json.dumps({"jsonrpc": "2.0", **frame}).encode() + b"\n")
    reader = asyncio.ensure_future(runtime._reader_loop())
    try:
        await async_wait_until(lambda: replies)
    finally:
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)

    assert replies == [("result", 5, {"success": True})]
    links = {
        sid: [f.method for f in _frames(runtime, sid) if f.method == METHOD_MCP_OAUTH_REQUEST]
        for sid in ("s1", "s2")
    }
    assert links == {"s1": [], "s2": [METHOD_MCP_OAUTH_REQUEST]}


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["finished", "earlier-turn", "waits-for-approval"])
async def test_a_call_that_met_no_401_does_not_take_the_link(runtime_fabric_on, monkeypatch, why):
    runtime = await _two_running_chats(monkeypatch)
    _calls(runtime, "s1", status="pending" if why == "waits-for-approval" else "in_progress")
    if why == "finished":
        _calls(runtime, "s1", kind="tool_call_update", status="completed")
    elif why == "earlier-turn":
        _turn_answered(runtime, 41)
        _turn_running(runtime, "s1", 51)
    _calls(runtime, "s2")

    await _shown(runtime, monkeypatch, "flow-1")

    assert _shown_in(runtime) == {"s1": 0, "s2": 1}


@pytest.mark.asyncio
@pytest.mark.parametrize(("ran_for", "first"), [(1.0, "s1"), (60.0, "s2")])
async def test_two_calls_get_a_card_each_the_one_that_may_have_met_the_401_first(
    runtime_fabric_on, monkeypatch, ran_for, first
):
    """Calls sent within seconds are linked in the order they were sent. One that has run for a
    minute with no link met no 401 then, so a new link is the newer call's."""
    now = [100.0]
    monkeypatch.setattr(kas_mcp_open_calls_fabric, "_clock", lambda: now[0])
    runtime = await _two_running_chats(monkeypatch)
    _calls(runtime, "s1")
    now[0] += ran_for
    _calls(runtime, "s2")
    second = {"s1": "s2", "s2": "s1"}[first]
    might_wait = kas_mcp_lazy_sign_in_fabric.might_wait

    await _shown(runtime, monkeypatch, "flow-1")

    assert _shown_in(runtime) == {first: 1, second: 0}
    assert might_wait(runtime, second, first, "remote")
    await _shown(runtime, monkeypatch, "flow-2")
    assert _shown_in(runtime) == {first: 0, second: 1}
    assert not might_wait(runtime, second, first, "remote"), "it has a card of its own"


@pytest.mark.asyncio
async def test_a_call_passed_over_waits_no_more_once_it_returns(runtime_fabric_on, monkeypatch):
    runtime = await _two_running_chats(monkeypatch)
    _calls(runtime, "s1")
    _calls(runtime, "s2")
    await _shown(runtime, monkeypatch, "flow-1")

    _calls(runtime, "s2", kind="tool_call_update", status="failed")

    assert not kas_mcp_lazy_sign_in_fabric.might_wait(runtime, "s2", "s1", "remote")


@pytest.mark.asyncio
async def test_a_call_whose_server_the_engine_did_not_name_falls_back_to_the_running_chats(
    runtime_fabric_on, monkeypatch
):
    """The person's turn gets the card, and the other chat is one it may be for."""
    runtime = await _two_running_chats(monkeypatch)
    _calls(runtime, "s2", server="")

    await _shown(runtime, monkeypatch, "flow-1")

    assert _shown_in(runtime) == {"s1": 1, "s2": 0}
    assert kas_mcp_lazy_sign_in_fabric.might_wait(runtime, "s2", "s1", "remote")


@pytest.mark.asyncio
async def test_a_workflow_steps_call_is_its_runs_chats(runtime_fabric_on, monkeypatch):
    runtime = await _two_running_chats(monkeypatch)
    runtime._announced_children["step-1"] = "s2"
    _calls(runtime, "step-1")

    await _shown(runtime, monkeypatch, "flow-1")

    assert _shown_in(runtime) == {"s1": 0, "s2": 1}


@pytest.mark.asyncio
async def test_a_views_call_from_an_idle_chat_draws_the_card_there(runtime_fabric_on, monkeypatch):
    """chat-1's turn runs and holds the server; the app view that called is chat-2's."""
    runtime = await _two_running_chats(monkeypatch)
    _turn_answered(runtime, 42)
    drawn = _dashboard_chat(runtime, "s2")
    answer: asyncio.Future[dict] = asyncio.get_running_loop().create_future()

    async def send(method, params):
        return answer

    monkeypatch.setattr(runtime, "send_request_for_answer", send)
    channel = kas_mcp_apps.AppChannel(runtime, "s2")
    await channel.send_for_answer(
        kas_mcp_apps.METHOD_KAS_MCP_CALL_TOOL, {"sessionId": "s2", "serverName": "remote"}
    )

    await _shown(runtime, monkeypatch, "flow-1")

    assert [frame.params["sessionId"] for frame in drawn] == ["s2"]
    assert _frames(runtime, "s1") == []
    answer.set_result({})
    await asyncio.sleep(0)
    assert kas_mcp_open_calls_fabric.callers(runtime, "remote") == []


@pytest.mark.asyncio
async def test_a_sub_agents_call_goes_to_a_chat_that_draws_cards(runtime_fabric_on, monkeypatch):
    runtime = await _two_running_chats(monkeypatch)
    runtime._mcp_consent_hooks.pop("s2")
    _calls(runtime, "s2")

    await _shown(runtime, monkeypatch, "flow-1")

    assert _shown_in(runtime) == {"s1": 1, "s2": 0}


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [[], {}, {"nested": []}, 7, None])
@pytest.mark.parametrize("field", ["sessionUpdate", "toolCallId", "status", "_meta"])
async def test_a_call_frame_with_a_field_of_another_type_never_raises(
    runtime_fabric_on, monkeypatch, field, bad
):
    """The reader serves every chat of the engine, so one odd frame must not end it."""
    runtime = await _two_running_chats(monkeypatch)
    update = {
        "sessionUpdate": "tool_call",
        "toolCallId": "call-1",
        "status": "in_progress",
        "_meta": {"kiro": {"serverName": "remote"}},
        field: bad,
    }

    kas_mcp_open_calls_fabric.note_frame(runtime, "s2", {"update": update})
    _calls(runtime, "s1", "call-2")

    expected = ["s1"] if field != "status" else ["s1", "s2"]
    assert kas_mcp_open_calls_fabric.callers(runtime, "remote") == expected


@pytest.mark.asyncio
async def test_the_open_calls_of_an_engine_are_bounded(runtime_fabric_on, monkeypatch):
    monkeypatch.setattr(kas_mcp_open_calls_fabric, "_CALLS_CAP", 2)
    runtime = await _two_running_chats(monkeypatch)
    for n in range(4):
        _calls(runtime, "s1", f"call-{n}")

    assert len(kas_mcp_open_calls_fabric._CALLS[runtime]) == 2


@pytest.mark.asyncio
async def test_of_two_running_holders_the_dashboard_chat_gets_the_link(
    runtime_fabric_on, monkeypatch
):
    """A person's chat and that chat's worker both run: the card goes where it is seen."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "work:item-1"), (key, "dashboard:chat-2"))
    _turn_running(runtime, "s1", 41)
    _turn_running(runtime, "s2", 42)
    _dashboard_chat(runtime, "s2")
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    assert [f.params["sessionId"] for f in _frames(runtime, "s2")] == ["s2"]
    assert _frames(runtime, "s1") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("person", ["s1", "s2"])
async def test_rf_row_32_of_two_dashboard_chats_the_persons_turn_gets_the_link(
    runtime_fabric_on, monkeypatch, person
):
    """A ledger worker is a dashboard chat too, so both have a consent hook: the card goes
    to the chat a person is running a turn in, whichever turn the engine was sent first."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    for n, session_id in enumerate(("s1", "s2")):
        kas_mcp_lazy_sign_in_fabric.note_turn(runtime, session_id, person=session_id == person)
        _turn_running(runtime, session_id, 41 + n)
        _dashboard_chat(runtime, session_id)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    other = "s2" if person == "s1" else "s1"
    assert [f.params["sessionId"] for f in _frames(runtime, person)] == [person]
    assert _frames(runtime, other) == []


@pytest.mark.asyncio
async def test_rf_row_58_a_link_no_chat_would_draw_goes_to_the_latest_persons_chat(
    runtime_fabric_on, monkeypatch
):
    """Only a sub-agent (no chat draws its card) runs a turn on the server: the card goes
    to an idle dashboard chat that holds it, the one a person used last, and is drawn at
    once. A chat an automation ran later and one without the server are passed over."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(
        ("sub", ["remote"]),
        ("s1", ["remote"]),
        ("s2", ["remote"]),
        ("s3", ["other"]),
        ("s4", ["remote"]),
    )
    key = _key()
    await _place(monkeypatch, runtime, *((key, f"dashboard:chat-{n}") for n in range(4)))
    drawn = {sid: _dashboard_chat(runtime, sid) for sid in ("s1", "s2", "s3", "s4")}
    for session_id, person in (("s1", True), ("s2", True), ("s3", True), ("s4", False)):
        kas_mcp_lazy_sign_in_fabric.note_turn(runtime, session_id, person=person)
    _turn_running(runtime, "sub", 41)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    assert {sid: len(frames) for sid, frames in drawn.items()} == {
        "s1": 0,
        "s2": 1,
        "s3": 0,
        "s4": 0,
    }
    assert _frames(runtime, "sub") == []


@pytest.mark.asyncio
async def test_a_running_session_whose_servers_are_unknown_is_not_picked(
    runtime_fabric_on, monkeypatch
):
    """A running turn on a session with no report is in the same pool: the holder whose
    report has the server gets the link, even though that turn started later."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)
    runtime._session_queues["s3"] = asyncio.Queue()
    _turn_running(runtime, "s3", 40)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    assert [f.params["sessionId"] for f in _frames(runtime, "s2")] == ["s2"]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s3") == []


@pytest.mark.asyncio
async def test_a_lone_running_session_that_may_hold_the_server_keeps_mains_refusal(
    runtime_fabric_on, monkeypatch
):
    """Only a session whose report has not heard from the host runs: it is not shown to
    hold the server, and the idle holder's turn did not meet the 401."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]))
    runtime._session_queues["s2"] = asyncio.Queue()
    runtime._open_mcp_report("s2", [{"name": "remote"}])
    key = _key()
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    _turn_running(runtime, "s2", 41)
    assert runtime._mcp_reports()["s2"].server_claim("remote") == "maybe"
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_a_registration_lease_beside_a_sharing_lease_keeps_mains_refusal(
    runtime_fabric_on, monkeypatch
):
    """One lease names the pool, another only the runtime: the second proves no scope."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    await _place(monkeypatch, runtime, (_key(), "dashboard:chat-1"), (runtime, "dashboard:chat-2"))
    _turn_running(runtime, "s2", 41)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_a_trust_scope_that_names_no_pool_keeps_mains_refusal(runtime_fabric_on, monkeypatch):
    """Every lease shares one scope, but that scope's pool is empty."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch, _key(""))
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


_UNSEEN = "a session this runtime cannot see may hold that MCP server"
_CHILD = "another session's child session may hold that MCP server"


def _unseen_or_child(runtime: AcpRuntime, shape: str) -> str:
    """Make main's rule refuse a lone holder for *shape*; returns main's words."""
    if shape == "unseen":
        runtime._session_inits_in_flight = 1
        return _UNSEEN
    runtime._announced_children = {"child-1": "s1"}
    return _CHILD


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["unseen", "child"])
async def test_one_pool_lifts_mains_unseen_and_child_session_refusals(
    runtime_fabric_on, monkeypatch, shape
):
    """s2 alone holds the server, but main refuses it because a session it cannot see
    (a start in flight) or a child of another session might hold it too. On an engine
    every lease of which is in one pool, those sessions are in that pool, so the
    running holder gets the link; with no running holder main's words stay."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["other"]), ("s2", ["remote"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    words = _unseen_or_child(runtime, shape)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy("flow-idle"))
    _turn_running(runtime, "s2", 41)
    await runtime._answer_open_external_url(6, _lazy("flow-running"))

    assert replies == [("error", 5, words), ("result", 6, {"success": True})]
    assert [f.params["sessionId"] for f in _frames(runtime, "s2")] == ["s2"]
    assert _frames(runtime, "s1") == []


@pytest.mark.asyncio
async def test_a_re_sent_link_stays_with_the_session_it_first_went_to(
    runtime_fabric_on, monkeypatch
):
    """The engine re-sends flow-1's link after s2's turn ended and s1's began: it
    replaces s2's card instead of opening a second one in s1, whose card could not
    finish the sign-in s2's started. Once s2 has left, the flow is picked again."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)
    replies = _answers(runtime, monkeypatch)
    await runtime._answer_open_external_url(5, _lazy())
    assert [f.params["sessionId"] for f in _frames(runtime, "s2")] == ["s2"]
    _turn_answered(runtime, 41)
    _turn_running(runtime, "s1", 42)
    second = _URL.replace("lazy-1", "lazy-2")

    await runtime._answer_open_external_url(6, _lazy(url=second))

    [frame] = _frames(runtime, "s2")
    assert frame.params == {
        "sessionId": "s2",
        "serverName": "remote",
        "oauthUrl": second,
        REPLACES_LINK: True,
    }
    assert _frames(runtime, "s1") == []

    runtime.unregister_session("s2")
    # A new session registered under the same id is not the one the link went to.
    runtime._session_queues["s2"] = asyncio.Queue()
    runtime._open_mcp_report("s2", [{"name": "remote"}])
    runtime._fold_mcp_frame(
        "s2",
        JsonRpcMessage(
            method=METHOD_KAS_MCP_STATUS,
            params={"sessionId": "s2", "servers": [{"name": "remote", "status": "connected"}]},
        ),
    )
    third = _URL.replace("lazy-1", "lazy-3")
    await runtime._answer_open_external_url(7, _lazy(url=third))

    assert replies == [("result", n, {"success": True}) for n in (5, 6, 7)]
    [moved] = _frames(runtime, "s1")
    assert moved.params["sessionId"] == "s1" and moved.params["oauthUrl"] == third
    assert _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_a_re_sent_link_once_a_second_scope_leases_the_engine_is_refused(
    runtime_fabric_on, monkeypatch
):
    """The flow's session still lives, but the leases now name two scopes."""
    _shared_crew(monkeypatch, True)
    runtime = await _two_chats_one_running(monkeypatch)
    replies = _answers(runtime, monkeypatch)
    await runtime._answer_open_external_url(5, _lazy())
    assert len(_frames(runtime, "s2")) == 1
    await _place(
        monkeypatch,
        runtime,
        (_key(), "dashboard:chat-1"),
        (_key("gen-alone-2"), "dashboard:chat-2"),
    )

    await runtime._answer_open_external_url(6, _lazy(url=_URL.replace("lazy-1", "lazy-2")))

    assert replies == [("result", 5, {"success": True}), ("error", 6, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_a_name_the_report_would_cut_keeps_mains_refusal(runtime_fabric_on, monkeypatch):
    """A name at the report's cap may match another server's cut name: as main, refused."""
    _shared_crew(monkeypatch, False)
    at_cap = "r" * 128
    runtime = _runtime(("s1", ["remote"]), ("s2", [at_cap + "-other"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    _turn_running(runtime, "s2", 41)
    assert runtime._mcp_reports()["s2"].server_claim(at_cap) == "held"
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, {**_lazy(), "serverName": at_cap})

    assert replies == [("error", 5, "the MCP server name is not a plain name")]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_another_sessions_explicit_sign_in_still_refuses_the_link(
    runtime_fabric_on, monkeypatch
):
    """The slot rule after the holder is found is main's: s1's own sign-in owns the link."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)
    runtime._mcp_sign_in = ("s1", "remote")
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_a_lone_holder_is_still_found_by_mains_rule(runtime_fabric_on, monkeypatch):
    """The engine's other chat holds no such server: main's answer, no turn needed."""
    _shared_crew(monkeypatch, True)
    runtime = _runtime(("s1", ["other"]), ("s2", ["remote"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    assert [f.params["sessionId"] for f in _frames(runtime, "s2")] == ["s2"]


# ── a re-sign-in that did not finish (N1b) ──────────────────────────────────


@pytest.mark.asyncio
async def test_an_engine_whose_re_sign_in_did_not_finish_takes_no_new_chat(
    runtime_fabric_on, monkeypatch
):
    """The real-machine failure: the AS restarted and forgot the client the engine
    registered, so the link chat-2 was shown is refused at the AS and the engine's wait
    ends without a sign-in. The engine keeps that client, so a new chat placed there
    would be shown the same refused link: it founds its own engine, which registers
    again. Both chats already there stay."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    key = _key()
    table = await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    _turn_running(runtime, "s2", 41)
    replies = _answers(runtime, monkeypatch)
    await runtime._answer_open_external_url(5, _lazy())
    assert replies == [("result", 5, {"success": True})]
    _frames(runtime, "s2")

    await settle_mid_session_sign_in(
        runtime, {"serverName": "remote", "success": False, "oauthFlowId": "flow-1"}
    )

    [ended] = _frames(runtime, "s2")
    assert ended.method == METHOD_MCP_SERVER_INIT_FAILURE
    assert ended.params == {
        "sessionId": "s2",
        "serverName": "remote",
        "error": "sign-in did not finish; open a new chat to sign in",
    }
    assert table.leases_on_runtime(runtime) == 2
    joined, placed = await _new_chat(table, key)
    assert joined is False and placed is not runtime


@pytest.mark.asyncio
async def test_a_finished_re_sign_in_keeps_the_engine_open_to_new_chats(
    runtime_fabric_on, monkeypatch
):
    """The sign-in finished: the engine's connection works, so a new chat joins it."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)
    table = runtime_ownership.table()
    _answers(runtime, monkeypatch)
    await runtime._answer_open_external_url(5, _lazy())

    await settle_mid_session_sign_in(
        runtime, {"serverName": "remote", "success": True, "oauthFlowId": "flow-1"}
    )

    assert await _new_chat(table, _key()) == (True, runtime)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("flow", "ended"),
    [
        ("flow-1", {"serverName": "remote", "success": False, "oauthFlowId": "flow-1"}),
        ("flow-1", {"serverName": "remote", "oauthFlowId": "flow-1"}),
        ("", {"serverName": "remote", "success": False}),
    ],
    ids=["refused", "no-success-field", "no-id"],
)
async def test_a_shown_sign_in_that_ends_without_success_once_closes_the_engine(
    runtime_fabric_on, monkeypatch, flow, ended
):
    """Crew never sees why a sign-in did not finish (the refusal reaches the person's
    browser, not Crew), so one end without ``success: true`` of a link a chat was shown
    is enough."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)
    table = runtime_ownership.table()
    await _shown(runtime, monkeypatch, flow)

    await settle_mid_session_sign_in(runtime, ended)

    assert table.leases_on_runtime(runtime) == 2
    joined, placed = await _new_chat(table, _key())
    assert joined is False and placed is not runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["unknown-flow", "refused-link", "session-left", "ended-twice"])
async def test_a_sign_in_end_no_chat_was_shown_leaves_the_engine_open(
    runtime_fabric_on, monkeypatch, case
):
    """An end that matches no link a live session was shown says nothing about the
    client the engine registered: a new chat still joins the engine."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)
    table = runtime_ownership.table()
    flow = "flow-1"
    if case == "refused-link":
        # No holder's turn runs, so Crew refuses the link and no chat gets a card.
        _turn_answered(runtime, 41)
        replies = _answers(runtime, monkeypatch)
        await runtime._answer_open_external_url(5, _lazy())
        assert replies == [("error", 5, _TWO_HOLD)]
    elif case == "ended-twice":
        await _shown(runtime, monkeypatch, flow)
        await settle_mid_session_sign_in(
            runtime, {"serverName": "remote", "success": True, "oauthFlowId": flow}
        )
    else:
        await _shown(runtime, monkeypatch, flow)
        if case == "unknown-flow":
            flow = "flow-unknown"
        else:
            # The session the link went to left; one registered since under its id
            # was shown nothing.
            runtime._session_queues["s2"] = asyncio.Queue()

    await settle_mid_session_sign_in(
        runtime, {"serverName": "remote", "success": False, "oauthFlowId": flow}
    )

    assert await _new_chat(table, _key()) == (True, runtime)


@pytest.mark.asyncio
async def test_the_failed_sign_in_close_counts_once_as_a_sign_in_reclaim(
    runtime_fabric_on, monkeypatch
):
    """The close is a drain like the others, so it counts in ``chat_runtime_share.reclaimed``
    (``sign_in``); a second failed end on the engine already closed counts nothing."""
    from kiro_crew.metrics import chat_runtime_share as crs

    counted: list[dict] = []
    monkeypatch.setattr(
        crs,
        "emit_counter",
        lambda name, attrs: counted.append(attrs) if name == crs.RECLAIMED else None,
    )
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)

    for flow in ("flow-1", "flow-2"):
        await _shown(runtime, monkeypatch, flow)
        await settle_mid_session_sign_in(
            runtime, {"serverName": "remote", "success": False, "oauthFlowId": flow}
        )

    assert counted == [{"reason": "sign_in"}]


@pytest.mark.asyncio
async def test_a_failed_sign_in_end_closes_only_the_engine_that_sent_it(
    runtime_fabric_on, monkeypatch
):
    """Another engine of the same key stays open: only this one kept the stale client."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)
    table = runtime_ownership.table()
    other = _runtime(("s9", ["remote"]))
    other._process = SimpleNamespace(returncode=None, pid=_PIDS[2])

    async def spawn_other() -> AcpRuntime:
        return other

    # The same session key twice may not share one engine, so this founds a second one.
    second = await table.acquire(_key(), "dashboard:chat-2", spawn_other, cap=8)
    assert second.runtime is other and second.joined is False

    await _shown(other, monkeypatch, "flow-1")
    await settle_mid_session_sign_in(
        other, {"serverName": "remote", "success": False, "oauthFlowId": "flow-1"}
    )

    assert [entry.closed for entry in table._entries if entry.runtime is other] == [True]
    assert await _new_chat(table, _key()) == (True, runtime)


@pytest.mark.asyncio
async def test_a_malformed_sign_in_end_changes_nothing(runtime_fabric_on, monkeypatch):
    """Params that are not an object end no sign-in and close nothing."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)
    table = runtime_ownership.table()

    await settle_mid_session_sign_in(runtime, ["remote", False])

    assert await _new_chat(table, _key()) == (True, runtime)


# ── switch off ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_off_two_holders_on_one_pool_engine_are_refused_as_on_main(monkeypatch):
    """Off, main's rule alone: refused with main's reason, and the fabric is never asked."""
    from kiro_crew.edition_locks import runtime_fabric_on

    # A gateway started off, also in a lane that starts every test on.
    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert runtime_fabric_on() is False
    stub = ModuleType(_FABRIC)

    def asked(*_args, **_kwargs):
        raise AssertionError("the fabric was asked with the switch off")

    stub.turn_holder = asked  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, _FABRIC, stub)
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    table = runtime_ownership.RuntimeOwnership()
    monkeypatch.setattr(runtime_ownership, "table", lambda: table)

    async def spawn() -> AcpRuntime:
        return runtime

    for session_key in ("dashboard:chat-1", "dashboard:chat-2"):
        await table.acquire(_key(), session_key, spawn, cap=8)
    _turn_running(runtime, "s2", 41)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["unseen", "child"])
async def test_off_the_unseen_and_child_session_refusals_stand_as_on_main(monkeypatch, shape):
    """Off, the running lone holder is still refused with main's words."""
    from kiro_crew.edition_locks import runtime_fabric_on

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert runtime_fabric_on() is False
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["other"]), ("s2", ["remote"]))
    await _place(monkeypatch, runtime, (_key(), "dashboard:chat-1"), (_key(), "dashboard:chat-2"))
    words = _unseen_or_child(runtime, shape)
    _turn_running(runtime, "s2", 41)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, words)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["remote", "second"])
async def test_a_card_left_beside_a_finished_sign_in_of_its_server_closes_nothing(
    runtime_fabric_on, monkeypatch, other
):
    """Each chat has a connection of its own, so two calls open two sign-ins. The person
    finishes one: its server knows the engine's client, and the other card's end says only
    that nobody used it. A finished sign-in of another server clears nothing."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote", "second"]), ("s2", ["remote", "second"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    _turn_running(runtime, "s1", 41)
    _turn_running(runtime, "s2", 42)
    _answers(runtime, monkeypatch)
    await runtime._answer_open_external_url(5, _lazy("flow-1"))
    await runtime._answer_open_external_url(6, {**_lazy("flow-2"), "serverName": other})
    closed: list[object] = []
    monkeypatch.setattr(
        runtime_ownership.table(),
        "close_runtimes_to_joins",
        lambda _which: closed.append(1) or 1,
    )

    for flow_id, server, success in (("flow-2", other, True), ("flow-1", "remote", False)):
        await settle_mid_session_sign_in(
            runtime, {"serverName": server, "success": success, "oauthFlowId": flow_id}
        )

    assert closed == ([] if other == "remote" else [1])


@pytest.mark.asyncio
async def test_off_a_sign_in_that_did_not_finish_leaves_the_engine_open_as_on_main(monkeypatch):
    """Off, the end only closes the chat's card (main's frame): the engine stays open to
    joins in main's own table, and the fabric is never asked."""
    from kiro_crew.edition_locks import runtime_fabric_on

    monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "0")
    assert runtime_fabric_on() is False
    stub = ModuleType(_FABRIC)

    def asked(*_args, **_kwargs):
        raise AssertionError("the fabric was asked with the switch off")

    stub.turn_holder = asked  # type: ignore[attr-defined]
    stub.close_after_failed_sign_in = asked  # type: ignore[attr-defined]
    stub.signed_in = asked  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, _FABRIC, stub)
    runtime = _runtime(("s1", ["other"]), ("s2", ["remote"]))
    table = runtime_ownership.RuntimeOwnership()
    monkeypatch.setattr(runtime_ownership, "table", lambda: table)

    async def spawn() -> AcpRuntime:
        return runtime

    for session_key in ("dashboard:chat-1", "dashboard:chat-2"):
        await table.acquire(_key(), session_key, spawn, cap=8)
    replies = _answers(runtime, monkeypatch)
    await runtime._answer_open_external_url(5, _lazy())
    assert replies == [("result", 5, {"success": True})]
    _frames(runtime, "s2")

    await settle_mid_session_sign_in(
        runtime, {"serverName": "remote", "success": False, "oauthFlowId": "flow-1"}
    )

    assert [f.method for f in _frames(runtime, "s2")] == [METHOD_MCP_SERVER_INIT_FAILURE]
    assert await _new_chat(table, _key()) == (True, runtime)
