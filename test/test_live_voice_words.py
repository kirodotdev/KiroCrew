"""The words that stop the live voice's work without its model, and the count of claims."""

from __future__ import annotations

import pytest

from kiro_crew.dashboard.live_voice_words import (
    ALL,
    HOLD,
    INSTRUCTIONS,
    INSTRUCTIONS_ACTING,
    THIS,
    VOICE,
    WAIT,
    adds_nothing,
    asks_for_an_app,
    asks_to_save,
    claims_an_act,
    finds_nothing,
    is_bare_stop,
    is_chinese,
    says_done,
    says_finished,
    says_only_done,
    says_yes,
    stop_level,
    tells_an_end,
    tells_of_a_rest,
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
    from kiro_crew.dashboard.live_voice_hands import NAMES
    from kiro_crew.dashboard.live_voice_tasks import ACTS, TASK_TOOLS, TOOLS

    for tools, told in ((TASK_TOOLS, INSTRUCTIONS), (TOOLS, INSTRUCTIONS_ACTING)):
        names = {tool.name for tool in tools}
        assert all(name in told for name in names - {"resume_task"})
        for gone in ("respond_to_approval", "get_screen_context", "open_application"):
            assert gone not in told
    assert ACTS < names and "You can not see or touch" in INSTRUCTIONS
    assert not [name for name in NAMES - {"look", "press", "choose"} if name in INSTRUCTIONS]


@pytest.mark.parametrize(
    "said",
    [
        *("Done.", "I have opened the clock.", "已经打开了。", "好了。"),
        *("I will note that.", "I'll switch it on.", "好的，我会记得您午餐要吃素食。"),
        *("没问题，我会记得的。", "好的。", "Okay."),
    ],
)
def test_words_that_claim_an_act(said: str) -> None:
    assert claims_an_act(said)


@pytest.mark.parametrize(
    "said",
    [
        "I could not open it.",
        "没找到。",
        "Which one?",
        "打开了吗？",
        "Good morning.",
        "The weather is fine.",
    ],
)
def test_words_that_claim_none(said: str) -> None:
    assert not claims_an_act(said)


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


@pytest.mark.parametrize(
    "said, yes",
    [
        *[
            (one, True)
            for one in ("Yes.", "OK", "Yes, please.", "Go on", "好", "可以。", "Ja", "Oui")
        ],
        *[(one, True) for one in ("Yes, do it", "はい", "네", "Sí", "да", "हाँ")],
        *[
            (one, False)
            for one in ("No.", "No, go on", "Don't", "不要", "不行", "", "Hm", "Thanks")
        ],
        *[
            (one, False)
            for one in ("Yes and close the window", "What?", "Stop", "Yes, but not now")
        ],
    ],
)
def test_a_clear_yes(said: str, yes: bool) -> None:
    assert says_yes(said) is yes


@pytest.mark.parametrize(
    "heard, text, app, asks",
    [
        ("Open the editor and write hello", "hello", ("TextEdit", "the editor"), True),
        ("Write hello in text edit", "hello", ("TextEdit", ""), True),
        ("Add milk to my note", "milk", ("Notes", ""), True),
        ("Add milk to my list", "milk", ("Notes", "my list"), False),
        ("Add milk to the shopping list", "milk", ("Notes", "the shopping list"), False),
        ("Add milk to my node", "milk", ("TextEdit", "my node"), False),
        ("在购物清单里加上 milk", "milk", ("Notes", "购物清单"), False),
        ("在 mousetag 里写 hello", "hello", ("Mousepad", "mousetag"), True),
        ("Write hello in my editor", "hello", ("TextEdit", "my editor"), True),
        ("Write hello in the app", "hello", ("TextEdit", "the app"), False),
        ("帮我记下 milk", "milk", ("Notes", "记下"), False),
        ("用它写 hello", "hello", ("Notes", "用"), False),
        ("add milk to my note and mouseopod", "milk", ("Mousepad", "mouseopod"), True),
        ("add milk to my node", "milk", ("Notes", "node"), False),
        ("add milk my study", "milk", ("Mousepad", "my study"), False),
        ("Please jot down milk", "milk", ("Notes", "jot down"), False),
        ("用编辑器写 hello", "hello", ("TextEdit", "编辑器"), True),
        ("Write hello with my text editor", "hello", ("Mousepad", "text editor"), True),
        ("Escribe hola en el editor", "hola", ("TextEdit", "el editor"), True),
        ("Schreib hallo im Editor", "hallo", ("TextEdit", "Editor"), True),
        ("write it in mouse pad", "", ("Notepad", "mousepad"), True),
        ("Add milk to my note", "milk", ("TextEdit", "my note"), False),
        ("在清单里加上 milk", "milk", ("Notes", "清单里"), False),
        ("Write hello in the editor", "hello", ("TextEdit", "the editor"), True),
        ("在备忘录里写 hello", "hello", ("Notes", "备忘录"), True),
        ("切换到备忘录", "", ("Notes", "备忘录"), True),
        ("Type hello here", "hello", ("TextEdit", ""), False),
        ("Type hello here", "hello", ("TextEdit", "here"), False),
        ("Type hello in this document", "hello", ("TextEdit", "this document"), False),
        ("在这里写 hello", "hello", ("TextEdit", "这里"), False),
        ("Type hello here", "hello", ("TextEdit", "TextEdit"), False),
        ("Write I love notes", "I love notes.", ("Notes", ""), False),
        ("Write open the door", "open the door", ("Notes", ""), False),
        ("Search for eggs", "eggs", ("Arc", ""), False),
        ("Add this text", "", ("TextEdit", ""), False),
        ("Open TextEdit and type hello", "hello", ("Notes", ""), False),
        ("Type hello in Keynote", "hello", ("Notes", ""), False),
        ("Type hello in my notebook app", "hello", ("Notes", ""), False),
        ("Type hello in Airmail", "hello", ("Mail", "Mail"), False),
        ("Type hello in Airmail", "hello", ("Mail", "mail"), False),
        ("Type hello in mail", "hello", ("Mail", "mail"), True),
    ],
)
def test_words_that_ask_for_an_app(heard: str, text: str, app: tuple[str, str], asks: bool) -> None:
    assert asks_for_an_app(heard, text, *app) is asks


def test_the_name_of_another_app_that_is_there_wins() -> None:
    heard = "Type hello in air mail"
    assert not asks_for_an_app(heard, "hello", "Mail", "mail", ("Airmail",))
    assert asks_for_an_app(heard, "hello", "Airmail", "air mail", ("Mail",))


def test_only_finished_is_told_as_done() -> None:
    """A task that was stopped was told as written, in 6 of 10 runs of the real model."""
    assert "Only the state finished means that a task is done." in INSTRUCTIONS
    assert "Stopped: it is not done" in INSTRUCTIONS and "Failed: it is not done" in INSTRUCTIONS
    assert "Only the state finished means that a task is done." in INSTRUCTIONS_ACTING


@pytest.mark.parametrize(
    "sentence, looks",
    [
        ("I could not find that.", True),
        ("I can't see your screen.", True),
        ("I don't see any switch for that.", True),
        ("我没有找到这个按钮。", True),
        ("I don't see why that would matter.", False),
        ("I do not see any reason for that.", False),
        ("I don't know who won.", False),
        ("这个我不知道。", False),
    ],
)
def test_what_says_that_it_was_looked_for(sentence: str, looks: bool) -> None:
    assert finds_nothing(sentence) is looks


@pytest.mark.parametrize(
    "sentence, ends",
    [
        ("Done.", True),
        ("I have updated the lights and heating settings for you.", True),
        ("I have adjusted the lights as you asked.", True),
        ("已经调高两度了。", True),
        ("One degree warmer.", False),
        ("The first one costs twelve euros.", False),
    ],
)
def test_which_sentence_ends_a_wish(sentence: str, ends: bool) -> None:
    assert tells_an_end(sentence) is ends


@pytest.mark.parametrize(
    "sentence, tells",
    [
        ("Everything you asked for is there.", False),
        ("Done.", False),
        ("The five sentences are in the document.", False),
        ("All of it is written, and nothing is missing.", False),
        ("Nothing is left to do.", False),
        ("五句话都在了。", False),
        ("都写好了，没问题。", False),
        ("全部写上了，一个字都不缺。", False),
        ("The last sentence is missing.", True),
        ("One and two are there, but three isn't.", True),
        ("I stopped in the last sentence.", True),
        ("Nothing was written.", True),
        ("Only a part of it is there.", True),
        ("最后一句没写完。", True),
        ("只写了前四句。", True),
        ("还差最后一句。", True),
        ("写到一半停下了。", True),
    ],
)
def test_what_tells_that_a_part_is_not_done(sentence: str, tells: bool) -> None:
    assert tells_of_a_rest(sentence) is tells


@pytest.mark.parametrize(
    "sentence, done, only",
    [
        ("Done.", True, True),
        ("Saved.", True, True),
        ("It is added now.", True, True),
        ("好了。", True, True),
        ("已经加上了。", True, True),
        ("The bridge was finished in 1932.", True, False),
        ("I will save it.", False, False),
        ("Saving it.", False, False),
        ("Is it saved?", True, True),
        ("我来保存。", False, False),
        ("I could not save it.", False, False),
        ("Three of five are written, the rest is missing.", False, False),
        ("Yes.", False, False),
        ("Which app do you mean?", False, False),
    ],
)
def test_a_sentence_that_says_an_act_is_done(sentence: str, done: bool, only: bool) -> None:
    assert (says_done(sentence), says_only_done(sentence)) == (done, only)


@pytest.mark.parametrize(
    "heard, asks",
    [
        ("Replace all of it with milk and save.", True),
        ("Save the file, please.", True),
        ("把文字换成牛奶，然后保存。", True),
        ("Replace all of it with milk.", False),
        ("Do not save it.", False),
        ("别保存。", False),
        ("Close the window.", False),
    ],
)
def test_words_that_ask_for_a_save(heard: str, asks: bool) -> None:
    assert asks_to_save(heard) is asks


def test_a_question_about_work_is_no_wish_to_do_it_again() -> None:
    """Asked how a cut-off request went, the real model started it anew in 8 of 60 runs."""
    assert "say how it is and begin nothing, also when the work was broken off" in INSTRUCTIONS


def test_japanese_is_not_chinese() -> None:
    assert is_chinese("运行测试") and not is_chinese("テストを実行してください")
