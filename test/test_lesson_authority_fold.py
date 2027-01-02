"""A consolidation rewording in full-width, zero-width or dotted-I letters is the user's rule.

The keyword reader split the stored text as written, so a consolidation write of the
user's own rule in full-width letters, with a zero-width space inside a word, or with
a dotted capital I shared no keyword with it and was stored beside it. The reader now
folds the text first (NFKC, dotted I, invisible characters), on the scan path and the
resident index alike.
"""

from __future__ import annotations

import pytest
from lesson_overlap_helpers import MODES, assert_mode, lesson_rules, open_store

from kiro_crew.learn import Lesson, _conflicting_preference
from kiro_crew.vector_memory import LessonWriteOutcome
from kiro_crew.vector_memory_runtime.lessons import lesson_keywords

USER_RULE = "Always run the integration tests before merging"


def _fullwidth(text: str) -> str:
    return "".join(chr(ord(c) + 0xFEE0) if "!" <= c <= "~" else "\u3000" for c in text)


#: Each variant beside the user rule it rewords. The dotted-I rule puts the letter in
#: most of its keywords, so the plain reader shares too few words to call it one topic.
DOTTED_I_RULE = "Initialize git submodules in CI"
VARIANTS = {
    "fullwidth": (USER_RULE, _fullwidth("Run the integration tests before merging always")),
    "zwsp": (USER_RULE, "Always run the integ\u200bration tests before mer\u200bging"),
    "dotted-i": (DOTTED_I_RULE, "\u0130nitialize g\u0130t submodules in CI"),
}


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_consolidation_variant_of_a_user_rule_is_declined(tmp_path, monkeypatch, mode, variant):
    store = open_store(tmp_path / "m.db", mode, monkeypatch)
    try:
        user_rule, reworded = VARIANTS[variant]
        store.write_lesson(user_rule, source="user_explicit")
        before = len(lesson_rules(store))
        result = store.write_lesson(reworded, source="consolidation")
        assert result.outcome is LessonWriteOutcome.DEDUPED
        assert result.reason == "higher_authority_overlap"
        assert len(lesson_rules(store)) == before
        assert_mode(store, mode)
    finally:
        store.close()


def test_jsonl_store_reads_the_same_variant_as_a_conflict():
    old = Lesson(ts="t", rule=USER_RULE, category="preference")
    new = Lesson(ts="t", rule=VARIANTS["fullwidth"][1], category="preference")
    assert _conflicting_preference(new, old, None)


# Legit uses: unchanged.


def test_ascii_keywords_are_unchanged():
    assert lesson_keywords(USER_RULE.lower()) == {
        "run",
        "integration",
        "tests",
        "before",
        "merging",
    }
    assert lesson_keywords("run integration_tests now") == {"run", "integration_tests", "now"}


def test_eszett_and_ss_stay_distinct():
    assert lesson_keywords("maße prüfen") != lesson_keywords("masse prüfen")


@pytest.mark.parametrize("mode", MODES)
def test_user_explicit_full_width_write_still_inserts(tmp_path, monkeypatch, mode):
    store = open_store(tmp_path / "m.db", mode, monkeypatch)
    try:
        result = store.write_lesson(VARIANTS["fullwidth"][1], source="user_explicit")
        assert result.outcome is LessonWriteOutcome.INSERTED
    finally:
        store.close()


@pytest.mark.parametrize("mode", MODES)
def test_unrelated_consolidation_rule_still_inserts(tmp_path, monkeypatch, mode):
    store = open_store(tmp_path / "m.db", mode, monkeypatch)
    try:
        store.write_lesson(USER_RULE, source="user_explicit")
        result = store.write_lesson("Prefer ruff over flake8 for linting", source="consolidation")
        assert result.outcome is LessonWriteOutcome.INSERTED
    finally:
        store.close()


def test_request_ranking_keywords_are_not_folded():
    # Ranking reads stored lessons and requests in the spelling they were written.
    assert lesson_keywords("ｄｏｃｋｅｒ ｃｏｍｐｏｓｅ") == {"ｄｏｃｋｅｒ", "ｃｏｍｐｏｓｅ"}


def test_retrieval_keywords_for_non_ascii_text_unchanged():
    assert lesson_keywords("пиши тесты перед слиянием") == {"пиши", "тесты", "перед", "слиянием"}
