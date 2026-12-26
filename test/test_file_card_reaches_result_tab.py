"""A sent file's card reaches a tab whose name is not its session key folded.

``file_send`` tells the dashboard through ``POST /api/outbox/notify`` with the
sender's session key, and the handler puts the file card in the tab showing that
session. A Task Runner result chat is the tab ``task-review-<token>`` running on
``taskrunner:<task>:chat:<token>``, and a workflow result tab minted for a closed
chat is ``workflow-<run>`` running on that chat's ``dashboard:<chat>`` key, so the
key folded (``dashboard_slot_key``) names a slot that does not exist. The handler
must still find the tab, for the sender itself and for a sub-agent whose parent
runs in such a tab. A session no tab shows still gets no card anywhere.

Driven through the real handler against a real ``DashboardState``, its slots and
the real surface registry; the audit log and the outbox folder are stand-ins.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state
from test_outbox_notify_broadcast import (  # noqa: F401  (two are fixtures)
    _make_app,
    mock_sel,
    outbox,
)
from test_session_notices_reach_named_tab import _FOLDED_TABS, _IDS, _RESULT_TABS

from kiro_crew.session_surface import set_dashboard_surfaced

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("mock_sel")]

_CLOSED_CHAT = "dashboard:chat-closed-42"


@pytest.fixture
def report(outbox):  # noqa: F811
    path = outbox / "report.txt"
    path.write_text("a made-up report\n")
    return path


@pytest.fixture
def state(tmp_path):
    made = _make_state(tmp_path)
    made.broadcast_ws = lambda kind, data: None
    yield made
    set_dashboard_surfaced(())


async def _send(state, report, session_key: str) -> dict:
    async with TestClient(TestServer(_make_app(state))) as client:
        resp = await client.post(
            "/api/outbox/notify",
            json={
                "path": str(report),
                "filename": report.name,
                "description": "the report",
                "size": report.stat().st_size,
            },
            headers={"X-Session-Key": session_key},
        )
        assert resp.status == 200
        return await resp.json()


def _cards(slot) -> list[str]:
    return [
        json.loads(row["content"])["filename"] for row in slot._messages if row["role"] == "file"
    ]


def _dedicated_subagent(state, parent_key: str) -> str:
    """Register one running dedicated-process sub-agent of *parent_key*; its session key."""
    state.subagents = SimpleNamespace(
        all_agents=[
            SimpleNamespace(
                id="a1",
                conversation_key="",
                done=False,
                started=1.0,
                root_session_key="",
                parent_session_key=parent_key,
            )
        ]
    )
    return "subagent:a1"


@pytest.mark.parametrize("name,key", _RESULT_TABS + _FOLDED_TABS, ids=_IDS)
async def test_a_sent_file_shows_its_card_in_the_senders_tab(state, report, name, key):
    slot = state.get_or_create_slot(name, linked_session_key=key)

    assert await _send(state, report, key) == {"ok": True}

    assert _cards(slot) == ["report.txt"]


async def test_a_card_goes_to_the_tab_running_the_turn(state, report):
    origin = state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)
    result._active_turn_session_key = _CLOSED_CHAT

    await _send(state, report, _CLOSED_CHAT)

    assert _cards(result) == ["report.txt"]
    assert _cards(origin) == []


async def test_a_card_goes_to_a_reopened_origin_chat_between_turns(state, report):
    origin = state.get_or_create_slot("chat-closed-42")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)

    await _send(state, report, _CLOSED_CHAT)

    assert _cards(origin) == ["report.txt"]
    assert _cards(result) == []


@pytest.mark.parametrize("name,key", _RESULT_TABS, ids=_IDS[:2])
async def test_a_subagents_card_reaches_its_parents_result_tab(state, report, name, key):
    slot = state.get_or_create_slot(name, linked_session_key=key)

    await _send(state, report, _dedicated_subagent(state, key))

    assert _cards(slot) == ["report.txt"]


async def test_a_channel_chat_shown_only_in_a_result_tab_gets_the_card_there(state, report):
    key = "telegram:5501:77"
    result = state.get_or_create_slot("workflow-r1", linked_session_key=key)

    await _send(state, report, key)

    assert _cards(result) == ["report.txt"]


@pytest.mark.parametrize(
    "sender",
    ["dashboard:chat-gone", "taskrunner:task-7c2e", "telegram:5501:78"],
    ids=["closed-chat", "task-run-with-no-chat", "channel-chat-with-no-tab"],
)
async def test_a_session_no_tab_shows_gets_no_card_anywhere(state, report, sender):
    other = state.get_or_create_slot("chat-1")
    result = state.get_or_create_slot("workflow-r1", linked_session_key=_CLOSED_CHAT)

    # The handler still answers ok: a suppressed card is not an error to the sender.
    assert await _send(state, report, sender) == {"ok": True}

    assert _cards(other) == []
    assert _cards(result) == []


@pytest.mark.parametrize("known", [True, False], ids=["parent-has-no-tab", "unknown-run"])
async def test_a_subagent_with_no_tab_to_show_it_gets_no_card_anywhere(state, report, known):
    other = state.get_or_create_slot("chat-1")
    sender = _dedicated_subagent(state, "dashboard:chat-gone")
    if not known:
        state.subagents.all_agents.clear()

    await _send(state, report, sender)

    assert _cards(other) == []
