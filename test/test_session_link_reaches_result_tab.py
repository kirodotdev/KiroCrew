"""The Slack "Open session" button opens a tab whose name is not its session key folded.

A Task Runner result chat is the tab ``task-review-<token>`` running on
``taskrunner:<task>:chat:<token>``, and a workflow result tab minted for a closed
chat is ``workflow-<run>`` running on that chat's ``dashboard:<chat>`` key, so the
key folded (``dashboard_slot_key``) names a slot that does not exist. A
``send_message`` with ``include_session_link`` from such a chat must still carry
the button, and its ``?sid=`` must name the open tab.

Tabs whose fold is their name (an ordinary chat, a channel-born tab) get the link
they had, and a session no tab shows still gets none.

Driven against a real ``DashboardState`` and its slots, with a scripted Slack
client. Compares links and counts posts, never time; nothing is sent to Slack.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_session_notices_reach_named_tab import _FOLDED_TABS, _IDS, _RESULT_TABS

from kiro_crew.dashboard.handlers import api_send_message
from kiro_crew.dashboard.handlers.messaging import _resolve_session_link_url
from kiro_crew.dashboard.slot_ownership import task_review_session_key
from kiro_crew.session_surface import set_dashboard_surfaced

#: Both result tabs, an ordinary chat and a channel-born tab.
_TABS = _RESULT_TABS + _FOLDED_TABS[:2]
_TAB_IDS = _IDS[:4]
_REVIEW_TAB, _REVIEW_KEY = _RESULT_TABS[0]
_CLOSED_CHAT = "dashboard:chat-closed-42"
_NO_TAB = [
    "dashboard:chat-gone",
    "taskrunner:task-7c2e",
    task_review_session_key("task-7c2e", "f" * 32),
    "telegram:5501:78",
]
_NO_TAB_IDS = ["closed-chat", "task-run", "closed-result-chat", "channel-chat-with-no-tab"]
_ORIGIN = "https://dash.example.com"
_TOKEN = "TESTTOKEN"


@pytest.fixture
def state(tmp_path):
    made = _make_state(tmp_path)
    made.broadcast_ws = lambda kind, data: None
    made.owner_id = "U_OWNER"
    yield made
    set_dashboard_surfaced(())


@pytest.fixture(autouse=True)
def link_parts():
    """A fixed dashboard origin and click token, so a link compares by value."""
    cfg = SimpleNamespace(
        slack=SimpleNamespace(use_tunnel_url=False),
        dashboard=SimpleNamespace(url=_ORIGIN),
    )
    with (
        patch("kiro_crew.dashboard.handlers.messaging.KiroCrewConfig") as cfg_cls,
        patch("kiro_crew.dashboard.handlers.messaging.generate_token", return_value=_TOKEN),
    ):
        cfg_cls.load.return_value = cfg
        yield


def _link(tab: str) -> str:
    return f"{_ORIGIN}/chat?sid={tab}&token={_TOKEN}"


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _TABS, ids=_TAB_IDS)
async def test_the_link_names_the_open_tab_showing_the_sender(state, name, key):
    state.get_or_create_slot(name, linked_session_key=key)

    assert await _resolve_session_link_url(state, "", key) == _link(name)


@pytest.mark.asyncio
@pytest.mark.parametrize("key", _NO_TAB, ids=_NO_TAB_IDS)
async def test_a_sender_no_tab_shows_gets_no_link(state, key):
    # Other tabs are open; none of them shows the sender.
    state.get_or_create_slot("chat-1")
    state.get_or_create_slot(_REVIEW_TAB, linked_session_key=_REVIEW_KEY)

    assert await _resolve_session_link_url(state, "", key) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("running", [False, True], ids=["between-turns", "running-a-turn"])
async def test_the_link_names_the_tab_running_the_turn_else_the_origin(state, running):
    state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)
    if running:
        result._active_turn_session_key = _CLOSED_CHAT

    url = await _resolve_session_link_url(state, "", _CLOSED_CHAT)

    assert url == _link("workflow-r1" if running else "chat-closed-42")


@pytest.mark.asyncio
async def test_a_cron_made_in_a_result_chat_links_to_that_chat(state):
    state.get_or_create_slot(_REVIEW_TAB, linked_session_key=_REVIEW_KEY)
    state.crons = MagicMock()
    state.crons.list_jobs.return_value = [
        SimpleNamespace(id="abc123", session_key=_REVIEW_KEY, name="watch")
    ]

    assert await _resolve_session_link_url(state, "cron:abc123", "") == _link(_REVIEW_TAB)


@pytest.mark.asyncio
@pytest.mark.parametrize("name,key", _RESULT_TABS + _FOLDED_TABS[:1], ids=_IDS[:3])
async def test_a_send_from_the_chat_carries_the_button_to_its_tab(name, key):
    """Through ``POST /api/send-message``: one post, with the button on it."""
    slack = MagicMock()
    slack.open_dm = AsyncMock(return_value="D_OWNER")
    slack.post_message = AsyncMock(return_value="1712793600.000001")
    slack.post_blocks = AsyncMock(return_value="1712793600.000002")
    slot = SimpleNamespace(key=name, linked_session_key=key, session_key=key)
    state = MagicMock(slack_client=slack, owner_id="U_OWNER", _slots={name: slot})
    state.get_slot = state._slots.get
    app = web.Application()
    app.router.add_post("/api/send-message", api_send_message)
    app["state"] = state

    with patch("kiro_crew.sel.sel", return_value=MagicMock()):
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "run is green", "session": "slack", "include_session_link": True},
                headers={"X-Session-Key": key},
            )
            assert resp.status == 200
            assert (await resp.json())["delivered_to"] == "slack"

    slack.post_message.assert_not_awaited()
    slack.post_blocks.assert_awaited_once()
    blocks = slack.post_blocks.call_args.args[1]
    button = next(b for b in blocks if b.get("type") == "actions")["elements"][0]
    assert button["text"]["text"] == "Open session"
    assert button["url"] == _link(name)
