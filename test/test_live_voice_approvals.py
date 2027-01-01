"""A spoken yes or no to an approval card in the live voice, over the fakes and the simulated clock
of ``test_live_voice``."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest
from test_live_voice import _run, _Talk, passes

from kiro_crew import voice_reply
from kiro_crew.dashboard import duplex_voice as duplex
from kiro_crew.dashboard import live_voice as mod
from kiro_crew.dashboard import live_voice_asking as asking
from kiro_crew.dashboard import live_voice_cards as cards
from kiro_crew.dashboard.live_voice_cards import Card
from kiro_crew.dashboard.live_voice_tasks import News
from kiro_crew.platform.interfaces import Ended, Transcript
from kiro_crew.platform.interfaces_conversation import OwnSpeech, Speaking, ToolCall

CARD = Card("chat", "r1", "m1", "run the tests with pytest", "用 pytest 跑测试")
HINT = "Please answer in two or three words."
#: 0.1 s of a voice, of a soft one, and of a room.
VOICE, SOFT, ROOM = b"\x00\x10" * 1600, b"\x00\x02" * 1600, b"\x10\x00" * 1600


def _card(task: str = "task 1", text: str = "waits for a click") -> News:
    return News(task, text, True, "a", card=CARD)


async def _read_out(talk: _Talk, *, answers: bool = True) -> None:
    """The gateway's sentence, and the time it takes to be read."""
    talk.work.news = [_card()]
    await passes(2)
    assert talk.page.of("reply")[-1]["text"].startswith("Task 1 wants to run the tests")
    await _heard(talk, answers=answers)


async def _heard(talk: _Talk, *, answers: bool = True) -> None:
    """The page's reader plays the gateway's newest sentence to its end, and says so. Then the
    microphone hears the person (*answers*), whose words the test has the model tell."""
    for _ in range(30):
        talk.page.speaks(ROOM)
        await passes(0.1)
    talk.page.sends(type="heard", id=talk.page.of("reply")[-1]["id"])
    for piece in (ROOM, ROOM, ROOM, VOICE if answers else ROOM):
        talk.page.speaks(piece)
    await passes(0.5)


def test_a_clear_yes_answers_the_card_that_was_read() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        asked = talk.page.of("reply")[-1]
        assert (
            asked["sound"] is False
            and asked["confirm"] is True
            and "[event]" not in " ".join(talk.told)
        ), "not the model"
        await passes(2)
        await talk.said("yes, go ahead")
        talk.model.says("You have to click it in the app.")
        talk.model.push(ToolCall("a", "send_message", {"task_id": "task 1", "message": "yes"}))
        await passes(3)
        assert talk.work.cards == [("task 1", True)] and talk.work.calls == []
        texts = [reply["text"] for reply in talk.page.of("reply")]
        assert texts == [asked["text"], "Okay, task 1 goes on."]

    _run(story)


def test_a_no_answers_it_too_and_a_card_that_is_gone_is_told() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await passes(3)
        talk.work.card_open = False
        await talk.said("no")
        await passes(2)
        assert talk.work.cards == [("task 1", False)]
        assert "not open any more" in talk.page.of("reply")[-1]["text"]

    _run(story)


