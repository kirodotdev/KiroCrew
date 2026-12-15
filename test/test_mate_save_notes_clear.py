# SPDX-License-Identifier: Apache-2.0
"""``save_notes`` with an empty text clears the notes, as its description says.

The tool description promises "an empty text clears it", and the route and the
writer (``member_notes.write_member_notes``) clear the briefing on ``""``. The
server-side argument check must let that call reach the route; a call that
leaves ``text`` out is still refused.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import mcp_mate, member_goals


@pytest.fixture
def posts(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def fake_post(path, payload, session_key=""):
        calls.append((path, dict(payload)))
        return {"ok": True, "chars": len(payload["text"])}

    monkeypatch.setattr(mcp_mate, "_post", fake_post)
    monkeypatch.setattr(mcp_mate, "_strict_session_key", lambda: ("dashboard_chat-1", ""))
    return calls


def test_the_description_promises_an_empty_text_clears_the_notes():
    tool = {t["name"]: t for t in mcp_mate._tool_definitions()}["save_notes"]
    assert "an empty text clears it" in tool["description"]


@pytest.mark.parametrize(
    "text", ["", "  \n ", "\u200b\u200b"], ids=["empty", "blank", "sanitized-away"]
)
def test_an_empty_text_reaches_the_route_and_is_reported_saved(posts, text):
    out = mcp_mate._call_tool("save_notes", {"text": text})
    assert posts == [
        ("/api/member/self/notes", {"text": ""})
    ], f"save_notes(text={text!r}) made {len(posts)} gateway call(s) and answered {out!r}"
    assert json.loads(out)["ok"] is True


def test_a_text_is_saved_as_before(posts):
    out = mcp_mate._call_tool("save_notes", {"text": "  Ship it.  "})
    assert posts == [("/api/member/self/notes", {"text": "Ship it."})]
    assert json.loads(out)["ok"] is True


@pytest.mark.parametrize("args", [{}, {"text": None}], ids=["missing", "null"])
def test_a_call_without_text_is_still_refused(posts, args):
    out = mcp_mate._call_tool("save_notes", args)
    assert out.startswith("Error: text: required"), out
    assert posts == []


def test_a_text_over_the_cap_is_still_refused(posts):
    out = mcp_mate._call_tool("save_notes", {"text": "x" * (member_goals.NOTES_MAX_CHARS + 1)})
    assert out.startswith("Error: text"), out
    assert posts == []
