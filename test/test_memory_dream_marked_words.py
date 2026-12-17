"""Dreaming refuses a rewrite that adds a word its source lessons do not hold, in any script.

``memory_dream.gate`` refuses a proposal whose text has a token its sources lack
(``REFUSE_NEW_WORDS``). The tokens come from the shared lesson tokenizer, which kept no
word of a Hindi sentence: the proposal's token set was empty, and an empty set is a
subset of anything, so a rewrite in entirely different words passed.
"""

from __future__ import annotations

import pytest

from kiro_crew import memory_dream as md

KEYS = ["lesson.a", "lesson.b"]
SOURCES = {
    "lesson.a": md.Row("lesson.a", {"rule": "हमेशा परीक्षण चलाओ"}, "consolidation", None, "t"),
    "lesson.b": md.Row("lesson.b", {"rule": "आज परीक्षण चलाओ"}, "consolidation", None, "t"),
}


def _gate(text: str) -> str | None:
    proposal = md.Proposal(md.KIND_UNCERTAIN, KEYS, ["lesson.b"], text=text, group=KEYS)
    return md.gate(proposal, read=set(KEYS), live=SOURCES, claimed=set())


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("कभी सीधे मुख्य शाखा पर मत भेजो", id="all-new-words"),
        pytest.param("हमेशा परीक्षण चलाओ तुरंत", id="one-new-word"),
    ],
)
def test_a_rewrite_with_words_its_sources_lack_is_refused(text: str) -> None:
    assert _gate(text) == md.REFUSE_NEW_WORDS


@pytest.mark.parametrize("text", ["हमेशा परीक्षण चलाओ", "आज परीक्षण चलाओ"])
def test_a_rewrite_made_of_its_sources_words_passes(text: str) -> None:
    assert _gate(text) is None