def test_a_yes_with_a_condition_is_words_for_the_model_and_the_card_stays() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        assert "allows nothing: call send_message to task 1" in talk.told[-1]
        await passes(5)
        talk.model.push(Speaking(True), Transcript("yes", True), Speaking(False))
        await passes(0.5)  # a pause in the sentence
        talk.model.push(Speaking(True), Transcript("but not the backend", True), Speaking(False))
        wish = {"task_id": "task 1", "message": "not the backend"}
        talk.model.push(ToolCall("a", "send_message", wish))
        await passes(1)
        talk.model.says("I passed it on.")
        await passes(3)
        said = "yes but not the backend"
        assert talk.work.cards == [] and talk.work.calls == [("send_message", wish, said)]
        assert "I passed it on." in [reply["text"] for reply in talk.page.of("reply")]
        await passes(10)
        assert talk.page.of("reply")[-1]["text"].startswith("Task 1 wants to run"), "read again"
        await _heard(talk)
        await talk.said("yes")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_the_end_of_a_sentence_with_a_pause_in_it_is_no_yes() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await talk.said("under no circumstances")
        await passes(1.5)
        await talk.said("approve it")
        await passes(2)
        assert talk.work.cards == []
        talk.model.says("All right.")
        await passes(8)
        assert len([r for r in talk.page.of("reply") if r.get("confirm")]) == 2, "read again"
        await _heard(talk)
        await talk.said("go ahead")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_a_yes_to_nothing_or_to_a_question_of_the_model_is_no_yes_to_the_card() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("yes")
        talk.model.says("Yes?")
        await passes(4)
        await _read_out(talk)
        await passes(5)
        await talk.said("what is the other one doing")
        talk.model.says("Shall I pause it?")
        await passes(0.5)
        await talk.said("yes")
        await passes(1.5)
        assert talk.work.cards == []
        talk.model.says("It is paused.")
        await passes(12)
        assert sum("wants to run" in r["text"] for r in talk.page.of("reply")) == 2, "read again"
        await _heard(talk)
        await talk.said("yes")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_a_card_that_was_cut_off_is_read_again_and_not_answered() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.news = [_card()]
        await passes(1.5)
        assert len(talk.page.of("reply")) == 1
        await talk.said("yes")  # with the sentence hardly begun
        assert talk.page.of("said")[-1]["reason"] == "interrupted"
        talk.model.says("Yes?")
        await passes(20)
        assert talk.work.cards == [] and len(talk.page.of("reply")) == 3

    _run(story)


def test_no_yes_counts_before_the_page_played_the_whole_question() -> None:
    """A reader that starts late, or not at all: how long it takes is nothing to guess at."""

    async def story(talk: _Talk) -> None:
        talk.work.news = [_card()]
        await passes(12)
        talk.page.sends(type="heard", id="another")
        await talk.said("yes")
        await passes(2)
        assert talk.work.cards == []
        talk.model.says("Yes?")
        await passes(2 * asking.HEARD_SECS)
        assert talk.told[-1] == "[event] waits for a click", (talk.told, talk.page.frames[-3:])
        talk.model.says("You have to click it.")
        await passes(3)
        await talk.said("yes")
        await passes(2)
        assert talk.work.cards == []

    _run(story)


def test_a_refusal_in_two_parts_is_no_approval() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Transcript("do not", True), Speaking(False))
        talk.model.push(ToolCall("a", "send_message", {"task_id": "task 1", "message": "no"}))
        await passes(0.5)
        talk.model.push(Speaking(True), Transcript("approve it", True), Speaking(False))
        await passes(2)
        assert talk.work.cards == [("task 1", False)]

    _run(story)


def test_a_card_that_voice_can_not_answer_any_more_is_not_told_as_gone() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)

        async def refuses(_news: News, _yes: bool) -> bool:
            return False

        talk.work.answer_card = refuses  # type: ignore[method-assign]
        await talk.said("yes")
        await passes(2)
        assert talk.page.of("reply")[-1]["text"] == "That one needs your click in the app."
        await passes(5)
        assert talk.told[-1] == "[event] waits for a click", "and the model is told so"

    _run(story)


@pytest.mark.parametrize("late", [0.0, 0.2, 1.0, 4.0])
@pytest.mark.parametrize("over", [True, False])
def test_the_microphones_sound_says_whether_a_yes_began_over_the_question(
    over: bool, late: float
) -> None:
    """The service tells the start of speech late, and nobody knows by how much."""

    async def story(talk: _Talk) -> None:
        talk.work.news = [_card()]
        await passes(2)
        for _ in range(29):
            talk.page.speaks(ROOM)
            await passes(0.1)
        talk.page.speaks(VOICE if over else ROOM)  # "ye"
        talk.page.sends(type="heard", id=talk.page.of("reply")[-1]["id"])
        for piece in (ROOM, VOICE, ROOM):  # "...s", in the very same words
            talk.page.speaks(piece)
        await passes(0.1 + late)
        await talk.said("yes")
        await passes(2)
        assert talk.work.cards == ([] if over else [("task 1", True)])
        if over:
            await passes(4)
            assert len([r for r in talk.page.of("reply") if r.get("confirm")]) == 2, "read again"
            await _heard(talk)
            await talk.said("yes")
            await passes(2)
            assert talk.work.cards == [("task 1", True)]

    _run(story)


