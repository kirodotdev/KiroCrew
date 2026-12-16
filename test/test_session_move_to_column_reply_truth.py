"""``session_move_to_column`` says a card moved into a column only when the board shows it there.

The drop route gives the card the column's one status tag and keeps its plain
labels; that is the board drag's own rule. A column that filters on that status
AND a label (``mode: all``) still does not show a card without the label, and a
``mode: none`` column never shows the status it excludes. This drives the real
``POST /api/chat/slots/{slot}/drop`` route, feeds its answer to the tool, and
judges the reply against the board's own column filter (``columnMatches`` in
``website/src/pages/chat-sidebar/board.ts``).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_state, _make_tags_app

from kiro_crew.dashboard import chat_tag_grants
from kiro_crew.dashboard.state import _ChatSlot
from kiro_crew.mcp_dashboard import TABLE
from kiro_crew.mcp_tools.dashboard_client import InMemoryDashboardClient
from kiro_crew.mcp_tools.table import Caller, ToolContext

_INTERNAL = {"X-Internal-Secret": "s3cret", "X-Internal-Caller": "kirocrew-dashboard"}
_SAVE = "kiro_crew.dashboard.chat_tags.save_slot_off_loop"


@pytest.fixture(autouse=True)
def _hermetic(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    from kiro_crew.dashboard import token_secret

    _floor_monkeypatch.setattr(token_secret, "_get_secret", lambda: b"test-signing-key")


def _tag(tid: str, name: str, *, status: bool) -> dict[str, Any]:
    return {"id": tid, "name": name, "color": "#000000", "order": 0, "status": status}


def _board_shows(col: dict, tags: list[str]) -> bool:
    """``columnMatches`` for a tag column, as the board UI draws it."""
    ids = col.get("tag_ids") or []
    if not ids:
        return not tags if col.get("include_untagged") else True
    if col.get("include_untagged") and not tags:
        return True
    have = set(tags)
    if col.get("mode") == "all":
        return all(t in have for t in ids)
    if col.get("mode") == "none":
        return not any(t in have for t in ids)
    return any(t in have for t in ids)


_COLUMNS = [
    {"id": "col-todo", "name": "Todo", "tag_ids": ["todo"], "mode": "any", "order": 0},
    # The person's "Review · backend" lane: status Review AND label backend.
    {
        "id": "col-rb",
        "name": "Review backend",
        "tag_ids": ["review", "backend"],
        "mode": "all",
        "order": 1,
    },
    {"id": "col-review", "name": "Review", "tag_ids": ["review"], "mode": "any", "order": 2},
    {
        "id": "col-rb-any",
        "name": "Review or backend",
        "tag_ids": ["review", "backend"],
        "mode": "any",
        "order": 3,
    },
    {"id": "col-review-all", "name": "Only review", "tag_ids": ["review"], "mode": "all"},
    {"id": "col-not-review", "name": "Not in review", "tag_ids": ["review"], "mode": "none"},
    {
        "id": "col-review-untagged",
        "name": "Review or untagged",
        "tag_ids": ["review"],
        "mode": "any",
        "include_untagged": True,
    },
    {
        "id": "col-rb-untagged",
        "name": "Review backend or untagged",
        "tag_ids": ["review", "backend"],
        "mode": "all",
        "include_untagged": True,
    },
    {"id": "col-two", "name": "Todo and review", "tag_ids": ["review", "todo"], "mode": "all"},
    {"id": "col-backend", "name": "Backend", "tag_ids": ["backend"], "mode": "any"},
]


async def _real_drop(
    tmp_path, column_id: str, slot_tags: list[str]
) -> tuple[dict, list[str], list[dict]]:
    state = _make_state(tmp_path)
    state._tags = [
        _tag("todo", "Todo", status=True),
        _tag("review", "Review", status=True),
        _tag("backend", "backend", status=False),
        _tag("frontend", "frontend", status=False),
    ]
    state._tag_boards = [dict(c) for c in _COLUMNS]
    app = _make_tags_app(state)
    for tid in ("todo", "review"):
        chat_tag_grants.mint_grant(tid, policy="add-remove", status=True)
    chat_tag_grants.refresh_cache()
    slot = _ChatSlot("chat-3-300")
    slot.tags = list(slot_tags)
    state._slots["chat-3-300"] = slot
    async with TestClient(TestServer(app)) as client:
        with patch(_SAVE, return_value=True):
            resp = await client.post(
                "/api/chat/slots/chat-3-300/drop", json={"column_id": column_id}, headers=_INTERNAL
            )
            assert resp.status == 200
            body = await resp.json()
    return body, list(slot.tags), [dict(t) for t in state._tags]


def _tool_reply(column: str, drop_answer: dict, tags: list[dict]) -> str:
    dash = InMemoryDashboardClient(
        {
            "GET /api/chat/tag-columns": _COLUMNS,
            "GET /api/chat/tags": tags,
            "GET /api/chat/slots": [
                {"key": "chat-1-100", "title": "Caller", "created": "c1"},
                {"key": "chat-3-300", "title": "Worker", "created": "c3"},
            ],
            "POST /api/chat/slots/{slot}/drop": drop_answer,
        }
    )
    ctx = ToolContext(dash, Caller.strict("dashboard:chat-1-100"))
    return TABLE.call("session_move_to_column", {"session": "chat-3-300", "column": column}, ctx)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "column_id, slot_tags",
    [
        pytest.param("col-rb", ["todo", "frontend"], id="all_label_missing"),
        pytest.param("col-rb", ["todo", "backend"], id="all_label_present"),
        pytest.param("col-review", ["todo", "frontend"], id="status_column"),
        pytest.param("col-rb-any", ["todo"], id="any_status_or_label"),
        pytest.param("col-review-all", ["todo"], id="all_status_only"),
        pytest.param("col-not-review", ["todo"], id="none_status"),
        pytest.param("col-review-untagged", [], id="any_plus_untagged"),
        pytest.param("col-rb-untagged", ["todo", "frontend"], id="all_plus_untagged"),
        pytest.param("col-two", ["frontend"], id="two_statuses_not_a_lane"),
        pytest.param("col-backend", ["todo"], id="label_only_not_a_lane"),
    ],
)
async def test_the_reply_names_the_column_only_when_the_board_shows_the_card(
    tmp_path, column_id, slot_tags
) -> None:
    answer, stored, tags = await _real_drop(tmp_path, column_id, slot_tags)
    col = next(c for c in _COLUMNS if c["id"] == column_id)
    out = _tool_reply(col["name"], answer, tags)
    moved = out.startswith(f"Moved session `chat-3-300` into column `{col['name']}`.")
    assert moved == (answer.get("ok") is True and _board_shows(col, stored)), (stored, out)
    if answer.get("ok") is not True:
        assert out.startswith("Not moved: session `chat-3-300` stays put"), out
    elif not moved:
        assert out.startswith(
            f"Session `chat-3-300` took the status of column `{col['name']}`"
        ), out


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "column_id, slot_tags, reply",
    [
        pytest.param(
            "col-rb",
            ["todo", "frontend"],
            "Session `chat-3-300` took the status of column `Review backend`, but the board "
            "does not show it there: the column shows tags `Review`, `backend` (match all), "
            "and the session lacks `backend`. Tags now: `frontend`, `Review`.",
            id="all_label_missing",
        ),
        pytest.param(
            "col-not-review",
            ["todo"],
            "Session `chat-3-300` took the status of column `Not in review`, but the board "
            "does not show it there: the column shows tags `Review` (match none), and the "
            "session carries `Review`. Tags now: `Review`.",
            id="none_status",
        ),
    ],
)
async def test_a_card_the_column_does_not_show_reads_as_not_shown_there(
    tmp_path, column_id, slot_tags, reply
) -> None:
    answer, stored, tags = await _real_drop(tmp_path, column_id, slot_tags)
    assert answer == {"ok": True, "tags": stored}
    col = next(c for c in _COLUMNS if c["id"] == column_id)
    assert _tool_reply(col["name"], answer, tags) == reply
