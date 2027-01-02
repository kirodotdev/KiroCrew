"""Decision cards: what an open refuses because the card would be hard to read.

Each fault, the part it names instead, that all of them are told at once, what counts as
evidence and as words, and that a card stored before these rules still shows and answers.
"""

from __future__ import annotations

import pytest
from decision_cards_helpers import BIG, _fields, _store

from kiro_crew import mcp_mate_decision_cards
from kiro_crew.dashboard import (
    decision_card_checks,
    decision_card_look,
    decision_card_page,
    decision_cards,
)
from kiro_crew.dashboard.decision_card_checks import reading_load

ANSWERS = [
    {"id": "a", "label": "Wait", "effect": "Nothing is lost."},
    {"id": "b", "label": "Now", "effect": "The work is gone."},
]
PLAIN = [{k: v for k, v in a.items() if k != "effect"} for a in ANSWERS]
WHEN = "<p>Checked Dec 3, 22:40.</p>"


def _refusal(**over) -> str:
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(**{"big": None, "answers": ANSWERS, **over})
    assert refused.value.status == 400 and refused.value.code == "invalid_card"
    return refused.value.message


@pytest.mark.parametrize(
    ("text", "load"),
    [
        ("放行没过的许可证扫描？", 10),
        ("テストが落ちた", 7),
        ("검사가 실패", 5),
        ("검사", 2),
        ("One new package has no license file.", 7 * 1.5),
        ("Bot 有活时，还重启吗？", 1.5 + 7),
        ("-- , … 。", 0),
        ("internationalization", 1.5),
        ("a/" * 30, 5 * 1.5),
        ("x" * 600, 100 * 1.5),
    ],
)
def test_reading_counts_an_ideograph_once_and_a_word_one_and_a_half_times(text, load):
    assert reading_load(text) == load


@pytest.mark.parametrize(
    "shown",
    [
        {"answers": ANSWERS},
        {"big": BIG},
        {"chart": {"type": "checks", "rows": [{"name": "Tests", "state": "ok"}]}},
        {"body_html": "<h4>1.8 GB</h4><p>taken</p>"},
        {"body_html": "<pre>The owner may restart a Bot.</pre>"},
    ],
    ids=["effects", "big", "chart", "number", "pre"],
)
def test_each_part_is_evidence_enough(shown):
    _fields(**{"big": None, "answers": PLAIN, **shown})


@pytest.mark.parametrize(
    "over",
    [
        {"answers": PLAIN},
        {"answers": [ANSWERS[0], PLAIN[1]]},
        {"answers": PLAIN, "body_html": "<h4>Two reviews are red</h4><p>One line.</p>"},
        {"answers": PLAIN, "body_html": f"<pre> </pre>{WHEN}"},
    ],
    ids=["none", "one-answer-without", "heading", "empty-pre"],
)
def test_a_card_with_no_evidence_is_refused(over):
    said = _refusal(**over)
    assert "shows no evidence" in said and "give every answer an effect" in said


def test_a_page_holds_a_hundred_and_a_pre_and_the_time_do_not_count():
    page = f"<p>{'字' * 100}</p><pre>{'原文' * 70}</pre>{WHEN}"
    assert _fields(body_html=page)["body_html"] == page
    assert "it counts 101 and the limit is 100" in _refusal(body_html=f"<p>{'字' * 101}</p>")
    _fields(body_html="<p>" + "word " * 66 + "</p>")
    assert "it counts 100.5" in _refusal(body_html="<p>" + "word " * 67 + "</p>")
    # Only the closing line is the time of the check.
    assert "it counts 106" in _refusal(body_html=f"{WHEN}<p>{'字' * 100}</p>")


@pytest.mark.parametrize(
    "page",
    [
        "<p><b>What:</b> a restart</p><p><b>Risk:</b> lost work</p>",
        "<p><strong>这是什么</strong>：重启</p>\n<p><b>风险：</b>丢活</p>",
        "<ul><li><b>UX:</b> no undo</li><li><b>GPT:</b> stale</li></ul>",
        "<p><b>What:</b> a restart<br><b>Risk:</b> lost work</p>",
    ],
)
def test_paragraphs_in_a_row_that_open_with_a_label_are_refused(page):
    said = _refusal(body_html=page)
    assert "open with a bold label" in said and "effect" in said


