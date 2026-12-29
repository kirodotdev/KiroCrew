"""``memory_recall`` finds a row by a word whose casefold is not its ``lower()``.

``recall_once`` ranks on ``memory_recall.recall_terms`` (NFKC + casefold), while the V1 fact
scan and lesson ranking fold stored text with ``str.lower()`` and V1's keyword episode search
with SQLite ``LIKE``. A word those folds spell apart from its terms (German ``ß``, Greek final
``ς``, Greek ``ΐ``, whose casefold cuts "Μαΐου" into two terms, full-width Latin) still matches
itself in all three: recalling "Straße" on a keyword-ranked V1 store finds the fact and the
episode that hold it, and ranks the lesson that holds it first. The ASCII control word matches
through its term alone. A word joined to CJK text, half-width kana included, or to another word
by an underscore counts too. The notebook search, which matches the terms in FTS5's unicode61
and CJK pairs in SQLite's ``lower()``, finds and shows the page that holds such a word as well,
a page written in half-width kana or in compatibility ideographs, and a word next to the
question's filler; it counts a term once whichever spelling a page holds.
"""

from __future__ import annotations

import pytest
from member_memory_helpers import env  # noqa: F401  (fixture)

from kiro_crew.memory import MemoryStore

WORDS = ["Straße", "λόγος", "Μαΐου", "ＡＰＩ", "Postgres"]
COMPATIBILITY = "\N{CJK COMPATIBILITY IDEOGRAPH-F900}"
# Each word the notebook holds, with the question that asks for it: half-width kana, a
# hanja in the compatibility form legacy Korean encodings use, and a word next to the
# filler ("什么") a question loses before its words spell a term.
NOTEBOOK_QUESTIONS = {
    **{word: word for word in WORDS},
    "ﾃｽﾄ": "ﾃｽﾄ",
    COMPATIBILITY: COMPATIBILITY,
    "ｱ": "ｱ什么?",
}


def test_the_notebook_search_shows_a_page_by_its_own_word(tmp_path):
    store = MemoryStore(workspace=tmp_path)
    # Earlier notes fill more than the stretch of page a snippet shows.
    earlier = "".join(f"- release {index} shipped on time\n" for index in range(40))
    lines = "".join(f"- office is on {word} 12\n" for word in NOTEBOOK_QUESTIONS)
    store.write_projects(f"# Active Projects\n{earlier}{lines}")

    # The dashboard's member recall searches a V1 notebook this way.
    shown = [
        word
        for word, question in NOTEBOOK_QUESTIONS.items()
        if any(
            word in row["snippet"] for row in store.search(question, match_any=True, strict=True)
        )
    ]

    assert shown == list(NOTEBOOK_QUESTIONS), f"the notebook search showed only {shown}"


def test_the_notebook_search_counts_a_term_once_whichever_spelling_a_page_holds(tmp_path):
    store = MemoryStore(workspace=tmp_path)
    # One page holds both spellings of one term, the other one spelling and a second term.
    store.write_projects("# Active Projects\n\n- office is on Straße, strasse\n")
    store.write_preferences("# User Preferences\n\n- office is on Straße in Berlin\n")

    rows = store.search("Straße Berlin Mitte", match_any=True, strict=True)

    assert ["Berlin" in row["snippet"] for row in rows] == [True]


@pytest.mark.parametrize("word", WORDS)
def test_a_v1_fact_is_recalled_by_its_own_word(env, word):  # noqa: F811
    store = env.tiers[""]
    assert store.algorithm_version == "v1"
    store.set_semantic("project.office_address", f"Office is on {word} 12", 1.0, "user_explicit")
    store.set_semantic("project.build_tool", "Builds run with make", 1.0, "user_explicit")

    result = store.recall(word, cap=3000)

    keys = [row.get("key") for row in result["retrieval"]["facts"]]
    assert keys == ["project.office_address"], f"recall({word!r}) returned facts {keys}"
    assert word in result["semantic_context"]


@pytest.mark.parametrize(
    ("question", "word"),
    [
        ("ＡＰＩの設定は?", "ＡＰＩ"),
        ("ＡＰＩｷｰの設定は?", "ＡＰＩ"),
        ("where is Straße_Weg?", "Straße"),
    ],
)
def test_a_v1_fact_is_recalled_by_its_word_joined_to_others(env, question, word):  # noqa: F811
    store = env.tiers[""]
    store.set_semantic("project.office_address", f"Office is on {word} 12", 1.0, "user_explicit")
    store.set_semantic("project.build_tool", "Builds run with make", 1.0, "user_explicit")

    result = store.recall(question, cap=3000)

    keys = [row.get("key") for row in result["retrieval"]["facts"]]
    assert keys == ["project.office_address"], f"recall({question!r}) returned facts {keys}"


@pytest.mark.parametrize("word", WORDS)
def test_a_v1_episode_is_recalled_by_its_own_word(env, word):  # noqa: F811
    store = env.tiers[""]
    # No embedder, so the keyword episode search decides.
    assert store.algorithm_version == "v1" and store.embed_fn is None
    assert store.write_episodic(f"Office is on {word} 12", defer_embedding=True)
    assert store.write_episodic("Builds run with make", defer_embedding=True)

    result = store.recall(word, cap=3000)

    texts = [row["text"] for row in result["retrieval"]["episodes"]]
    assert texts == [f"Office is on {word} 12"], f"recall({word!r}) returned episodes {texts}"


def test_a_spelling_never_takes_a_term_from_the_keyword_episode_window(env):  # noqa: F811
    store = env.tiers[""]
    assert store.embed_fn is None
    assert store.write_episodic("Schedule for zulu team", defer_embedding=True)

    # Five terms fill the keyword search's five-word window; "Maße" sorts first as its
    # term "masse", and its own spelling comes after every term.
    result = store.recall("Maße whiskey xray yankee zulu", cap=3000)

    texts = [row["text"] for row in result["retrieval"]["episodes"]]
    assert texts == ["Schedule for zulu team"]


@pytest.mark.parametrize("name", ["", "member-alice"])
@pytest.mark.parametrize("word", WORDS)
def test_a_lesson_is_ranked_first_by_its_own_word(env, name, word):  # noqa: F811
    store = env.tiers[name]
    rule = f"always send parcels to {word} by courier"
    assert store.write_lesson(rule, "preference", source="user_explicit")
    # Newer lessons that share no word with the question: newest-first order puts them first.
    for index, repo in enumerate(["alpha", "bravo", "charlie", "delta"]):
        assert store.write_lesson(
            f"in repo {repo} the build needs flag {index}", "knowledge", source="user_explicit"
        )

    result = store.recall(word, cap=3000)

    rules = [line[2:] for line in result["lessons_context"].splitlines() if line.startswith("- ")]
    assert rules, result["lessons_context"]
    assert rules[0] == rule, f"recall({word!r}) listed lessons {rules}"
