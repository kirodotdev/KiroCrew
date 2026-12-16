"""A GitLab issue's comments reach the Issues panel oldest first.

GitLab's notes API (``GET /projects/:id/issues/:iid/notes``) sorts by
``created_at`` and defaults to ``sort=desc``. The panel renders ``comments`` in
list order, and the GitHub, Jira and Linear reads of the same panel hand their
comments over oldest first (Linear sorts on ``createdAt``), so
``_fetch_gitlab_issue`` asks for the newest page and turns it around.

The fake ``glab`` below follows the documented notes ordering and page size, so
it answers exactly as GitLab does to whatever query the read sends.
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import pytest
from source_providers_helpers import _clear_shared_fetch_state  # noqa: F401
from source_providers_helpers import _mock_source_sel_fixture  # noqa: F401
from source_providers_helpers import _no_visibility_refresh_side_task  # noqa: F401

from kiro_crew.dashboard.handlers import source_providers as source

ISSUE_URL = "https://gitlab.com/acme/service/-/issues/42"

# Five user notes and one system note, written in this order.
NOTES = [
    {"id": 101, "body": "Panel is blank after a reload", "created_at": "2026-07-01T09:00:00Z"},
    {"id": 102, "body": "Which browser?", "created_at": "2026-07-01T10:00:00Z"},
    {"id": 103, "body": "Firefox 140", "created_at": "2026-07-01T11:00:00Z"},
    {"id": 104, "system": True, "body": "added ~bug label", "created_at": "2026-07-01T11:30:00Z"},
    {"id": 105, "body": "Reproduced on Firefox", "created_at": "2026-07-01T12:00:00Z"},
    {"id": 106, "body": "Fixed in !34, please retest", "created_at": "2026-07-01T13:00:00Z"},
]


def _gitlab_notes_reply(api_path: str, notes: list[dict]) -> list[dict]:
    """The first notes page as GitLab returns it: by ``order_by`` (default created_at),
    ``sort`` default desc, ``per_page`` rows (default 20)."""
    query = parse_qs(urlsplit(api_path).query)
    order_by = query.get("order_by", ["created_at"])[0]
    descending = query.get("sort", ["desc"])[0] != "asc"
    rows = sorted(notes, key=lambda note: note[order_by], reverse=descending)
    rows = rows[: int(query.get("per_page", ["20"])[0])]
    return [{**note, "author": {"username": f"user{note['id']}"}} for note in rows]


def _fake_glab(notes: list[dict], user_notes_count: int):
    async def fake_run(*argv: str, **_kwargs: object):
        api_path = argv[2]
        if "with_labels_details" in api_path:
            return {
                "iid": 42,
                "title": "Blank panel",
                "state": "opened",
                "user_notes_count": user_notes_count,
            }
        if "/notes" in api_path:
            return _gitlab_notes_reply(api_path, notes)
        if api_path.endswith("/related_merge_requests"):
            return []
        raise AssertionError(api_path)

    return fake_run


@pytest.mark.asyncio
async def test_gitlab_issue_comments_read_oldest_first(monkeypatch) -> None:
    monkeypatch.setattr(source, "_run_json", _fake_glab(NOTES, user_notes_count=5))

    data = await source._fetch_gitlab_issue(source.parse_source_url(ISSUE_URL))

    # The panel renders `comments` in list order: the conversation must read top-down.
    assert [comment["body"] for comment in data["comments"]] == [
        "Panel is blank after a reload",
        "Which browser?",
        "Firefox 140",
        "Reproduced on Firefox",
        "Fixed in !34, please retest",
    ]
    assert "comments" not in data["partialSections"]


@pytest.mark.asyncio
async def test_gitlab_issue_long_thread_keeps_the_newest_page(monkeypatch) -> None:
    # One note more than a page holds: the read keeps the newest page (an ascending
    # read would keep the oldest), still shown oldest first, and marks it partial.
    count = source._SECONDARY_PAGE_SIZE + 1
    notes = [
        {"id": n, "body": f"note {n}", "created_at": f"2026-07-01T{n // 60:02d}:{n % 60:02d}:00Z"}
        for n in range(1, count + 1)
    ]
    monkeypatch.setattr(source, "_run_json", _fake_glab(notes, user_notes_count=count))

    data = await source._fetch_gitlab_issue(source.parse_source_url(ISSUE_URL))

    assert [comment["body"] for comment in data["comments"]] == [
        f"note {n}" for n in range(2, count + 1)
    ]
    assert "comments" in data["partialSections"]
