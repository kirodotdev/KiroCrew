"""``connectionCrewSignIn`` on the /api/mcp rows a Connections card owns."""

from __future__ import annotations

from kiro_crew.connections import crew_oauth
from kiro_crew.dashboard.handlers import mcp_probe

_NOTION_URL = "https://mcp.notion.com/mcp"


def _rows() -> list[dict]:
    return [
        {"name": "notion", "url": _NOTION_URL},
        # The card's slug at another url is not the card's row.
        {"name": "linear", "url": "https://example.com/mcp", "connectionCrewSignIn": True},
        {"name": "my-server", "url": "https://example.com/other"},
    ]


def test_marks_only_the_card_rows_crew_sign_in_may_hold(monkeypatch):
    monkeypatch.setattr(crew_oauth, "manages", lambda slug: slug in {"notion", "linear"})
    rows = _rows()
    mcp_probe._annotate_crew_sign_in_card(rows)
    assert rows[0]["connectionCrewSignIn"] is True
    # A stale key from a cached row is cleared.
    assert "connectionCrewSignIn" not in rows[1]
    assert "connectionCrewSignIn" not in rows[2]


def test_marks_nothing_while_crew_sign_in_serves_no_provider(monkeypatch):
    monkeypatch.setattr(crew_oauth, "manages", lambda slug: False)
    rows = _rows()
    mcp_probe._annotate_crew_sign_in_card(rows)
    assert not any("connectionCrewSignIn" in row for row in rows)
