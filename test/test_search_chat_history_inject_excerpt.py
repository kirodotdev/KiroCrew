"""search_chat_history: a hit whose words sit in an ``inject`` row gets that row's excerpt.

``get_chat_session`` reads ``RECALL_ROLES`` (user, assistant and inject), because an
inject row (a ``/note`` breadcrumb, a cron prompt delivered into a chat) is a message
meant to be found again across sessions. The ranking matches it too, so the excerpt of
the hit must come from the row the Bot can then read, not be left out.
"""

from __future__ import annotations

import pytest

from kiro_crew import mcp_core
from kiro_crew.history import ConversationLog


@pytest.fixture(autouse=True)
def established_session(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")


def _seed(home):
    sessions = home / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    cl = ConversationLog(base_dir=sessions)
    cl.append("dashboard_chat-1", "user", "what is the key point of today's plan?")
    cl.append("dashboard_chat-1", "inject", "note breadcrumb: rotate the zanzibar staging key")
    cl.append("dashboard_chat-1", "assistant", "the key point is to ship the release")
    # A system row is never shown by get_chat_session, so it never gives an excerpt.
    cl.append("dashboard_chat-2", "user", "hello there")
    cl.append("dashboard_chat-2", "system", "internal marker zanzibar")
    return cl


def test_an_inject_row_gives_the_hit_its_excerpt(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _seed(tmp_path)
    read = mcp_core._call_tool_inner("get_chat_session", {"session_key": "dashboard_chat-1"})
    assert "rotate the zanzibar staging key" in read, "the inject row is readable"

    out = mcp_core._call_tool_inner("search_chat_history", {"query": "zanzibar"})
    assert "`dashboard_chat-1`" in out
    assert "<<<zanzibar>>>" in out, f"the hit carries no excerpt of the row it matched:\n{out}"


def test_a_system_or_tool_row_still_gives_no_excerpt():
    msgs = [
        {"role": "system", "content": "internal marker zanzibar"},
        {"role": "tool", "content": "[trace] zanzibar probe"},
    ]
    assert mcp_core._extract_history_snippet(msgs, "zanzibar") == ""
