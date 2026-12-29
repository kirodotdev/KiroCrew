"""The desktop agent's roster says what the person sees in the sidebar.

Which rows: one fixture (``fixtures/sidebar_rows.json``) for the roster's filter and the
sidebar's own, so neither side gains a filter alone. What each row says: rows built by
the real slot projection (``DashboardState.serialize_slots``), so a field that carries an
id, a key or a placeholder there is caught here and not in a hand-written row.

Where each spoken field's shown text comes from:

* title: ``title``, through the sidebar's untitled rule (``sessionDisplayTitle``)
* tags: ``tags`` holds ids; the chip shows the vocabulary's name (``state._tags``)
* folder: ``folder_id``; the folder's name and its parents' (``folder_breadcrumb``)
* state: ``pending_approval``, ``needs_input``, ``running``, ``interrupted`` (``tabStatus``)
* time: ``last_turn_ts``, else ``last_ts``, else ``created`` (``slotActivityTs``)
* summary: the side panel's cached summary, no row field
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from chat_test_helpers import _make_state

from kiro_crew.dashboard import desktop_agent_sessions as das

FIXTURE = Path(__file__).parent / "fixtures" / "sidebar_rows.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_the_roster_filter_lists_the_rows_the_sidebar_lists(case, monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.edition.EDITION", "lts" if case["lts"] else "oss")
    assert [r["key"] for r in das._sidebar_rows(case["rows"])] == case["expected"]


@pytest.fixture
def real_state(tmp_path, monkeypatch) -> Any:
    monkeypatch.setattr(das, "shared_stores", lambda: frozenset({""}))
    return _make_state(tmp_path)


def test_every_spoken_field_of_a_projected_row_is_what_the_person_sees(real_state) -> None:
    from kiro_crew.dashboard.chat_tags_store import _tag_by_id

    state = real_state
    state._tags = [
        {"id": "a1b2c3d4e5f6", "name": "payments", "color": "#fff", "order": 0},
        {"id": "0f1e2d3c4b5a", "name": "urgent", "color": "#fff", "order": 1},
    ]
    state._folders = [
        {"id": "f0f0f0f0f0f0", "name": "Shop", "parent_id": None, "order": 0},
        {"id": "e1e1e1e1e1e1", "name": "Checkout", "parent_id": "f0f0f0f0f0f0", "order": 0},
    ]
    slot = state.get_or_create_slot("billing")
    slot.title = "Refund flow"
    slot.tags = ["a1b2c3d4e5f6", "dead00000000", "0f1e2d3c4b5a"]
    slot.folder_id = "e1e1e1e1e1e1"
    slot.append("user", "refunds fail", "msg msg-u")
    slot.append("assistant", "fixed", "msg msg-a")
    state.get_or_create_slot("blank")
    assert _tag_by_id(state, "a1b2c3d4e5f6") is not None

    rows = {r["key"]: r for r in state.serialize_slots()}
    by_slot = {e.slot: e.as_row() for e in asyncio.run(das.read_roster(state)).entries}

    assert rows["billing"]["tags"] == slot.tags, "the projection carries ids"
    said = by_slot["billing"]
    assert said["title"] == "Refund flow"
    assert said["tags"] == ["payments", "urgent"]
    assert said["folder"] == "Shop / Checkout"
    assert said["state"] == "idle"
    assert said["last_activity"] == rows["billing"]["last_turn_ts"] != ""
    assert by_slot["blank"]["untitled"] is True and by_slot["blank"]["title"] == ""
    spoken = json.dumps(said)
    assert not any(i in spoken for i in (*slot.tags, "e1e1e1e1e1e1", "f0f0f0f0f0f0"))


@pytest.mark.parametrize(
    "row, shown",
    [
        ({"last_turn_ts": "T1", "last_ts": "T2", "last_activity_ts": "T3", "created": "T0"}, "T1"),
        ({"last_turn_ts": "", "last_ts": "T2", "created": "T0"}, "T2"),
        ({"last_ts": "", "created": "T0"}, "T0"),
        ({}, ""),
    ],
)
def test_the_time_is_the_sidebars_ladder(row, shown) -> None:
    assert das._last_activity(row) == shown


def test_a_session_is_found_by_its_tags_name_and_never_by_its_id(real_state) -> None:
    from kiro_crew.dashboard.desktop_agent_sessions_find import find

    real_state._tags = [{"id": "a1b2c3d4e5f6", "name": "payments", "order": 0}]
    slot = real_state.get_or_create_slot("billing")
    slot.title, slot.tags = "Refund flow", ["a1b2c3d4e5f6"]
    entries = asyncio.run(das.read_roster(real_state)).entries

    (match,) = asyncio.run(find(None, entries, "the session tagged payments"))["matches"]
    assert match["title"] == "Refund flow" and match["reason"] == "Its tag has the word payments."
    assert asyncio.run(find(None, entries, "a1b2c3d4e5f6"))["matches"] == []
