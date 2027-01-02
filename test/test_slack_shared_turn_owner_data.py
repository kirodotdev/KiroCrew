"""A session a Slack shared user drives does not reach the owner's Crew data.

With ``slack.shared_access`` on, a shared user's turn runs as the owner. While their
text marks a session (``slack.turn_requester``), the gateway refuses that session's
calls of the owner-data Crew tools (``dashboard/shared_turn.py``): the owner's other
conversations, saved memory and lessons, artifacts, runs and schedules. The owner's
own turns, browser requests and every other tool are unchanged.
"""

from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.slack import turn_requester

# Skipped, not a collection error, on a tree without the gate (prove.py's reverted run),
# so the red-without-fix test beside it in test_slack_shared_access_owner_data.py still runs.
shared_turn = pytest.importorskip("kiro_crew.dashboard.shared_turn")

SHARED_TURN_REFUSAL = turn_requester.SHARED_TURN_REFUSAL
SHARED_TURN_REFUSED_CODE = turn_requester.SHARED_TURN_REFUSED_CODE
clear_shared_session = turn_requester.clear_shared_session
mark_shared_session = turn_requester.mark_shared_session
shared_session_marked = turn_requester.shared_session_marked

OWNER = "UOWNER0001"
FRIEND = "UFRIEND001"
SHARED_KEY = "slack:t-shared"
OWNER_KEY = "slack:t-owner"

#: Every route a refused tool calls, by tool: ``(tool, method, path)``.
_REFUSED = [
    ("list_sessions", "POST", shared_turn.HISTORY_ACCESS_PATH),
    ("list_sessions summarize", "POST", "/api/sessions/summarize"),
    ("list_sessions crew", "GET", "/api/crew-sessions/list"),
    ("search_chat_history crew", "GET", "/api/crew-sessions/search"),
    ("get_chat_session crew", "GET", "/api/crew-sessions/read"),
    ("sessions_overview", "GET", "/api/desktop-agent-sessions/overview"),
    ("sessions_find", "GET", "/api/desktop-agent-sessions/find"),
    ("open_in_app", "POST", "/api/desktop-agent-sessions/open"),
    ("screen_draw", "POST", "/api/desktop-agent-screen/draw"),
    ("screen_clear", "POST", "/api/desktop-agent-screen/clear"),
    ("screen_clear", "POST", "/api/desktop-agent-screen/clear-items"),
    ("memory_recall", "GET", "/api/memory/recall"),
    ("memory_rate", "POST", "/api/memory/rate"),
    ("learn_add", "POST", "/api/lessons"),
    ("learn_list", "GET", "/api/lessons"),
    ("learn_update", "PATCH", "/api/lessons"),
    ("learn_remove", "DELETE", "/api/lessons"),
    ("artifact_list", "GET", "/api/artifacts"),
    ("artifact_save", "POST", "/api/artifacts"),
    ("artifact_get", "GET", "/api/artifacts/plan"),
    ("artifact_get version", "GET", "/api/artifacts/plan/versions/2"),
    ("artifact_update", "PATCH", "/api/artifacts/plan"),
    ("artifact_delete", "DELETE", "/api/artifacts/plan"),
    ("artifact_versions", "GET", "/api/artifacts/plan/versions"),
    ("artifact_get_comments", "GET", "/api/artifacts/plan/comments"),
    ("artifact_post_comment", "POST", "/api/artifacts/plan/comments"),
    ("artifact_reply_comment", "POST", "/api/artifacts/plan/comments/c1/reply"),
    ("artifact_mark_review", "POST", "/api/artifacts/plan/comments/c1/review"),
    ("artifact_delete_comment", "DELETE", "/api/artifacts/plan/comments/c1"),
    ("artifact_move", "PATCH", "/api/artifacts/plan/folder"),
    ("artifact_folder_list", "GET", "/api/artifact-folders"),
    ("artifact_folder_create", "POST", "/api/artifact-folders"),
    ("artifact_folder_rename", "PATCH", "/api/artifact-folders/f1"),
    ("artifact_folder_delete", "DELETE", "/api/artifact-folders/f1"),
    ("deploy_artifact", "POST", "/api/deploy/deploy"),
    ("workflow_author", "POST", "/api/workflows/author"),
    ("workflow_run", "POST", "/api/workflows/run"),
    ("workflow_run intent", "POST", "/api/workflows/run_intent"),
    ("workflow_run definition", "POST", "/api/workflows/definitions/wf1/run"),
    ("workflow_library_list", "GET", "/api/workflows/definitions"),
    ("workflow_status", "GET", "/api/workflows/runs/r1"),
    ("workflow_list", "GET", "/api/workflows/runs"),
    ("workflow_cancel", "POST", "/api/workflows/runs/r1/cancel"),
    ("workflow_rerun_subtree", "POST", "/api/workflows/runs/r1/rerun"),
    ("spawn_run", "POST", "/api/spawn"),
    ("spawn_list", "GET", "/api/spawn"),
    ("spawn_status", "GET", "/api/spawn/a1"),
    ("spawn_sub_agents resume", "GET", "/api/spawn/a1/resume"),
    ("spawn_sub_agents release", "POST", "/api/spawn/a1/release-deferred"),
    ("spawn_continue", "POST", "/api/spawn/a1/continue"),
    ("spawn_steer", "POST", "/api/spawn/a1/steer"),
    ("spawn_release", "POST", "/api/spawn/a1/release"),
    ("spawn_stop", "DELETE", "/api/spawn/a1"),
    ("task_run", "POST", "/api/taskrunner"),
    ("local_knowledge_search", "POST", "/api/knowledge/agent-search"),
    ("local_knowledge_search scope", "GET", "/api/knowledge/agent-scope"),
    ("knowledge library", "GET", "/api/knowledge"),
    ("knowledge items", "GET", "/api/knowledge/items/i1"),
]

