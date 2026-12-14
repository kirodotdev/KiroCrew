"""A forge-reference search's excerpt shows the reference, not an earlier mention of its repo.

``owner/repo#4411`` and a full PR URL gate on pull request 4411's spellings and add
the repo slug as a ranking-only needle. The excerpt must still anchor on the message
that names the pull request: the slug alone is in nearly every message of a chat
that works in that repository, so it says nothing about where the session matched.
"""

from __future__ import annotations

import pytest

from kiro_crew import history_search, mcp_core
from kiro_crew.history import ConversationLog

_EARLY = "cloned kirodotdev/KiroCrew and ran the unit tests on main"
_LATER = "PR #4411 fails because the runner times out on the e2e lane"


@pytest.fixture(autouse=True)
def established_session(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")


def _seed(sessions) -> ConversationLog:
    sessions.mkdir(parents=True, exist_ok=True)
    log = ConversationLog(base_dir=sessions)
    log.append("dashboard_chat-1", "user", _EARLY)
    log.append("dashboard_chat-1", "assistant", _LATER)
    log.update_metadata("dashboard_chat-1", {"title": "Runner fix"})
    return log


@pytest.mark.parametrize(
    "query",
    [
        "kirodotdev/KiroCrew#4411",
        "https://github.com/kirodotdev/KiroCrew/pull/4411",
    ],
    ids=["repo-sigil", "url"],
)
def test_history_search_excerpt_shows_the_reference(tmp_path, query):
    log = _seed(tmp_path / "sessions")

    rows = log.search_sessions(query, 10)

    assert [r["key"] for r in rows] == ["dashboard_chat-1"]
    assert "#4411" in rows[0]["snippet"], f"excerpt is not the PR mention: {rows[0]['snippet']!r}"


def test_search_chat_history_excerpt_shows_the_reference(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    _seed(tmp_path / "sessions")

    out = mcp_core._call_tool_inner("search_chat_history", {"query": "kirodotdev/KiroCrew#4411"})

    assert "`dashboard_chat-1`" in out
    assert "#4411" in out, f"the excerpt is not where the session matched:\n{out}"
    assert "cloned" not in out, f"the excerpt is the repo mention:\n{out}"


@pytest.mark.parametrize(
    ("query", "messages", "anchor"),
    [
        (
            "https://github.com/kirodotdev/KiroCrew/pull/4411",
            [
                "merged https://github.com/kirodotdev/KiroCrew/pull/4398 first",
                "now PR #4411 is green",
            ],
            "now PR #4411 is green",
        ),
        ("grp/proj!12", ["merge_requests in grp/proj are slow", "!12 is ready"], "!12 is ready"),
        ("o/r#9", ["we use o/r here", "#9 is it"], "#9 is it"),
        ("o/r#9 runner", ["we use o/r here", "#9 is it"], "#9 is it"),
        ("o/r#9 ci", ["we decided to wait", "now #9 is green"], "now #9 is green"),
        (
            "issue 5 timeout",
            ["it took 5 minutes to clone", "the timeout hits issue 5 again"],
            "the timeout hits issue 5 again",
        ),
        (
            "pr 5 timeout",
            ["it took 5 minutes to clone", "the timeout hits pr 5 again"],
            "the timeout hits pr 5 again",
        ),
    ],
    ids=[
        "other-pr-link-first",
        "gitlab",
        "one-digit",
        "one-digit-with-a-term",
        "one-digit-with-a-short-term",
        "bare-number-spelling-waits",
        "bare-number-spelling-waits-pr",
    ],
)
def test_the_excerpt_anchor_is_the_message_holding_the_reference(query, messages, anchor):
    hit = history_search.tiered_first_hit(messages, history_search.snippet_needle_tiers(query))

    assert hit is not None
    assert hit[0] == anchor


def test_the_slug_still_anchors_when_no_message_holds_the_reference():
    """The reference may sit in the title only; the repo mention is then the best excerpt."""
    messages = ["only kirodotdev/KiroCrew here", "nothing else"]

    hit = history_search.tiered_first_hit(
        messages, history_search.snippet_needle_tiers("kirodotdev/KiroCrew#4411")
    )

    assert hit is not None
    assert hit[0] == "only kirodotdev/KiroCrew here"
    assert hit[2] == "kirodotdev/kirocrew"


def test_the_slug_beats_a_short_term_inside_another_word():
    """A ``ci`` inside an early ``decided`` must not take the excerpt from the repo line."""
    messages = ["we decided to wait", "only kirodotdev/KiroCrew here"]

    hit = history_search.tiered_first_hit(
        messages, history_search.snippet_needle_tiers("kirodotdev/KiroCrew#4411 ci")
    )

    assert hit is not None
    assert hit[0] == "only kirodotdev/KiroCrew here"


def test_a_title_only_reference_still_gets_the_repo_excerpt(tmp_path):
    log = ConversationLog(base_dir=tmp_path / "sessions")
    log.append("dashboard_chat-1", "user", "nothing about it yet")
    log.append("dashboard_chat-1", "assistant", "cloned kirodotdev/KiroCrew for the runner")
    log.update_metadata("dashboard_chat-1", {"title": "PR #4411 runner fix"})

    rows = log.search_sessions("kirodotdev/KiroCrew#4411", 10)

    assert [r["key"] for r in rows] == ["dashboard_chat-1"]
    assert "kirodotdev/KiroCrew" in rows[0]["snippet"], rows[0]["snippet"]


def test_the_slug_is_still_a_scoring_needle():
    needles, _, _ = history_search.parse_search_query("kirodotdev/KiroCrew#4411")

    slug = [n for n in needles if n.text == "kirodotdev/kirocrew"]

    assert len(slug) == 1
    assert not slug[0].required
