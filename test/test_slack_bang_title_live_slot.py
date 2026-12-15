"""``!title`` renames the open dashboard tab of the thread, as Slack's own rename does.

A Slack thread opened in the dashboard (``!dashboard``, or a chat sent to Slack) has a
live slot that runs on ``slack:<ts>``. The slot is authoritative: a rename that writes
only the transcript is saved over by the slot's next save, and the tab keeps its old
name meanwhile. Slack's own thread rename (``session_events.handle_title_changed``)
and Telegram's ``/title`` go through ``rename_channel_title_live``; ``!title`` must too.
"""

from __future__ import annotations

import pytest
from chat_test_helpers import _make_state
from slack_handler_helpers import _clean_approval_state  # noqa: F401
from slack_handler_helpers import FakeSessionManager

from conftest import MockSlackClient
from kiro_crew.slack import handler as slack_handler
from kiro_crew.slack.handler import _handle_slash_command

THREAD = "1700.1"
SESSION_KEY = f"slack:{THREAD}"


@pytest.fixture
def state(tmp_path, monkeypatch):
    state = _make_state(tmp_path)
    monkeypatch.setattr(slack_handler, "_owner_id", "U_OWNER")
    monkeypatch.setattr(slack_handler, "_dashboard_state", state)
    return state


def _record_transcript_titles(state) -> list[tuple[str, str]]:
    titles: list[tuple[str, str]] = []
    state.conversation_log.set_title = lambda key, title: titles.append((key, title))
    return titles


async def _bang_title(cmd: str, state, sessions=None) -> MockSlackClient:
    slack = MockSlackClient()
    await _handle_slash_command(
        cmd,
        slack,
        sessions or FakeSessionManager(),
        "C1",
        THREAD,
        "msg1",
        SESSION_KEY,
        "U_OWNER",
        conversation_log=state.conversation_log,
    )
    return slack


@pytest.mark.asyncio
async def test_bang_title_renames_the_open_dashboard_tab_of_the_thread(state):
    slot = state.get_or_create_slot("chat-2")
    slot.linked_session_key = SESSION_KEY
    slot.title = "Old name"
    titles = _record_transcript_titles(state)

    slack = await _bang_title("!title ETL Debug", state)

    assert [a[1]["title"] for a in slack.actions if a[0] == "set_thread_title"] == ["ETL Debug"]
    assert slot.title == "ETL Debug"
    assert slot._titled is True
    assert titles == []


@pytest.mark.asyncio
async def test_bang_title_renames_every_tab_sharing_the_thread(state):
    """A workflow result tab injected into the thread shares its key."""
    first = state.get_or_create_slot("chat-2")
    first.linked_session_key = SESSION_KEY
    second = state.get_or_create_slot("chat-4")
    second.linked_session_key = SESSION_KEY
    other = state.get_or_create_slot("chat-3")
    other.title = "Unrelated"

    await _bang_title("!title Shared", state)

    assert (first.title, second.title, other.title) == ("Shared", "Shared", "Unrelated")


@pytest.mark.asyncio
async def test_bang_title_in_a_thread_a_dashboard_chat_was_sent_to_renames_that_chat(state):
    """The thread's turns run on the chat's own ``dashboard:`` session, not ``slack:<ts>``."""
    chat = state.get_or_create_slot("chat-2")
    chat.title = "Old name"
    sessions = FakeSessionManager()
    sessions.get_session_for_thread = lambda ts: "dashboard:chat-2" if ts == THREAD else None

    await _bang_title("!title Sent chat", state, sessions)

    assert chat.title == "Sent chat"


@pytest.mark.asyncio
async def test_bang_title_leaves_an_incognito_chat_sent_to_the_thread_unnamed(state):
    """The sent chat's own privacy mode decides; the Slack key's says nothing about it."""
    chat = state.get_or_create_slot("chat-2")
    chat.title = "Old name"
    chat.memory_mode = "incognito"
    titles = _record_transcript_titles(state)
    sessions = FakeSessionManager()
    sessions.get_session_for_thread = lambda ts: "dashboard:chat-2" if ts == THREAD else None

    await _bang_title("!title Secret", state, sessions)

    assert (chat.title, titles) == ("Old name", [])


@pytest.mark.asyncio
async def test_bang_title_with_no_open_tab_still_names_the_transcript(state):
    titles = _record_transcript_titles(state)

    await _bang_title("!title No tab", state)

    assert titles == [(SESSION_KEY, "No tab")]
