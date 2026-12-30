"""Decision cards: the ``chart`` a Bot sends and the dashboard draws.

What each kind of picture takes, that a fault names its field and what to send instead,
that the words in it are redacted like any other, and that a card without one is stored
and listed exactly as before.
"""

from __future__ import annotations

import json

import pytest
from decision_cards_helpers import _fields, _store

from kiro_crew import mcp_mate_decision_cards
from kiro_crew.dashboard import decision_card_chart, decision_cards

CHECKS = {
    "type": "checks",
    "rows": [
        {"name": "License scan", "state": "bad", "note": "one package has no license"},
        {"name": "Unit tests", "state": "ok"},
    ],
}
CHANGES = {
    "type": "changes",
    "rows": [
        {"name": "Theme", "now": "empty", "to": "dark"},
        {"name": "Default project", "now": "empty", "to": "Website"},
    ],
}
SCALE = {"type": "scale", "unit": "MB", "limit": 10, "to": 50, "values": [14, 22.5]}
TIMELINE = {
    "type": "timeline",
    "rows": [
        {"name": "Backup", "from": "23:00", "to": "00:40"},
        {"name": "Deploy", "from": "23:00", "to": "23:30", "move_to": "02:00"},
    ],
}


def _with(chart: dict, **over) -> dict:
    return {**chart, **over}


def _row(chart: dict, **over) -> dict:
    return {**chart, "rows": [{**chart["rows"][0], **over}]}


@pytest.mark.parametrize("chart", [CHECKS, CHANGES, SCALE, TIMELINE], ids=lambda c: c["type"])
def test_a_chart_is_kept_as_the_facts_it_was_given(chart):
    kept = _fields(chart=chart)["chart"]
    for row in kept.get("rows", []):
        if row.get("note") == "":
            del row["note"]
    assert kept == chart


def test_the_smallest_scale_needs_no_unit_and_no_new_limit():
    chart = {"type": "scale", "limit": 4, "values": [0]}
    assert _fields(chart=chart)["chart"] == {**chart, "unit": ""}


def test_four_checks_open():
    rows = [{"name": f"Check {i}", "state": "ok"} for i in range(4)]
    assert len(_fields(chart={"type": "checks", "rows": rows})["chart"]["rows"]) == len(rows)


