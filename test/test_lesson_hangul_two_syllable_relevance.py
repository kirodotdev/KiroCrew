"""A two-syllable Hangul word is a shared word on the JSONL lesson path too.

``memory.relevance_rule`` (default ``enforce``) counts a two-character word with a
Chinese, Japanese or Korean character as a match, and the vector store's findings
tier admits ``설정 변경 완료`` for the request ``설정 해줘``
(``test_memory_relevance_rule``). The JSONL store tokenizes through
``lesson_validation._relevance_tokens``, whose three-character floor is for Latin
function words: a two-syllable Hangul word (``로그``, ``설정``, ``배포``) is an
ordinary Korean word there too, so a finding that shares one is admitted and a
rule that shares one ranks first. The lesson tier policy's quote floor and the
dream gate's new-word check read the same tokens.

Counts lessons rendered; no clock is read.
"""

from __future__ import annotations

from kiro_crew import lesson_validation, memory_dream, memory_tier_policy
from kiro_crew.learn import Lesson, LessonStore

_FINDING = "로그 설정은 config 폴더에 있다"
_OTHER = "Run black before every commit"
_REQUEST = "로그 설정 바꿔줘"


def _finding(rule: str) -> Lesson:
    return Lesson(rule=rule, category="knowledge", ts="2026-12-01T00:00:00Z", applies="on_topic")


def test_two_syllable_hangul_word_is_a_relevance_token():
    assert "설정" in lesson_validation._relevance_tokens("설정 해줘")
    assert lesson_validation.any_request_overlap([(None, "설정 변경 완료")], "설정 해줘")
    # A lone syllable and a two-letter Latin word stay below the floor.
    assert lesson_validation._relevance_tokens("이 to") == frozenset()


def test_jsonl_findings_tier_keeps_a_finding_sharing_a_two_syllable_word(tmp_path):
    store = LessonStore(base_dir=tmp_path)
    assert store.save(_finding(_FINDING)) == "inserted"
    assert store.save(_finding(_OTHER)) == "inserted"

    block = store.get_context(query_text=_REQUEST, experience_budget=2_000)

    rendered = [line for line in block.splitlines() if line.startswith("- ")]
    assert rendered.count(f"- {_FINDING}") == 1, block
    assert "Withheld all" not in block


def test_jsonl_rule_tier_orders_the_matching_rule_first(tmp_path):
    store = LessonStore(base_dir=tmp_path)
    # Older matching rule, newer unrelated one: newest-first would lead with the other.
    assert (
        store.save(
            Lesson(
                rule="배포 전에 테스트를 돌린다",
                category="knowledge",
                ts="2026-11-01T00:00:00Z",
                applies="always",
            )
        )
        == "inserted"
    )
    assert (
        store.save(
            Lesson(
                rule="Keep commit messages short",
                category="knowledge",
                ts="2026-12-01T00:00:00Z",
                applies="always",
            )
        )
        == "inserted"
    )

    block = store.get_context(query_text="배포 확인", directive_budget=2_000)

    rendered = [line for line in block.splitlines() if line.startswith("- ")]
    assert rendered[0] == "- 배포 전에 테스트를 돌린다", block


def test_a_korean_quote_of_three_two_syllable_words_holds_the_quote_floor():
    """A person's quote backs an ``always`` lesson only from three relevance tokens."""
    person = {"role": "user", "content": "로그 설정 변경 부탁해", "meta": {"human": True}}

    assert (
        memory_tier_policy.quote_check("로그 설정 변경", [person]) == memory_tier_policy.QUOTE_PASS
    )


def test_a_merge_that_brings_in_a_two_syllable_word_is_refused():
    """A merged lesson may hold no word that none of the lessons it merges holds."""
    live = {
        key: memory_dream.Row(key, {"rule": rule}, "consolidation", None, "t")
        for key, rule in (("lesson.a", "배포 전에 테스트"), ("lesson.b", "테스트 먼저 배포"))
    }
    keys = list(live)

    def gate(text: str) -> str | None:
        proposal = memory_dream.Proposal(
            memory_dream.KIND_UNCERTAIN, keys, ["lesson.b"], text=text, group=keys
        )
        return memory_dream.gate(proposal, read=set(keys), live=live, claimed=set())

    assert gate("배포 전에 테스트") is None
    assert gate("배포 전에 로그 테스트") == memory_dream.REFUSE_NEW_WORDS
