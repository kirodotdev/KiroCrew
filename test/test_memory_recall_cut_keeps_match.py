"""A long row that ``exact``, ``words`` or ``latest`` lists for a match past its
first ``ROW_CHARS`` characters is shown around that match, still redacted whole
before it is cut.

Each case builds the store through the real write path (``write_episodic``,
``set_semantic``) and asks the call the route makes (``memory_recall_tools.run``).
"""

from __future__ import annotations

import re

import pytest
from test_memory_edit import store  # noqa: F401  (the v1 / v2 store fixture)

from kiro_crew import memory_recall_tools as tools

# About 1,700 characters of ordinary report text before the sentence that matters:
# an experience may hold up to 2,000 characters, a fact's value up to 4 KiB.
_LEAD = "Checked the release pipeline and the nightly build logs again today. " * 25
_EPISODE = _LEAD + "The fix landed in PR #51234 after review."
_FACT = _LEAD + "Shipped as v0.15.2 on Tuesday."
# The longest a shown body may be: ROW_CHARS and the two cut markers.
_LONGEST = tools.ROW_CHARS + len("[cut] … ") + len(" … [cut]")


def _keep(text: str) -> str:
    return text


def _bodies(context: str, head: str = "[memory:") -> list[str]:
    """The body shown under each listed item whose head line starts with *head*."""
    return [
        "\n".join(line.removeprefix(tools.BODY_INDENT) for line in block.splitlines()[1:])
        for block in context.split("\n\n")
        if block.startswith(head)
    ]


@pytest.mark.parametrize(
    ("mode", "query", "evidence"),
    [
        ("exact", "PR #51234", "PR #51234"),
        ("exact", "which PR fixed it, #51234?", "PR #51234"),
        ("words", "51234", "PR #51234"),
        ("latest", "fix landed 51234", "PR #51234"),
        ("exact", "v0.15.2", "v0.15.2"),
        ("latest", "shipped v0.15.2", "v0.15.2"),
    ],
)
def test_a_long_row_listed_for_a_late_match_shows_the_match(
    store, mode, query, evidence  # noqa: F811
):
    assert len(_EPISODE) <= 2000
    assert store.write_episodic(_EPISODE, conversation_id="c1")
    assert store.set_semantic("project.release_notes", _FACT, 1, "user_explicit") is None
    reply = tools.run(store, mode, query, None, _keep)
    (body,) = _bodies(reply["context"])
    assert len(reply["ids"]) == 1
    # The row was listed because it holds the evidence; its shown text does too.
    assert evidence in body, body[-200:]
    # Still one bounded row, marked as cut in front, starting at a sentence start.
    assert body.startswith("[cut] … Checked the release pipeline")
    assert len(body) <= _LONGEST


def test_a_row_whose_match_is_in_its_head_is_cut_as_before(store):  # noqa: F811
    text = "PR #51234 merged. " + "Then the nightly build ran again. " * 55
    assert len(text) <= 2000
    assert store.write_episodic(text, conversation_id="c1")
    (body,) = _bodies(tools.run(store, "exact", "PR #51234", None, _keep)["context"])
    head = text[: text.rindex(". ", 0, tools.ROW_CHARS) + 1]
    assert body == tools.cut_text(text) == head + " … [cut]"


def test_a_words_query_with_one_word_in_the_head_shows_the_other(store):  # noqa: F811
    assert store.write_episodic(_EPISODE, conversation_id="c1")
    (body,) = _bodies(tools.run(store, "words", "release 51234", None, _keep)["context"])
    assert "PR #51234" in body and "release" in body and len(body) <= _LONGEST


def test_a_spaceless_sentence_end_starts_the_window(store):  # noqa: F811
    text = "今日もリリースの確認をした。" * 103 + "修正は PR #777 で入った。"
    assert len(text) <= 2000 and store.write_episodic(text, conversation_id="c1")
    (body,) = _bodies(tools.run(store, "exact", "PR #777", None, _keep)["context"])
    assert body.startswith("[cut] … 今日も") and body.endswith("PR #777 で入った。")
    assert len(body) <= _LONGEST


def test_a_notebook_entry_is_cut_around_its_match_too(store):  # noqa: F811
    text = _LEAD + "Reverted commit abc1234def before the release."
    documents = [("/m/preferences.md", text)]
    reply = tools.run(store, "exact", "abc1234def", None, _keep, lambda: iter(documents))
    (body,) = _bodies(reply["context"], "[notebook:")
    assert "abc1234def" in body and body.startswith("[cut] … ") and len(body) <= _LONGEST


