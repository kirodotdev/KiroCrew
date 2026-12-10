"""``dashboard_fields`` keeps the LESSON of a value mistake the Bot later corrected.

A value refusal (``wrong_type`` and its siblings) is answered by a later accepted write
to the SAME field, so the group's ``corrected_to`` names the field that was refused. The
mistake book then has nothing to say "use instead": the name was right and the value was
wrong. Rendering that group as "use `<the same field>` instead" drops the refusal's
reason -- what type the field wants -- which is the one thing the book is there to keep.

Built through the real write and fields routes and the real ``kirocrew-panel`` tool
entry point, in a throwaway data home, the way ``test_agent_panel_routes_dashboard``'s
clear tests drive it.
"""

from __future__ import annotations

import asyncio

import pytest
from agent_panel_routes_helpers import (  # noqa: F401 -- fixtures are used by name
    _client,
    _crew_log_on,
    vetted_fixture,
)

# Bound at collection, before conftest's autouse ``gateway_posts`` swaps
# ``mcp_core._post`` for its recorder in each test.
from kiro_crew.mcp_core import _get as _real_mcp_get
from kiro_crew.mcp_core import _post as _real_mcp_post


async def _tool(name: str, args: dict) -> str:
    from kiro_crew import mcp_panel

    return await asyncio.wait_for(asyncio.to_thread(mcp_panel._call_tool, name, args), timeout=60)


def _book_lines(reply: str) -> list[str]:
    """The mistake-book rows of a ``dashboard_fields`` reply."""
    lines = reply.splitlines()
    try:
        start = lines.index("Your mistake book (refused writes you have made before):")
    except ValueError:
        return []
    rows = []
    for line in lines[start + 1 :]:
        if not line.startswith("  "):
            break
        rows.append(line.strip())
    return rows


@pytest.mark.asyncio
async def test_a_corrected_wrong_type_keeps_what_the_field_wants(vetted, monkeypatch):
    from kiro_crew import mcp_core, mcp_panel

    monkeypatch.setattr(mcp_panel, "_post", _real_mcp_post)
    monkeypatch.setattr(mcp_panel, "_get", _real_mcp_get)

    # The conductor's own default page: `needs_you` is an agentic ARRAY field.
    async with _client("kirocrew-conductor") as c:
        monkeypatch.setattr(mcp_core, "_API", f"http://127.0.0.1:{c.server.port}")
        monkeypatch.setattr(mcp_core, "_API_UNIX_SOCKET", "")
        monkeypatch.setattr(mcp_core, "_internal_secret", lambda: "unused-by-this-app")
        monkeypatch.setattr(mcp_core, "_resolve_session_key_strict", lambda: "dashboard:chat-1")

        # The common slip: one line as a bare string instead of a list of lines.
        refused = await _tool(
            "dashboard_write", {"field": "needs_you", "value": "approve the plan"}
        )
        assert refused.startswith("Error:") and "wants array" in refused, refused

        fixed = await _tool(
            "dashboard_write", {"field": "needs_you", "value": ["approve the plan"]}
        )
        assert "It corrected an earlier refused write." in fixed, fixed

        reply = await _tool("dashboard_fields", {})

    rows = [row for row in _book_lines(reply) if "wrong_type on `needs_you`" in row]
    assert len(rows) == 1, reply
    row = rows[0]
    # The lesson is the TYPE the field wants. Telling the Bot to "use `needs_you`
    # instead" of `needs_you` names the field it already used and teaches nothing.
    assert "use `needs_you` instead" not in row, row
    assert "wants array" in row, row
    assert row.endswith("(a later write fixed it)"), row


def _book(mistakes: list[dict]) -> list[str]:
    from kiro_crew.mcp_panel import _render_fields

    out = _render_fields(
        {
            "template": {"id": "fixture-board", "version": 1},
            "instance_version": 2,
            "fields": [],
            "mistakes": mistakes,
        }
    )
    return _book_lines(out)


def test_a_name_correction_still_names_the_other_field():
    rows = _book(
        [
            {
                "code": "unknown_field",
                "field": "ask",
                "count": 1,
                "reason": "'ask' is not a field of this page",
                "use_instead": "asks",
            }
        ]
    )
    assert rows == ["once: unknown_field on `ask` -- use `asks` instead"]


def test_an_uncorrected_mistake_keeps_its_reason():
    rows = _book(
        [
            {
                "code": "wrong_type",
                "field": "credits",
                "count": 2,
                "reason": "'credits' wants number, and this value is string.",
            }
        ]
    )
    assert rows == [
        "2 times: wrong_type on `credits` -- 'credits' wants number, and this value is string."
    ]


def test_a_corrected_value_mistake_with_no_stored_reason_still_reads_whole():
    rows = _book(
        [
            {
                "code": "wrong_type",
                "field": "credits",
                "count": 1,
                "reason": "",
                "use_instead": "credits",
            }
        ]
    )
    assert rows == ["once: wrong_type on `credits` -- a later write fixed it"]
