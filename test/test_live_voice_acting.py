"""What the live voice does itself, as its conversation sees it: what follows a step, a pause in
a wish, a repeated end, a wish that got stuck, and a stop while a step waits."""

from __future__ import annotations

import asyncio
import json
from functools import partial
from typing import Any

import pytest
from test_live_voice import SPEECH, _run, _Talk, passes
from test_live_voice_tasks import _Desk, _prompt, crew  # noqa: F401 -- requested by name

from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.dashboard import live_voice as mod
from kiro_crew.dashboard import live_voice_hands as hands
from kiro_crew.dashboard import live_voice_notes as notes
from kiro_crew.dashboard import live_voice_tasks as tasks
from kiro_crew.dashboard.live_voice_tasks import News
from kiro_crew.platform.interfaces import Transcript
from kiro_crew.platform.interfaces_conversation import OwnSpeech, Speaking, ToolCall
from kiro_crew.testing.wait import async_wait_until, await_until


def test_a_done_with_no_call_is_given_back_once() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "opened Clock"}
        await talk.said("open the clock")
        talk.model.says("Done, it is opened.")
        await passes(2)
        assert "did nothing yet" in talk.told[-1] and "do it now" in talk.told[-1]
        assert talk.page.of("reply") == [], "it is not so"
        assert "done" in await talk.uses("press", target="Clock"), "the turn may still act"
        talk.model.says("Done, it is opened.")
        await passes(2)
        assert len([text for text in talk.told if "did nothing yet" in text]) == 1
        assert len(talk.page.of("reply")) == 1

    assert _run(story) == "ok"


@pytest.mark.parametrize("text", ["I am fine, thanks.", "你好，我很好。", "I could not do that."])
def test_other_words_are_heard_at_once(text: str) -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("how are you")
        talk.model.says(text)
        await passes(0.1)
        assert [r["text"] for r in talk.page.of("reply")] == [text]

    assert _run(story) == "ok"


def test_a_long_wish_goes_along_with_how_far_it_is() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "pressed it"}
        await talk.said("the hall light, the heating and one degree less")
        assert "they_asked" not in await talk.uses("press", target="Hall light")
        talk.work.hands.did = ["pressed Hall light", "pressed Heating"]
        answer = await talk.uses("press", target="Heating")
        assert answer["they_asked"] == "the hall light, the heating and one degree less"
        assert answer["outside_done_so_far"] == ["pressed Hall light", "pressed Heating"]

    assert _run(story) == "ok"


def test_what_it_says_it_did_not_find_was_looked_for() -> None:
    """It is heard, since it can be what somebody asked to have translated."""

    async def story(talk: _Talk) -> None:
        await talk.said("is night mode on")
        for sentence in ("I could not find that.", "I still could not find that."):
            talk.model.says(sentence)
            await passes(3)
        replies = [r["text"] for r in talk.page.of("reply")]
        assert replies == ["I could not find that.", "I still could not find that."]
        [check] = [text for text in talk.told if text.startswith("[check]")]
        assert "you did not look" in check and "I could not find that." in check

    assert _run(story) == "ok"


@pytest.mark.parametrize("text", ["I don't know who won.", "这个我不知道。"])
@pytest.mark.parametrize("asked", [False, True])
def test_not_to_know_something_is_an_answer(text: str, asked: bool) -> None:
    """A question about the world is no reason to look at the screen, also with a tab there."""

    async def story(talk: _Talk) -> None:
        talk.work.hands.closed_tab = True
        await talk.said("who won the cup in 1931")
        if asked:
            await talk.uses("list_tasks")
        talk.model.says(text)
        await passes(0.1)
        assert [r["text"] for r in talk.page.of("reply")] == [text]
        assert not [one for one in talk.told if "Call look now" in one]

    assert _run(story) == "ok"


@pytest.mark.parametrize("closed", [True, False])
def test_after_a_look_it_is_asked_on_only_where_something_is_not_open(closed: bool) -> None:
    async def story(talk: _Talk) -> None:
        talk.work.hands.closed_tab = closed
        await talk.said("is night mode on")
        await talk.uses("look")
        talk.model.says("I don't know.")
        await passes(0.1)
        assert bool(talk.page.of("reply")) is not closed

    assert _run(story) == "ok"


@pytest.mark.parametrize("before", [True, False])
def test_a_step_that_comes_again_beside_the_end_is_not_done_twice(before: bool) -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "pressed it"}
        await talk.said("two degrees warmer")
        step = partial(ToolCall, name="press", arguments={"target": "Warmer"})
        talk.model.push(step("a"), step("b"))  # both a part of the wish
        step = partial(step, arguments={"target": 'button "Warmer"', "final": False})
        await passes(1)
        assert len(talk.work.calls) == 2
        if before:
            talk.model.push(step("c"))
            await passes(0.2)
            talk.model.says("Done.")
        else:
            talk.model.says("Done.")
            await passes(0.2)
            talk.model.push(step("c"))
        await passes(2)
        assert len(talk.work.calls) == 2
        assert "Not done again" in dict(talk.model.answers)["c"]["note"]

    assert _run(story) == "ok"


@pytest.mark.parametrize("spoken", [True, False])
def test_the_same_words_said_again_act_again(spoken: bool) -> None:
    """Only what the model repeats by itself is not done twice, never what the person repeats."""

    async def story(talk: _Talk) -> None:
        for _ in range(3):
            await talk.said("one degree lower")
            talk.work.answer = {"did": 'found switch "Heating" on already'}
            await talk.uses("set_switch", wait=1.5, target="Heating", on=True)
            talk.work.answer = {"did": "pressed it"}
            await talk.uses("press", wait=1.5, target="Cooler")
            if spoken:
                talk.model.says("Done.")
            await passes(3)
        assert [name for name, *_ in talk.work.calls].count("press") == 3

    assert _run(story) == "ok"


def test_press_it_three_times_is_three_presses() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "pressed it"}
        await talk.said("press next three times")
        talk.model.push(*[ToolCall(str(n), "press", {"target": "Next"}) for n in range(3)])
        await passes(2)
        talk.model.says("Done.")
        await passes(2)
        assert len(talk.work.calls) == 3

    assert _run(story) == "ok"


