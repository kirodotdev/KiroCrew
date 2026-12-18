"""An agent's question card reaches a tab whose name is not its session key folded.

A Task Runner result chat is the tab ``task-review-<token>`` running on
``taskrunner:<task>:chat:<token>``, and a workflow result tab minted for a closed
chat is ``workflow-<run>`` running on that chat's ``dashboard:<chat>`` key, so the
key folded (``dashboard_slot_key``) names a slot that does not exist. The
``ask_question`` tool and its ``POST /api/agent-ask/open`` route must still put the
card in that tab and hand the answer back to the session that asked.

A tab linked to a conversation that began elsewhere (a channel's thread, a cron
job) still gets no card: its session is steered from there, not by the owner. A
session no tab shows gets none either.

The route is driven against a real ``DashboardState`` and its slots, with one
attached window standing in for the browser; the tool against a scripted gateway.
Compares names and counts cards, never time.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from test_ask_question_blocking import ANSWERED, QUESTIONS, _ask, _FakeGateway, _TimeNamespace
from test_session_notices_reach_named_tab import _FOLDED_TABS, _IDS, _RESULT_TABS

import kiro_crew.mcp_core as mcp_core
from kiro_crew import session_surface
from kiro_crew.dashboard.handlers import ask_question as route
from kiro_crew.dashboard.slot_ownership import task_review_session_key
from kiro_crew.notifications import bridge_question_note
from kiro_crew.session_surface import set_dashboard_surfaced

#: The tabs whose own session the owner steers: both result tabs and an ordinary chat.
_OWNER_TABS = _RESULT_TABS + _FOLDED_TABS[:1]
_OWNER_IDS = _IDS[:3]
#: Tabs linked to a conversation that began elsewhere: a channel's thread, a cron job.
_LINKED_TABS = _FOLDED_TABS[1:]
_LINKED_IDS = _IDS[3:]
_CLOSED_CHAT = "dashboard:chat-closed-42"
_REVIEW_KEY = _RESULT_TABS[0][1]
_ANSWERS = {"Which colour?": "Red", "Toppings?": "Cheese"}


@pytest.fixture
def state(tmp_path, monkeypatch):
    made = _make_state(tmp_path)
    made.frames = []
    made.broadcast_ws = lambda kind, data: None
    made.broadcast_ws_owners = lambda kind, data: made.frames.append((kind, data))

    async def _one_window(kind, data) -> int:
        made.frames.append((kind, data))
        return 1

    # One dashboard window is attached, so an opened card stays up.
    made.deliver_ws_owners = _one_window
    monkeypatch.setattr(route, "sel", lambda: MagicMock())
    monkeypatch.setattr(bridge_question_note, "schedule_pending_question", lambda s, **kw: None)
    yield made
    for ask in list(made._agent_asks.values()):
        watcher = ask.get("watcher")
        if watcher is not None:
            watcher.cancel()
    set_dashboard_surfaced(())


def _request(state, session_key: str, ask_id: str = "") -> SimpleNamespace:
    """A tool call of the session *session_key*, as the strict internal path hands it on."""
    return SimpleNamespace(
        app={"state": state},
        headers={"X-Session-Key": session_key},
        get=lambda name, default=None: {"internal_auth": True}.get(name, default),
        match_info={"ask_id": ask_id},
        json=AsyncMock(return_value={"questions": QUESTIONS}),
    )


async def _open(state, monkeypatch, session_key: str) -> tuple[int, dict]:
    """``POST /api/agent-ask/open`` from the attested session *session_key*."""
    monkeypatch.setattr(route, "session_key_is_attested", lambda request, key: key == session_key)
    response = await route.api_agent_ask_open(_request(state, session_key))
    return response.status, json.loads(response.body)


def _cards(state) -> list[str]:
    """The name of the tab each ``question_card`` frame sent so far is addressed to."""
    return [data["slot"] for kind, data in state.frames if kind == "question_card"]


# ── The route ──


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _OWNER_TABS, ids=_OWNER_IDS)
async def test_the_card_opens_in_the_tab_showing_the_session_that_asked(
    state, monkeypatch, name, key
):
    slot = state.get_or_create_slot(name, linked_session_key=key)

    status, body = await _open(state, monkeypatch, key)

    assert status == 200, body
    assert body["clients"] == 1
    assert _cards(state) == [name]
    assert slot.to_dict()["needs_input"] is True
    assert [card["ask_id"] for card in route.pending_question_cards(state, name)] == [
        body["ask_id"]
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _OWNER_TABS, ids=_OWNER_IDS)
async def test_the_answer_goes_back_to_the_session_that_asked(state, monkeypatch, name, key):
    slot = state.get_or_create_slot(name, linked_session_key=key)
    status, body = await _open(state, monkeypatch, key)
    assert status == 200, body

    assert state.resolve_question(body["ask_id"], _ANSWERS) is True
    waited = await route.api_agent_ask_wait(_request(state, key, body["ask_id"]))

    outcome = json.loads(waited.body)
    assert (outcome["status"], outcome["answers"]) == ("answered", _ANSWERS)
    assert slot.to_dict()["needs_input"] is False
    assert route.pending_question_cards(state, name) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True], ids=["between-turns", "running-a-turn"])
async def test_the_card_goes_to_the_tab_running_the_turn_else_the_reopened_chat(
    state, monkeypatch, running
):
    state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)
    if running:
        result._active_turn_session_key = _CLOSED_CHAT

    status, _body = await _open(state, monkeypatch, _CLOSED_CHAT)

    assert status == 200
    assert _cards(state) == ["workflow-r1" if running else "chat-closed-42"]


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _LINKED_TABS, ids=_LINKED_IDS)
async def test_a_tab_linked_to_a_conversation_from_elsewhere_still_gets_no_card(
    state, monkeypatch, name, key
):
    state.get_or_create_slot(name, linked_session_key=key)

    status, body = await _open(state, monkeypatch, key)

    assert (status, body["code"]) == (403, "not_dashboard_session")
    assert _cards(state) == [] and state._agent_asks == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key,refusal",
    [
        ("dashboard:chat-gone", (404, "slot_not_found")),
        (_REVIEW_KEY, (403, "not_dashboard_session")),
        ("taskrunner:task-7c2e", (403, "not_dashboard_session")),
        ("telegram:5501:78", (403, "not_dashboard_session")),
    ],
    ids=["closed-chat", "closed-result-chat", "task-run-with-no-chat", "channel-chat-with-no-tab"],
)
async def test_a_session_no_tab_shows_gets_no_card(state, monkeypatch, key, refusal):
    # Another chat is open, so a card that found a tab would have somewhere to go.
    state.get_or_create_slot("chat-1")

    status, body = await _open(state, monkeypatch, key)

    assert (status, body["code"]) == refusal
    assert _cards(state) == [] and state._agent_asks == {}


@pytest.mark.asyncio
async def test_a_task_runner_key_opens_no_card_in_a_tab_not_minted_for_it(state, monkeypatch):
    # The link is this session, but the tab's name is another result chat's token.
    state.get_or_create_slot("task-review-00ff00ff00ff00ff", linked_session_key=_REVIEW_KEY)

    status, body = await _open(state, monkeypatch, _REVIEW_KEY)

    assert (status, body["code"]) == (403, "not_dashboard_session")
    assert _cards(state) == [] and state._agent_asks == {}


# ── The tool ──


@pytest.fixture
def tool(monkeypatch):
    """The ``ask_question`` tool in a process the dashboard publishes no tabs to."""
    monkeypatch.setattr(mcp_core, "time", _TimeNamespace(sleep=lambda _seconds: None))
    gateway = _FakeGateway({"ask_id": "a1", "clients": 1}, [ANSWERED])
    monkeypatch.setattr(mcp_core, "_post", gateway)
    set_dashboard_surfaced(())
    return gateway


@pytest.mark.parametrize("key", [key for _name, key in _OWNER_TABS], ids=_OWNER_IDS)
def test_the_tool_asks_the_dashboard_for_a_session_its_owner_steers(tool, monkeypatch, key):
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: key)

    out = _ask()

    assert out.startswith("User has answered your questions:")
    assert [(path, sk) for path, _body, sk in tool.posts if path.endswith("/open")] == [
        ("/api/agent-ask/open", key)
    ]


@pytest.mark.parametrize(
    "key",
    ["telegram:5501:77", "cron:nightly", "taskrunner:task-7c2e", "taskrunner:task-7c2e:task3"],
    ids=["channel", "cron", "task-run", "task-step"],
)
def test_the_tool_still_refuses_a_session_steered_from_elsewhere(tool, monkeypatch, key):
    monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: key)

    out = _ask()

    assert out.startswith("ask_question only works from a dashboard chat session")
    assert tool.posts == []


def test_the_key_the_dashboard_mints_for_a_result_chat_has_the_shape_the_tool_admits():
    assert session_surface.is_task_review_session_key(_REVIEW_KEY) is True
    # A task id is the spec's stem as written, so it can hold colons.
    assert (
        session_surface.is_task_review_session_key(task_review_session_key("run:a:b", "3f9a"))
        is True
    )
    for key in (
        "taskrunner:task-7c2e",
        "taskrunner:task-7c2e:chat:",
        "taskrunner::chat:3f9a",
        "taskrunner:task-7c2e:chat:3f9a:task3",
    ):
        assert session_surface.is_task_review_session_key(key) is False
    for key in ("dashboard:chat-1", "slack:taskrunner:t:chat:3f9a", ""):
        assert session_surface.is_task_review_session_key(key) is False
