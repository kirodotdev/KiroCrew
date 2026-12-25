"""Decision cards: the rules a card must pass before it opens.

Field limits counted in characters or in drawn width, labels that call themselves
recommended, kinds, looks and answer lists, hidden characters, redaction of a Bot's words,
the page checks that read ``body_html`` as a browser decodes it, and the examples in the
decision-cards skill.
"""

from __future__ import annotations

import json

import pytest
from decision_cards_helpers import _fields

from kiro_crew.dashboard import decision_cards

# ── the card's own rules ──


def _one_answer(label: str) -> dict:
    return {"answers": [{"id": "a", "label": label, "send": "Go"}]}


@pytest.mark.parametrize(
    ("field", "limit", "over"),
    [
        ("title", decision_cards.TITLE_MAX_CHARS, lambda text: {"title": text}),
        ("subtitle", decision_cards.SUBTITLE_MAX_CHARS, lambda text: {"subtitle": text}),
    ],
)
@pytest.mark.parametrize("char", ["x", "选"], ids=["latin", "chinese"])
def test_a_short_field_is_taken_at_its_limit_and_refused_one_past_it(field, limit, over, char):
    """Counted in characters (code points), so a Chinese line has the same room."""
    at = _fields(**over(char * limit))
    assert char * limit in json.dumps(at, ensure_ascii=False)
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(**over(char * (limit + 1)))
    assert refused.value.status == 400 and refused.value.code == "invalid_card"
    assert str(refused.value) == (
        f"{field} is {limit + 1} characters; the limit is {limit}. "
        "Shorten it and put the detail in this chat."
    )


@pytest.mark.parametrize(
    ("char", "fits"),
    [("x", 24), ("选", 12), ("Ｆ", 12), ("🚀", 12), ("❤", 12), ("❤\ufe0f", 12)],
    ids=["latin", "chinese", "full-width", "emoji", "text-emoji", "emoji-selector"],
)
def test_a_label_is_measured_by_how_wide_it_draws(char, fits):
    """A wide character counts 2: the open card's button holds 24 Latin letters or 12 Chinese."""
    assert char * fits in json.dumps(_fields(**_one_answer(char * fits)), ensure_ascii=False)
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(**_one_answer(char * (fits + 1)))
    assert refused.value.status == 400 and refused.value.code == "invalid_card"
    assert str(refused.value).startswith(
        f"answers[0].label is {(fits + 1) * (24 // fits)} units wide; the limit is 24"
    )


def test_a_label_of_24_chinese_characters_is_refused_not_cut():
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(**_one_answer("选" * 24))
    assert "answers[0].label is 48 units wide; the limit is 24" in str(refused.value)


@pytest.mark.parametrize("label", ["Ship B (Recommended)", "recommended", "B 推荐"])
def test_a_label_that_calls_itself_recommended_is_refused_with_the_flag_to_use(label):
    with pytest.raises(decision_cards.CardError) as refused:
        _fields(**_one_answer(label))
    assert str(refused.value) == (
        "answers[0].label names itself recommended. "
        "Take the word out of the label and set recommended: true."
    )


@pytest.mark.parametrize(
    ("over", "needle"),
    [
        ({"kind": "approve"}, "kind"),
        ({"kind": []}, "kind"),
        ({"kind": {}}, "kind"),
        ({"look": "neon"}, "look"),
        ({"look": []}, "look"),
        ({"look": {}}, "look"),
        ({"answers": []}, "answers"),
        ({"answers": [{"id": f"x{i}", "label": "L", "send": "S"} for i in range(5)]}, "answers"),
        ({"answers": [{"id": "Bad Id", "label": "L", "send": "S"}]}, "id"),
        ({"answers": [{"id": "later", "label": "L", "send": "S"}]}, "taken"),
        ({"answers": [{"id": "a", "label": "L", "send": "S"}] * 2}, "taken"),
        ({"answers": [{"id": "a", "label": "x" * 25, "send": "S"}]}, "label"),
        ({"answers": [{"id": "a", "label": "L", "send": "s" * 601}]}, "send"),
        (
            {
                "answers": [
                    {"id": "a", "label": "A", "send": "A", "recommended": True},
                    {"id": "b", "label": "B", "send": "B", "recommended": True},
                ]
            },
            "recommended",
        ),
        ({"title": ""}, "title"),
        ({"title": "two\nlines"}, "title"),
        ({"body_html": "<html><body>x</body></html>"}, "body_html"),
        ({"body_html": "<p>\ud800</p>"}, "body_html"),
        ({"body_html": "<p>" + "x" * decision_cards.BODY_MAX_BYTES + "</p>"}, "body_html"),
        # The chat renderer would run a widget block in a scripted frame.
        ({"body_html": '<mcwidget title="E">\n<script>x()</script>\n</mcwidget>'}, "mcwidget"),
        ({"body_html": "<p>a</p>\n< MCWidget >\n<p>b</p>"}, "mcwidget"),
        ({"body_html": "<p>a</p></mcwidget>"}, "mcwidget"),
    ],
)
def test_a_card_that_breaks_a_rule_is_refused_with_a_reason(over, needle):
    with pytest.raises(decision_cards.CardError) as err:
        _fields(**over)
    assert err.value.status == 400
    assert err.value.code == "invalid_card"
    assert needle in err.value.message


