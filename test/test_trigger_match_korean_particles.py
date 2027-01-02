"""A Korean particle written onto a Latin name does not hide the name from a trigger.

Korean puts spaces between its words, but writes a particle straight onto the
word before it, a product or tool name included: ``Redis를`` ("Redis" and the
object particle), ``Kubernetes에서`` ("in Kubernetes"). A run of Hangul is a word
of its own, so the name is still a word of the message, while a Hangul word
still matches whole, as an English word does.
"""

from __future__ import annotations

import pytest

from kiro_crew.trigger_match import rank_triggered, trigger_score, words_of

INFRA = ("infra crew", "redis, kubernetes, k8s")


@pytest.mark.parametrize(
    "text",
    [
        "Redis를 재시작해줘",  # "restart Redis"
        "Kubernetes에서 pod가 죽었어",  # "a pod died in Kubernetes"
        "k8s의 노드가 응답이 없어",  # "a k8s node is not answering"
    ],
)
def test_a_latin_trigger_word_with_a_particle_still_matches(text: str) -> None:
    assert rank_triggered(text, [INFRA]) == [("infra crew", 1.0)]


def test_a_halfwidth_hangul_particle_also_ends_the_name() -> None:
    assert "redis" in words_of("Redis\uffa9\uffda\uffa9 재시작해줘")


def test_an_exact_phrase_and_a_negative_read_the_same_words() -> None:
    assert trigger_score("=Slack", words_of("Slack으로 보내줘")) == (1.0, False)
    assert trigger_score("deploy, !staging", words_of("staging에 deploy 해줘")) == (1.0, True)


def test_a_hangul_word_is_still_one_word() -> None:
    # Only the boundary between Latin and Hangul splits a run.
    exact = {"=Redis", "=를", "=재시작해줘"}
    assert words_of("Redis를 재시작해줘") == {"redis", "를", "재시작해줘"} | exact
    assert rank_triggered("배포 해줘", [("bot", "배포")]) == [("bot", 1.0)]
    assert rank_triggered("점심 메뉴를 추천해줘", [INFRA]) == []


def test_a_korean_word_keeps_the_digits_written_in_it() -> None:
    # "Q1 results" is one word and a number, so "Q2 results, page 1" holds only half of it.
    assert words_of("1분기 실적") == {"1분기", "실적", "=1분기", "=실적"}
    assert words_of("제3회 회의") == {"제3회", "회의", "=제3회", "=회의"}  # "the 3rd meeting"
    assert rank_triggered("2분기 실적 1페이지", [("bot", "1분기 실적")]) == []