@pytest.mark.parametrize(
    "before, since, counts",
    [
        ([SOFT, SOFT], [SOFT, VOICE, VOICE], False),  # "go" softly over the end, then "AHEAD"
        ([ROOM, SOFT], [ROOM, VOICE, VOICE], False),
        ([SOFT, SOFT], [ROOM, ROOM, ROOM, VOICE], False),  # "go", a pause, "AHEAD"
        ([ROOM, ROOM], [ROOM, SOFT, VOICE], True),  # a soft start after it
        ([ROOM, ROOM], [ROOM, VOICE, VOICE], True),  # at once
        ([SOFT, ROOM, ROOM], [ROOM, VOICE], True),  # another voice, then quiet, then they
    ],
)
def test_a_yes_that_began_softly_before_the_end_does_not_count(
    before: "list[bytes]", since: "list[bytes]", counts: bool
) -> None:
    """Its loud end comes after the question, and its start does not."""

    async def story(talk: _Talk) -> None:
        talk.work.news = [_card()]
        await passes(2)
        for piece in [ROOM] * 20 + before:
            talk.page.speaks(piece)
        await passes(0.1)
        talk.page.sends(type="heard", id=talk.page.of("reply")[-1]["id"])
        for piece in since:
            talk.page.speaks(piece)
        await passes(0.1)
        await talk.said("go ahead")
        await passes(2)
        assert talk.work.cards == ([("task 1", True)] if counts else [])

    _run(story)


def test_a_second_sound_after_the_hint_does_not_clear_what_was_lost() -> None:
    """ "Mm, do not ... approve it", of which only the first word and the last part came."""

    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await talk.said("mm")
        await passes(3)
        assert talk.page.of("reply")[-1]["text"] == HINT
        await _heard(talk)
        await talk.said("mm")
        talk.model.push(Speaking(True), Speaking(False))  # "do not", which nobody wrote down
        await passes(5)
        await talk.said("approve it")
        await passes(2)
        assert talk.work.cards == []

    _run(story)


def test_the_quiet_that_fills_a_gap_is_no_end_of_the_question() -> None:
    """The next piece that the page sends can still be of a "yes" over the question."""

    async def story(talk: _Talk) -> None:
        talk.work.news = [_card()]
        await passes(4)  # no sound comes, so quiet goes to the model in its place
        talk.page.sends(type="heard", id=talk.page.of("reply")[-1]["id"])
        await passes(0.3)
        talk.page.speaks(VOICE)
        await talk.said("yes")
        await passes(2)
        assert talk.work.cards == []

    _run(story)


def test_a_knock_after_a_yes_over_the_question_makes_no_answer_of_it() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.news = [_card()]
        await passes(2)
        talk.page.speaks(VOICE)
        talk.page.sends(type="heard", id=talk.page.of("reply")[-1]["id"])
        await passes(0.3)
        await talk.said("yes")
        talk.page.speaks(b"\x00\x7f" * 1600)
        await passes(2)
        assert talk.work.cards == []

    _run(story)


@pytest.mark.parametrize("sound", [ROOM, b""], ids=["room", "none"])
def test_a_yes_that_no_sound_shows_after_the_question_does_not_count(sound: bytes) -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk, answers=False)
        talk.page.speaks(sound)
        await talk.said("yes")
        await passes(2)
        assert talk.work.cards == []
        await passes(4)
        await _heard(talk, answers=False)
        await talk.said("no")
        await passes(2)
        assert talk.work.cards == [("task 1", False)], "a no asks for nothing"

    _run(story)


def test_the_end_of_the_hint_heard_back_answers_nothing() -> None:
    """Also when the page can not play it: then no yes counts at all, and it waits for a click."""

    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Speaking(False))  # "do not", which nobody wrote down
        await passes(7)
        assert talk.page.of("reply")[-1]["text"] == HINT
        await passes(1)
        await talk.said("approve it")  # while it is read
        await passes(2)
        assert talk.work.cards == []
        talk.model.says("All right.")
        await passes(8)
        assert "wants to run the tests" in talk.page.of("reply")[-1]["text"], "it is read again"

    _run(story)

    async def silent(talk: _Talk) -> None:
        await _read_out(talk)
        await passes(6 + asking.HEARD_SECS)
        assert talk.told[-1] == "[event] waits for a click"
        await talk.said("approve it")
        await passes(2)
        assert talk.work.cards == []

    _run(silent)