def test_a_match_found_only_once_folded_is_shown(store):  # noqa: F811
    # Full-width characters fold to the ASCII the query wrote, as the row search does.
    assert store.write_episodic(_LEAD + "修正は ＰＲ ＃５１２３４ で入った。", conversation_id="c1")
    (body,) = _bodies(tools.run(store, "exact", "PR #51234", None, _keep)["context"])
    assert "ＰＲ ＃５１２３４" in body and len(body) <= _LONGEST


def test_a_words_row_listed_for_an_identifier_shows_it(store):  # noqa: F811
    # `words` lists a row that mentions the identifier even where no query word is in it.
    assert store.write_episodic(_LEAD + "Merged as PR 51234 today.", conversation_id="c1")
    (body,) = _bodies(tools.run(store, "words", "#51234", None, _keep)["context"])
    assert "PR 51234" in body and len(body) <= _LONGEST


_COUNTED = "Processed 51234 events. " + "Reviewed the deployment logs. " * 48


@pytest.mark.parametrize("query", ["#51234", "PR 51234", "issue 51234"])
def test_a_words_row_shows_the_number_spelled_as_the_query_spells_it(store, query):  # noqa: F811
    # The same digits as an earlier count do not stand in for the PR the row was
    # listed for.
    assert store.write_episodic(_COUNTED + "Merged as PR 51234 today.", conversation_id="c1")
    (body,) = _bodies(tools.run(store, "words", query, None, _keep)["context"])
    assert body.endswith("Merged as PR 51234 today.") and len(body) <= _LONGEST


def test_a_words_row_for_a_bare_number_keeps_its_head(store):  # noqa: F811
    # A bare number is held wherever its digits stand alone, so the earlier count is it.
    text = _COUNTED + "Merged as PR 51234 today."
    assert store.write_episodic(text, conversation_id="c1")
    (body,) = _bodies(tools.run(store, "words", "51234", None, _keep)["context"])
    assert body == tools.cut_text(text) and body.startswith("Processed 51234 events.")


def test_cut_text_keeps_the_earliest_late_match_and_cuts_after_it():
    pattern = re.compile
    filler = "A plain sentence about the build. " * 40
    text = filler + "Then alpha happened. " + filler + "Then omega happened. " + filler
    body = tools.cut_text(text, needles=[pattern("omega"), pattern("alpha")])
    assert "alpha" in body and "omega" not in body
    assert body.startswith("[cut] … A plain sentence") and body.endswith(". … [cut]")
    assert len(body) <= _LONGEST


def test_cut_text_keeps_the_head_for_a_match_just_past_the_sentence_cut():
    text = ("x" * 99 + ". ") * 10 + "y" * 150 + " needle " + "z" * 500
    body = tools.cut_text(text, needles=[re.compile("needle")])
    assert body == text[: tools.ROW_CHARS].strip() + " … [cut]" and "needle" in body
    assert tools.cut_text(text) != body


def test_cut_text_shows_a_match_longer_than_the_limit_from_its_start():
    phrase = "word " * 300
    text = _LEAD + phrase + "end."
    body = tools.cut_text(text, needles=[re.compile(re.escape(phrase))])
    assert body.startswith("[cut] … word word") and len(body) <= _LONGEST


def test_meaning_and_browse_rows_are_cut_at_their_head(store):  # noqa: F811
    store.embed_fn = lambda text: [1.0, 0.0, 0.05]
    assert store.set_semantic("project.release_notes", _FACT, 1, "user_explicit") is None
    store.backfill_missing_embeddings(pace=False)
    for mode, query in (("meaning", "v0.15.2"), ("browse", "project.")):
        (body,) = _bodies(tools.run(store, mode, query, None, _keep)["context"])
        assert body == tools.cut_text(_FACT) and "v0.15.2" not in body


def test_a_match_only_redaction_removes_is_never_searched_or_shown(store):  # noqa: F811
    from kiro_crew.dashboard.handlers._shared_scrub import _redact_memory_field
    from kiro_crew.testing import synthetic_credentials

    # Shaped like a commit SHA, so `exact` reads it as an identifier, and set where
    # the redactor replaces it: the one place the row holds it.
    token = "7" + synthetic_credentials.synth(31, "0123456789abcdef")
    text = _LEAD + f"Sent Authorization: Bearer {token} once."
    assert store.set_semantic("project.sent", text, 1, "user_explicit") is None
    query = f"Authorization: Bearer {token}"
    reply = tools.run(store, "exact", query, None, _redact_memory_field)
    assert reply["ids"] == ["key:project.sent"] and token not in reply["context"]
    (body,) = _bodies(reply["context"])
    # The redacted row is cut at its head, exactly as a row with no match past it.
    assert body == tools.cut_text(_redact_memory_field(text))
    assert body.startswith("Checked the release pipeline") and body.endswith(" … [cut]")
