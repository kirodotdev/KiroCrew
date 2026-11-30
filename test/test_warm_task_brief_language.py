"""The warm brief's fixed-line language: the owner's configured language first,
then the script of what they wrote, and never Russian for another Cyrillic-script
language."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from kiro_crew.config import live
from kiro_crew.dashboard import warm_task_brief
from kiro_crew.dashboard import warm_task_brief_checking as checking
from kiro_crew.dashboard import warm_task_brief_welcome as welcome
from kiro_crew.dashboard.warm_task_brief_inputs import BRIEF_LANGUAGES, language_of


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Привет, как дела с релизом? Объясни ещё раз.", "ru"),
        ("Привіт, як справи з релізом? Що ще потрібно від мене?", "uk"),
        ("Ґанок і їжа є", "uk"),
        ("Що нового?", "en"),
        ("Как си?", "en"),
        ("Къде си?", "en"),
        ("Як справы?", "en"),
        ("Добры дзень, гэта ўсё?", "en"),
        ("Прывітанне, як справы ў рэлізе?", "en"),
        ("Здраво, како иде са издањем? Још једном.", "en"),
        ("Қалайсыз, бәрі жақсы ма?", "en"),
        ("Ship the fix", "en"),
        ("修复这个问题", "zh"),
    ],
)
def test_the_script_picks_only_a_language_it_can_tell(text, expected):
    assert language_of(text) == expected


@pytest.mark.parametrize(
    "preferred,expected", [("ru", "ru"), ("zh-CN", "zh"), ("en", "en"), ("es", "en")]
)
def test_a_configured_language_wins_over_the_script(preferred, expected):
    assert language_of("Привіт, що нового?", preferred) == expected


def test_no_preference_falls_back_to_the_script():
    assert language_of("Привіт, що нового?", "") == "uk"
    assert language_of("Привіт, що нового?", None) == "uk"


def test_every_fixed_text_table_has_every_brief_language():
    assert set(welcome.WORDS) == BRIEF_LANGUAGES
    assert set(warm_task_brief._QUIET_TEXT) == BRIEF_LANGUAGES
    assert set(checking._TEXT) == BRIEF_LANGUAGES


def test_ukrainian_lines_are_ukrainian():
    assert welcome.WORDS["uk"]["nothing"] == "Зараз від вас нічого не потрібно."
    assert (
        checking.checking_text("uk", "Реліз", 0, 2, 0) == "Перевіряю: завдання: 2 — щодо «Реліз»."
    )


def test_the_preference_is_read_from_the_live_snapshot(monkeypatch):
    cfg = SimpleNamespace(dashboard=SimpleNamespace(preferred_language="ru"))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    assert warm_task_brief._preferred_language() == "ru"
    monkeypatch.setattr(live, "snapshot", lambda: None)
    assert warm_task_brief._preferred_language() == ""
