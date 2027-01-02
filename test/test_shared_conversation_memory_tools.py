"""The memory tools of a conversation that others read answer as its prompt does.

``is_shared_session_key`` decides what goes into the prompt of a group's or a channel
guest's conversation. ``dashboard/shared_conversation.py`` asks it for the tools that
return the same material. This file imports nothing the fix adds at module level, so on
a tree without it the tests fail on an assertion.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard import shared_turn
from kiro_crew.messaging.dispatch import TOOLLESS_TURN_AGENT, is_shared_session_key

SPACE = "webex:kirocrew:forum:space:R1"
SHARED = [
    SPACE,
    "webex:shop-helper:forum:space:R1:gen2",
    "feishu:kirocrew:forum:oc_1",
    "whatsapp:kirocrew:forum:1-2@g.us",
    f"wecom:{TOOLLESS_TURN_AGENT}:direct:guest-1",
]
#: The owner's chats, a Bot's own chat, a job, and groups whose prompt carries the context.
OTHERS = [
    "dashboard:chat-1",
    "dashboard:member-helper",
    "webex:kirocrew:direct:ann@example.com",
    "whatsapp:kirocrew:direct:1",
    "slack:1700000000.000100",
    "discord:kirocrew:group:9",
    "telegram:kirocrew:forum:-100:5",
    "cron:job-1",
]
READS = [
    ("GET", "/api/memory/recall?q=x"),
    ("GET", "/api/memory/recall?mode=open&id=key:a.b"),
    ("GET", "/api/lessons"),
    ("HEAD", "/api/lessons"),
    ("POST", "/api/sessions/summarize"),
    ("GET", "/api/crew-sessions/list"),
    ("GET", "/api/crew-sessions/search"),
    ("GET", "/api/crew-sessions/read"),
]
CODE = "shared_conversation"


@pytest.fixture(autouse=True)
def audit(_floor_monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """The audit log that both modules write to."""
    log = MagicMock()
    _floor_monkeypatch.setattr(shared_turn, "sel", lambda: log)
    try:
        from kiro_crew.dashboard import shared_conversation
    except ImportError:  # a tree without the fix
        return log
    _floor_monkeypatch.setattr(shared_conversation, "sel", lambda: log)
    return log


def _app(
    *, internal: bool = True, attested: bool = True, answer: dict | None = None
) -> web.Application:
    @web.middleware
    async def _auth(request: web.Request, handler: Any) -> web.StreamResponse:
        if internal:
            request["internal_auth"] = True
            request["peer_verified"] = attested
        return await handler(request)

    async def _ok(_request: web.Request) -> web.Response:
        return web.json_response(answer or {"ok": True})

    app = web.Application(
        middlewares=[
            shared_turn.shared_turn_arrival_middleware,
            _auth,
            shared_turn.shared_turn_owner_data_middleware,
        ]
    )
    app.router.add_post(shared_turn.HISTORY_ACCESS_PATH, shared_turn.api_history_access)
    app.router.add_route("*", "/{tail:.*}", _ok)
    return app


async def _status(app: web.Application, method: str, path: str, **headers: str) -> int:
    async with TestClient(TestServer(app)) as client:
        return (await client.request(method, path, headers=headers)).status


@pytest.mark.asyncio
@pytest.mark.parametrize("key", SHARED + OTHERS)
async def test_a_memory_read_follows_the_rule_of_the_prompt(key: str) -> None:
    from kiro_crew.context_assembly.inclusion import _agent_includes_cross_session_context

    in_prompt = _agent_includes_cross_session_context(None, None, key)
    assert in_prompt is (key in OTHERS)
    app = _app()
    async with TestClient(TestServer(app)) as client:
        for method, path in READS:
            resp = await client.request(method, path, headers={"X-Session-Key": key})
            assert (resp.status == 200) is in_prompt, (method, path)


@pytest.mark.asyncio
async def test_the_answer_is_one_sentence_with_a_code() -> None:
    from kiro_crew.dashboard.shared_conversation import SHARED_CONVERSATION_NOTICE

    async with TestClient(TestServer(_app())) as client:
        resp = await client.get("/api/lessons", headers={"X-Session-Key": SPACE})
        assert resp.status == 403
        assert await resp.json() == {"error": SHARED_CONVERSATION_NOTICE, "code": CODE}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "method, path",
    [
        ("POST", "/api/lessons"),
        ("PATCH", "/api/lessons"),
        ("DELETE", "/api/lessons"),
        ("GET", "/api/artifacts"),
        ("GET", "/api/session-ledger"),
        ("POST", "/api/crons/tools"),
    ],
)
async def test_every_other_tool_of_the_conversation_is_answered(method: str, path: str) -> None:
    assert await _status(_app(), method, path, **{"X-Session-Key": SPACE}) == 200


@pytest.mark.asyncio
async def test_the_dashboards_own_requests_are_not_judged() -> None:
    assert (
        await _status(_app(internal=False), "GET", "/api/lessons", **{"X-Session-Key": SPACE})
        == 200
    )


@pytest.mark.asyncio
async def test_the_session_a_verified_token_names_is_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew import session_token_sig

    monkeypatch.setattr(
        session_token_sig, "verify_session_token", lambda t: SPACE if t == "tok" else ""
    )
    owner = {"X-Session-Key": "dashboard:chat-1"}
    read = ("GET", "/api/memory/recall?q=x")
    assert await _status(_app(), *read, **owner, **{"X-Session-Token": "tok"}) == 403
    assert await _status(_app(), *read, **owner, **{"X-Session-Token": "other"}) == 200


def _bridge(monkeypatch: pytest.MonkeyPatch, client: TestClient, key: str) -> None:
    """Run the tools as session *key*, with ``mcp_core``'s requests sent through *client*."""
    from kiro_crew import mcp_core

    loop = asyncio.get_running_loop()

    def _send(method: str, path: str, body: Any = None) -> dict:
        async def _go() -> dict:
            resp = await client.request(method, path, json=body, headers={"X-Session-Key": key})
            return await resp.json()

        return asyncio.run_coroutine_threadsafe(_go(), loop).result(timeout=30)

    monkeypatch.setattr(mcp_core, "_get", lambda path, session_key=None, **_k: _send("GET", path))
    monkeypatch.setattr(
        mcp_core, "_post", lambda path, body=None, session_key=None, **_k: _send("POST", path, body)
    )
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda _r, *_a: (key, ""))
    monkeypatch.setenv("KIROCREW_SESSION_KEY", key)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "module, tool, args",
    [
        ("learn", "memory_recall", {"query": "color"}),
        ("learn", "memory_recall", {"query": "color", "mode": "words"}),
        ("learn", "memory_recall", {"mode": "open", "id": "key:a.b"}),
        ("learn", "learn_list", {}),
        ("sessions", "list_sessions", {}),
        ("sessions", "search_chat_history", {"query": "color"}),
        ("sessions", "get_chat_session", {"session_key": "dashboard:chat-1"}),
        ("sessions", "get_chat_session", {"session_key": SPACE, "crew": "other"}),
    ],
)
async def test_each_tool_gives_the_sentence_and_reads_nothing(
    monkeypatch: pytest.MonkeyPatch, module: str, tool: str, args: dict
) -> None:
    import importlib

    from kiro_crew.mcp_tools import sessions

    read = MagicMock(side_effect=AssertionError("read a transcript"))
    monkeypatch.setattr(sessions, "ConversationLog", read)
    monkeypatch.setattr(sessions, "_listing_log", read)
    run = getattr(importlib.import_module(f"kiro_crew.mcp_tools.{module}"), tool)
    async with TestClient(TestServer(_app())) as client:
        _bridge(monkeypatch, client, SPACE)
        answer = await asyncio.to_thread(run, tool, dict(args))
    assert "Other people read this conversation" in answer
    read.assert_not_called()