def test_hidden_characters_are_stripped_from_the_words_the_host_draws():
    fields = _fields(
        title="Which\u200b page?",
        answers=[{"id": "a", "label": "Use\x07 A", "send": "Go\u202e with A"}],
    )
    assert fields["title"] == "Which page?"
    assert fields["answers"][0]["label"] == "Use A"
    assert fields["answers"][0]["send"] == "Go with A"
    assert fields["look"] == decision_cards.DEFAULT_LOOK


def test_a_bots_words_are_redacted_before_anyone_sees_them():
    from kiro_crew.testing.synthetic_credentials import github_classic

    secret = github_classic()
    fields = _fields(
        subtitle=f"the token is {secret}",
        answers=[{"id": "a", "label": "Use A", "send": f"token={secret}"}],
        body_html=f"<p>{secret}</p>",
    )
    for text in (fields["subtitle"], fields["answers"][0]["send"], fields["body_html"]):
        assert secret not in text


def _encoded(text: str) -> str:
    return "".join(f"&#{ord(ch)};" for ch in text)


@pytest.mark.parametrize(
    "page",
    [
        lambda s: f"<p>{_encoded(s)}</p>",
        lambda s: f"<p>{s[:6]}<b></b>{s[6:]}</p>",
        lambda s: f'<a href="https://x.example/?t={_encoded(s)}">docs</a>',
    ],
    ids=["character-references", "split-by-a-tag", "encoded-in-an-address"],
)
def test_a_page_whose_decoded_text_holds_a_credential_is_refused(page):
    """The dashboard decodes the page (``CardPageText``), so the check reads it decoded."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    with pytest.raises(decision_cards.CardError) as refused:
        _fields(body_html=page(github_classic()))
    assert refused.value.code == "invalid_card"
    assert str(refused.value).startswith("body_html holds a credential or a private link")


@pytest.mark.parametrize(
    "page",
    [
        lambda s: f"<svg><style>{_encoded(s)}</style></svg>",
        lambda s: f"<math><script>{_encoded(s)}</script></math>",
        lambda s: f"<SVG ><desc>{s[:6]}<![CDATA[{s[6:]}]]></desc></SVG>",
        lambda s: f"<!-->{s[:12]}<b></b>{s[12:]}-->",
        lambda s: f"<!--->{s[:12]}<b></b>{s[12:]}-->",
        lambda s: f"<p>{s[:6]}<!x>{s[6:]}</p>",
        lambda s: f"{s[:12]}<table><tr><td>x</td></tr>{s[12:]}</table>",
        lambda s: f"<p>{s[:12]}\x00{s[12:]}</p>",
        lambda s: f"<p>{s[:6]}<?x>{s[6:]}</p>",
        lambda s: f"<table>{_encoded(s)}</table>",
    ],
    ids=[
        "references-in-svg-style",
        "references-in-mathml-script",
        "cdata-in-svg",
        "abrupt-empty-comment",
        "abrupt-dash-comment",
        "declaration",
        "table-moves-text",
        "nul-in-a-token",
        "processing-instruction",
        "unsupported-element",
    ],
)
def test_markup_the_browser_reads_by_other_rules_is_refused(page):
    """A browser reads these by rules the credential check's parser does not follow."""
    from kiro_crew.testing.synthetic_credentials import github_classic

    with pytest.raises(decision_cards.CardError) as refused:
        _fields(body_html=page(github_classic()))
    assert refused.value.code == "invalid_card"
    assert "a page may only use these elements" in str(refused.value)


def test_a_page_of_every_element_the_card_draws_still_opens():
    page = (
        "<h2>Plan</h2><p>One <b>bold</b>, <strong>strong</strong>, <i>i</i>, <em>em</em>"
        "<br>and <code>x</code>.</p><ul><li>a</li></ul><ol><li>b</li></ol>"
        '<pre>a &gt; b</pre><p><a href="https://example.com/docs">docs</a></p>'
    )
    assert _fields(body_html=page)["body_html"] == page


def test_a_page_with_ordinary_character_references_still_opens():
    fields = _fields(
        body_html="<p>Tom &amp; Jerry &lt;3 &#8212; caf&eacute;</p><pre>a &gt; b</pre>"
    )
    assert "Tom &amp; Jerry" in fields["body_html"]


def test_every_card_the_skill_shows_as_json_opens():
    """A Bot copies the skill's example: each JSON card in SKILL.md passes the open checks."""
    import re
    from pathlib import Path

    import kiro_crew

    skill = Path(kiro_crew.__file__).parent / "builtin_skills" / "decision-cards" / "SKILL.md"
    blocks = re.findall(r"```json\n(.*?)```", skill.read_text(encoding="utf-8"), re.S)
    assert blocks
    for block in blocks:
        card = decision_cards.validate_open(json.loads(block))
        assert card["kind"] in decision_cards.KINDS
