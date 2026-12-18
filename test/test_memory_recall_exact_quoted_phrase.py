"""``memory_recall`` ``mode: exact`` finds a phrase written in quotes.

For a query that names no identifier ``exact`` looks for the query as one phrase.
A query wholly wrapped in one pair of quote marks asks for the words inside them.
The store is built through the real write path and asked through
``memory_recall_tools.run``, the call the route makes.
"""

from __future__ import annotations

import pytest
from test_memory_edit import store  # noqa: F401  (the v1 / v2 store fixture)

from kiro_crew import memory_recall_tools as tools


def _keep(text: str) -> str:
    return text


def _seed(store) -> None:  # noqa: F811
    refused = store.set_semantic(
        "project.deploy",
        "The deploy failed on staging because the cert expired.",
        1,
        "user_explicit",
    )
    assert refused is None
    assert store.write_episodic(
        "Ran the nightly; the deploy failed again at 03:10.", conversation_id="c1"
    )


def _missing_lines(context: str) -> int:
    prefix = tools.NOTE_NOT_MENTIONED.split("{}")[0]
    return sum(block.startswith(prefix) for block in context.split("\n\n"))


@pytest.mark.parametrize(
    "query",
    [
        '"deploy failed"',
        "“deploy failed”",
        "'deploy failed'",
        "`deploy failed`",
        "「deploy failed」",
        "＂deploy failed＂",
        "„deploy failed“",
    ],
)
def test_a_quoted_phrase_finds_the_rows_holding_it(store, query):  # noqa: F811
    _seed(store)
    plain = tools.run(store, "exact", "deploy failed", None, _keep)
    assert len(plain["ids"]) == 2 and _missing_lines(plain["context"]) == 0
    quoted = tools.run(store, "exact", query, None, _keep)
    assert sorted(quoted["ids"]) == sorted(plain["ids"])
    assert _missing_lines(quoted["context"]) == 0


def test_a_quoted_phrase_no_row_holds_is_named_without_its_quotes(store):  # noqa: F811
    _seed(store)
    reply = tools.run(store, "exact", '"deploy succeeded"', None, _keep)
    assert reply["ids"] == []
    assert tools.NOTE_NOT_MENTIONED.format("deploy succeeded") in reply["context"]


def test_quotes_that_do_not_wrap_the_whole_query_stay_part_of_it(store):  # noqa: F811
    refused = store.set_semantic("project.say", 'they "said "hi" twice"', 1, "user_explicit")
    assert refused is None
    for query in ('said "hi"', '"hi" twice', '"said "hi" twice"'):
        assert tools.run(store, "exact", query, None, _keep)["ids"] == ["key:project.say"]
    # A pair of quote marks with nothing inside is the phrase itself.
    assert tools.exact_identifiers('""')[0][0].text == '""'
    _seed(store)
    longer = tools.run(store, "exact", 'the "deploy failed" error', None, _keep)
    assert longer["ids"] == []
    assert tools.NOTE_NOT_MENTIONED.format('the "deploy failed" error') in longer["context"]


def test_a_quoted_identifier_is_read_as_the_identifier(store):  # noqa: F811
    refused = store.set_semantic("project.pr", "The fix landed in PR #51234.", 1, "user_explicit")
    assert refused is None
    reply = tools.run(store, "exact", '"PR #51234"', None, _keep)
    assert reply["ids"] == ["key:project.pr"] and _missing_lines(reply["context"]) == 0


def test_a_session_with_no_bot_finds_the_quoted_phrase_in_its_notebook(store):  # noqa: F811
    documents = [("/m/preferences.md", "Last week the deploy failed twice.")]
    reply = tools.run(store, "exact", '"deploy failed"', None, _keep, lambda: iter(documents))
    assert "[notebook:preferences.md]" in reply["context"]
    assert _missing_lines(reply["context"]) == 0