@pytest.mark.parametrize(
    ("chart", "says"),
    [
        ("checks", "chart must be an object with a type"),
        ({}, "chart.type must be one of checks, changes, scale, timeline"),
        ({"type": ["checks"]}, "chart.type must be one of checks, changes, scale, timeline"),
        ({"type": "pie"}, "chart.type must be one of checks, changes, scale, timeline"),
        ({"type": "checks"}, "chart.rows is missing; add it"),
        (_with(CHECKS, title="x"), "chart.title is not a field; use only type, rows"),
        (_with(CHECKS, rows=[]), "chart.rows must be a list of 1 to 12 objects"),
        (_with(CHECKS, rows=["x"]), "chart.rows[0] must be an object"),
        (_row(CHECKS, state="red"), 'chart.rows[0].state must be "ok" (passed) or "bad" (failed)'),
        (_row(CHECKS, state=["ok"]), 'chart.rows[0].state must be "ok" (passed) or "bad"'),
        (_row(CHECKS, state=None), "chart.rows[0].state is missing; add it"),
        (_row(CHECKS, color="red"), "chart.rows[0].color is not a field; use only name, state"),
        (_row(CHECKS, name="x" * 25), "chart.rows[0].name is 25 units wide; the limit is 24"),
        (_row(CHECKS, note="选" * 31), "chart.rows[0].note is 62 units wide; the limit is 60"),
        (
            _row(CHECKS, name="a" + "\u0301" * 96),
            "chart.rows[0].name is 97 characters; the limit is 96",
        ),
        (_row(CHECKS, note="a" + "\u0301" * 240), "chart.rows[0].note is 241 characters"),
        (_with(SCALE, unit="a" + "\u0301" * 32), "chart.unit is 33 characters; the limit is 32"),
        (_row(TIMELINE, name="a" + "\u0301" * 96), "chart.rows[0].name is 97 characters"),
        (_row(CHECKS, name=7), "chart.rows[0].name must be a string"),
        (_with(CHANGES, rows=CHANGES["rows"] * 3), "chart.rows must be a list of 1 to 4"),
        (_row(CHANGES, state="ok"), "chart.rows[0].state is not a field; use only name, now, to"),
        (_row(CHANGES, to=None), "chart.rows[0].to is missing; add it"),
        (_row(CHANGES, to="empty"), "chart.rows[0].to equals chart.rows[0].now"),
        (_row(CHANGES, to="选" * 13), "chart.rows[0].to is 26 units wide; the limit is 24"),
        (_with(SCALE, limit="10 MB"), "chart.limit must be a number above 0"),
        (_with(SCALE, limit=0), "chart.limit must be a number above 0"),
        (_with(SCALE, limit=True), "chart.limit must be a number above 0"),
        (_with(SCALE, values=[]), "chart.values must be a list of 1 to 12 numbers"),
        (_with(SCALE, values=[1, -2]), "chart.values[1] must be a number 0 or more"),
        (_with(SCALE, values=[float("nan")]), "chart.values[0] must be a number 0 or more"),
        (_with(SCALE, values=[10**400]), "chart.values[0] must be a number 0 or more"),
        (_with(SCALE, to=10), "chart.to equals chart.limit"),
        (_with(SCALE, to=1_000_000), "at most 999999"),
        (_with(SCALE, unit="megabytes"), "chart.unit is 9 units wide; the limit is 8"),
        (_with(TIMELINE, rows=TIMELINE["rows"] * 3), "chart.rows must be a list of 1 to 4"),
        (_row(TIMELINE, **{"from": "9:00"}), "chart.rows[0].from must be a 24-hour time"),
        (_row(TIMELINE, to="24:00"), "chart.rows[0].to must be a 24-hour time written HH:MM"),
        (_row(TIMELINE, to="23:00"), "chart.rows[0].to equals chart.rows[0].from"),
        (_row(TIMELINE, move_to="2 AM"), "chart.rows[0].move_to must be a 24-hour time"),
        (_row(TIMELINE, move_to="23:00"), "chart.rows[0].move_to equals chart.rows[0].from"),
    ],
)
def test_a_faulty_chart_refuses_the_card_and_names_the_field_and_the_cure(chart, says):
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(chart=chart)
    assert refused.value.status == 400 and refused.value.code == "invalid_card"
    assert says in refused.value.message


@pytest.mark.parametrize(
    "name",
    [
        "\u0e17\u0e35\u0e48" * 24,
        "\u0915\u094d\u0937\u093f" * 8,
        "e\u0323\u0302" * 24,
        "\U0001f468\u200d\U0001f469\u200d\U0001f467" * 4,
    ],
)
def test_a_name_in_a_script_that_stacks_marks_is_kept_whole(name):
    assert _fields(chart=_row(CHECKS, name=name))["chart"]["rows"][0]["name"] == name


def test_the_bot_is_told_to_fix_the_field_and_open_again():
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(chart=_row(CHECKS, state="red"))
    said = mcp_mate_decision_cards.call(
        mcp_mate_decision_cards.OPEN,
        {"title": "Ship it?"},
        "dashboard:member-ada",
        lambda *_a, **_k: {"error": refused.value.message, "code": refused.value.code},
        lambda _n, r: r,
    )
    assert "chart.rows[0].state" in said
    assert "Fix this and call decision_card again;" in said


def test_a_secret_in_a_charts_words_is_redacted():
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    chart = _fields(chart=_row(CHECKS, note=secret))["chart"]
    assert secret not in json.dumps(chart)


def test_a_card_without_a_chart_carries_no_chart_field():
    assert "chart" not in _fields()
    assert _fields(chart=None) == _fields()


@pytest.mark.asyncio
async def test_a_chart_is_listed_with_its_card_and_survives_a_restart(tmp_path):
    store = _store(tmp_path)
    rec, _ = await store.open_saved(
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="dashboard:member-ada",
        fields=_fields(chart=TIMELINE),
    )
    again = _store(tmp_path)
    await again.warm()
    for held in (store, again):
        shown = held.public(held.get_shown(rec["card_id"]))
        assert shown["chart"] == TIMELINE
        assert shown["has_body"] is False


def test_the_tool_names_only_charts_the_gateway_takes():
    assert set(mcp_mate_decision_cards.CHART_TYPES) < set(decision_card_chart.TYPES)