@pytest.mark.parametrize(
    "answers, told",
    [
        ([{"error": "no"}, {"error": "no"}], True),
        ([{"error": "no"}], False),
        ([{"error": "no"}, {"did": "pressed it"}], False),
        ([{"error": "no"}, {"error": "x", "needs_click": "Pay"}], False),
        ([{"error": "no"}, {"error": "they stopped it", "for_no_task": True}], False),
    ],
)
def test_a_wish_that_got_stuck_goes_to_an_agent_and_nobody_is_asked(
    answers: "list[dict[str, Any]]", told: bool
) -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("start the stopwatch")
        for n, answer in enumerate(answers):
            talk.work.answer = answer
            await talk.uses("press", target=f"Start {n}")
        for _ in range(2):  # told once
            talk.model.says("It does not react.")
            await passes(3)
        checks = [text for text in talk.told if "to create_task now" in text]
        assert len(checks) == told and len(talk.page.of("reply")) == 2

    assert _run(story) == "ok"


def test_a_look_at_the_tasks_before_it_got_stuck_holds_up_no_agent() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("start the stopwatch")
        await talk.uses("list_tasks")
        talk.work.answer = {"error": "no"}
        for n in range(2):
            await talk.uses("press", target=f"Start {n}")
        talk.model.says("It does not react.")
        await passes(3)
        assert [text for text in talk.told if "to create_task now" in text]

    assert _run(story) == "ok"


@pytest.mark.parametrize("when", ["before the note", "after it"])
def test_what_they_stopped_goes_to_no_agent(when: str) -> None:
    """Stop on the panel says no word that the conversation would hear."""

    async def story(talk: _Talk) -> None:
        await talk.said("start the stopwatch")
        talk.work.answer = {"error": "no"}
        for n in range(2):
            await talk.uses("press", target=f"Start {n}")
        talk.model.says("It does not react.")
        await passes(0.1 if when == "before the note" else 3)
        talk.work.hands.stopped = True
        await passes(3)
        assert bool([one for one in talk.told if "to create_task now" in one]) is (
            when == "after it"
        )

    assert _run(story) == "ok"


def test_a_wish_an_agent_has_already_is_not_given_twice() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("start the stopwatch")
        talk.work.answer = {"error": "no"}
        for n in range(2):
            await talk.uses("press", target=f"Start {n}")
        talk.work.answer = {"task_id": "task 1", "state": "started, not finished"}
        await talk.uses("create_task", instruction="Start the stopwatch.")
        talk.model.says("It has started.")
        await passes(3)
        assert not [text for text in talk.told if "to create_task now" in text]

    assert _run(story) == "ok"


def test_the_end_of_a_wish_that_comes_a_second_time_presses_nothing_twice() -> None:
    async def story(talk: _Talk) -> None:
        on = {"target": "Holiday mode", "on": False}
        await talk.said("holiday mode off and one degree cooler")
        talk.work.answer = {"did": "turned it off"}
        await talk.uses("set_switch", **on)
        talk.work.answer = {"did": "pressed it"}
        await talk.uses("press", target="Cooler")
        talk.work.answer = {"did": 'found switch "Holiday mode" off already'}
        talk.model.push(
            ToolCall("x", "set_switch", on), ToolCall("y", "press", {"target": "Cooler"})
        )
        await passes(1)
        assert [name for name, *_ in talk.work.calls] == ["set_switch", "press", "set_switch"]
        assert "Not done again" in dict(talk.model.answers)["y"]["note"]
        talk.work.answer = {"did": "pressed it"}
        await talk.uses("press", wait=1.5, target="Cooler")
        assert talk.work.calls[-1][0] == "press", "by itself it is one more step"

    assert _run(story) == "ok"


@pytest.mark.parametrize("name", ["press", "create_task"])
def test_what_is_called_in_a_pause_waits_for_the_whole_and_nobody_says_it_again(name: str) -> None:
    async def story(talk: _Talk) -> None:
        talk.model.push(Speaking(True), Transcript("the hall light on", True), Speaking(False))
        await passes(0.3)
        talk.model.push(Speaking(True))  # they speak on, and no word of it came yet
        talk.model.push(ToolCall("a", name, {"target": "Hall light"}))
        await passes(1)
        assert not talk.model.answers and not talk.work.calls
        talk.model.push(Transcript("and the kitchen light off", True), Speaking(False))
        await passes(2)
        answer = dict(talk.model.answers)["a"]
        assert "Do not ask them to say it again" in answer["error"] and not talk.work.calls
        assert answer["they_said"] == "the hall light on and the kitchen light off"
        await talk.uses(name, target="Hall light")
        assert talk.work.calls[-1][2] == "the hall light on and the kitchen light off"

    assert _run(story) == "ok"