@pytest.mark.parametrize("hinted", [True, False])
def test_a_yes_has_an_end(hinted: bool) -> None:
    """Minutes later it is said to somebody else."""

    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        if hinted:
            await passes(6)
            await _heard(talk)
        else:
            talk.model.push(Speaking(True), Transcript("mm", True), Speaking(False))
            await passes(2)
            await _heard(talk)
        await passes(asking.ANSWER_SECS)
        assert talk.told[-1] == "[event] waits for a click"
        talk.model.says("It waits for your click.")
        await passes(3)
        await talk.said("yes, go ahead")
        await passes(3)
        assert talk.work.cards == [] and len(talk.page.of("reply")) == 3

    _run(story)


def test_a_yes_that_begins_too_late_is_none_also_when_a_look_takes_long() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await passes(6)
        await _heard(talk)
        await passes(asking.ANSWER_SECS - 1.5)

        async def slow() -> list[News]:
            await passes(4)
            return []

        talk.work.look = slow  # type: ignore[method-assign]
        await passes(2)
        await talk.said("yes, go ahead")
        await passes(6)
        assert talk.work.cards == []

    _run(story)


def test_a_hint_that_is_late_does_not_open_the_card_again() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)

        async def slow() -> list[News]:
            await passes(asking.ANSWER_SECS + 2)
            return []

        talk.work.look = slow  # type: ignore[method-assign]
        await passes(asking.ANSWER_SECS + 5)
        assert [r["text"] for r in talk.page.of("reply") if r["text"] == HINT] == []

    _run(story)


def test_a_yes_that_begins_in_time_counts_to_its_end() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await passes(6)
        await _heard(talk)
        await passes(asking.ANSWER_SECS - 1)
        talk.model.push(Speaking(True))
        await passes(2)
        talk.model.push(Transcript("yes, go ahead", True), Speaking(False))
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


@pytest.mark.parametrize("said", ["Yes, just", "可以，那就"])
def test_a_yes_that_goes_on_waits_for_its_condition(said: str) -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await talk.said(said)
        await passes(3)
        assert talk.work.cards == []

    _run(story)


@pytest.mark.parametrize("said", ["Okay, Kiro.", "好的，Kiro。"])
def test_a_yes_that_calls_the_voice_allows_nothing_and_a_no_after_it_counts(said: str) -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await talk.said(said)
        await passes(3)
        assert talk.work.cards == [], "they are asked for a clear answer"
        assert talk.page.of("reply")[-1]["text"] == cards.hint(said[0] == "好")
        await _heard(talk)
        await talk.said("don't do it")
        await passes(3)
        assert talk.work.cards == [("task 1", False)]

    _run(story)


def test_no_receipt_is_read_over_the_next_wish() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        go = asyncio.Event()

        async def slow(news: News, yes: bool) -> bool:
            await go.wait()
            return True

        talk.work.answer_card = slow  # type: ignore[method-assign]
        await talk.said("yes")
        await passes(1.5)
        talk.model.push(Speaking(True))  # and no word of it yet
        await passes(0.2)
        go.set()
        await passes(1)
        assert len(talk.page.of("reply")) == 1

    _run(story)


def test_what_a_look_of_the_model_does_between_two_parts_of_a_no_makes_no_yes() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Transcript("do not", True), Speaking(False))
        talk.model.push(ToolCall("a", "get_task_status", {"task_id": "task 1"}))
        await passes(0.5)
        talk.model.push(Speaking(True), Transcript("approve it", True), Speaking(False))
        await passes(2)
        assert talk.work.cards == [("task 1", False)]

    _run(story)


def test_stop_while_a_card_is_read_stops_the_voice_and_no_task() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.at_work = ["task 2"]
        talk.work.news = [_card()]
        await passes(12)  # a slow reader still reads
        await talk.said("stop")
        await passes(2)
        assert talk.work.halted == [] and talk.page.of("said")[-1]["reason"] == "interrupted"

    _run(story)