@pytest.mark.parametrize(
    "page",
    [
        "<p><b>Risk:</b> lost work</p>",
        "<p><b>Risk:</b> lost work</p><p>Rare.</p><p><b>Cost:</b> none</p>",
        "<p><b>Two</b> are red</p><p><b>One</b> is slow: see it</p>",
    ],
)
def test_one_label_or_bold_words_alone_still_open(page):
    assert _fields(body_html=page)["body_html"] == page


def test_every_fault_is_told_at_once_and_the_bot_is_told_to_open_again():
    rows = [{"name": f"Check {i}", "state": "ok"} for i in range(5)]
    said = _refusal(
        chart={"type": "checks", "rows": rows},
        body_html=f"<p><b>一：</b>{'字' * 90}</p><p><b>二：</b>{'字' * 90}</p>",
    )
    assert "too long to read" in said and "bold label" in said
    assert "chart.rows has 5 checks and the card shows 4" in said
    told = mcp_mate_decision_cards.call(
        mcp_mate_decision_cards.OPEN,
        {"title": "Ship it?"},
        "dashboard:member-ada",
        lambda *_a, **_k: {"error": said, "code": "invalid_card"},
        lambda _n, r: r,
    )
    assert "Fix this and call decision_card again; do not ask in chat instead." in told


def test_an_effect_is_kept_only_where_it_was_given_and_is_measured():
    assert [a.get("effect") for a in _fields(answers=ANSWERS)["answers"]] == [
        "Nothing is lost.",
        "The work is gone.",
    ]
    assert all("effect" not in a for a in _fields()["answers"])
    said = _refusal(answers=[{**ANSWERS[0], "effect": "选" * 31}])
    assert "answers[0].effect is 62 units wide; the limit is 60" in said


@pytest.mark.parametrize(
    ("big", "says"),
    [
        ("410 ms", "big must be an object with name, now and to"),
        ({**BIG, "unit": "ms"}, "big.unit is not a field; use only name, now, to"),
        ({"name": "x", "now": "1"}, "big.to is missing; add it"),
        ({**BIG, "to": BIG["now"]}, "big.to equals big.now"),
        ({**BIG, "to": "x" * 17}, "big.to is 17 units wide; the limit is 16"),
        ({**BIG, "name": "x" * 41}, "big.name is 41 units wide; the limit is 40"),
    ],
)
def test_a_faulty_number_names_the_field_and_the_cure(big, says):
    assert says in _refusal(big=big)


def test_the_tools_limits_are_the_gateways_and_it_shows_no_card_to_copy():
    dc = mcp_mate_decision_cards
    assert dc.READING_MAX == decision_card_checks.READING_MAX
    assert dc.EFFECT_MAX_CHARS == decision_cards.EFFECT_MAX_CHARS
    assert dc.HINT_MAX_CHARS == decision_cards.HINT_MAX_CHARS
    assert dc.PICTURE_MAX_BYTES == decision_card_page.PICTURE_MAX_BYTES
    (tool,) = [t for t in dc.definitions() if t["name"] == dc.OPEN]
    assert '{"' not in tool["description"]
    # Claude Code cuts a tool's description at 2,048 characters.
    assert len(tool["description"]) <= 2048
    look = tool["inputSchema"]["properties"]["look"]["properties"]
    assert {*decision_card_look.COLOURS, "radius", "title", "art"} == set(look)
    assert tuple(look["title"]["enum"]) == decision_card_look.TITLES


@pytest.mark.asyncio
async def test_a_card_stored_before_these_rules_still_shows_and_answers(tmp_path):
    """Twelve checks, a long and tall page of labels: read back whole, then reserved."""
    old = {
        **_fields(answers=PLAIN),
        "body_html": f"<p><b>一：</b>{'字' * 200}</p><p><b>二：</b>{'字' * 200}</p>",
        "chart": {
            "type": "checks",
            "rows": [{"name": f"Check {i}", "state": "ok", "note": ""} for i in range(12)],
        },
    }
    del old["big"]
    assert len(decision_card_checks.faults(old)) == 4
    store = _store(tmp_path)
    rec, _ = await store.open_saved(
        slot_key="member-ada",
        owner_kind="bot",
        owner_name="ada",
        session_key="dashboard:member-ada",
        fields=old,
    )
    again = _store(tmp_path)
    await again.warm()
    (shown,) = again.list_open()
    assert shown["chart"] == old["chart"] and shown["has_body"] is True
    assert "big" not in shown and all("effect" not in a for a in shown["answers"])
    assert again.get_shown(rec["card_id"])["body_html"] == old["body_html"]
    assert await again.reserve_saved(rec["card_id"]) is True