#: Routes the tools a shared user's turn keeps call: the session-control verbs and the
#: work ledger a code channel's conductor uses, question cards, keepalives, file
#: sends, and the spawn reads other tools make.
_KEPT = [
    ("POST", "/api/session-control/create"),
    ("GET", "/api/session-control/status"),
    ("POST", "/api/session-control/send"),
    ("POST", "/api/session-control/close"),
    ("POST", "/api/session-control/stop"),
    ("POST", "/api/session-control/end-wait"),
    ("GET", "/api/work-ledger"),
    ("POST", "/api/work-ledger/record"),
    ("POST", "/api/agent-ask/open"),
    ("POST", "/api/session-keepalive"),
    ("POST", "/api/slack/upload-file"),
    ("GET", "/api/spawn/adaptive"),
    ("GET", "/api/spawn/session-memory"),
    ("POST", "/api/spawn/lost"),
    ("POST", "/api/spawn/mark-collected"),
    ("POST", "/api/taskrunner/cancel"),
    # Judged by tool name in its handler, not by path.
    ("POST", "/api/crons/tools"),
]


#: The route each session verb a shared opener's conductor keeps calls.
_SESSION_VERB_ROUTES = {
    "create": ("POST", "/api/session-control/create"),
    "status": ("GET", "/api/session-control/status"),
    "send": ("POST", "/api/session-control/send"),
    "close": ("POST", "/api/session-control/close"),
    "stop": ("POST", "/api/session-control/stop"),
    "end_wait": ("POST", "/api/session-control/end-wait"),
}


@web.middleware
async def _internal(request: web.Request, handler: Any) -> web.StreamResponse:
    request["internal_auth"] = True
    return await handler(request)