def test_the_next_wish_is_not_lost_behind_the_receipt() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        go = asyncio.Event()

        async def slow(news: News, yes: bool) -> bool:
            await go.wait()
            return True

        talk.work.answer_card = slow  # type: ignore[method-assign]
        await talk.said("yes")
        await passes(1.5)
        await talk.said("write to Ada")
        go.set()
        await passes(0.3)
        assert "error" not in await talk.uses("create_task", wait=1, instruction="Write to Ada.")

    _run(story)


def test_one_syllable_gets_a_hint_once_and_approves_nothing() -> None:
    """A spoken "no" of one syllable was written down as a "yes" of one syllable."""

    async def story(talk: _Talk) -> None:
        await talk.said("早上好")
        talk.model.push(OwnSpeech("早上好。"))
        await passes(3)
        talk.work.news = [_card()]
        await passes(4)
        await _heard(talk)
        await talk.said("好")
        talk.model.push(OwnSpeech("好的，已经同意了。"))
        await passes(3)
        hint = talk.page.of("reply")[-1]
        assert talk.work.cards == [] and hint["text"] == "请用两三个字回答。" and hint["confirm"]
        await _heard(talk)
        await talk.said("行")
        await passes(6)
        assert talk.work.cards == [], "told once, then the card is read again"
        assert [r["text"] for r in talk.page.of("reply")].count(hint["text"]) == 1
        assert talk.page.of("reply")[-1]["text"].startswith("任务1想")
        await _heard(talk)
        await passes(8)
        assert [r["text"] for r in talk.page.of("reply")].count(hint["text"]) == 1, "once a card"
        await talk.said("同意")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_silence_gets_the_hint_once_and_no_second_question() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await passes(6)
        await _heard(talk)
        await passes(12)
        texts = [reply["text"] for reply in talk.page.of("reply")]
        assert len(texts) == 2 and texts[1] == HINT
        assert talk.work.cards == []
        await talk.said("go ahead")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_a_yes_with_words_that_never_came_after_it_approves_nothing() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await talk.said("yes")
        await passes(0.3)
        talk.model.push(Speaking(True), Speaking(False))  # "but not the backend"
        await passes(4)
        assert talk.work.cards == []
        await passes(4)
        assert talk.page.of("reply")[-1]["text"] == HINT
        await _heard(talk)
        await talk.said("go ahead")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_an_answer_whose_first_part_was_not_written_down_approves_nothing() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Speaking(False))  # "do not"
        await passes(0.5)
        await talk.said("do it")
        await passes(3)
        assert talk.work.cards == [] and talk.page.of("reply")[-1]["text"] == HINT
        await _heard(talk)
        await passes(2)
        await talk.said("go ahead")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_a_part_that_was_not_written_down_counts_however_long_ago_it_was() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Speaking(False))  # "do not"
        await passes(3.6)
        await talk.said("approve it")
        await passes(2)
        assert talk.work.cards == [] and talk.page.of("reply")[-1]["text"] == HINT
        await _heard(talk)
        await talk.said("approve it")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_a_sound_before_the_hint_costs_no_yes_after_it() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Speaking(False))  # a cough
        await passes(9)
        assert talk.page.of("reply")[-1]["text"] == HINT
        await _heard(talk)
        await talk.said("go ahead")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_a_card_that_was_answered_since_the_last_look_is_not_read_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def story(talk: _Talk) -> None:
        looks: list[str] = []

        def stands(news: News) -> bool:
            looks.append(news.text)
            return len(looks) < 2  # it is clicked right after the look for news

        monkeypatch.setattr(talk.work, "stands", stands)
        talk.work.news = [_card()]
        await passes(6)
        assert len(looks) >= 2 and talk.page.of("reply") == [] and talk.told == []

    _run(story)