@pytest.mark.asyncio
async def test_the_conversations_own_transcript_stays_readable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.history import ConversationLog
    from kiro_crew.mcp_tools import sessions

    log = ConversationLog()
    log.append(SPACE, "user", "the build is green")
    log.append("dashboard:chat-1", "user", "a note from another chat")
    async with TestClient(TestServer(_app())) as client:
        _bridge(monkeypatch, client, SPACE)
        for spelling in (SPACE, SPACE.replace(":", "_")):
            own = await asyncio.to_thread(
                sessions.get_chat_session, "get_chat_session", {"session_key": spelling}
            )
            assert "the build is green" in own
        other = await asyncio.to_thread(
            sessions.get_chat_session, "get_chat_session", {"session_key": "dashboard_chat-1"}
        )
        assert "a note from another chat" not in other


@pytest.mark.asyncio
async def test_the_own_transcript_needs_an_attested_caller() -> None:
    path, own = shared_turn.HISTORY_ACCESS_PATH, {"session_key": SPACE}
    for attested, status in ((True, 200), (False, 403)):
        async with TestClient(TestServer(_app(attested=attested))) as client:
            resp = await client.post(path, json=own, headers={"X-Session-Key": SPACE})
            assert resp.status == status


@pytest.mark.asyncio
async def test_a_refusal_that_tests_false_is_still_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The oldest supported aiohttp gives a response no ``__bool__``, only ``__len__``."""
    monkeypatch.setattr(web.StreamResponse, "__bool__", lambda _self: False, raising=False)
    path = shared_turn.HISTORY_ACCESS_PATH
    assert await _status(_app(), "POST", path, **{"X-Session-Key": SPACE}) == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("verified", [SHARED[1], "dashboard:chat-1"])
async def test_the_audit_names_the_session_of_the_verified_token(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock, verified: str
) -> None:
    from kiro_crew import session_token_sig

    monkeypatch.setattr(session_token_sig, "verify_session_token", lambda _t: verified)
    headers = {"X-Session-Key": SPACE, "X-Session-Token": "tok"}
    for method, path in (("GET", "/api/lessons"), ("POST", shared_turn.HISTORY_ACCESS_PATH)):
        assert await _status(_app(), method, path, **headers) == 403
        row = audit.log_api_access.call_args.kwargs
        assert (row["caller"], row["outcome"]) == (verified, "denied")


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [SPACE, "dashboard:chat-1"])
async def test_a_lesson_reply_quotes_stored_text_only_where_the_prompt_may(
    key: str, audit: MagicMock
) -> None:
    """Whichever store answers: the route itself stands in for every one of them."""
    saved = {
        "ok": True,
        "superseded": ["stored one"],
        "evicted": ["stored two"],
        "winner": "stored three",
        "winner_repo_scope": "",
        "swept": [{"removed": "stored four", "cause": "stored five"}],
        "swept_dropped": 1,
    }
    async with TestClient(TestServer(_app(answer=saved))) as client:
        resp = await client.post("/api/lessons", json={}, headers={"X-Session-Key": key})
        reply = await resp.json()
    if not is_shared_session_key(key):
        assert reply == saved
        return
    assert "stored" not in str(reply)
    # The reply still counts what was replaced or removed, and the owner's audit log has it.
    assert [len(reply[f]) for f in ("superseded", "evicted", "swept")] == [1, 1, 1]
    assert reply["swept_dropped"] == 1
    kept = [call.kwargs["metadata"]["rule"] for call in audit.log_api_access.call_args_list]
    assert kept == ["stored one", "stored two"]


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [SPACE, "dashboard:chat-1"])
async def test_the_row_of_a_lesson_sweep_follows_the_same_rule(
    monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    from kiro_crew.dashboard import chat_cards, session_control
    from kiro_crew.dashboard.handlers import cron_lesson_supersede as sweep

    async def _loaded(*_a: Any) -> None:
        return None

    rows: list[str] = []
    monkeypatch.setattr(sweep, "_lesson_sweep_notice_shown", lambda: True)
    monkeypatch.setattr(session_control, "caller_slot_key", lambda _state, _key: "slot")
    monkeypatch.setattr(chat_cards, "load_conversation_window", _loaded)
    monkeypatch.setattr(
        sweep, "append_and_surface", lambda _st, _sl, _r, text, *_a, **_k: rows.append(text)
    )
    state = MagicMock()
    state.get_slot.return_value = MagicMock(task=None)
    await sweep._show_removal_in_saving_chat(state, key, "the stored rule", "the new rule")
    assert len(rows) == 1 and "the new rule" in rows[0]
    assert ("the stored rule" in rows[0]) is not is_shared_session_key(key)


@pytest.mark.asyncio
@pytest.mark.parametrize("key, left_out", [(SPACE, True), ("dashboard:chat-1", False)])
async def test_a_pin_list_and_the_settings_diagnosis_follow_the_same_rule(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock, key: str, left_out: bool
) -> None:
    from kiro_crew import member_memory_auth
    from kiro_crew.dashboard.handlers import change_cards, pinned_memory

    async def _caller(_request: web.Request, _operation: str) -> tuple[str, str]:
        return "slot", key

    async def _pins(*_a: Any, **_k: Any) -> web.Response:
        return web.json_response({"ok": True, "pins": []})

    monkeypatch.setattr(member_memory_auth, "session_key_is_attested", lambda *_a: True)
    monkeypatch.setattr(pinned_memory.pm, "configured_mode", lambda: "on")
    monkeypatch.setattr(pinned_memory, "_answer", _pins)
    monkeypatch.setattr(change_cards, "_resolve_agent_caller", _caller)
    monkeypatch.setattr(
        change_cards.cards,
        "diagnose_settings",
        lambda _topic, _app, *, include_history: {"history": include_history},
    )

    @web.middleware
    async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
        request["internal_auth"] = True
        return await handler(request)

    app = web.Application(middlewares=[_internal])
    app["state"] = MagicMock(_slots={}, _restricted_keys=set(), subagents=None)
    app.router.add_post("/pins", pinned_memory.api_pinned_memory)
    app.router.add_get("/diagnose", change_cards.api_cards_agent_diagnose)
    async with TestClient(TestServer(app)) as client:
        headers = {"X-Session-Key": key}
        ask = {"op": "list"}
        pins = await (await client.post("/pins", json=ask, headers=headers)).json()
        diagnosis = await (await client.get("/diagnose", headers=headers)).json()
    assert pins.get("reason") == (CODE if left_out else None)
    assert diagnosis["history"] is not left_out
    denied = [call.kwargs["outcome"] for call in audit.log_api_access.call_args_list]
    assert denied == (["denied"] if left_out else [])