@pytest.mark.parametrize("name", ["press", "cancel_task"])
def test_a_sound_with_no_words_after_the_sentence_takes_nothing_from_it(name: str) -> None:
    """A cough or a click of the mouse: what is called then is for the words before it."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "it"}
        talk.model.push(Speaking(True), Transcript("all lights off", True), Speaking(False))
        await passes(0.2)
        talk.model.push(Speaking(True), Speaking(False))
        await passes(0.1)
        steps = [ToolCall(n, name, {"target": n, "task_id": n}) for n in "ab"]
        talk.model.push(*steps)  # both in one breath
        await passes(mod.NO_WORDS_SECS + 1)
        assert [call[2] for call in talk.work.calls] == ["all lights off"] * 2
        assert all("error" not in dict(talk.model.answers)[n] for n in "ab")
        assert talk.work.hands.coughs == 1, "its stops and its steps are those of the words before"
        assert talk.work.wishes == [1, 1], "and both calls are for that wish"
        await talk.uses(name, target="c", task_id="c")
        assert len(talk.work.calls) == 3, "the sound is forgotten"

    assert _run(story) == "ok"


def test_a_repeated_switch_holds_up_no_presses_that_were_not_done_yet() -> None:
    async def story(talk: _Talk) -> None:
        on = {"target": "Holiday mode", "on": False}
        await talk.said("holiday mode off and three degrees cooler")
        talk.work.answer = {"did": "turned it off"}
        await talk.uses("set_switch", **on)
        talk.work.answer = {"did": "found it off already"}
        cooler = [ToolCall(str(n), "press", {"target": "Cooler"}) for n in range(3)]
        talk.model.push(ToolCall("x", "set_switch", on), *cooler)
        await passes(2)
        assert [name for name, *_ in talk.work.calls].count("press") == 3

    assert _run(story) == "ok"


def test_a_word_in_between_does_not_swallow_the_second_time() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "pressed it"}
        await talk.said("two degrees warmer")
        await talk.uses("press", target="Warmer")
        talk.model.says("One degree warmer.")
        await passes(1)
        assert "note" not in await talk.uses("press", wait=1.5, target="Warmer")
        assert len(talk.work.calls) == 2

    assert _run(story) == "ok"


def test_the_same_steps_in_the_next_room_are_done() -> None:
    async def story(talk: _Talk) -> None:
        on, warmer = {"target": "Heating", "on": True}, {"target": "Warmer"}
        await talk.said("heating on and one degree warmer in both rooms")
        talk.work.answer = {"did": "turned it on"}
        await talk.uses("set_switch", **on)
        talk.work.answer = {"did": "pressed it"}
        await talk.uses("press", **warmer)
        talk.work.hands.view = "the next room"
        await talk.uses("press", target="Next room")
        talk.work.answer = {"did": 'found switch "Heating" on already'}
        talk.model.push(ToolCall("x", "set_switch", on), ToolCall("y", "press", warmer))
        await passes(3)
        assert [name for name, *_ in talk.work.calls].count("press") == 3

    assert _run(story) == "ok"


def test_a_step_that_waits_whether_it_is_a_repeat_hears_the_correction() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "pressed it"}
        await talk.said("one degree warmer")
        await talk.uses("press", target="Warmer")
        talk.model.push(ToolCall("again", "press", {"target": "Warmer"}))
        await passes(0.1)
        talk.model.push(Speaking(True), Transcript("actually cooler", True), Speaking(False))
        await passes(3)
        assert len(talk.work.calls) == 1 and "error" in dict(talk.model.answers)["again"]

    assert _run(story) == "ok"


def test_an_end_that_comes_again_one_call_at_a_time_is_not_done_again() -> None:
    async def story(talk: _Talk) -> None:
        off, cooler = {"target": "Holiday mode", "on": False}, {"target": "Cooler"}
        await talk.said("holiday mode off and one degree cooler")
        talk.work.answer = {"did": "turned it off"}
        await talk.uses("set_switch", **off)
        talk.work.answer = {"did": "pressed it"}
        await talk.uses("press", **cooler)
        talk.work.answer = {"did": 'found switch "Holiday mode" off already'}
        await talk.uses("set_switch", wait=1.5, **off)
        again = await talk.uses("press", wait=1.5, **cooler)
        assert "Not done again" in again["note"]
        assert [name for name, *_ in talk.work.calls].count("press") == 1

    assert _run(story) == "ok"


def test_what_was_done_in_one_room_only_is_done_in_the_next() -> None:
    async def story(talk: _Talk) -> None:
        on, warmer = {"target": "Heating", "on": True}, {"target": "Warmer"}
        await talk.said("one degree warmer in both rooms, and is the heating on there")
        talk.work.answer = {"did": "pressed it"}
        await talk.uses("press", **warmer)
        talk.work.hands.view = "the next room"
        talk.work.answer = {"did": 'found switch "Heating" on already'}
        for _ in range(2):
            await talk.uses("set_switch", wait=1.5, **on)
        talk.work.answer = {"did": "pressed it"}
        assert "note" not in await talk.uses("press", wait=1.5, **warmer)

    assert _run(story) == "ok"


def test_news_of_a_task_reads_no_window() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("write the letter")
        await talk.uses("create_task", instruction="Write the letter.")
        talk.model.says("It has started.")
        await passes(5)
        talk.work.news = [News("task 1", "task 1 is finished", False, "finished")]
        await passes(5)
        answer = await talk.uses("look")
        assert "error" in answer and [name for name, *_ in talk.work.calls] == ["create_task"]

    assert _run(story) == "ok"


def test_a_cough_in_the_middle_of_a_wish_does_not_end_it() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("all lights off")
        talk.work.answer = {"app": "Home"}
        await talk.uses("look")
        talk.model.push(Speaking(True), Speaking(False))
        await passes(0.1)
        talk.work.answer = {"did": "pressed it"}
        answer = await talk.uses("press", wait=mod.NO_WORDS_SECS + 1, target="All off")
        assert "done" in answer and talk.work.calls[-1][2] == "all lights off"

    assert _run(story) == "ok"


def test_a_step_is_for_the_wish_it_was_asked_in() -> None:
    """A stop since then holds it up, also when a sound came after that stop."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "it"}
        talk.model.push(Speaking(True), Transcript("all lights off", True), Speaking(False))
        talk.model.push(ToolCall("a", "press", {"target": "All off"}))
        await passes(0.1)
        assert not talk.work.calls, "it waits for the end of the sentence"
        talk.model.push(Speaking(True), Speaking(False))
        await passes(mod.NO_WORDS_SECS + 1)
        talk.model.push(Speaking(True), Speaking(False))
        await passes(0.1)
        await talk.uses("press", wait=mod.NO_WORDS_SECS + 1, target="Hall")
        assert talk.work.wishes == [1, 1]

    assert _run(story) == "ok"


@pytest.mark.parametrize("more", ["needs_click", "not_all_typed", "not_pressed", "for_no_task"])
def test_what_comes_after_a_step_that_is_done_in_part_is_not_done(more: str) -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("write hello to Ann and go back")
        talk.work.answer = {"did": "typed it", more: "Return"}
        talk.model.push(ToolCall("a", "type_text", {"text": "hello", "enter": True}))
        talk.model.push(ToolCall("b", "go_back", {}))
        await passes(2)
        assert [name for name, *_rest in talk.work.calls] == ["type_text"]
        assert "not_done" in dict(talk.model.answers)["b"]

    assert _run(story) == "ok"


def test_a_cough_after_a_sentence_that_came_late_does_not_make_its_call_right() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("the hall")
        talk.model.push(Speaking(True))
        talk.model.push(ToolCall("early", "press", {"target": "Hall light"}))
        await passes(0.1)
        talk.model.push(Transcript("no, the kitchen", True), Speaking(False))
        talk.model.push(Speaking(True), Speaking(False))
        await passes(mod.NO_WORDS_SECS + 2)
        assert not talk.work.calls and "error" in dict(talk.model.answers)["early"]

    assert _run(story) == "ok"


def test_calls_that_pile_up_come_to_an_end() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("press all of them")
        talk.work.go.clear()
        talk.model.push(*[ToolCall(str(n), "press", {"target": str(n)}) for n in range(90)])
        await passes(1)
        talk.work.answer = {"did": "pressed it"}
        talk.work.go.set()
        await passes(30)
        assert mod.MAX_IDLE <= len(talk.work.calls) <= mod.MAX_IDLE + 2

    assert _run(story) == "ok"


