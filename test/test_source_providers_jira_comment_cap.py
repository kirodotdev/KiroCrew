"""A Jira issue with more comments than the panel keeps says its comments are partial.

The comments ride the one issue read, and the reader keeps the first
``_JIRA_MAX_COMMENTS`` of them. Whether the comments were left out by the read
(the ticket's ``total`` is larger) or cut by that cap, ``comments`` lands in
``partialSections``, which the Issues panel shows as its "Provider results may be
partial" line.
"""

from __future__ import annotations

import pytest
from source_providers_helpers import _clear_shared_fetch_state  # noqa: F401
from source_providers_helpers import _mock_source_sel_fixture  # noqa: F401
from source_providers_helpers import _no_visibility_refresh_side_task  # noqa: F401
from test_source_providers_jira import _jira_fetch

from kiro_crew.dashboard.source_providers import jira


def _comments(count: int, *, total: int | None = None) -> dict:
    return {
        "summary": "A long ticket",
        "comment": {
            "comments": [
                {"id": str(i), "author": {"displayName": "Dana"}, "body": f"comment {i}"}
                for i in range(count)
            ],
            "total": count if total is None else total,
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "count",
    [jira._JIRA_MAX_COMMENTS + 1, jira._JIRA_MAX_COMMENTS * 2 + 20, jira._JIRA_MAX_COMMENTS * 20],
)
async def test_comments_cut_to_the_cap_are_declared_partial(monkeypatch, count: int) -> None:
    issue, _seen = await _jira_fetch(monkeypatch, _comments(count))

    assert len(issue["comments"]) == jira._JIRA_MAX_COMMENTS
    assert issue["commentCount"] == count
    assert "comments" in issue["partialSections"]


@pytest.mark.asyncio
async def test_comments_beyond_the_read_stay_declared_partial(monkeypatch) -> None:
    """The read itself returned fewer than the issue holds, and fewer than the cap."""
    kept = jira._JIRA_MAX_COMMENTS - 1
    total = jira._JIRA_MAX_COMMENTS * 5
    issue, _seen = await _jira_fetch(monkeypatch, _comments(kept, total=total))

    assert len(issue["comments"]) == kept
    assert issue["commentCount"] == total
    assert "comments" in issue["partialSections"]


@pytest.mark.asyncio
async def test_comments_cut_to_the_cap_without_a_total_are_declared_partial(monkeypatch) -> None:
    """An answer with no ``total`` still says the cap cut its comments."""
    fields = _comments(jira._JIRA_MAX_COMMENTS + 1)
    del fields["comment"]["total"]
    issue, _seen = await _jira_fetch(monkeypatch, fields)

    assert len(issue["comments"]) == jira._JIRA_MAX_COMMENTS
    assert "comments" in issue["partialSections"]


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 1, jira._JIRA_MAX_COMMENTS])
async def test_comments_within_the_cap_are_not_partial(monkeypatch, count: int) -> None:
    issue, _seen = await _jira_fetch(monkeypatch, _comments(count))

    assert len(issue["comments"]) == count
    assert "comments" not in issue["partialSections"]