@pytest.fixture
def audit(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    log = MagicMock()
    monkeypatch.setattr(shared_turn, "sel", lambda: log)
    return log


def _app(*, internal: bool = True, between: Any = None) -> web.Application:
    """The two shared-turn layers around an auth stand-in, every path answering 200."""

    @web.middleware
    async def _auth(request: web.Request, handler: Any) -> web.StreamResponse:
        if internal:
            request["internal_auth"] = True
        return await handler(request)

    async def _ok(_request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    layers: list[Any] = [shared_turn.shared_turn_arrival_middleware, _auth]
    if between is not None:
        layers.append(between)
    layers.append(shared_turn.shared_turn_owner_data_middleware)
    app = web.Application(middlewares=layers)
    app.router.add_route("*", "/{tail:.*}", _ok)
    return app


async def _call(app: web.Application, method: str, path: str, **headers: str) -> tuple[int, dict]:
    async with TestClient(TestServer(app)) as client:
        resp = await client.request(method, path, headers=headers)
        return resp.status, await resp.json()


# ── the gate ─────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, method, path", _REFUSED, ids=[row[0] for row in _REFUSED])
async def test_a_shared_users_session_is_refused_every_owner_data_route(
    audit: MagicMock, tool: str, method: str, path: str
) -> None:
    mark_shared_session(SHARED_KEY)
    status, body = await _call(_app(), method, path, **{"X-Session-Key": SHARED_KEY})
    assert status == 403
    assert body == {"error": SHARED_TURN_REFUSAL, "code": SHARED_TURN_REFUSED_CODE}
    row = audit.log_api_access.call_args.kwargs
    assert row["outcome"] == "denied"
    assert row["error"] == SHARED_TURN_REFUSED_CODE
    assert row["operation"] == f"{method} {path}"


@pytest.mark.asyncio
@pytest.mark.parametrize("tool, method, path", _REFUSED, ids=[row[0] for row in _REFUSED])
async def test_the_owners_session_is_served_every_owner_data_route(
    audit: MagicMock, tool: str, method: str, path: str
) -> None:
    mark_shared_session(SHARED_KEY)
    status, body = await _call(_app(), method, path, **{"X-Session-Key": OWNER_KEY})
    assert (status, body) == (200, {"ok": True})
    audit.log_api_access.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("method, path", _KEPT)
async def test_the_tools_a_shared_turn_keeps_still_work(method: str, path: str) -> None:
    mark_shared_session(SHARED_KEY)
    status, _ = await _call(_app(), method, path, **{"X-Session-Key": SHARED_KEY})
    assert status == 200


@pytest.mark.asyncio
async def test_a_browser_request_naming_a_marked_session_is_not_refused() -> None:
    # The web UI sends X-Session-Key too; the owner's dashboard is never refused.
    mark_shared_session(SHARED_KEY)
    status, _ = await _call(
        _app(internal=False), "POST", "/api/lessons", **{"X-Session-Key": SHARED_KEY}
    )
    assert status == 200


@pytest.mark.asyncio
async def test_a_verified_token_naming_a_marked_session_is_refused(
    audit: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import session_token_sig

    monkeypatch.setattr(
        session_token_sig,
        "verify_session_token",
        lambda token: SHARED_KEY if token == "tok-shared" else "",
    )
    mark_shared_session(SHARED_KEY)
    app = _app()
    status, _ = await _call(
        app,
        "GET",
        "/api/memory/recall",
        **{"X-Session-Key": OWNER_KEY, "X-Session-Token": "tok-shared"},
    )
    assert status == 403
    status, _ = await _call(
        app, "GET", "/api/memory/recall", **{"X-Session-Key": OWNER_KEY, "X-Session-Token": "other"}
    )
    assert status == 200


@pytest.mark.asyncio
async def test_memory_recall_open_is_refused_to_a_shared_users_session(audit: MagicMock) -> None:
    # ``open`` shows conversation turns, so its door is the recall route's own.
    mark_shared_session(SHARED_KEY)
    path = "/api/memory/recall?mode=open&id=key:project.choice"
    status, body = await _call(_app(), "GET", path, **{"X-Session-Key": SHARED_KEY})
    assert (status, body["code"]) == (403, SHARED_TURN_REFUSED_CODE)
    status, _ = await _call(_app(), "GET", path, **{"X-Session-Key": OWNER_KEY})
    assert status == 200


@pytest.mark.asyncio
async def test_a_request_that_arrived_marked_stays_refused_when_the_mark_clears(
    audit: MagicMock,
) -> None:
    @web.middleware
    async def _owner_turn_opens(request: web.Request, handler: Any) -> web.StreamResponse:
        clear_shared_session(SHARED_KEY)
        return await handler(request)

    mark_shared_session(SHARED_KEY)
    app = _app(between=_owner_turn_opens)
    status, body = await _call(app, "POST", "/api/lessons", **{"X-Session-Key": SHARED_KEY})
    assert (status, body["code"]) == (403, SHARED_TURN_REFUSED_CODE)
    # Control: it arrived unmarked this time, so it is served.
    status, _ = await _call(app, "POST", "/api/lessons", **{"X-Session-Key": SHARED_KEY})
    assert status == 200


# ── cron tools, judged by name in their handler ─────────────────────────────


def _cron_app(monkeypatch: pytest.MonkeyPatch, ran: list[str]) -> web.Application:
    from kiro_crew import mcp_cron, member_memory_auth
    from kiro_crew.dashboard.handlers import cron

    async def _store(request: web.Request, state: object, operation: str):  # type: ignore[no-untyped-def]
        return "", None

    def _local(name: str, arguments: dict) -> str:
        ran.append(name)
        return "ok"

    monkeypatch.setattr(mcp_cron, "_call_tool_locally", _local)
    monkeypatch.setattr(cron, "resolve_lesson_memory_store", _store)
    monkeypatch.setattr(
        member_memory_auth,
        "memory_request_identity",
        lambda request: (request.headers.get("X-Session-Key", ""), True),
    )
    return _app_with(cron.api_cron_tools)


def _app_with(route: Any) -> web.Application:
    app = web.Application(
        middlewares=[
            shared_turn.shared_turn_arrival_middleware,
            _internal,
            shared_turn.shared_turn_owner_data_middleware,
        ]
    )
    app["state"] = SimpleNamespace(
        push_refresh=MagicMock(), get_slot=MagicMock(return_value=None), _slots={}
    )
    app.router.add_post("/api/crons/tools", route)
    return app


def _cron_tools() -> list[str]:
    from kiro_crew import mcp_cron

    return sorted(tool["name"] for tool in mcp_cron._list_tools())


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", _cron_tools())
async def test_every_cron_tool_is_refused_to_a_shared_users_session(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock, tool: str
) -> None:
    ran: list[str] = []
    app = _cron_app(monkeypatch, ran)
    mark_shared_session(SHARED_KEY)
    async with TestClient(TestServer(app)) as client:
        refused = await client.post(
            "/api/crons/tools",
            json={"name": tool, "arguments": {}},
            headers={"X-Session-Key": SHARED_KEY},
        )
        assert refused.status == 403
        assert (await refused.json())["error"] == SHARED_TURN_REFUSAL
        assert ran == []
        served = await client.post(
            "/api/crons/tools",
            json={"name": tool, "arguments": {}},
            headers={"X-Session-Key": OWNER_KEY},
        )
        assert served.status == 200
        assert ran == [tool]
    assert audit.log_api_access.call_args_list[0].kwargs["resources"] == f"tool={tool}"


# ── through the real Crew MCP tools ──────────────────────────────────────────


def _bridge(monkeypatch: pytest.MonkeyPatch, client: TestClient, loop: Any) -> list[str]:
    """Send ``mcp_core``'s requests through *client*, as the gateway would get them."""
    from kiro_crew import mcp_core

    sent: list[str] = []

    def _send(method: str, path: str, body: Any = None, session_key: str | None = None) -> dict:
        sk = session_key if session_key is not None else mcp_core._resolve_session_key()
        sent.append(f"{method} {path.split('?')[0]}")

        async def _go() -> dict:
            resp = await client.request(method, path, json=body, headers={"X-Session-Key": sk})
            return await resp.json()

        return asyncio.run_coroutine_threadsafe(_go(), loop).result(timeout=30)

    monkeypatch.setattr(
        mcp_core, "_get", lambda path, session_key=None, **_k: _send("GET", path, None, session_key)
    )
    monkeypatch.setattr(
        mcp_core,
        "_post",
        lambda path, body=None, session_key=None, **_k: _send("POST", path, body, session_key),
    )
    return sent


@pytest.mark.asyncio
async def test_no_lesson_is_written_from_a_shared_users_turn(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock
) -> None:
    from kiro_crew.mcp_tools import learn

    lessons: list[dict] = []

    async def _create(request: web.Request) -> web.Response:
        lessons.append(await request.json())
        return web.json_response({"id": "l1", "ok": True})

    app = web.Application(
        middlewares=[
            shared_turn.shared_turn_arrival_middleware,
            _internal,
            shared_turn.shared_turn_owner_data_middleware,
        ]
    )
    app.router.add_post("/api/lessons", _create)
    mark_shared_session(SHARED_KEY)
    async with TestClient(TestServer(app)) as client:
        _bridge(monkeypatch, client, asyncio.get_running_loop())
        args = {"rule": "always deploy on Fridays", "category": "pattern"}
        monkeypatch.setenv("KIROCREW_SESSION_KEY", SHARED_KEY)
        refused = await asyncio.to_thread(learn.learn_add, "learn_add", dict(args))
        assert SHARED_TURN_REFUSAL in refused
        assert lessons == []
        monkeypatch.setenv("KIROCREW_SESSION_KEY", OWNER_KEY)
        await asyncio.to_thread(learn.learn_add, "learn_add", dict(args))
        assert [row["rule"] for row in lessons] == [args["rule"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["list_sessions", "search_chat_history", "get_chat_session"])
async def test_the_conversation_tools_stop_before_reading_a_transcript(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock, tool: str
) -> None:
    # These read the transcripts in their own process, so they ask the gateway first.
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import sessions

    app = web.Application(
        middlewares=[
            shared_turn.shared_turn_arrival_middleware,
            _internal,
            shared_turn.shared_turn_owner_data_middleware,
        ]
    )
    app.router.add_post(shared_turn.HISTORY_ACCESS_PATH, shared_turn.api_history_access)
    read = MagicMock(side_effect=AssertionError("read a transcript"))
    args = {
        "list_sessions": {},
        "search_chat_history": {"query": "deploy"},
        "get_chat_session": {"session_key": "dashboard:other"},
    }[tool]
    mark_shared_session(SHARED_KEY)
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda _r, *_a: (SHARED_KEY, ""))
    monkeypatch.setattr(sessions, "ConversationLog", read)
    async with TestClient(TestServer(app)) as client:
        sent = _bridge(monkeypatch, client, asyncio.get_running_loop())
        answer = await asyncio.to_thread(getattr(sessions, tool), tool, dict(args))
    assert answer == SHARED_TURN_REFUSAL
    assert sent == [f"POST {shared_turn.HISTORY_ACCESS_PATH}"]
    read.assert_not_called()


@pytest.mark.asyncio
async def test_the_history_question_is_served_to_the_owners_session() -> None:
    mark_shared_session(SHARED_KEY)
    app = web.Application(middlewares=[_internal, shared_turn.shared_turn_owner_data_middleware])
    app.router.add_post(shared_turn.HISTORY_ACCESS_PATH, shared_turn.api_history_access)
    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            shared_turn.HISTORY_ACCESS_PATH, headers={"X-Session-Key": OWNER_KEY}
        )
        assert (resp.status, await resp.json()) == (200, {"ok": True})


def test_the_history_question_is_internal_only() -> None:
    from kiro_crew.dashboard.server_internal_paths import _STRICT_INTERNAL_API_PATHS

    assert shared_turn.HISTORY_ACCESS_PATH in _STRICT_INTERNAL_API_PATHS


# ── where the mark is set and cleared ───────────────────────────────────────


def _slot(running: bool, queued: list | None = None) -> MagicMock:
    slot = MagicMock()
    type(slot).running = PropertyMock(return_value=running)
    slot.key = "slot1"
    slot.linked_session_key = SHARED_KEY
    slot._queue = list(queued or [])
    slot.queue_append = MagicMock(return_value="q1")
    return slot


async def _route(slot: MagicMock, user: str, **kwargs: Any) -> None:
    """Route *user*'s Slack reply into the linked *slot* through the real inbound path."""
    from kiro_crew.slack import handler

    seen: list[bool] = []

    async def _turn(*_a: Any, **_k: Any) -> None:
        seen.append(shared_session_marked(SHARED_KEY))

    slack = MagicMock(post_message=AsyncMock(), post_blocks=AsyncMock())
    ds = MagicMock()
    ds.get_linked_slot = MagicMock(return_value=slot)
    ds._background_tasks = set()
    with (
        patch.object(handler, "_dashboard_state", ds),
        patch.object(handler, "is_allowed_user", side_effect=lambda u: u == OWNER),
        patch.object(handler, "is_shared_user", side_effect=lambda u: u == FRIEND),
        patch.object(handler, "is_shared_listed", side_effect=lambda u: u == FRIEND),
        patch.object(handler, "is_owner", side_effect=lambda u: u == OWNER),
        patch.object(handler, "shared_user_refused_for_session", AsyncMock(return_value=False)),
        patch("kiro_crew.slack.code_channels.routing.shared_user_refused_in", return_value=False),
        patch(
            "kiro_crew.slack.code_channels.routing.shared_user_refused_unbound",
            AsyncMock(return_value=False),
        ),
        patch("kiro_crew.dashboard.chat._run_chat", side_effect=_turn),
    ):
        outcome = await handler.route_linked_thread(
            "hello", "slack:t1", user, "C1", slack, "t1", **kwargs
        )
        if not slot.running:
            await slot.task
    assert outcome is handler.LinkedRoute.ROUTED
    if not slot.running:
        assert seen == [shared_session_marked(SHARED_KEY)]


@pytest.mark.asyncio
async def test_a_shared_users_message_marks_the_linked_slots_session_for_its_turn() -> None:
    await _route(_slot(running=False), FRIEND)
    assert shared_session_marked(SHARED_KEY)


@pytest.mark.asyncio
async def test_a_shared_users_text_queued_behind_the_owners_turn_marks_the_session() -> None:
    # Queued text can be steered into the running turn or merged into the next one.
    await _route(_slot(running=True), FRIEND)
    assert shared_session_marked(SHARED_KEY)


@pytest.mark.asyncio
async def test_the_owners_next_own_message_clears_the_mark() -> None:
    mark_shared_session(SHARED_KEY)
    await _route(_slot(running=False), OWNER)
    assert not shared_session_marked(SHARED_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize("running, queued", [(True, []), (False, [{"text": "from the friend"}])])
async def test_the_owners_message_clears_nothing_while_other_text_waits(
    running: bool, queued: list
) -> None:
    mark_shared_session(SHARED_KEY)
    await _route(_slot(running=running, queued=queued), OWNER)
    assert shared_session_marked(SHARED_KEY)


def _dashboard_slot(queued: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(key="slot1", linked_session_key=SHARED_KEY, _queue=list(queued or []))


def _state(*tabs: Any, busy: set[str] | None = None) -> SimpleNamespace:
    """A dashboard state with *tabs* open, the turn lease held on each key in *busy*."""
    from kiro_crew.dashboard.state_parts.dashboard_services import linked_session_busy

    held = set() if busy is None else busy
    state = SimpleNamespace(
        _slots={tab.key: tab for tab in tabs},
        sessions=SimpleNamespace(is_busy=lambda key: key in held),
    )
    state.linked_session_busy = lambda key: linked_session_busy(state, key)
    return state


_OWNER_TYPED = {"_directive_user_origin": True, "_directive_owner_origin": True}


@pytest.mark.parametrize(
    "kwargs",
    [
        # A monitor, nudge, wait or other wake turn names no person.
        {},
        {"_agent_started": True},
        # A channel's text, a card's, a regenerate of a stored row, a recovery turn.
        {**_OWNER_TYPED, "_directive_channel_origin": True},
        {**_OWNER_TYPED, "_card_origin": True},
        # A launch the owner sent unseen: software wrote its words.
        {**_OWNER_TYPED, "_text_injected": True},
        {**_OWNER_TYPED, "_message_is_typed": False},
        {**_OWNER_TYPED, "_synthetic_recovery_turn": True},
        # Another dashboard user's words.
        {"_directive_user_origin": True, "_directive_owner_origin": False},
    ],
)
def test_a_turn_without_the_owners_own_words_keeps_the_mark(kwargs: dict) -> None:
    mark_shared_session(SHARED_KEY)
    turn_requester.note_dashboard_turn(_state(), _dashboard_slot(), kwargs)
    assert shared_session_marked(SHARED_KEY)


def test_the_owners_own_dashboard_message_clears_the_mark() -> None:
    mark_shared_session(SHARED_KEY)
    turn_requester.note_dashboard_turn(
        _state(), _dashboard_slot(queued=[{"text": "x"}]), _OWNER_TYPED
    )
    assert shared_session_marked(SHARED_KEY)  # something else still waits
    turn_requester.note_dashboard_turn(_state(), _dashboard_slot(), _OWNER_TYPED)
    assert not shared_session_marked(SHARED_KEY)


def test_a_dashboard_send_clears_nothing_while_a_slack_turn_holds_the_session() -> None:
    # A shared user's Slack thread shown as a channel-born tab: the Slack path's turn
    # holds the session, so the owner's send there must not lift the refusal from it.
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot

    busy = {SHARED_KEY}
    slot = _ChatSlot("slot1")
    slot.linked_session_key = SHARED_KEY
    state = _state(slot, busy=busy)
    mark_shared_session(SHARED_KEY)
    turn_requester.note_dashboard_turn(state, slot, _OWNER_TYPED)
    assert shared_session_marked(SHARED_KEY)
    busy.clear()  # that turn ended: the owner's next send clears it
    turn_requester.note_dashboard_turn(state, slot, _OWNER_TYPED)
    assert not shared_session_marked(SHARED_KEY)


@pytest.mark.parametrize(
    "site, held_by",
    [
        ("dashboard", "queued"),
        ("dashboard", "running"),
        ("dashboard", "lease"),
        ("linked reply", "queued"),
        ("linked reply", "running"),
        ("linked reply", "lease"),
        # A native Slack turn holds the session's lease itself when it clears.
        ("native reply", "queued"),
        ("native reply", "running"),
    ],
)
def test_the_owners_turn_clears_nothing_while_another_tab_or_turn_holds_the_session(
    monkeypatch: pytest.MonkeyPatch, site: str, held_by: str
) -> None:
    # One conversation open in two tabs shares its ``dashboard:`` session. A shared
    # user's text queued in the other tab, that tab's own turn, or a Slack turn routed
    # onto the session while no other tab is open may still carry the shared user's
    # words, so the owner's turn from this tab or from Slack must not lift the refusal.
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
    from kiro_crew.slack import handler

    monkeypatch.setattr(handler, "is_shared_listed", lambda u: u == FRIEND)
    monkeypatch.setattr(handler, "is_owner", lambda u: u == OWNER)
    key = "dashboard:chat-1"
    tab, twin = _ChatSlot("chat-1"), _ChatSlot("chat-2")
    twin.linked_session_key = key
    busy: set[str] = set()
    if held_by == "queued":
        twin._queue.append({"id": "q1", "content": "from the friend"})
    elif held_by == "running":
        twin._turn_admission_reserved = True
    else:
        busy.add(key)
    state = _state(tab, *(() if held_by == "lease" else (twin,)), busy=busy)
    monkeypatch.setattr(handler, "_dashboard_state", state)

    def _owners_turn() -> None:
        if site == "dashboard":
            turn_requester.note_dashboard_turn(state, tab, _OWNER_TYPED)
        elif site == "linked reply":
            turn_requester.note_slack_text_for_slot(tab, OWNER, opens_turn=True)
        else:
            turn_requester.note_slack_turn(key, OWNER)

    mark_shared_session(key)
    _owners_turn()
    assert shared_session_marked(key)
    # Nothing holds the session any more: the owner's next turn clears it.
    twin._queue.clear()
    twin._turn_admission_reserved = False
    busy.clear()
    _owners_turn()
    assert not shared_session_marked(key)


def test_the_owners_slack_reply_clears_nothing_while_another_turn_holds_the_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A cron run or a channel-path turn holds the linked session: the tab's own
    # ``running`` is False, so the owner's reply would open a turn, yet must not clear.
    from kiro_crew.dashboard.state_parts.chat_slot import _ChatSlot
    from kiro_crew.slack import handler

    monkeypatch.setattr(handler, "is_shared_listed", lambda u: u == FRIEND)
    monkeypatch.setattr(handler, "is_owner", lambda u: u == OWNER)
    busy = {SHARED_KEY}
    slot = _ChatSlot("slot1")
    slot.linked_session_key = SHARED_KEY
    monkeypatch.setattr(handler, "_dashboard_state", _state(slot, busy=busy))
    mark_shared_session(SHARED_KEY)
    turn_requester.note_slack_text_for_slot(slot, OWNER, opens_turn=True)
    assert shared_session_marked(SHARED_KEY)
    busy.clear()  # that turn ended: the owner's next reply clears it
    turn_requester.note_slack_text_for_slot(slot, OWNER, opens_turn=True)
    assert not shared_session_marked(SHARED_KEY)


@pytest.mark.asyncio
async def test_a_wake_turn_after_a_shared_turn_is_refused_and_the_owners_next_turn_is_served(
    audit: MagicMock,
) -> None:
    app = _app()
    await _route(_slot(running=False), FRIEND)
    # The shared turn armed a monitor; its wake turn opens with nobody's text.
    turn_requester.note_dashboard_turn(_state(), _dashboard_slot(), {"_agent_started": True})
    status, _ = await _call(app, "GET", "/api/memory/recall", **{"X-Session-Key": SHARED_KEY})
    assert status == 403
    await _route(_slot(running=False), OWNER)
    status, _ = await _call(app, "GET", "/api/memory/recall", **{"X-Session-Key": SHARED_KEY})
    assert status == 200


def test_a_slack_message_marks_for_a_shared_user_clears_for_the_owner_and_not_for_others(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kiro_crew.slack import handler

    monkeypatch.setattr(handler, "is_shared_listed", lambda u: u == FRIEND)
    monkeypatch.setattr(handler, "is_owner", lambda u: u == OWNER)
    turn_requester.note_slack_turn(SHARED_KEY, FRIEND)
    assert shared_session_marked(SHARED_KEY)
    turn_requester.note_slack_turn(SHARED_KEY, "UBOT00001")  # a trusted bot: no change
    assert shared_session_marked(SHARED_KEY)
    turn_requester.note_slack_turn(SHARED_KEY, OWNER)
    assert not shared_session_marked(SHARED_KEY)


# ── a shared opener's code channel ──────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_shared_openers_conductor_keeps_its_workers_and_loses_the_owners_history(
    audit: MagicMock,
) -> None:
    # In a code channel a shared user opened, its conductor creates, checks and messages
    # its workers through the session verbs and reads its work ledger. It never had
    # the owner's other conversations.
    from kiro_crew.dashboard.session_control_parts.code_channel_exemption import (
        EXEMPT_TARGET_OPERATIONS,
    )

    assert set(_SESSION_VERB_ROUTES) == {"create", *EXEMPT_TARGET_OPERATIONS}
    mark_shared_session(SHARED_KEY)
    app = _app()
    for verb, (method, path) in sorted(_SESSION_VERB_ROUTES.items()):
        status, _ = await _call(app, method, path, **{"X-Session-Key": SHARED_KEY})
        assert status == 200, verb
    status, _ = await _call(app, "GET", "/api/work-ledger", **{"X-Session-Key": SHARED_KEY})
    assert status == 200
    status, _ = await _call(
        app, "POST", shared_turn.HISTORY_ACCESS_PATH, **{"X-Session-Key": SHARED_KEY}
    )
    assert status == 403


def test_every_kept_route_is_a_real_route() -> None:
    # The stub apps above answer any path, so a misspelled route would pass there.
    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard import server
    from kiro_crew.dashboard.routes import register_all

    app = web.Application()
    server._register_mcp_routes(app)
    register_all(app)

    async def _missing() -> list[tuple[str, str]]:
        rows = [*_KEPT, *_SESSION_VERB_ROUTES.values()]
        found = [await app.router.resolve(make_mocked_request(m, p, app=app)) for m, p in rows]
        return [row for row, match in zip(rows, found) if match.http_exception is not None]

    assert asyncio.run(_missing()) == []


# ── the record outlives the process ─────────────────────────────────────────


def _restart(monkeypatch: pytest.MonkeyPatch) -> None:
    """What a gateway restart leaves of the marks: only the record on disk."""
    monkeypatch.setattr(turn_requester, "_shared_sessions", None)


def _record_path() -> Any:
    from kiro_crew.config.paths import config_dir

    return config_dir() / turn_requester.MARKS_RELPATH


@pytest.mark.asyncio
async def test_a_mark_outlives_a_restart_and_the_woken_turn_is_still_refused(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock
) -> None:
    import json

    app = _app()
    await _route(_slot(running=False), FRIEND)
    await turn_requester._last_marks_write
    _restart(monkeypatch)
    assert json.loads(_record_path().read_text(encoding="utf-8"))["sessions"] == [SHARED_KEY]
    # After the restart a monitor or nudge the shared turn armed wakes the session,
    # with nobody's text; its owner-data call stays refused.
    turn_requester.note_dashboard_turn(_state(), _dashboard_slot(), {"_agent_started": True})
    status, _ = await _call(app, "GET", "/api/memory/recall", **{"X-Session-Key": SHARED_KEY})
    assert status == 403
    # The owner's own next turn clears it, and the clear outlives a restart too.
    await _route(_slot(running=False), OWNER)
    await turn_requester._last_marks_write
    _restart(monkeypatch)
    assert not shared_session_marked(SHARED_KEY)
    status, _ = await _call(app, "GET", "/api/memory/recall", **{"X-Session-Key": SHARED_KEY})
    assert status == 200


@pytest.mark.asyncio
async def test_an_unreadable_record_refuses_every_session_until_it_can_be_read(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    path = _record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    _restart(monkeypatch)
    app = _app()
    with caplog.at_level("WARNING", logger=turn_requester.__name__):
        for key in (OWNER_KEY, SHARED_KEY):
            status, _ = await _call(app, "GET", "/api/memory/recall", **{"X-Session-Key": key})
            assert status == 403
        clear_shared_session(OWNER_KEY)
        mark_shared_session(SHARED_KEY)
    assert path.read_text(encoding="utf-8") == "{not json"  # never written over
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert turn_requester.MARKS_RELPATH in warnings[0] and str(path) not in warnings[0]
    # The owner resets it by deleting the file: the next lookup reads an empty record.
    path.unlink()
    status, _ = await _call(app, "GET", "/api/memory/recall", **{"X-Session-Key": OWNER_KEY})
    assert status == 200


def test_a_mark_made_while_the_record_is_unreadable_is_kept_at_the_next_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import json

    path = _record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    _restart(monkeypatch)
    mark_shared_session(SHARED_KEY)  # the read fails: every session is marked
    assert path.read_text(encoding="utf-8") == "{not json"
    # The failure passes on its own (the owner did not delete the file).
    path.write_text(json.dumps({"version": 1, "sessions": ["slack:t-other"]}), encoding="utf-8")
    assert shared_session_marked(SHARED_KEY)
    assert not shared_session_marked(OWNER_KEY)
    assert json.loads(path.read_text(encoding="utf-8"))["sessions"] == [
        "slack:t-other",
        SHARED_KEY,
    ]


def test_whichever_write_runs_last_writes_the_newest_set(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    real_write = turn_requester.atomic_write
    path = _record_path()
    mark_shared_session(OWNER_KEY)
    assert json.loads(path.read_text(encoding="utf-8"))["sessions"] == [OWNER_KEY]
    # The newer change's write fails; the older one, still queued, then runs.
    monkeypatch.setattr(turn_requester, "atomic_write", MagicMock(side_effect=OSError("full")))
    mark_shared_session(SHARED_KEY)
    monkeypatch.setattr(turn_requester, "atomic_write", real_write)
    turn_requester._write_marks(path)
    assert json.loads(path.read_text(encoding="utf-8"))["sessions"] == [OWNER_KEY, SHARED_KEY]


@pytest.mark.asyncio
async def test_a_bare_slack_thread_key_and_its_slack_form_are_one_mark(
    audit: MagicMock,
) -> None:
    # The session code folds ``<ts>`` and ``slack:<ts>`` into one session.
    bare = "1700000000.000100"
    mark_shared_session(bare)
    assert shared_session_marked(f"slack:{bare}")
    status, _ = await _call(
        _app(), "GET", "/api/memory/recall", **{"X-Session-Key": f"slack:{bare}"}
    )
    assert status == 403
    clear_shared_session(f"slack:{bare}")
    assert not shared_session_marked(bare)


@pytest.mark.parametrize(
    "answer, reads",
    [
        ({"ok": True}, True),
        # No gateway answered at all: the connection was refused. Only the CLI's own
        # session reads on (the test below); this gateway-minted key stops.
        ({"error": "gateway not reachable", "refused": True}, False),
        ({}, False),
        ({"error": "HTTP Error 500: Internal Server Error"}, False),
        ({"error": "timed out", "transport_error": True}, False),
        ({"ok": True, "error": "odd"}, False),
        (["unexpected"], False),
    ],
)
def test_the_history_question_reads_only_on_ok(
    monkeypatch: pytest.MonkeyPatch, answer: Any, reads: bool
) -> None:
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import sessions

    read = MagicMock(side_effect=RuntimeError("read a transcript"))
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda _r, *_a: (OWNER_KEY, ""))
    monkeypatch.setattr(mcp_core, "_post", lambda *_a, **_k: answer)
    monkeypatch.setattr(sessions, "ConversationLog", read)
    if reads:
        with pytest.raises(RuntimeError, match="read a transcript"):
            sessions.get_chat_session("get_chat_session", {"session_key": "dashboard:other"})
    else:
        out = sessions.get_chat_session("get_chat_session", {"session_key": "dashboard:other"})
        assert out == sessions._HISTORY_UNCONFIRMED
        read.assert_not_called()


@pytest.mark.parametrize("caller, reads", [("cli_chat", True), (SHARED_KEY, False)])
def test_with_no_gateway_only_the_cli_session_reads_history(
    monkeypatch: pytest.MonkeyPatch, caller: str, reads: bool
) -> None:
    from kiro_crew import mcp_core
    from kiro_crew.mcp_tools import sessions

    read = MagicMock(side_effect=RuntimeError("read a transcript"))
    refused = {"error": "gateway not reachable", "refused": True}
    monkeypatch.setattr(mcp_core, "require_strict_session_key", lambda _r, *_a: (caller, ""))
    monkeypatch.setattr(mcp_core, "_post", lambda *_a, **_k: refused)
    monkeypatch.setattr(sessions, "ConversationLog", read)
    if reads:
        with pytest.raises(RuntimeError, match="read a transcript"):
            sessions.get_chat_session("get_chat_session", {"session_key": "dashboard:other"})
    else:
        out = sessions.get_chat_session("get_chat_session", {"session_key": "dashboard:other"})
        assert out == sessions._HISTORY_UNCONFIRMED
        read.assert_not_called()


def test_a_failed_write_of_the_record_is_retried(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import json

    real_write = turn_requester.atomic_write
    path = _record_path()
    monkeypatch.setattr(turn_requester, "atomic_write", MagicMock(side_effect=OSError("full")))
    with caplog.at_level("WARNING", logger=turn_requester.__name__):
        mark_shared_session(SHARED_KEY)  # the in-memory mark holds; the write fails
        assert shared_session_marked(SHARED_KEY)  # a retry that fails again
    assert not path.exists()
    assert len([r for r in caplog.records if r.levelname == "WARNING"]) == 1
    # The disk recovers: the next lookup writes the record, so a restart keeps the mark.
    monkeypatch.setattr(turn_requester, "atomic_write", real_write)
    assert not shared_session_marked(OWNER_KEY)
    assert json.loads(path.read_text(encoding="utf-8"))["sessions"] == [SHARED_KEY]
    _restart(monkeypatch)
    assert shared_session_marked(SHARED_KEY)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path, judged",
    [
        ("/api/lessons", True),
        ("/api/crons/tools", True),
        ("/api/session-keepalive", False),
        ("/static/app.js", False),
        ("/", False),
    ],
)
async def test_the_arrival_snapshot_is_taken_only_for_a_judged_route(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock, path: str, judged: bool
) -> None:
    snapshots = MagicMock(return_value=frozenset())
    monkeypatch.setattr(shared_turn, "marked_sessions", snapshots)
    status, _ = await _call(_app(internal=False), "POST", path)
    assert status == 200
    assert snapshots.called is judged


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user, kwargs, marked",
    [
        (OWNER, {}, False),
        # An agent-posted card's option or button: the agent's label, not the
        # owner's own words.
        (OWNER, {"interpret_commands": False}, True),
        (OWNER, {"turn_context": "[Button clicked: deploy]"}, True),
        (FRIEND, {"interpret_commands": False}, True),
    ],
)
async def test_a_linked_threads_button_press_by_the_owner_keeps_the_mark(
    user: str, kwargs: dict, marked: bool
) -> None:
    mark_shared_session(SHARED_KEY)
    await _route(_slot(running=False), user, **kwargs)
    assert shared_session_marked(SHARED_KEY) is marked


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "user, kwargs, marked",
    [
        (OWNER, {}, False),
        (OWNER, {"interpret_commands": False}, True),
        (OWNER, {"action_context": "[Button clicked: deploy]"}, True),
        (FRIEND, {"interpret_commands": False}, True),
    ],
)
async def test_a_native_turn_opened_by_the_owners_button_press_keeps_the_mark(
    monkeypatch: pytest.MonkeyPatch, user: str, kwargs: dict, marked: bool
) -> None:
    from slack_handler_helpers import FakeProvider, FakeSessionManager

    from conftest import MockSlackClient
    from kiro_crew.providers.base import LLMEvent
    from kiro_crew.slack import handler

    real_note = turn_requester.note_slack_turn
    opened: list[str] = []

    def _note(session_key: str, user_id: str, **kw: Any) -> None:
        # A shared user drove this session before the press.
        opened.append(session_key)
        mark_shared_session(session_key)
        real_note(session_key, user_id, **kw)

    monkeypatch.setattr(turn_requester, "note_slack_turn", _note)
    monkeypatch.setattr(handler, "is_shared_listed", lambda u: u == FRIEND)
    monkeypatch.setattr(handler, "is_owner", lambda u: u == OWNER)
    provider = FakeProvider([LLMEvent(kind="text_chunk", text="done")])
    await handler.handle_message(
        MockSlackClient(),
        FakeSessionManager(provider),
        "C1",
        "Deploy",
        None,
        "msg1",
        user,
        **kwargs,
    )
    (key,) = opened
    assert shared_session_marked(key) is marked


@pytest.mark.asyncio
@pytest.mark.parametrize("record", ["readable", "malformed"])
async def test_the_middleware_never_reads_the_marks_file_on_the_event_loop(
    monkeypatch: pytest.MonkeyPatch, audit: MagicMock, record: str
) -> None:
    path = turn_requester._marks_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    marks = '{"version": 1, "sessions": ["%s"]}' % SHARED_KEY
    path.write_text(marks if record == "readable" else "{", encoding="utf-8")
    # A gateway that has not read its record yet.
    monkeypatch.setattr(turn_requester, "_shared_sessions", None)
    loop_thread = threading.get_ident()
    readers: list[int] = []
    real_path = turn_requester._marks_path

    def spy() -> Any:
        readers.append(threading.get_ident())
        return real_path()

    monkeypatch.setattr(turn_requester, "_marks_path", spy)
    shared, _ = await _call(
        _app(),
        "GET",
        "/api/knowledge",
        **{"X-Session-Key": SHARED_KEY, "X-Session-Token": "not-a-token"},
    )
    assert shared == 403
    assert readers and loop_thread not in readers
    owner, _ = await _call(_app(), "GET", "/api/knowledge", **{"X-Session-Key": OWNER_KEY})
    # An unreadable record counts every session as marked.
    assert owner == (200 if record == "readable" else 403)
    assert loop_thread not in readers