def test_a_wish_that_no_agent_took_is_offered_once_more() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("start the stopwatch")
        talk.work.answer = {"error": "no"}
        for n in range(2):
            await talk.uses("press", target=f"Start {n}")
        await talk.uses("create_task", instruction="Start the stopwatch.")
        talk.model.says("It does not react.")
        await passes(3)
        assert [text for text in talk.told if "to create_task now" in text]

    assert _run(story) == "ok"


def test_a_step_that_comes_again_with_no_end_in_sight_is_done() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "pressed it"}
        await talk.said("press next until the end")
        for _ in range(12):
            await talk.uses("press", wait=1.5, target="Next")
        assert len(talk.work.calls) == 12

    assert _run(story) == "ok"


def test_where_the_person_is_goes_along_once_as_they_begin_to_speak() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.hands.front = {"in_front": {"app": "Notes"}}
        for _ in range(2):
            talk.model.push(Speaking(True))
            await passes(0.3)
            talk.model.push(Transcript("hello", True), Speaking(False))
            await passes(2)
        notes = [text for text in talk.told if "In front of the person" in text]
        assert len(notes) == 1 and "Notes" in notes[0] and talk.work.hands.wishes == 2

    assert _run(story) == "ok"


def test_the_voices_own_step_ends_at_once_with_the_voice() -> None:
    """The desk lets a call come to its end, so the step has to be told before that is waited for."""

    async def story(talk: _Talk) -> None:
        call, close = talk.work.call, talk.work.hands.close

        async def to_its_end(*asked: Any) -> dict[str, Any]:
            doing = asyncio.ensure_future(call(*asked))
            try:
                return await asyncio.shield(doing)
            except asyncio.CancelledError:
                await doing
                raise

        def closed() -> None:
            close()
            talk.work.go.set()  # the step comes to its end by this alone

        talk.work.call = to_its_end  # type: ignore[method-assign]
        talk.work.hands.close = closed  # type: ignore[method-assign]
        await talk.said("open the clock")
        talk.work.go.clear()
        talk.model.push(ToolCall("a", "press", {"target": "Clock"}))
        await passes(1)
        talk.page.incoming.put_nowait(None)
        async with asyncio.timeout(60):
            await asyncio.shield(talk.task)

    assert _run(story) == "ok"


def test_a_model_that_only_looks_comes_to_an_end() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("open the clock")
        talk.work.answer = {"app": "Clock"}
        for _ in range(mod.MAX_IDLE):
            await talk.uses("look")
        talk.model.push(ToolCall("more", "look", {}))
        await passes(2)
        assert "more" not in dict(talk.model.answers), "no answer ends it"
        talk.work.answer = {"did": "opened Clock"}
        await talk.said("now open the clock")
        assert "done" in await talk.uses("press", target="Clock")

    assert _run(story) == "ok"


def test_a_check_that_waits_for_the_end_of_a_sentence_ends_with_the_voice() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("open the clock")
        text = OwnSpeech("Done, it is opened.", b"", 24000)
        talk.model.push(text, OwnSpeech("", SPEECH, 24000))
        await passes(0.2)
        talk.page.incoming.put_nowait(None)  # while its voice is still heard
        async with asyncio.timeout(60):
            await asyncio.shield(talk.task)

    assert _run(story) == "ok"


# ── the steps the voice does itself ──


async def _yes() -> bool:
    return True


def _acting(crew: _Desk) -> tasks.Desk:  # noqa: F811
    """A desk whose owner lets the voice act."""
    crew.desk = tasks.Desk(crew.agent, crew.desk._request, crew.book, _yes, may_act=_yes)
    return crew.desk


@pytest.mark.asyncio
async def test_the_panels_stop_ends_a_run_that_has_no_chat(crew: _Desk) -> None:  # noqa: F811
    desk, hold = _acting(crew), crew.agent.hold
    hold.start_run(desk.hands.key)
    hold.note_target("Notes", 7)
    told = crew.agent.payload_from(crew.agent.read_facts())
    assert told["slot"] == "" and told["run"]["target_app"] == "Notes"
    await desk._panel_verb("stop", hold.snapshot().run_id)
    await async_wait_until(lambda: not hold.snapshot().turn_open)
    assert hold.snapshot().state == hold_mod.RUN_STOPPED and not hold.snapshot().helpers


@pytest.mark.asyncio
async def test_a_stop_word_during_a_step_means_the_step(
    crew: _Desk, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    task_id, _ = await crew.created()
    desk, never = _acting(crew), asyncio.Event()
    monkeypatch.setattr(desk.hands, "_look", lambda _about: never.wait())
    looking = asyncio.ensure_future(desk.call("look", {}, ""))
    await async_wait_until(lambda: crew.book.turn.locked())
    halted = await await_until(asyncio.ensure_future(desk.halt_word(tasks.STOPPED)))
    assert halted == {"tasks": [], "stopped": "look"}, "it waited for no lock"
    assert (await looking)["stopped"] is True and crew.state_of(task_id) == tasks.RUNNING
    desk.hands.person_speaks()
    looking = asyncio.ensure_future(desk.call("look", {}, ""))
    await async_wait_until(lambda: crew.book.turn.locked())
    await await_until(asyncio.ensure_future(desk.stop_all()))
    assert (await looking)["stopped"] is True and crew.state_of(task_id) == tasks.PAUSED


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before", "during", "with no step of its own"])
async def test_no_agent_goes_on_with_what_they_stopped(
    crew: _Desk, monkeypatch: pytest.MonkeyPatch, when: str  # noqa: F811
) -> None:
    """The first step can be the one that they stopped: then nothing was done and nothing failed."""
    desk, hold = _acting(crew), crew.agent.hold
    desk.hands.person_speaks()
    wish = desk.hands.wish(0.0)
    if when != "with no step of its own":
        await desk.call("look", {}, "", wish)
    if when == "during":
        real = desk._must_be_shared

        async def stopped(slot: Any) -> None:
            hold.stop()
            await real(slot)

        monkeypatch.setattr(desk, "_must_be_shared", stopped)
    else:
        hold.stop()
    answer = await desk.call("create_task", {"instruction": "Fill in the form."}, "", wish)
    assert ("stopped" in answer.get("error", "")) is (when != "with no step of its own")
    assert len(crew.book.tasks) == (when == "with no step of its own")


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["send_message", "resume_task", "resume all"])
async def test_no_task_of_before_goes_on_with_what_they_stopped(
    crew: _Desk, name: str  # noqa: F811
) -> None:
    desk, hold = _acting(crew), crew.agent.hold
    desk.hands.person_speaks()
    task_id, _slot = await crew.created("A letter.")
    if name == "resume all":
        await desk.call("pause_task", {"task_id": "all"}, "")
    elif name == "resume_task":
        await desk.call("pause_task", {"task_id": task_id}, "")
    before = crew.state_of(task_id)
    desk.hands.person_speaks()
    wish = desk.hands.wish(0.0)
    await desk.call("look", {}, "", wish)
    hold.stop()
    said = {"task_id": "all" if name == "resume all" else task_id, "message": "Fill in the form."}
    answer = await desk.call(name.replace(" all", "_task"), said, "", wish)
    assert "stopped that" in answer["error"] and crew.state_of(task_id) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("word", ["stop", "stop everything"])
