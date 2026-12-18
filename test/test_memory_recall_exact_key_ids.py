"""``memory_recall`` ``mode: exact`` finds a memory by the id a recall reply prints.

A reply names a fact as ``[memory:key:<key>]`` and an experience as
``[memory:<uuid>]``. The tool sends an id given in ``id`` to the same route as one
given in ``query``, so both are answered here, through ``memory_recall_tools.run``.
"""

from __future__ import annotations

import pytest
from test_memory_edit import store  # noqa: F401  (the v1 / v2 store fixture)

from kiro_crew import memory_recall_tools as tools


def _keep(text: str) -> str:
    return text


def _seed(store) -> str:  # noqa: F811
    for key, value in (
        ("project.alpha", "The alpha build ships on Friday."),
        ("project.beta", "The beta build waits on review."),
    ):
        assert store.set_semantic(key, value, 1, "user_explicit") is None
    assert store.write_episodic("Talked about the gamma rollout.", conversation_id="c1")
    episodes = [i for i in tools.run(store, "exact", "gamma rollout", None, _keep)["ids"]]
    assert len(episodes) == 1
    return episodes[0]


def _missing_lines(context: str) -> int:
    prefix = tools.NOTE_NOT_MENTIONED.split("{}")[0]
    return sum(block.startswith(prefix) for block in context.split("\n\n"))


@pytest.mark.parametrize(
    "query",
    ["key:project.alpha", "[memory:key:project.alpha]", "  [memory:key:project.alpha] "],
)
def test_a_fact_is_found_by_the_id_recall_prints(store, query):  # noqa: F811
    _seed(store)
    bare = tools.run(store, "exact", "project.alpha", None, _keep)
    assert bare["ids"] == ["key:project.alpha"]
    reply = tools.run(store, "exact", query, None, _keep)
    assert reply["ids"] == bare["ids"]
    assert _missing_lines(reply["context"]) == 0


def test_an_experience_is_found_by_its_bracketed_id(store):  # noqa: F811
    episode = _seed(store)
    reply = tools.run(store, "exact", f"[memory:{episode}]", None, _keep)
    assert reply["ids"] == [episode] and _missing_lines(reply["context"]) == 0


def test_non_fact_memory_reference_does_not_expose_its_number(store):  # noqa: F811
    phrase = "Use [memory:1234] in the template"
    assert store.set_semantic("project.template", phrase, 1, "user_explicit") is None
    assert store.set_semantic("project.number", "Only 1234.", 1, "user_explicit") is None

    reply = tools.run(store, "exact", phrase, None, _keep)

    assert reply["ids"] == ["key:project.template"]


def test_each_fact_id_in_one_query_is_looked_for(store):  # noqa: F811
    _seed(store)
    query = "[memory:key:project.alpha] [memory:key:project.beta]"
    reply = tools.run(store, "exact", query, None, _keep)
    assert sorted(reply["ids"]) == ["key:project.alpha", "key:project.beta"]
    assert _missing_lines(reply["context"]) == 0


@pytest.mark.parametrize(
    "query",
    [
        "[memory:key:project.alpha],[memory:key:project.beta]",
        "[memory:key:project.alpha]、[memory:key:project.beta]",
        "key:project.alpha;key:project.beta",
        "key:project.alpha|key:project.beta",
    ],
)
def test_each_separator_delimited_fact_id_is_looked_for(store, query):  # noqa: F811
    _seed(store)
    reply = tools.run(store, "exact", query, None, _keep)
    assert sorted(reply["ids"]) == ["key:project.alpha", "key:project.beta"]
    assert _missing_lines(reply["context"]) == 0


@pytest.mark.parametrize(
    "query",
    [
        "`[memory:key:project.alpha]`",
        "(key:project.alpha)",
        "[memory:key:project.alpha]: the alpha one",
        "is it [memory:key:project.alpha]?",
        "key:project.alpha.",
        "key:project.alpha。",
        "（key:project.alpha）！",
        "KEY:project.alpha",
        "[memory:KEY:Project.Alpha]",
    ],
)
def test_punctuation_around_a_fact_id_is_not_part_of_its_key(store, query):  # noqa: F811
    _seed(store)
    reply = tools.run(store, "exact", query, None, _keep)
    assert reply["ids"] == ["key:project.alpha"]
    assert _missing_lines(reply["context"]) == 0


