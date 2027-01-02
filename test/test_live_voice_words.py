"""The words that stop the live voice's work without its model, and the count of claims."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.live_voice_words import (
    ALL,
    HOLD,
    INSTRUCTIONS,
    THIS,
    VOICE,
    WAIT,
    adds_nothing,
    is_bare_stop,
    is_chinese,
    says_finished,
    stop_level,
)


@pytest.mark.parametrize(
    ("said", "level"),
    [
        ("Stop talking.", VOICE),
        ("stop", VOICE),
        ("OK, that's enough, thank you.", VOICE),
        ("别说了", VOICE),
        ("好了，安静一下吧。", VOICE),
        ("stop 别说了", VOICE),
        ("Wait!", WAIT),
        ("Please don't change it yet", WAIT),
        ("hold on, do not touch that", WAIT),
        ("等一下", WAIT),
        ("先别改", WAIT),
        ("Pause everything.", HOLD),
        ("全部暂停", HOLD),
        ("Cancel that.", THIS),
        ("forget it", THIS),
        ("算了", THIS),
        ("好的，算了吧", THIS),
        ("好了，算了", THIS),
        ("给我算", ""),
        ("取消那个任务", THIS),
        ("Stop everything!", ALL),
        ("Kiro, cancel all the tasks please", ALL),
        ("全部停下来。", ALL),
        ("都停下", ALL),
        ("全部 stop", ALL),
    ],
)
def test_a_whole_utterance_that_stops(said: str, level: str) -> None:
    assert stop_level(said) == level


@pytest.mark.parametrize(
    "said",
    [
        "",
        "ok",
        "好了",
        "Where is the next bus stop?",
        "Stop the music at eight tomorrow",
        "Cancel my flight to Berlin",
        "Tell the report task to stop using tables",
        "公交车站在哪里",
        "别忘了发邮件",
        "Write everything down",
        "all right",
        "Cancel that? No.",
        "Cancel everything?",
        "全部停下来？",
    ],
)
def test_a_longer_sentence_with_such_a_word_stops_nothing(said: str) -> None:
    assert stop_level(said) == ""


def test_a_bare_stop_does_not_say_what_it_stops() -> None:
    assert is_bare_stop("Stop!") and is_bare_stop("停！") and is_bare_stop("停下来")
    assert not is_bare_stop("stop talking")


@pytest.mark.parametrize(
    ("sentence", "claims"),
    [
        ("Your report is finished.", True),
        ("Done.", True),
        ("周报已经完成了。", True),
        ("It has started.", False),
        ("The report is not done yet.", False),
        ("I will tell you when it is done.", False),
        ("还没完成。", False),
    ],
)
def test_a_sentence_that_says_something_is_finished(sentence: str, claims: bool) -> None:
    assert says_finished(sentence) is claims


def test_the_instructions_name_only_tools_there_are() -> None:
    from kiro_crew.dashboard.live_voice_tasks import ACTS, TOOLS

    names = {tool.name for tool in TOOLS}
    assert ACTS < names and all(name in INSTRUCTIONS for name in names - {"resume_task"})
    for gone in ("respond_to_approval", "get_screen_context", "open_application"):
        assert gone not in INSTRUCTIONS


@pytest.mark.parametrize(
    ("said", "nothing"),
    [
        ("", True),
        ("嗯。", True),
        ("OK, thanks!", True),
        ("No.", False),
        ("不", False),
        ("to Bob", False),
    ],
)
def test_a_sound_or_a_politeness_adds_nothing(said: str, nothing: bool) -> None:
    assert adds_nothing(said) is nothing


def test_only_finished_is_told_as_done() -> None:
    """A task that was stopped was told as written, in 6 of 10 runs of the real model."""
    assert "Only the state finished means that a task is done." in INSTRUCTIONS
    assert "Stopped: it is not done" in INSTRUCTIONS and "Failed: it is not done" in INSTRUCTIONS


def test_a_question_about_work_is_no_wish_to_do_it_again() -> None:
    """Asked how a cut-off request went, the real model started it anew in 8 of 60 runs."""
    assert "say how it is and begin nothing, also when the work was broken off" in INSTRUCTIONS


def test_japanese_is_not_chinese() -> None:
    assert is_chinese("运行测试") and not is_chinese("テストを実行してください")
