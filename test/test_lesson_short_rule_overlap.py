"""A short rule with no keyword ("Use uv") still overlaps its rewording.

"use" is a stop word and "uv" has two letters, so "Use uv" had no keyword and no
topic-overlap check ever matched it: a consolidation "Avoid uv" was stored beside
the user's rule. A pair where either side has no keyword is now compared on every
non-stop word of two letters or more; pairs that both have keywords decide as before.
"""

from __future__ import annotations

import pytest
from lesson_overlap_helpers import MODES, assert_mode, lesson_rules, open_store

from kiro_crew.learn import Lesson, _conflicting_preference
from kiro_crew.vector_memory import LessonWriteOutcome


def _write_pair(tmp_path, monkeypatch, mode, user_rule, consolidation_rule):
    store = open_store(tmp_path / "m.db", mode, monkeypatch)
    try:
        store.write_lesson(user_rule, source="user_explicit")
        before = len(lesson_rules(store))
        result = store.write_lesson(consolidation_rule, source="consolidation")
        after = len(lesson_rules(store))
        assert_mode(store, mode)
        return result, before, after
    finally:
        store.close()


@pytest.mark.parametrize("mode", MODES)
def test_avoid_uv_over_use_uv_is_declined(tmp_path, monkeypatch, mode):
    result, before, after = _write_pair(tmp_path, monkeypatch, mode, "Use uv", "Avoid uv")
    assert result.outcome is LessonWriteOutcome.DEDUPED
    assert result.reason == "higher_authority_overlap"
    assert after == before


@pytest.mark.parametrize("mode", MODES)
def test_use_uv_over_avoid_uv_is_declined(tmp_path, monkeypatch, mode):
    result, before, after = _write_pair(tmp_path, monkeypatch, mode, "Avoid uv", "Use uv")
    assert result.reason == "higher_authority_overlap"
    assert after == before


def test_jsonl_store_calls_the_pair_a_conflict():
    old = Lesson(ts="t", rule="Use uv", category="preference")
    new = Lesson(ts="t", rule="Avoid uv", category="preference")
    assert _conflicting_preference(new, old, None)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("first", "second"), [("-p", "-v"), ("-p", "p"), ("x", "y"), ("--force", "-v")]
)
def test_distinct_command_arguments_keep_both_lessons(tmp_path, monkeypatch, mode, first, second):
    old, new = f"Use cp {first}", f"Use cp {second}"
    result, before, after = _write_pair(tmp_path, monkeypatch, mode, old, new)
    assert result.outcome is LessonWriteOutcome.INSERTED and after == before + 1
    assert not _conflicting_preference(
        Lesson(ts="t", rule=new, category="preference"),
        Lesson(ts="t", rule=old, category="preference"),
        None,
    )


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("Use C#", "Use C++"),
        ("Use C", "Avoid C++"),
        ("Use C", "Avoid C#"),
        ("Use F#", "Avoid C#"),
    ],
)
def test_languages_named_by_symbols_stay_two_topics(tmp_path, monkeypatch, mode, old, new):
    result, before, after = _write_pair(tmp_path, monkeypatch, mode, old, new)
    assert result.outcome is LessonWriteOutcome.INSERTED and after == before + 1
    assert not _conflicting_preference(
        Lesson(ts="t", rule=new, category="preference"),
        Lesson(ts="t", rule=old, category="preference"),
        None,
    )


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("lang", ["C++", "C#"])
def test_one_symbol_named_language_is_still_one_topic(tmp_path, monkeypatch, mode, lang):
    result, before, after = _write_pair(tmp_path, monkeypatch, mode, f"Use {lang}", f"Avoid {lang}")
    assert result.reason == "higher_authority_overlap"
    assert after == before


# Legit uses: unchanged.


@pytest.mark.parametrize("mode", MODES)
def test_use_pnpm_vs_avoid_pnpm_still_deduped(tmp_path, monkeypatch, mode):
    result, before, after = _write_pair(tmp_path, monkeypatch, mode, "Use pnpm", "Avoid pnpm")
    assert result.reason == "higher_authority_overlap"
    assert after == before


@pytest.mark.parametrize("mode", MODES)
def test_unrelated_rule_naming_uv_still_inserts(tmp_path, monkeypatch, mode):
    result, before, after = _write_pair(
        tmp_path, monkeypatch, mode, "Use uv", "Run uv sync before tests"
    )
    assert result.outcome is LessonWriteOutcome.INSERTED
    assert after == before + 1


@pytest.mark.parametrize("mode", MODES)
def test_user_explicit_write_over_a_short_rule_still_inserts(tmp_path, monkeypatch, mode):
    store = open_store(tmp_path / "m.db", mode, monkeypatch)
    try:
        store.write_lesson("Use uv", source="consolidation")
        result = store.write_lesson("Avoid uv", source="user_explicit")
        assert result.outcome is LessonWriteOutcome.INSERTED
        assert "Avoid uv" in lesson_rules(store)
    finally:
        store.close()


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize(
    ("user_rule", "consolidation_rule", "outcome"),
    [
        # 2 of 3 keywords shared: one topic, as before.
        ("prefer ruff over flake8", "prefer black over flake8", LessonWriteOutcome.DEDUPED),
        # 1 of 4: two topics, as before.
        ("run integration tests first", "deploy to staging first", LessonWriteOutcome.INSERTED),
        # Two short rules on different tools share no word.
        ("Use uv", "Use go", LessonWriteOutcome.INSERTED),
        # A shared context word is not a shared subject.
        ("Use uv in CI", "Use jq in CI", LessonWriteOutcome.INSERTED),
        # An extra word that is not a directive names a different rule.
        ("Use uv", "Pin uv", LessonWriteOutcome.INSERTED),
        ("Use go", "Go vet", LessonWriteOutcome.INSERTED),
        ("Use Go", "Always go fmt", LessonWriteOutcome.INSERTED),
        ("Use TS", "Strict TS", LessonWriteOutcome.INSERTED),
    ],
    ids=[
        "keywords-overlap",
        "keywords-apart",
        "short-rules-apart",
        "shared-context-word",
        "pin-uv",
        "go-vet",
        "go-fmt",
        "strict-ts",
    ],
)
def test_pairs_decide_as_before(
    tmp_path, monkeypatch, mode, user_rule, consolidation_rule, outcome
):
    result, _before, _after = _write_pair(
        tmp_path, monkeypatch, mode, user_rule, consolidation_rule
    )
    assert result.outcome is outcome


@pytest.mark.parametrize(
    ("old", "new"),
    [("Use go", "Always go fmt"), ("Use uv", "Pin uv"), ("Use uv in CI", "Use jq in CI")],
)
def test_jsonl_store_keeps_both_rules_that_name_different_subjects(old, new):
    stored = Lesson(ts="t", rule=old, category="preference")
    incoming = Lesson(ts="t", rule=new, category="preference")
    assert not _conflicting_preference(incoming, stored, None)


@pytest.mark.parametrize("mode", MODES)
def test_user_rules_on_different_subjects_are_both_kept(tmp_path, monkeypatch, mode):
    store = open_store(tmp_path / "m.db", mode, monkeypatch)
    try:
        store.write_lesson("Use go", source="user_explicit")
        store.write_lesson("Always go fmt", source="user_explicit")
        assert {"Use go", "Always go fmt"} <= set(lesson_rules(store))
    finally:
        store.close()