@pytest.mark.parametrize(
    "query",
    [
        "key:project.alpha...",
        "Was it key:project.alpha... or another fact?",
        "key:project.alpha..",
    ],
)
def test_trailing_periods_are_not_part_of_a_fact_id(store, query):  # noqa: F811
    _seed(store)

    reply = tools.run(store, "exact", query, None, _keep)

    assert "key:project.alpha" in reply["ids"]
    assert "No stored memory mentions key:" not in reply["context"]


@pytest.mark.parametrize(
    ("query", "has_number"),
    [
        ("key:project.alpha,#123", True),
        ("key:project.alpha#123", True),
        ("key:project.alpha!", False),
        ("key:project.alpha)", False),
    ],
)
def test_bare_fact_id_ends_before_non_key_punctuation(store, query, has_number):  # noqa: F811
    _seed(store)

    reply = tools.run(store, "exact", query, None, _keep)

    assert reply["ids"] == ["key:project.alpha"]
    if has_number:
        assert "No stored memory mentions key:" not in reply["context"]


@pytest.mark.parametrize(
    "query",
    [
        "key:project.alpha-beta",
        "key:project.alpha/beta",
        "key:project.alpha@x",
        "key:project.alpha:beta",
    ],
)
def test_name_joiner_does_not_shorten_a_bare_fact_id(query):
    identifiers, skipped = tools.exact_identifiers(query)

    assert skipped == 0
    assert not any(identifier.fact_key for identifier in identifiers)


def test_a_fact_id_does_not_find_a_longer_key(store):  # noqa: F811
    for key in (
        "project.alphabet",
        "project.alpha.beta",
        "project.alpha._beta",
        "user.project.alpha",
        "project.gone2",
    ):
        assert store.set_semantic(key, "another fact", 1, "user_explicit") is None
    _seed(store)
    assert tools.run(store, "exact", "key:project.alpha", None, _keep)["ids"] == [
        "key:project.alpha"
    ]
    gone = tools.run(store, "exact", "key:project.gone", None, _keep)
    assert gone["ids"] == []
    assert tools.NOTE_NOT_MENTIONED.format("key:project.gone") in gone["context"]


def test_a_fact_id_does_not_find_a_longer_key_in_the_notebook(store):  # noqa: F811
    longer = [("/m/preferences.md", "See project.alphabet and project.alpha._beta here.")]
    reply = tools.run(store, "exact", "key:project.alpha", None, _keep, lambda: iter(longer))
    assert "[notebook:" not in reply["context"]
    assert tools.NOTE_NOT_MENTIONED.format("key:project.alpha") in reply["context"]
    named = [("/m/preferences.md", "The note is in project.alpha.")]
    reply = tools.run(store, "exact", "key:project.alpha", None, _keep, lambda: iter(named))
    assert "[notebook:preferences.md]" in reply["context"]


def test_fact_ids_keep_their_place_in_the_query_under_the_cap():
    keys = " ".join(f"key:project.k{n}" for n in range(tools.MAX_IDENTIFIERS))
    identifiers, skipped = tools.exact_identifiers(f"#123 {keys}")
    assert [ident.text for ident in identifiers][:2] == ["#123", "key:project.k0"]
    assert skipped == 1 and identifiers[-1].text == f"key:project.k{tools.MAX_IDENTIFIERS - 2}"


def test_a_fact_id_no_row_holds_is_named_as_written(store):  # noqa: F811
    _seed(store)
    reply = tools.run(store, "exact", "[memory:key:project.gone]", None, _keep)
    assert reply["ids"] == []
    assert tools.NOTE_NOT_MENTIONED.format("key:project.gone") in reply["context"]
    upper = tools.run(store, "exact", "KEY:project.gone", None, _keep)
    assert tools.NOTE_NOT_MENTIONED.format("KEY:project.gone") in upper["context"]