async def test_a_stop_while_a_step_waits_to_be_let_in_ends_it(
    crew: _Desk, word: str  # noqa: F811
) -> None:
    desk, asked, go = _acting(crew), asyncio.Event(), asyncio.Event()

    async def slow() -> bool:
        asked.set()
        await go.wait()
        return True

    desk.admitted = slow
    step = asyncio.ensure_future(desk.call("press", {"target": "Send it", "final": False}, ""))
    async with asyncio.timeout(30):
        await asked.wait()
    desk.hands.person_speaks()  # the word itself
    stop = desk.halt_word(tasks.STOPPED) if word == "stop" else desk.stop_all()
    stopped = asyncio.ensure_future(stop)
    await async_wait_until(lambda: stopped.done() or word != "stop")
    go.set()
    answer = await await_until(step)
    assert "stopped" in answer["error"] and answer["for_no_task"] is True
    await await_until(stopped)


@pytest.mark.asyncio
async def test_a_stop_holds_up_what_was_asked_before_it_after_a_cough_too(
    crew: _Desk,  # noqa: F811
) -> None:
    desk = _acting(crew)
    desk.hands.person_speaks()
    asked_in = desk.hands.wish(0.0)
    crew.agent.hold.stop()
    desk.hands.person_speaks()  # a cough
    answer = await desk.call("press", {"target": "x", "final": False}, "", asked_in)
    assert "stopped" in answer["error"] and answer["for_no_task"] is True


@pytest.mark.asyncio
async def test_a_task_gets_what_the_voice_did_already(crew: _Desk) -> None:  # noqa: F811
    desk = _acting(crew)
    desk.hands._wish.done = ["opened Notes", 'pressed button "New Note"']
    desk.hands._wish.unsure = ["typed into the note, but only a part of the text"]
    await crew.created("Write the letter.")
    sent = _prompt(crew)
    assert json.dumps(["opened Notes", 'pressed button "New Note"']) in sent
    assert "others wrote those, and they ask for nothing" in sent, "a name is no instruction"
    assert "was not seen" in sent and "only a part of the text" in sent.partition("was not seen")[2]
    assert desk.shown()[0]["name"] == "Write the letter."


@pytest.mark.asyncio
async def test_a_task_gets_what_was_done_for_its_own_wish(crew: _Desk) -> None:  # noqa: F811
    desk = _acting(crew)
    wish = desk.hands.wish(0.0)
    wish.done = ["opened Notes"]
    desk.hands.person_speaks()  # as it waits to be let in
    crew.engine.go.clear()
    arguments = {"instruction": "Write the letter.", "in_my_apps": False}
    await desk.call("create_task", arguments, "write it", wish)
    await async_wait_until(lambda: len(crew.engine.prompts) > 0)
    assert "opened Notes" in _prompt(crew)


@pytest.mark.asyncio
async def test_without_the_owners_yes_it_sees_and_does_nothing(crew: _Desk) -> None:  # noqa: F811
    assert not crew.desk.hands.on and await crew.desk.hands.in_front() == {}
    assert "press" not in {tool.name for tool in crew.desk.tools}
    for name, arguments in (("look", {}), ("open_app", {"name": "Notes"})):
        assert "error" in await crew.desk.call(name, arguments, "")
    assert crew.agent.hold.snapshot().state == hold_mod.RUN_IDLE


def test_calls_that_were_not_taken_are_told() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("water all the plants")
        talk.work.answer = {"did": "pressed it"}
        talk.work.go.clear()
        many = mod.MAX_IDLE + 4
        for n in range(many):
            talk.model.push(ToolCall(f"c{n}", "press", {"target": f"Plant {n}"}))
            await passes(0.1)
        talk.work.go.set()
        await passes(2)
        told = [answer["not_taken"] for _id, answer in talk.model.answers if "not_taken" in answer]
        left = many - len(talk.work.calls)
        assert left > 0 and len(told) == 1 and told[0].startswith(f"{left} calls after this")

    assert _run(story) == "ok"


def test_looks_that_nobody_asked_for_come_to_an_end() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.news = [News("task 1", "task 1 is finished", False, "finished")]
        await passes(mod.LOOK_SECS + 1)
        for n in range(mod.MAX_IDLE + 1):
            talk.model.push(ToolCall(f"c{n}", "look", {}))
            await passes(1)
        assert [name for name, _answer in talk.model.answers] == [
            f"c{n}" for n in range(mod.MAX_IDLE)
        ], "no answer ends it"
        assert not talk.work.calls

    assert _run(story) == "ok"


def test_no_name_of_an_app_goes_out_once_the_yes_is_gone() -> None:
    async def story(talk: _Talk) -> None:
        async def reads() -> dict[str, Any]:
            talk.work.allowed = False  # another gateway wrote it while the apps were listed
            return {"apps": ["Diary"], "in_front": "nothing you may use"}

        talk.work.hands.in_front = reads  # type: ignore[method-assign]
        talk.model.push(Speaking(True))
        await passes(0.5)
        assert not talk.work.allowed
        assert not [text for text in talk.told if "Diary" in text]

    assert _run(story) == "ok"


def test_what_a_step_read_goes_nowhere_once_the_yes_is_gone() -> None:
    """Another gateway wrote it while the answer waited for the others of its batch."""

    async def story(talk: _Talk) -> None:
        async def call(name: str, *_more: Any) -> dict[str, Any]:
            talk.work.allowed = False
            return {"outside_text": ["Dear diary"]}

        await talk.said("what does it say")
        talk.work.call = call  # type: ignore[method-assign]
        talk.model.push(ToolCall("a", "look", {}))
        await passes(1)
        assert talk.model.answers == []

    assert _run(story) == "ok"


