# SPDX-License-Identifier: Apache-2.0
"""A ``kirocrew-mate`` write whose gateway reply was lost says the outcome is unknown.

``mcp_core_parts.gateway._post`` sets ``transport_error`` when the request may have
reached the gateway before this client stopped waiting (most often its read timeout
while the route is still writing). The route then still saves: a report filed under
the Bot's reports with its notification, a key-result reading, the notes, the Bot's
own name or face. Telling the Bot "was not saved; do not say it was" makes it save
again, so the user gets a second report and a second notification. Same rule as the
artifact, lesson and send_message tools.
"""

from __future__ import annotations

import json

import pytest

from kiro_crew import mcp_mate

_LOST = {"error": "timed out", "transport_error": True}

_WRITES = {
    "save_goal_report": {"kind": "weekly", "title": "Week 49", "markdown": "# Done"},
    "key_result_progress": {"id": "k0123abcd", "current": "42"},
    "save_notes": {"text": "Ship the release notes."},
    "update_self": {"display_name": "Ada"},
}

#: The definite-failure line each write appends to a refusal.
_NOT_SAVED = ("was not saved", "were not saved", "Nothing about you changed")


class _Gateway:
    """A fake gateway that records each write it applies and answers *reply*."""

    def __init__(self, reply: dict, *, lands: bool) -> None:
        self.reply = reply
        self.lands = lands
        self.applied: list[str] = []

    def post(self, path, payload, session_key=""):
        if self.lands:
            self.applied.append(path)
        return dict(self.reply)


def _call(monkeypatch, tool: str, reply: dict, *, lands: bool) -> tuple[str, _Gateway]:
    gw = _Gateway(reply, lands=lands)
    monkeypatch.setattr(mcp_mate, "_post", gw.post)
    monkeypatch.setattr(mcp_mate, "_strict_session_key", lambda: ("dashboard_chat-1", ""))
    return mcp_mate._call_tool(tool, dict(_WRITES[tool])), gw


@pytest.mark.parametrize("lands", [True, False], ids=["write-landed", "write-lost"])
@pytest.mark.parametrize("tool", sorted(_WRITES))
def test_a_lost_reply_says_the_outcome_is_unknown_whether_or_not_it_landed(
    monkeypatch, tool, lands
):
    text, gw = _call(monkeypatch, tool, _LOST, lands=lands)
    assert len(gw.applied) == (1 if lands else 0)
    assert text.startswith("Error: timed out. The outcome is unknown"), text
    assert not any(phrase in text for phrase in _NOT_SAVED), text


def test_every_write_names_how_to_check_and_none_claims_a_failure(monkeypatch):
    replies = {tool: _call(monkeypatch, tool, _LOST, lands=True)[0] for tool in _WRITES}
    claimed = {t: r for t, r in replies.items() if any(p in r for p in _NOT_SAVED)}
    assert claimed == {}, f"{len(claimed)} of {len(_WRITES)} writes claimed a failure"
    # Each one says what to look at, so the Bot checks before it writes again.
    assert all("Do not say it failed." in r for r in replies.values()), replies
    assert len(set(replies.values())) == len(replies), "each write needs its own check"


@pytest.mark.parametrize("tool", sorted(_WRITES))
def test_a_refusal_still_says_nothing_was_saved(monkeypatch, tool):
    reply = {"error": "no key result has that id", "code": "key_result_not_found"}
    text, _ = _call(monkeypatch, tool, reply, lands=False)
    assert text.startswith("Error: no key result has that id (key_result_not_found)")
    assert any(phrase in text for phrase in _NOT_SAVED), text


@pytest.mark.parametrize("tool", sorted(_WRITES))
def test_a_refused_connection_still_says_nothing_was_saved(monkeypatch, tool):
    """Nothing reached the gateway, so "not saved" is true there."""
    text, _ = _call(monkeypatch, tool, {"error": "refused", "refused": True}, lands=False)
    assert "outcome is unknown" not in text
    assert any(phrase in text for phrase in _NOT_SAVED), text


@pytest.mark.parametrize("tool", sorted(_WRITES))
def test_a_slow_reply_that_arrives_reads_as_saved(monkeypatch, tool):
    reply = {"ok": True, "title": "Week 49", "url": "/r/1", "changed": ["display_name"]}
    text, gw = _call(monkeypatch, tool, reply, lands=True)
    assert len(gw.applied) == 1
    assert json.loads(text)["ok"] is True, text