def test_a_word_ending_in_key_is_not_a_fact_id(store):  # noqa: F811
    assert (
        store.set_semantic("project.lock", "the monkey:project.alpha note", 1, "user_explicit")
        is None
    )
    _seed(store)
    reply = tools.run(store, "exact", "monkey:project.alpha", None, _keep)
    assert reply["ids"] == ["key:project.lock"]


@pytest.mark.parametrize(
    "query",
    ["x[memory:key:project.alpha]", "a.key:project.alpha"],
)
def test_a_key_continuation_is_not_a_fact_id(query):
    identifiers, skipped = tools.exact_identifiers(query)

    assert skipped == 0
    assert not any(identifier.fact_key for identifier in identifiers)


def test_requested_fact_is_not_crowded_out_by_newer_mentions(store):  # noqa: F811
    assert store.set_semantic("project.alpha", "The requested fact.", 1, "user_explicit") is None
    for number in range(tools.ROW_LIMIT + 1):
        assert store.write_episodic(
            f"Newer mention {number} of project.alpha.", conversation_id=f"c{number}"
        )

    reply = tools.run(store, "exact", "[memory:key:project.alpha]", None, _keep)

    assert reply["ids"][0] == "key:project.alpha"
    assert len(reply["ids"]) == tools.ROW_LIMIT


def test_explicit_fact_id_overrides_same_version_identifier():
    identifiers, skipped = tools.exact_identifiers("v1.2 and [memory:key:v1.2]")

    assert skipped == 0
    assert identifiers[0].needle == "v1.2"
    assert identifiers[0].fact_key
    assert identifiers[0].text == "key:v1.2"


def test_invalid_fact_id_suffix_is_not_shortened():
    query = "key:project.alpha.beta-release"

    identifiers, skipped = tools.exact_identifiers(query)

    assert skipped == 0
    assert [(identifier.text, identifier.needle) for identifier in identifiers] == [(query, query)]


def test_consecutive_dot_fact_id_is_not_shortened(store):  # noqa: F811
    assert store.set_semantic("project.alpha", "A different fact.", 1, "user_explicit") is None
    query = "key:project.alpha..beta-release"

    reply = tools.run(store, "exact", query, None, _keep)

    assert reply["ids"] == []
    assert tools.NOTE_NOT_MENTIONED.format(query) in reply["context"]


def test_literal_memory_reference_remains_an_exact_phrase(store):  # noqa: F811
    phrase = "Use [memory:example] in the template"
    assert store.set_semantic("project.template", phrase, 1, "user_explicit") is None

    reply = tools.run(store, "exact", phrase, None, _keep)

    assert reply["ids"] == ["key:project.template"]


@pytest.mark.parametrize(
    "query",
    ["key:project.alpha..beta", "key:1abc", "key:project_", "key:p" + "a" * 110],
)
def test_a_key_the_store_would_refuse_is_not_a_fact_id(query):
    identifiers, skipped = tools.exact_identifiers(query)

    assert skipped == 0
    assert not any(identifier.fact_key for identifier in identifiers)


def test_a_key_prefix_inside_prose_is_read_as_a_fact_id():
    identifiers, skipped = tools.exact_identifiers("sort key:timestamp")

    assert skipped == 0
    assert [(ident.text, ident.needle, ident.fact_key) for ident in identifiers] == [
        ("key:timestamp", "timestamp", True)
    ]


@pytest.mark.parametrize(
    "query",
    ["[memory:key:project.alpha-beta]", "[memory:key:project.alpha"],
)
def test_a_malformed_bracketed_fact_id_is_not_its_key_prefix(query):
    identifiers, _ = tools.exact_identifiers(query)

    assert not any(
        identifier.fact_key and identifier.needle == "project.alpha" for identifier in identifiers
    )