def test_a_yes_on_a_connection_that_was_lost_is_asked_for_again() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await talk.said("yes")
        talk.model.push(Ended("lost"))
        await passes(15)
        assert talk.work.cards == []
        questions = [r for r in talk.page.of("reply") if r.get("confirm")]
        assert len(questions) == 2
        await _heard(talk)
        await talk.said("yes, go ahead")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_words_from_before_the_question_that_come_late_are_no_answer_to_it() -> None:
    async def story(talk: _Talk) -> None:
        talk.model.push(Speaking(True), Speaking(False))
        await passes(4)
        await _read_out(talk)
        talk.model.push(Transcript("Yes, go ahead.", True))
        await passes(3)
        assert talk.work.cards == []

    _run(story)


def test_a_card_that_was_clicked_meanwhile_gets_no_hint() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.work.card_open = False
        await passes(20)
        assert len(talk.page.of("reply")) == 1

    _run(story)


def test_a_question_about_the_card_is_answered_with_no_hint_over_it() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await passes(3.5)
        await talk.said("What does this command do?")
        await passes(2.5)
        talk.model.says("It runs the tests.")
        await passes(1)
        texts = [reply["text"] for reply in talk.page.of("reply")]
        assert texts[1:] == ["It runs the tests."] and talk.work.cards == []

    _run(story)


def test_a_question_that_would_say_a_hidden_word_is_for_a_click(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Also one that shows only once the reader took the marks off the text."""
    monkeypatch.setattr(
        duplex, "redact_via_context", lambda text: text.replace("Project Cedar", "[gone]")
    )
    asks = replace(CARD, english="change the file `Project` Cedar")

    async def story(talk: _Talk) -> None:
        talk.work.news = [News("task 1", "waits for a click", True, "a", card=asks)]
        await passes(3)
        assert talk.page.of("reply") == [] and talk.told == ["[event] waits for a click"]

    _run(story)


@pytest.mark.parametrize("name", ["Project_Cedar", "test_a.py", "left-pad", "readme.md"])
def test_a_name_that_is_covered_only_once_its_lines_are_gone_is_for_a_click(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The reader's own text turns "_" into a space, and what covers names looks at it after that."""

    def covers(text: str) -> str:
        return text.replace("Project Cedar", "[gone]")

    monkeypatch.setattr(duplex, "redact_via_context", covers)
    monkeypatch.setattr(voice_reply, "redact_via_context", covers)
    asks = replace(CARD, english=f"change the file {name}")

    async def story(talk: _Talk) -> None:
        talk.work.news = [News("task 1", "waits for a click", True, "a", card=asks)]
        await passes(3)
        assert len(talk.page.of("reply")) == (0 if name == "Project_Cedar" else 1)

    _run(story)


def test_declining_a_card_pauses_no_other_task() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.at_work = ["task 2"]
        await _read_out(talk)
        await passes(3)
        await talk.said("Do not do it.")  # a word to wait, too, when no card is asked about
        await passes(2)
        assert talk.work.cards == [("task 1", False)] and talk.work.halted == []

    _run(story)


def test_a_card_the_page_cut_off_takes_no_yes() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.news = [_card()]
        await passes(1.5)
        talk.page.sends(type="interrupt")
        await passes(0.2)
        await talk.said("okay")
        await passes(2)
        assert talk.work.cards == []

    _run(story)


def test_a_card_nobody_answered_is_asked_about_on_the_next_socket() -> None:
    memory = mod.Memory()

    async def first(talk: _Talk) -> None:
        await _read_out(talk)

    async def second(talk: _Talk) -> None:
        await talk.said("yes")
        await passes(2)
        assert talk.work.cards == [], "it was not asked here yet"
        talk.model.says("Yes?")
        await passes(12)
        assert "wants to run" in talk.page.of("reply")[-1]["text"]
        await _heard(talk)
        await talk.said("yes")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(first, memory=memory)
    _run(second, memory=memory)


def test_no_other_news_comes_between_the_card_and_the_yes() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.work.news = [News("task 2", "finished", False, "b")]
        await passes(5)
        assert "[event] finished" not in talk.told
        await passes(1)
        await _heard(talk)
        await passes(6)
        assert "[event] finished" not in talk.told, "nor after the hint"
        await passes(3)
        assert "[event] finished" in talk.told
        talk.model.says("Task two is finished.")
        await passes(3)
        await talk.said("okay")
        await passes(3)
        assert talk.work.cards == [], "it may mean the news"

    _run(story)


def test_two_cards_at_once_take_one_yes_each() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.news = [_card(), _card("task 2")]
        await passes(2)
        await _heard(talk)
        await talk.said("yes, go ahead")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]
        await passes(6)
        assert talk.page.of("reply")[-1]["text"].startswith("Task 2 wants to run the tests")
        assert talk.work.cards == [("task 1", True)], "the first yes is used up"
        assert "a permission of task 2" in talk.told[-1], "a stop of the model finds the right one"
        await _heard(talk)
        await talk.said("no")
        await passes(2)
        assert talk.work.cards == [("task 1", True), ("task 2", False)]

    _run(story)


