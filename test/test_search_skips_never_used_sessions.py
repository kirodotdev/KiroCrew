"""A never-used session (no title, no message) is not a session search hit.

The catalog titles a transcript with no title and no user message by its own
storage key (``dashboard_chat-3-1790874603``). A never-used tab, the blank tab the
chat page opens when no tab is left, leaves exactly such a transcript: a metadata
line and nothing else. Session search matched that key as if it were a title, with
the title boost, so a one-word query that is part of a storage key (``dashboard``,
``chat``) listed every never-used tab above the conversation that holds the word,
and with ``search_chat_history``'s default limit of 10 the conversation was not
listed at all.

An untitled session that holds text is listed under its key too and keeps
matching it; only a session with nothing a reader could find is left out. Each
query runs on the scan path (index off) and on the index path (after a backfill),
which must agree.
"""

from __future__ import annotations

import pytest

from kiro_crew import history_search, mcp_core
from kiro_crew._sqlite_compat import fts5_available
from kiro_crew.history import ConversationLog
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

#: Never-used tabs on disk: more than ``search_chat_history``'s default limit of 10.
NEVER_USED = 12
CONVERSATION = "dashboard_chat-90-1790870000"
#: Untitled, with text: its only row is an assistant notice, so it is listed by its key.
UNTITLED_WITH_TEXT = "dashboard_chat-50-1790875000"
EMPTY_TABS = {f"dashboard_chat-{n}-17908746{n:02d}" for n in range(NEVER_USED)}


def _seed(base) -> ConversationLog:
    log = ConversationLog(base_dir=base)
    # A real conversation about the dashboard, titled as a person would see it.
    log.update_metadata("dashboard:chat-90-1790870000", {"title": "Sidebar overflow fix"})
    log.append(
        "dashboard:chat-90-1790870000", "user", "the dashboard sidebar overflows on chat screens"
    )
    log.append("dashboard:chat-90-1790870000", "assistant", "I changed the dashboard grid")
    log.append("dashboard:chat-50-1790875000", "assistant", "a notice about the deploy")
    # Tabs opened and closed without a message: a metadata line only.
    for n in range(NEVER_USED):
        log.update_metadata(f"dashboard:chat-{n}-17908746{n:02d}", {"agent": "kirocrew"})
    return log


@pytest.fixture(params=["scan", "index"])
def log(request, tmp_path, monkeypatch):
    """The seeded log, searched by transcript scan or through a backfilled index."""
    seeded = _seed(tmp_path)
    if request.param == "index":
        if not fts5_available():
            pytest.skip("SQLite built without FTS5")
        # The transcripts above are written moments before the backfill reads them.
        monkeypatch.setattr(history_search, "_INDEX_QUIET_WINDOW_SECS", 0.0)
        report = seeded._catalog_projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)
        assert report["indexed"] >= 2
    else:
        seeded._catalog_projection.search_index.available = False
    yield seeded
    seeded._catalog_projection.search_index.close()


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("dashboard", {CONVERSATION, UNTITLED_WITH_TEXT}),
        ("chat", {CONVERSATION, UNTITLED_WITH_TEXT}),
        # Digits of the empty tabs' mint time, held by nothing but their keys.
        ("1790874", set()),
        ("title:chat -zzz", {UNTITLED_WITH_TEXT}),
        ("chat deploy", {UNTITLED_WITH_TEXT}),
        ("notice", {UNTITLED_WITH_TEXT}),
    ],
)
def test_a_never_used_session_does_not_match_its_storage_key(log, query, expected):
    rows = log.search_sessions(query, limit=50, by_meaning=False)

    assert {row["key"] for row in rows} == expected
    # The empty tabs still count as sessions the search covered.
    if not query.startswith("title:"):
        assert (rows.searched, rows.eligible) == (NEVER_USED + 2, NEVER_USED + 2)


#: Real sessions, a query, the order without empty tabs, and how many empty tabs.
#: Two mirrored sessions where "dashboard" is the rarer word: tabs whose keys say it
#: must not make it the commoner word. A short and a long session: tabs of no text
#: must not drag the mean length down and so penalise the long one.
WEIGHT_CASES = [
    (
        {
            "say-dashboard": "dashboard dashboard dashboard dashboard grid",
            "say-grid": "dashboard grid grid grid grid",
            "grid-only": "grid notes",
        },
        "dashboard grid",
        ["say-dashboard", "say-grid"],
        NEVER_USED,
    ),
    (
        {
            "short": "configuration " * 3 + "x",
            "long": "configuration " * 20 + " ".join(f"filler{i}" for i in range(1000)),
            "other": "nothing here " * 20,
        },
        "configuration",
        ["long", "short"],
        200,
    ),
]


@pytest.mark.parametrize("path", ["scan", "index"])
@pytest.mark.parametrize(("texts", "query", "order", "tabs"), WEIGHT_CASES)
def test_never_used_sessions_do_not_weigh_the_ranking(
    tmp_path, monkeypatch, path, texts, query, order, tabs
):
    seeded = ConversationLog(base_dir=tmp_path)
    for key, text in texts.items():
        seeded.update_metadata(key, {"title": f"t {key}"})
        seeded.append(key, "user", text)
    for n in range(tabs):
        seeded.update_metadata(f"dashboard:chat-{n}-1790874{n:03d}", {"agent": "kirocrew"})
    if path == "index":
        if not fts5_available():
            pytest.skip("SQLite built without FTS5")
        monkeypatch.setattr(history_search, "_INDEX_QUIET_WINDOW_SECS", 0.0)
        seeded._catalog_projection.backfill_index(budget_secs=FALLBACK_TIMEOUT_SECS)
    else:
        seeded._catalog_projection.search_index.available = False
    try:
        rows = seeded.search_sessions(query, limit=50, by_meaning=False)
    finally:
        seeded._catalog_projection.search_index.close()

    assert [row["key"] for row in rows] == order


def test_a_title_only_query_skips_never_used_sessions_too(log):
    # Matched on listing titles alone, and agreeing with ``title:chat -zzz`` above.
    rows = log.search_sessions("title:dashboard", limit=50, by_meaning=False)

    assert {row["key"] for row in rows} == {UNTITLED_WITH_TEXT}


def test_a_session_with_a_message_but_no_text_still_matches_its_key(tmp_path):
    # An empty user turn (an attachment-only message holds no text either) is a
    # message: Older Sessions lists the session, so search keeps finding it.
    seeded = ConversationLog(base_dir=tmp_path)
    seeded.append("dashboard:chat-7-1790874700", "user", "")
    seeded._catalog_projection.search_index.available = False

    rows = seeded.search_sessions("dashboard", limit=50, by_meaning=False)

    assert [row["key"] for row in rows] == ["dashboard_chat-7-1790874700"]


def test_the_listing_still_shows_a_never_used_session_by_its_key(log):
    titles = {meta["key"]: meta["title"] for meta in log.list_sessions()}

    assert all(titles[key] == key for key in EMPTY_TABS)


@pytest.fixture
def mcp_home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_SESSION_KEY", "dashboard:global-v1")
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    base = tmp_path / "sessions"
    base.mkdir(parents=True)
    _seed(base)


def test_search_chat_history_lists_the_conversation_not_empty_tabs(mcp_home):
    out = mcp_core._call_tool_inner("search_chat_history", {"query": "dashboard"})

    listed_empty = sorted(key for key in EMPTY_TABS if key in out)
    assert listed_empty == [], f"never-used sessions listed:\n{out[:600]}"
    assert CONVERSATION in out, out[:600]
