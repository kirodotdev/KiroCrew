"""A forge-reference search's excerpt lands where the gate matched, not inside a longer number.

``pr 4411`` gates on the spellings of pull request 4411 with a digit boundary
(``count_needle``): ``4411`` inside ``144110`` does not count. The excerpt anchor must
skip the same matches, or the hit's excerpt shows a build number for a session that
matched on the pull request's own mention further down.
"""

from __future__ import annotations

import pytest

from kiro_crew import history_search, mcp_core
from kiro_crew.history import ConversationLog
from kiro_crew.mcp_core_parts import history as history_part
from kiro_crew.mcp_tools.sessions import _release_search_log


@pytest.fixture(autouse=True)
def established_session(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")


_EARLY = "build 2026.144110 failed on the runner"
_LATER = "I merged PR #4411 to fix the flaky runner"


def _seed(home) -> ConversationLog:
    sessions = home / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    cl = ConversationLog(base_dir=sessions)
    cl.append("dashboard_chat-1", "user", _EARLY)
    cl.append("dashboard_chat-1", "assistant", _LATER)
    cl.update_metadata("dashboard_chat-1", {"title": "Runner fix"})
    return cl


@pytest.mark.parametrize("query", ["pr 4411", "#4411", "pull request 4411"])
def test_the_tool_excerpt_skips_digits_inside_a_longer_number(tmp_path, monkeypatch, query):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _seed(tmp_path)
    out = mcp_core._call_tool_inner("search_chat_history", {"query": query})
    assert "`dashboard_chat-1`" in out
    assert "<<<#4411>>>" in out, f"the excerpt is not where the session matched:\n{out}"
    assert "144110" not in out, f"the excerpt shows a longer number:\n{out}"


def test_the_window_marks_the_bounded_match_when_both_sit_in_one_message():
    msgs = [{"role": "assistant", "content": "build 144110 broke; the fix landed as 4411 on main"}]
    snip = mcp_core._extract_history_snippet(msgs, "pr 4411")
    assert "as <<<4411>>> on" in snip, snip


def test_the_window_skips_a_number_its_cut_splits():
    # The window starts one character in, so the first ``4411`` it holds is the
    # tail of ``94411``: inside a longer number, not the match.
    head = "94411 " + "x" * (history_part._SNIPPET_RADIUS - 9) + " as "
    content = head + "4411 on main"
    msgs = [{"role": "assistant", "content": content}]
    snip = mcp_core._extract_history_snippet(msgs, "pr 4411")
    assert snip.startswith("…4411 x"), snip
    assert "as <<<4411>>> on" in snip, snip


def test_a_phrase_ending_in_the_reference_does_not_anchor_inside_a_longer_number():
    msgs = [
        {"role": "user", "content": "fix pr 44110 later"},
        {"role": "assistant", "content": "merged #4411, fix landed"},
    ]
    snip = mcp_core._extract_history_snippet(msgs, "fix pr 4411")
    # The phrase does not anchor inside ``44110``; the first message still gives the
    # excerpt through its own word, by the tier rule.
    assert "<<<fix pr 4411" not in snip, snip
    assert snip == "<<<fix>>> pr 44110 later", snip


def test_the_marker_receives_the_bounded_needle_the_anchor_chose(monkeypatch):
    # The tag rides on the needle from the tiers to the marker; a reader in between
    # that turned it into a plain ``str`` would bring the longer-number match back.
    seen = []
    real = history_part._casefold_match_span

    def spy(text, needle_cf, **kwargs):
        seen.append(needle_cf)
        return real(text, needle_cf, **kwargs)

    monkeypatch.setattr(history_part, "_casefold_match_span", spy)
    msgs = [{"role": "assistant", "content": "build 144110 broke; the fix landed as 4411 on main"}]
    history_part._extract_history_snippet(msgs, "pr 4411")
    assert seen and all(isinstance(n, history_search.BoundedSpelling) for n in seen), seen


@pytest.mark.parametrize("query", ["pr 4411 x4411", "4411 #4411"])
def test_a_phrase_the_digit_boundary_does_not_end_is_not_bounded(query):
    # ``x4411`` (unbounded, longer than ``4411``) ends the first phrase, and the
    # second starts with a digit, so neither phrase ends where a reference does.
    [first, *_] = mcp_core.snippet_needle_tiers(query)
    assert first[0] == query
    assert not isinstance(first[0], history_search.BoundedSpelling), first


def test_a_bare_number_still_matches_inside_a_longer_one(tmp_path, monkeypatch):
    # Plain digits gate as a substring, so the excerpt may sit inside a longer number.
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _seed(tmp_path)
    out = mcp_core._call_tool_inner("search_chat_history", {"query": "4411"})
    assert "2026.1<<<4411>>>0" in out, out


def test_the_dashboard_excerpt_skips_digits_inside_a_longer_number(tmp_path):
    cl = _seed(tmp_path)
    try:
        rows = cl.search_sessions("pr 4411", 10)
    finally:
        _release_search_log(cl)
    assert [r["key"] for r in rows] == ["dashboard_chat-1"]
    assert "#4411" in rows[0]["snippet"], rows[0]
    assert "144110" not in rows[0]["snippet"], rows[0]