def test_a_chinese_talk_is_asked_in_chinese() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("早上好")
        talk.model.push(OwnSpeech("早上好。"))
        await passes(3)
        talk.work.news = [_card()]
        await passes(4)
        assert talk.page.of("reply")[-1]["text"] == "任务1想用 pytest 跑测试，说同意就做。"
        await _heard(talk)
        await talk.said("可以，让它做吧")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]
        assert talk.page.of("reply")[-1]["text"] == "好，任务1继续。"

    _run(story)


def test_two_pieces_of_words_for_one_part_approve_nothing() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Speaking(False))  # "do not"
        await passes(0.3)
        talk.model.push(Speaking(True), Transcript("go", True), Transcript("ahead", True))
        talk.model.push(Speaking(False))
        await passes(3)
        assert talk.work.cards == []

    _run(story)


def test_a_connection_lost_before_the_words_came_asks_again() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Speaking(False))  # "do not", and nobody wrote it down
        await passes(0.2)
        talk.model.push(Ended("lost"))
        await passes(4)
        await talk.said("go ahead")
        await passes(2)
        assert talk.work.cards == [], "the question was not heard on this connection"
        assert len([r for r in talk.page.of("reply") if r.get("confirm")]) == 2

    _run(story)


def test_words_that_come_late_of_a_sentence_are_no_answer_by_themselves() -> None:
    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Transcript("I never said", True), Speaking(False))
        await passes(1.5)
        talk.model.push(Transcript("go ahead", True))
        await passes(3)
        assert talk.work.cards == []
        talk.model.says("All right.")
        await passes(8)
        await _heard(talk)  # it is read again
        await talk.said("go ahead")
        await passes(2)
        assert talk.work.cards == [("task 1", True)]

    _run(story)


def test_the_late_end_of_an_answer_that_was_not_whole_approves_nothing() -> None:
    """ "Never", which nobody wrote down, then "ever", and late "approve it"."""

    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        talk.model.push(Speaking(True), Speaking(False))
        await passes(0.3)
        talk.model.push(Speaking(True), Transcript("ever", True), Speaking(False))
        await passes(1.5)
        talk.model.push(Transcript("approve it", True))
        await passes(3)
        assert talk.work.cards == []

    _run(story)


def test_a_yes_in_two_parts_is_asked_for_in_one_and_a_no_is_not() -> None:
    """What was between the two parts of a yes can be a "not" that nobody wrote down."""

    async def story(talk: _Talk) -> None:
        await _read_out(talk)
        await talk.said("yes")
        await passes(0.5)
        await talk.said("go ahead")
        talk.model.says("It runs now.")
        await passes(2)
        assert talk.work.cards == []
        assert talk.page.of("reply")[-1]["text"] == HINT, "not the model's"
        await _heard(talk)
        await talk.said("no")
        await passes(0.5)
        await talk.said("do not do it")
        await passes(2)
        assert talk.work.cards == [("task 1", False)]

    _run(story)


def test_words_about_a_card_that_was_clicked_meanwhile_mean_the_work_again() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.at_work = ["task 1"]
        await _read_out(talk)
        talk.work.card_open = False
        await talk.said("mhm")
        await passes(2)
        assert len(talk.page.of("reply")) == 1, "no hint for a card that is gone"

        talk.work.card_open = True
        await _read_out(talk)
        talk.work.card_open = False
        await talk.said("do not do it")
        await passes(2)
        assert talk.work.halted and talk.work.cards == []

    _run(story)