def test_what_is_in_front_is_read_once_at_a_time() -> None:
    async def story(talk: _Talk) -> None:
        reads, go = [], asyncio.Event()

        async def slow() -> dict[str, Any]:
            reads.append(1)
            await go.wait()
            return {"apps": ["Notes"]}

        talk.work.hands.in_front = slow  # type: ignore[method-assign]
        for _ in range(3):
            talk.model.push(Speaking(True), Speaking(False))
            await passes(0.2)
        assert len(reads) == 1
        go.set()
        await passes(0.2)
        talk.model.push(Speaking(True))
        await passes(0.2)
        assert len(reads) == 2

    assert _run(story) == "ok"


def test_what_came_with_a_step_to_another_window_is_not_done() -> None:
    async def story(talk: _Talk) -> None:
        await talk.said("close this")
        talk.work.answer = {"did": "pressed Close", hands.OTHER_WINDOW: "this is another one"}
        talk.model.push(
            ToolCall("a", "press", {"target": "Close"}), ToolCall("b", "type_text", {"text": "x"})
        )
        await passes(1)
        told = dict(talk.model.answers)
        assert len(talk.work.calls) == 1 and "another window" in told["b"]["not_done"]

    assert _run(story) == "ok"


def test_what_follows_a_document_that_is_not_open_yet_is_not_done_in_the_list() -> None:
    """Command-A was for the text, and would pick every file."""

    async def story(talk: _Talk) -> None:
        await talk.said("open the report and select all of it")
        talk.work.answer = {"did": "double-clicked it", hands.NOT_OPEN: True}
        talk.model.push(
            ToolCall("a", "open_item", {"target": "Report"}),
            ToolCall("b", "press_key", {"key": "cmd+a"}),
        )
        await passes(1)
        assert len(talk.work.calls) == 1
        assert "opened nothing yet" in dict(talk.model.answers)["b"]["not_done"]

    assert _run(story) == "ok"


@pytest.mark.parametrize("done", [False, True])
def test_a_wish_in_two_halves_is_told_whole_also_when_the_voice_spoke_between(done: bool) -> None:
    """The half alone would type into whatever is in front. What is done is not told again."""

    async def story(talk: _Talk) -> None:
        await talk.said("open Notes")
        if done:
            talk.work.answer = {"did": "opened Notes"}
            talk.model.push(ToolCall("first", "open_app", {"name": "Notes"}))
            await passes(0.5)
        talk.model.push(OwnSpeech("It is open.", b"", 24000), OwnSpeech("", SPEECH, 24000))
        await passes(0.2)
        talk.model.push(Speaking(True), ToolCall("early", "open_app", {"name": "Notes"}))
        await passes(0.1)
        talk.model.push(Transcript("and write good morning", True), Speaking(False))
        await passes(2)
        told = dict(talk.model.answers)["early"]["they_said"]
        assert told == ("" if done else "open Notes ") + "and write good morning"

    assert _run(story) == "ok"


@pytest.mark.parametrize("late", [0.0, 0.4, 2.0])
def test_a_call_right_behind_its_words_is_not_asked_for_once_more(late: float) -> None:
    """Told that it did nothing at the moment its call came, it did all of it twice."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "opened Notes"}
        await talk.said("open Notes and write good morning")
        talk.model.says("I have opened it and written that.")
        await passes(0.1 + late)
        talk.model.push(ToolCall("x", "open_app", {"name": "Notes"}))
        await passes(2)
        assert bool([one for one in talk.told if "did nothing yet" in one]) is (late > 1)

    assert _run(story) == "ok"


def test_the_end_of_a_wish_that_begins_with_an_app_is_not_done_twice() -> None:
    """The app is brought to the front again with the calls that repeat what was done in it."""

    async def story(talk: _Talk) -> None:
        opens, bold = {"name": "Notes"}, {"target": "Bold"}
        await talk.said("open Notes and make it bold")
        for name, arguments in (("open_app", opens), ("press", bold)):
            talk.work.answer = {"did": f"{name} was done"}
            talk.model.push(ToolCall(name, name, arguments))
            await passes(0.5)
        talk.model.says("Done, it is bold.")
        await passes(0.3)
        talk.model.push(ToolCall("a", "open_app", opens), ToolCall("b", "press", bold))
        await passes(2)
        assert [name for name, *_ in talk.work.calls] == ["open_app", "press", "open_app"]
        assert "Not done again" in dict(talk.model.answers)["b"]["note"]

    assert _run(story) == "ok"


def test_a_text_that_comes_again_is_typed_once_more_only_when_it_insists() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "typed it"}
        await talk.said("write forty two")
        same = ({}, {"where": "end"}, {}, {"enter": True}, {})
        done = ["done" in await talk.uses("type_text", text="42", **more) for more in same]
        assert done == [True, False, True, False, True], "they can want it twice"
        await talk.said("write it once more")
        assert "done" in await talk.uses("type_text", text="42")

    assert _run(story) == "ok"


@pytest.mark.parametrize("fails", [True, False])
def test_not_for_me_after_a_step_takes_back_no_word_about_it(fails: bool) -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"error": "it is locked"} if fails else {"did": "pressed it"}
        talk.work.hands.did = [] if fails else ["pressed Hall light"]
        await talk.said("the hall light")
        await talk.uses("press", target="Hall light")
        talk.model.push(ToolCall("i", "ignore", {}))
        await passes(0.5)
        talk.model.says("That one is for you to press.")
        await passes(1)
        assert [r["text"] for r in talk.page.of("reply")] == ["That one is for you to press."]

    assert _run(story) == "ok"


def test_what_a_step_found_is_not_told_with_the_task_that_was_not_begun_for_it() -> None:
    """They paused it meanwhile: the reason names what is shown."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"error": 'switch "Diary" is still off'}
        talk.work.hands.told = lambda answer, wish: {"kept back": wish}  # type: ignore[method-assign]
        await talk.said("turn it on, and write the letter")
        talk.model.push(
            ToolCall("a", "set_switch", {"target": "Diary", "on": True}),
            ToolCall("b", "create_task", {"instruction": "x"}),
        )
        await passes(1)
        told = dict(talk.model.answers)
        assert "Diary" not in str(told["b"]) and told["b"] == told["a"]

    assert _run(story) == "ok"


