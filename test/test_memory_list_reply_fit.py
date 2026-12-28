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

    def start(rows: list[dict[str, Any]], named: dict[str, Any] | None = None):
        def post(_path: str, body: dict[str, Any], **_kw: Any) -> dict[str, Any]:
            offset, limit = body.get("offset", 0), body.get("limit", 25)
            page = rows[offset : offset + limit]
            more = offset + limit < len(rows)
            return {
                **(named or {}),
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


# KAS saves a tool result of this many characters or more to a file and shows the
# model only its first and last 500.
_KAS_CUT = 30_000


def test_a_default_page_on_kas_stays_under_its_cut_and_resumes_at_the_first_row_left_out(ask):
    """The route names ``read_budget`` for a caller on KAS; the page is fitted to it."""
    from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY

    rows = _rows(25, FACT_CHARS)
    whole, _ = ask(rows)()
    assert len(whole) >= _KAS_CUT, "the default page must overflow KAS's cut"

    sent, page = ask(rows, {"read_budget": KAS_SKILL_READ_CAPACITY})()

    shown = len(page["entries"])
    assert len(sent) <= KAS_SKILL_READ_CAPACITY < _KAS_CUT
    assert 0 < shown < 25 and page["entries"] == rows[:shown]
    assert (page["has_more"], page["next_offset"]) == (True, shown)
    assert "read_budget" not in page, "the bound is the tool's, not the page's"


def test_a_page_under_the_kas_cut_is_the_same_reply_on_kas(ask):
    from kiro_crew.skills_body_reads import KAS_SKILL_READ_CAPACITY

    rows = _rows(8, 200)
    assert ask(rows, {"read_budget": KAS_SKILL_READ_CAPACITY})(limit=5)[0] == ask(rows)(limit=5)[0]


def test_a_last_page_only_just_over_the_budget_keeps_its_own_pagination_fields(ask):
    """Fitting must not flip ``has_more`` for a page that keeps every row."""
    rows = _rows(8, 200)
    whole = mcp_mate._render(
        {"ok": True, "entries": rows, "total": 8, "has_more": False, "next_offset": None}
    )
    # One character under the whole page: it only fits if ``has_more`` flips to true.
    sent, page = ask(rows, {"read_budget": len(whole) - 1})()
    assert len(page["entries"]) < 8, "a page over the budget leaves a row out"
    assert (page["has_more"], page["next_offset"]) == (True, len(page["entries"]))
    # Equal to the budget: nothing is left out and nothing is flipped.
    sent, page = ask(rows, {"read_budget": len(whole)})()
    assert sent == whole and (page["has_more"], page["next_offset"]) == (False, None)
