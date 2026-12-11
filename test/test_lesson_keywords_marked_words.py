"""Lesson dedup keywords keep a word that holds a combining mark whole.

``lesson_keywords`` feeds the topic-overlap dedup of ``write_lesson`` (shared words
over the larger set, 0.5 or more retires the older lesson), the write's candidate
index and the JSONL store's preference conflict check. The vowel signs and the
virama of Devanagari and Tamil are combining marks, which ``\\W`` treats as
separators, so a split there cut each word into stray consonant runs: two unrelated
Hindi rules then shared most of their few keywords and one retired the other. A
word is a run of letters, digits, underscores and combining marks, and text with no
combining mark gives the same keywords as the ``\\W`` split.
"""

from __future__ import annotations

import json

from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.vector_memory import VectorMemoryStore
from kiro_crew.vector_memory_runtime.lessons import lesson_keywords

#: "Always run the tests before a commit" / "Give the summary first in a reply".
HINDI_TESTS = "कमिट से पहले हमेशा टेस्ट करना"
HINDI_SUMMARY = "उत्तर में पहले सार देना, फिर विवरण करना"
#: "Log errors at once" / "Share the report with the team".
TAMIL_ERRORS = "பிழைகளை உடனே பதிவு செய்ய வேண்டும்"
TAMIL_REPORT = "அறிக்கையை குழு உடன் பகிரவும்"


def _store(tmp_path) -> VectorMemoryStore:
    store = VectorMemoryStore(db_path=tmp_path / "m.db", embedding_dim=4)
    store.init()
    return store


def _active_rules(store: VectorMemoryStore) -> list[str]:
    rows = store._fetch_all_locked(
        "SELECT value_json FROM semantic_memory WHERE key LIKE 'lesson.%' AND is_deleted = 0"
    )
    return sorted(json.loads(row["value_json"])["rule"] for row in rows)


def _write_both(tmp_path, first: str, second: str, **kwargs) -> list[str]:
    store = _store(tmp_path)
    try:
        store.write_lesson(first, rule_emb_resolved=True, **kwargs)
        store.write_lesson(second, rule_emb_resolved=True, **kwargs)
        return _active_rules(store)
    finally:
        store.close()


def test_two_different_hindi_rules_both_stay(tmp_path) -> None:
    assert _write_both(tmp_path, HINDI_TESTS, HINDI_SUMMARY) == sorted([HINDI_TESTS, HINDI_SUMMARY])


def test_two_different_tamil_rules_both_stay(tmp_path) -> None:
    assert _write_both(tmp_path, TAMIL_ERRORS, TAMIL_REPORT) == sorted([TAMIL_ERRORS, TAMIL_REPORT])


def test_two_different_hindi_preferences_both_stay_in_the_jsonl_store(tmp_path) -> None:
    store = LessonStore(base_dir=tmp_path)
    store.save_or_enrich(Lesson("2026-06-01", HINDI_TESTS, "preference"))
    store.save_or_enrich(Lesson("2026-06-02", HINDI_SUMMARY, "preference"))
    assert sorted(lesson.rule for lesson in store.load_all()) == sorted(
        [HINDI_TESTS, HINDI_SUMMARY]
    )


def test_a_marked_word_is_one_keyword_and_its_length_counts_its_marks() -> None:
    # "पहले" is four code points (two marks); "करो" three (one mark); "को" two.
    assert [len(word) for word in ("पहले", "करो", "को")] == [4, 3, 2]
    assert lesson_keywords("पहले करो को") == {"पहले", "करो"}
    assert lesson_keywords("சோதனைகளை இயக்க") == {"சோதனைகளை", "இயக்க"}


def test_an_underscore_joins_a_word_in_marked_and_plain_text() -> None:
    assert lesson_keywords("run cron_add then जाँच_सूची") == {
        "run",
        "cron_add",
        "then",
        "जाँच_सूची",
    }
    assert lesson_keywords("use snake_case_name, __init__ and ___") == {
        "snake_case_name",
        "__init__",
        "___",
    }


def test_text_with_no_combining_mark_keeps_its_keywords() -> None:
    assert lesson_keywords("café naïve: résumé-review (straße)") == {
        "café",
        "naïve",
        "résumé",
        "review",
        "straße",
    }
    # "실행" is two characters, under the length rule.
    assert lesson_keywords("東京駅で乗り換え, 테스트 실행 always") == {"東京駅で乗り換え", "테스트"}


def test_two_overlapping_english_rules_still_retire_the_older(tmp_path) -> None:
    older = "Run the unit tests before every commit"
    newer = "Run the unit tests before every commit and push"
    assert _write_both(tmp_path, older, newer + " later") == [newer + " later"]
    overlap = "Run unit tests before each commit, always locally"
    assert _write_both(tmp_path / "b", older, overlap) == [overlap]


def test_the_same_hindi_rule_written_twice_is_stored_once(tmp_path) -> None:
    assert _write_both(tmp_path, HINDI_TESTS, HINDI_TESTS) == [HINDI_TESTS]


def test_a_hindi_rule_that_contains_the_older_one_retires_it(tmp_path) -> None:
    longer = HINDI_TESTS + " और लॉग देखना"
    assert _write_both(tmp_path, HINDI_TESTS, longer) == [longer]


def test_two_different_rules_with_one_vector_still_meet_the_cosine_branch(tmp_path) -> None:
    vector = [1.0, 0.0, 0.0, 0.0]
    rules = _write_both(tmp_path, HINDI_TESTS, HINDI_SUMMARY, rule_emb=vector)
    assert rules == [HINDI_SUMMARY]