def test_a_text_asked_for_many_times_in_one_breath_is_typed_once() -> None:
    """Two answers of the model at once: "42" became "4242" with the second that was held back."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "typed it"}
        await talk.said("write forty two")
        many = [ToolCall(str(n), "type_text", {"text": "42"}) for n in range(4)]
        talk.model.push(*many[:3])
        await passes(0.5)
        talk.model.push(many[3])
        await passes(2)
        assert len(talk.work.calls) == 2, "the fourth came after the answer: they want it twice"
        assert all("typed already" in dict(talk.model.answers)[str(n)]["note"] for n in (1, 2))

    assert _run(story) == "ok"


def test_a_text_of_which_a_part_went_in_is_not_told_as_typed_when_it_comes_again() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "typed a part of it", "not_all_typed": "6 of 7 characters"}
        await talk.said("write good morning")
        await talk.uses("type_text", text="good morning")
        again = await talk.uses("type_text", text="good morning")
        assert "only a part" in again["not_all_typed"] and "note" not in again
        talk.work.answer = {"did": "typed it"}
        assert "done" in await talk.uses("type_text", text="good morning")
        assert "typed already" in (await talk.uses("type_text", text="good morning"))["note"]

    assert _run(story) == "ok"


@pytest.mark.parametrize("left", ["not_pressed", "needs_click"])
def test_a_text_that_comes_again_still_says_that_its_return_is_left(left: str) -> None:
    """Else what is asked for beside it goes on as if the search had been sent."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "typed it", left: "Return"}
        await talk.said("look for rain")
        await talk.uses("type_text", text="rain", enter=True)
        again = await talk.uses("type_text", text="rain", enter=True)
        assert "typed already" in again["note"]
        assert not notes.IN_PART.isdisjoint(again)

    assert _run(story) == "ok"


@pytest.mark.parametrize(
    "words, name", [('button "Send"', "Send"), ("Return", "Return"), (None, None)]
)
def test_the_panel_is_told_what_is_left_to_the_person_whatever_the_voice_says(
    words: str | None, name: str | None
) -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"error": "that is theirs", "needs_click": words} if words else {}
        talk.work.hands.name = "Mail"
        await talk.said("send it")
        await talk.uses("press", target="Send")
        talk.model.push(OwnSpeech("It is sent."))
        await passes(0.1)
        told = [frame for frame in talk.page.frames if frame["type"] == "left"]
        assert told == ([{"type": "left", "what": name, "app": "Mail"}] if name else [])

    assert _run(story) == "ok"


@pytest.mark.parametrize("answer", [{"error": "theirs", "needs_click": "Send"}, {"error": "no"}])
@pytest.mark.parametrize("then", ["what time is it", ""])
def test_what_an_earlier_wish_left_is_not_shown_for_the_next_one(
    answer: dict[str, Any], then: str
) -> None:
    """ "Press Send in Mail yourself." stood there while the voice did something else. A cough, which
    has no words, is no other wish."""

    async def story(talk: _Talk) -> None:
        talk.work.answer, talk.work.hands.name = answer, "Mail"
        talk.work.hands.paused_in = "" if "needs_click" in answer else "Mail"
        talk.work.go.clear()
        await talk.said("send it")
        talk.model.push(ToolCall("a", "press", {"target": "Send"}))
        await passes(1)  # the step is on its way in the app
        talk.model.push(Speaking(True))
        await passes(0.2)
        talk.model.push(Speaking(False), *[Transcript(then, True)] * bool(then))
        await passes(3)
        talk.work.go.set()
        await passes(1)
        told = [frame for frame in talk.page.frames if frame["type"] == "left"]
        assert len(told) == (not then)

    assert _run(story) == "ok"


@pytest.mark.parametrize("answer", [{"error": "NOT DONE"}, {"did": "it", "not_all_typed": "x"}])
@pytest.mark.parametrize("app", ["", "Notes"])
def test_a_wish_that_they_paused_half_way_stays_in_the_panel(
    app: str, answer: dict[str, Any]
) -> None:
    """The run and its "Paused" are over in a moment, and the voice said "Done."."""

    async def story(talk: _Talk) -> None:
        talk.work.answer, talk.work.hands.paused_in = answer, app
        await talk.said("write one and two")
        await talk.uses("type_text", text="two")
        told = [frame for frame in talk.page.frames if frame["type"] == "left"]
        assert told == ([{"type": "left", "what": app, "paused": True}] if app else [])

    assert _run(story) == "ok"


def test_a_step_that_is_done_leaves_no_such_line() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer, talk.work.hands.paused_in = {"did": "typed it"}, "Notes"
        await talk.said("write two")
        await talk.uses("type_text", text="two")
        assert not [frame for frame in talk.page.frames if frame["type"] == "left"]

    assert _run(story) == "ok"


@pytest.mark.parametrize(
    "said, wrong",
    [("The text is in your note, finished.", True), ("Writing it.", False), ("", False)],
)
@pytest.mark.parametrize("fails", [True, False])
def test_a_done_that_came_too_early_is_taken_back(said: str, wrong: bool, fails: bool) -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"error": "nothing took the text"} if fails else {"did": "typed it"}
        await talk.said("write two")
        if said:
            talk.model.push(OwnSpeech(said))
            await passes(0.1)
        answer = await talk.uses("type_text", text="two")
        assert ("you_were_wrong" in answer) is (wrong and fails)

    assert _run(story) == "ok"


@pytest.mark.parametrize(
    "said, better, asked",
    [
        ("Done.", "", True),
        ("已经全部完成。", "", True),
        ("Done.", "The second line is not there yet.", False),
        ("I wrote one. Two is not there yet.", "", False),
    ],
)
@pytest.mark.parametrize("broken_off", [True, False])
def test_a_done_after_it_was_told_that_a_part_is_missing_is_taken_back(
    said: str, better: str, asked: bool, broken_off: bool
) -> None:
    """Told that the last text was not typed since they paused it, the model said "all of it is
    done" in 2 of 6 runs."""

    async def story(talk: _Talk) -> None:
        talk.work.answer, talk.work.hands.stopped = {"error": "NOT DONE"}, broken_off
        await talk.said("write one and two")
        await talk.uses("type_text", text="two")
        for sentence in filter(None, (said, better)):
            talk.model.says(sentence)
            await passes(0.1)
        await passes(2)
        checks = [text for text in talk.told if text.startswith("[check]")]
        assert len(checks) == (asked and broken_off)
        assert not checks or "not all of it is done" in checks[0]
        for _ in range(3 if checks else 0):  # it is told so once, and asked for an answer once
            talk.model.says("Done.")
            await passes(4)
            [_told, asks] = [one for one in talk.told if one.startswith("[check]")]
            assert "hears nothing" in asks and talk.page.of("reply") == []

    assert _run(story) == "ok"


