"""A Bot's ``memory_list`` page reaches it as whole JSON, however long its facts are.

Every kirocrew-mate tool answer leaves the server through ``build_tool_response``,
which keeps the first ``MAX_RESPONSE_LEN`` characters. A page holds up to
``LIST_PAGE_MAX`` rows and a fact may hold 4,096 bytes, so a full page rendered past
the cut and the Bot got torn JSON without the ``has_more`` and ``next_offset`` it
pages on. The tool leaves rows that do not fit for the next page instead.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from kiro_crew import mcp_mate
from kiro_crew.dashboard.member_memory_records import LIST_PAGE_MAX
from kiro_crew.validation import MAX_RESPONSE_LEN, build_tool_response

FACT_CHARS = 2_400


def _rows(count: int, chars: int) -> list[dict[str, Any]]:
    return [
        {
            "kind": "fact",
            "id": f"project.fact{n:02d}",
            "text": f"fact {n:02d} "
            + "the quick brown fox jumps over the lazy dog " * (chars // 44),
            "created_at": "2026-12-01T00:00:00Z",
            "updated_at": "2026-12-02T00:00:00Z",
            "confidence": 0.8,
        }
        for n in range(count)
    ]


@pytest.fixture
def ask(monkeypatch):
    """The ``memory_list`` tool over *rows*, paged as the route pages them, as the Bot receives it."""
    monkeypatch.setattr(mcp_mate, "_strict_session_key", lambda: ("dashboard:member-mate", ""))

    def start(rows: list[dict[str, Any]]):
        def post(_path: str, body: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            offset, limit = body.get("offset", 0), body.get("limit", 25)
            page = rows[offset : offset + limit]
            more = offset + limit < len(rows)
            return {
                "ok": True,
                "entries": page,
                "total": len(rows),
                "has_more": more,
                "next_offset": offset + limit if more else None,
            }

        monkeypatch.setattr(mcp_mate, "_post", post)

        def call(**args: Any) -> tuple[str, dict[str, Any]]:
            text = mcp_mate._call_tool_inner("memory_list", {"kind": "fact", **args})
            sent = build_tool_response(text)["content"][0]["text"]
            return sent, json.loads(sent)

        return call

    return start


def test_a_full_page_of_long_facts_is_whole_json_and_resumes_at_the_first_row_left_out(ask):
    rows = _rows(LIST_PAGE_MAX, FACT_CHARS)
    call = ask(rows)
    sent, page = call(limit=LIST_PAGE_MAX)
    shown = len(page["entries"])
    assert len(sent) <= MAX_RESPONSE_LEN
    assert 0 < shown < LIST_PAGE_MAX
    assert page["entries"] == rows[:shown]
    assert (page["total"], page["has_more"], page["next_offset"]) == (LIST_PAGE_MAX, True, shown)
    _, resumed = call(limit=LIST_PAGE_MAX, offset=page["next_offset"])
    assert resumed["entries"][0] == rows[shown]


def test_reading_on_from_next_offset_shows_every_row_once(ask):
    rows = _rows(LIST_PAGE_MAX, FACT_CHARS)
    call = ask(rows)
    seen: list[str] = []
    offset: int | None = 0
    while offset is not None:
        _, page = call(limit=LIST_PAGE_MAX, offset=offset)
        seen += [r["id"] for r in page["entries"]]
        offset = page["next_offset"]
    assert seen == [r["id"] for r in rows]


def test_the_last_page_that_does_not_fit_says_more_follows(ask):
    rows = _rows(30, 4_000)
    sent, page = ask(rows)(limit=LIST_PAGE_MAX)
    assert len(sent) <= MAX_RESPONSE_LEN and len(page["entries"]) < 30
    assert (page["has_more"], page["next_offset"]) == (True, len(page["entries"]))


def test_a_page_that_fits_is_rendered_exactly_as_before(ask):
    rows = _rows(8, 200)
    sent, page = ask(rows)(limit=5, offset=1)
    expected = mcp_mate._render(
        {"ok": True, "entries": rows[1:6], "total": 8, "has_more": True, "next_offset": 6}
    )
    assert sent == expected
    assert page["next_offset"] == 6


def test_a_page_of_one_row_stays_whole(ask):
    rows = _rows(1, 4_000)
    sent, page = ask(rows)(limit=1)
    assert page["entries"] == rows and page["has_more"] is False
