"""A mid-session MCP sign-in on an engine two chats of one person share, switch on.

With the runtime fabric on, chats share one KAS engine by default, keyed to one trust
scope (``chat_runtime_sharing_fabric.ChatRuntimeKey``). Two chats that both hold an
OAuth-gated remote server are then common, and when the authorization server forgets
its tokens the engine opens a mid-session sign-in (``_kiro/openExternalUrl`` with
``serverName``, ``oauthCompletion: 'notification'``) that names no session. Main's rule
(``kas_mcp_lazy_sign_in.lone_holder``) refuses it because more than one session holds
the server, so the chat that needs it gets no card and its tool call fails. These tests
pin that, switch on, the link goes to the one holder whose turn is running when every
lease on the engine is one person's, that every other shape keeps main's refusal, and
that with the switch off nothing changes.
"""

from __future__ import annotations

import asyncio
import sys
from types import ModuleType, SimpleNamespace

import pytest

from kiro_crew import runtime_ownership
from kiro_crew.acp.chat_runtime_sharing_fabric import POOL_PRINCIPAL, ChatRuntimeKey
from kiro_crew.acp.kas_mcp_lazy_sign_in import REPLACES_LINK, settle_mid_session_sign_in
from kiro_crew.acp.runtime import AcpRuntime
from kiro_crew.acp.types import (
    ACP_BACKEND_KAS,
    METHOD_KAS_MCP_STATUS,
    METHOD_MCP_OAUTH_REQUEST,
    METHOD_MCP_SERVER_INITIALIZED,
    JsonRpcMessage,
)
from kiro_crew.runtime_ownership_leases_fabric import FabricRuntimeOwnership

_URL = "https://auth.example.com/authorize?state=lazy-1"
_TWO_HOLD = "more than one session may hold that MCP server"
_FABRIC = "kiro_crew.acp.kas_mcp_lazy_sign_in_fabric"


def _runtime(*holders: tuple[str, list[str]]) -> AcpRuntime:
    """A live KAS runtime with one registered session per (session id, servers it holds)."""
    runtime = AcpRuntime(acp_backend=ACP_BACKEND_KAS)
    runtime._process = SimpleNamespace(returncode=None, pid=424242)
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


def _key(person: str = "alice") -> ChatRuntimeKey:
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
        trust_scope=(person, "", ""),
    )


async def _place(monkeypatch, runtime: AcpRuntime, *placements: tuple[object, str]) -> None:
    """Take one lease per (key, session key) on *runtime* in a fresh fabric table."""
    table = FabricRuntimeOwnership()
    monkeypatch.setattr(runtime_ownership, "table", lambda: table)

    async def spawn() -> AcpRuntime:
        return runtime

    for key, session_key in placements:
        placed = await table.acquire(key, session_key, spawn, cap=8)
        assert placed.runtime is runtime


def _answers(runtime: AcpRuntime, monkeypatch) -> list[tuple]:
    answers: list[tuple] = []

    async def send_response(request_id, result):
        answers.append(("result", request_id, result))

    async def send_error(request_id, code, message):
        answers.append(("error", request_id, message))

    monkeypatch.setattr(runtime, "send_response", send_response)
    monkeypatch.setattr(runtime, "send_error", send_error)
    return answers


def _lazy(flow: str = "flow-1") -> dict:
    return {
        "url": _URL,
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


# ── switch on ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_running_chat_gets_the_link_on_an_engine_one_person_shares(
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
async def test_the_pool_of_a_gateway_only_its_owner_reaches_is_one_person(
    runtime_fabric_on, monkeypatch
):
    """People not isolated because Shared Crew is off: every lease is the owner's."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch, _key(POOL_PRINCIPAL))
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("result", 5, {"success": True})]
    assert [f.params["sessionId"] for f in _frames(runtime, "s2")] == ["s2"]


@pytest.mark.asyncio
@pytest.mark.parametrize("shared_crew", [True, None], ids=["shared-crew-on", "unreadable"])
async def test_a_pool_other_people_may_reach_keeps_mains_refusal(
    runtime_fabric_on, monkeypatch, shared_crew
):
    """Isolation turned off while Shared Crew lets others in: the pool may be two people."""
    from kiro_crew.shared_crew import preview

    if shared_crew is None:

        def unreadable() -> bool:
            raise OSError("keystone unreadable")

        monkeypatch.setattr(preview, "preview_enabled", unreadable)
    else:
        _shared_crew(monkeypatch, shared_crew)
    runtime = await _two_chats_one_running(monkeypatch, _key(f"{POOL_PRINCIPAL}#app:notes"))
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_two_people_on_one_engine_keep_mains_refusal(runtime_fabric_on, monkeypatch):
    """Leases under two trust scopes on one process: the link may be the other person's."""
    _shared_crew(monkeypatch, True)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    await _place(
        monkeypatch,
        runtime,
        (_key("alice"), "dashboard:chat-1"),
        (_key("bob"), "dashboard:chat-2"),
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
@pytest.mark.parametrize("running", [(), ("s1", "s2")], ids=["no-turn-runs", "both-turns-run"])
async def test_no_single_running_holder_keeps_mains_refusal(
    runtime_fabric_on, monkeypatch, running
):
    """No turn runs (a view's call between turns) or two do: which one met the 401 is unknown."""
    _shared_crew(monkeypatch, False)
    runtime = _runtime(("s1", ["remote"]), ("s2", ["remote"]))
    key = _key()
    await _place(monkeypatch, runtime, (key, "dashboard:chat-1"), (key, "dashboard:chat-2"))
    for req_id, session_id in enumerate(running, start=41):
        _turn_running(runtime, session_id, req_id)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert replies == [("error", 5, _TWO_HOLD)]
    assert _frames(runtime, "s1") == [] and _frames(runtime, "s2") == []


@pytest.mark.asyncio
async def test_a_running_session_whose_servers_are_unknown_keeps_mains_refusal(
    runtime_fabric_on, monkeypatch
):
    """A second running turn on a session with no report may be the one that met the 401."""
    _shared_crew(monkeypatch, False)
    runtime = await _two_chats_one_running(monkeypatch)
    runtime._session_queues["s3"] = asyncio.Queue()
    _turn_running(runtime, "s3", 42)
    replies = _answers(runtime, monkeypatch)

    await runtime._answer_open_external_url(5, _lazy())

    assert [kind for kind, _id, _msg in replies] == ["error"]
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


# ── switch off ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_off_two_holders_on_one_person_engine_are_refused_as_on_main(monkeypatch):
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