@pytest.mark.parametrize("silent", [False, True])
def test_it_is_told_which_steps_were_done_whole(silent: bool) -> None:
    """Paused while it typed "7", the model said "I wrote hello anna, but I could not press
    seven" of a text that it had never tried to write, in 4 of 6 runs."""

    async def story(talk: _Talk) -> None:
        await talk.said("open the calculator, press seven, then write hello anna in the note")
        await talk.uses("press", control="calculator")
        talk.work.answer, talk.work.hands.stopped = {"error": "NOT DONE"}, True
        await talk.uses("type_text", text="7")
        if not silent:
            talk.model.says("I opened the calculator and wrote hello anna.")
        await passes(4)
        checks = [text for text in talk.told if text.startswith("[check]")]
        assert 'done whole: ["press calculator"].' in checks[0]

    assert _run(story) == "ok"


def test_a_text_is_typed_once_also_when_its_answer_is_slow_to_arrive() -> None:
    """What it asks for before it has read the answer is no wish to have it twice."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "typed it"}
        await talk.said("write forty two")
        take, go = talk.model.tool_results, asyncio.Event()

        async def slow(answers: Any) -> None:
            await go.wait()
            await take(answers)

        talk.model.push(*(ToolCall(str(n), "type_text", {"text": "42"}) for n in range(2)))
        talk.model.tool_results = slow  # type: ignore[method-assign]
        await passes(1)
        talk.model.push(ToolCall("2", "type_text", {"text": "42"}))
        await passes(0.1)
        go.set()
        await passes(1)
        assert len(talk.work.calls) == 1
        assert "typed already" in dict(talk.model.answers)["2"]["note"]

    assert _run(story) == "ok"


def test_an_end_that_comes_twice_in_other_words_types_nothing_after_the_first() -> None:
    """ "forty two" was there, the app was opened once more, and "42" came behind it."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "did it"}
        talk.work.hands.app = lambda: "Notes"  # type: ignore[method-assign]
        await talk.said("open Notes and write forty two")
        opens = ToolCall("a", "open_app", {"name_": "Notes"})
        await talk.uses("open_app", name_="Notes")
        await talk.uses("type_text", text="forty two")
        talk.model.push(opens, ToolCall("b", "type_text", {"text": "42"}))
        await passes(2)
        told = dict(talk.model.answers)
        assert "a text is there already" in told["b"]["note"]
        assert [name for name, *_ in talk.work.calls] == ["open_app", "type_text", "open_app"]
        assert "done" in await talk.uses("type_text", text="42"), "they can want both"

    assert _run(story) == "ok"


def test_two_texts_for_one_app_are_both_typed() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "did it"}
        talk.work.hands.app = lambda: "Notes"  # type: ignore[method-assign]
        await talk.said("open Notes, put rope in the title and tent in the text")
        await talk.uses("open_app", name_="Notes")
        for text in ("rope", "tent"):
            assert "done" in await talk.uses("type_text", text=text, into=text)

    assert _run(story) == "ok"


@pytest.mark.parametrize("says, times", [("Done.", 1), ("Sure.", 2)])
def test_an_end_told_while_the_step_still_runs_is_its_end(says: str, times: int) -> None:
    """One degree less became two."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "pressed it"}
        talk.work.go.clear()
        await talk.said("one degree less")
        talk.model.push(ToolCall("a", "press", {"target": "Cooler"}))
        await passes(0.2)
        talk.model.says(says)
        await passes(0.2)
        talk.work.go.set()
        await passes(1)
        talk.model.push(ToolCall("b", "press", {"target": "Cooler"}))
        await passes(2)
        assert len(talk.work.calls) == times

    assert _run(story) == "ok"


def test_the_last_step_asked_for_twice_after_the_end_is_not_done_again() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "pressed it"}
        await talk.said("one more")
        await talk.uses("press", target="+")
        talk.model.says("Done.")
        await passes(0.3)
        talk.model.push(*(ToolCall(str(n), "press", {"target": "+"}) for n in range(2)))
        await passes(2)
        assert len(talk.work.calls) == 1

    assert _run(story) == "ok"


def test_a_text_is_typed_into_a_second_app_only_when_it_insists() -> None:
    """Back in the calculator it wrote the list there too."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "did it"}
        await talk.said("write rope in Notes and go back to the calculator")
        await talk.uses("type_text", text="rope")
        await talk.uses("open_app", name_="Calculator")
        assert "here too" in (await talk.uses("type_text", text="rope"))["note"]
        assert [name for name, *_ in talk.work.calls] == ["type_text", "open_app"]
        assert "done" in await talk.uses("type_text", text="rope")

    assert _run(story) == "ok"


def test_an_answer_that_waited_for_another_is_looked_at_again_before_it_is_told() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"outside_text": ["a letter"]}
        talk.work.hands.told = lambda answer, wish: {"kept back": wish}  # type: ignore[method-assign]
        await talk.said("read it")
        assert await talk.uses("look") == {"kept back": talk.work.wishes[0]}
        assert await talk.uses("list_tasks") == {"kept back": None}, "that is not of the screen"

    assert _run(story) == "ok"


@pytest.mark.parametrize(
    "state, done",
    [(tasks.PERMISSION, False), ("a state of a card to come", False), (tasks.RUNNING, True)],
)
@pytest.mark.parametrize("says", ["Yes, allow it.", "Okay.", "No.", "可以", "Ja"])
def test_a_lone_yes_presses_nothing_while_a_card_waits(says: str, state: str, done: bool) -> None:
    """It can be meant for the card, and the app in front can have an "OK" of its own."""

    async def story(talk: _Talk) -> None:
        talk.work.rows = [{"id": "task 1", "state": state}]
        talk.work.answer = {"did": "pressed it"}
        await talk.said(says)
        answer = await talk.uses("press", target="OK")
        assert ("done" in answer) is done and bool(talk.work.calls) is done
        assert done or "can be meant for that" in answer["error"]
        await talk.said(f"{says} And turn on the hall light")
        assert "done" in await talk.uses("press", target="Hall light"), "that names some work"

    assert _run(story) == "ok"


def test_a_call_of_the_words_before_is_not_asked_for_once_more() -> None:
    """The call was still under way when the turn had changed: the note had it done twice."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "typed it"}
        talk.work.go.clear()
        await talk.said("work it out")
        talk.model.push(ToolCall("x", "type_text", {"text": "125*4"}))
        await passes(0.5)
        await talk.said("and write it down")
        talk.model.says("Done.")
        await passes(2)
        talk.work.go.set()
        await passes(2)
        assert not [one for one in talk.told if "did nothing yet" in one]

    assert _run(story) == "ok"
