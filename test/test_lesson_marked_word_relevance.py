"""A request in a script whose words carry combining marks is matched to rows by its words.

``any_request_overlap`` admits the findings tier and ``order_by_request_relevance`` ranks
every lesson tier by the words a request shares with each row. Both read the shared lesson
tokenizer, which kept no word of a Hindi sentence, so such a request matched nothing and
ranked nothing. The same two functions order the JSONL lesson block and the preferences
block, so both are checked through their own entry points.
"""

from __future__ import annotations

from kiro_crew.learn import Lesson, LessonStore
from kiro_crew.lesson_validation import any_request_overlap, order_by_request_relevance
from kiro_crew.vector_memory import VectorMemoryStore

CACHE = "बिल्ड से पहले कैश साफ करो"
REPORT = "रिपोर्ट सोमवार को भेजो"
TESTS = "परीक्षण हमेशा चलाओ"
BACKUP = "डेटाबेस का बैकअप रोज लो"
ROWS = list(enumerate((CACHE, REPORT, TESTS, BACKUP)))

#: Shares two words with TESTS and none with the other rows.
RUN_TESTS = "आज परीक्षण चलाओ"
#: Shares no word of three characters or more with any row.
WEATHER = "आज मौसम बहुत अच्छा है"


def test_a_request_that_shares_a_word_admits_the_findings() -> None:
    assert any_request_overlap(ROWS, RUN_TESTS)


def test_a_request_that_shares_a_word_ranks_that_row_first() -> None:
    assert [index for index, _ in order_by_request_relevance(ROWS, RUN_TESTS)] == [2, 0, 1, 3]


def test_a_request_that_shares_no_word_admits_nothing_and_keeps_the_order() -> None:
    assert not any_request_overlap(ROWS, WEATHER)
    assert order_by_request_relevance(ROWS, WEATHER) == ROWS


def test_the_jsonl_block_serves_the_finding_a_request_names(tmp_path) -> None:
    store = LessonStore(base_dir=tmp_path)
    for day, rule in enumerate((TESTS, CACHE, REPORT, BACKUP), 1):
        store.save(Lesson(f"2026-06-{day:02d}", rule, "knowledge", applies="on_topic"))
    out = store.get_context(directive_budget=7_000, experience_budget=1_500, query_text=RUN_TESTS)
    assert "Withheld all" not in out
    assert out.index(TESTS) < out.index(CACHE)


def test_a_preference_that_speaks_to_the_request_survives_the_startup_cut(tmp_path) -> None:
    store = VectorMemoryStore(db_path=tmp_path / "mem.db")
    store.init()
    try:
        for i in range(40):
            store.set_semantic(f"pref.row_{i:02d}", f"filler-{i} " * 20, 0.9, "user_explicit")
        # Sorted last by key, so a key-ordered cut tries it last, and longer than
        # a filler row, so it cannot fit the room that cut leaves.
        store.set_semantic("pref.zzz_tests", f"{TESTS} " * 12, 0.9, "user_explicit")
        assert "pref.zzz_tests" not in store.get_preferences_context(cap=1_800)
        assert "pref.zzz_tests" in store.get_preferences_context(query_text=RUN_TESTS, cap=1_800)
    finally:
        store.close()
