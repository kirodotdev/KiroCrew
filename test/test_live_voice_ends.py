"""When what the person says is over, and what the voice may say of a step: the end of a sentence
that the service does not tell, the note that kept it from that, and a "Done." with nothing done."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable

import pytest
from test_live_voice import LOUD, PCM, SPEECH, _run, _Talk, passes

from kiro_crew.dashboard import duplex_voice as duplex
from kiro_crew.dashboard import live_voice as mod
from kiro_crew.platform.interfaces import Transcript
from kiro_crew.platform.interfaces_conversation import OwnSpeech, Speaking, ToolCall
from kiro_crew.testing.synthetic_credentials import ALNUM, synth

NOTE = "[note] In front of the person now"


@asynccontextmanager
async def _microphone(talk: _Talk, loud: Callable[[], bool]) -> AsyncIterator[None]:
    """The page streams, whether they speak or not."""

    async def streams() -> None:
        while True:
            talk.page.speaks(LOUD if loud() else PCM)
            await passes(0.1)

    task = asyncio.ensure_future(streams())
    try:
        yield
    finally:
        task.cancel()


def _replies(talk: _Talk) -> "list[str]":
    return [frame["text"] for frame in talk.page.of("reply")]


def _checks(talk: _Talk) -> "list[str]":
    return [text for text in talk.told if text.startswith("[check]")]


# ── the end of a sentence ──


@pytest.mark.parametrize("early", [0.0, 0.1, 0.2, 0.3, 0.6, -0.1, None])
def test_a_note_about_the_app_never_takes_the_end_of_a_sentence_away(early: float | None) -> None:
    """Measured: with a text less than about 0.35 s before the last words the service does not tell
    that they stopped, and the step it called for them waited for ever."""

    async def story(talk: _Talk) -> None:
        now = asyncio.get_running_loop().time
        noted = [-9.0]
        tell = talk.model.tell

        async def told(text: str) -> None:
            noted[0] = now()
            await tell(text)

        talk.model.tell = told  # type: ignore[method-assign]
        begins, sound_ends = now(), now() + 1.5
        words_at = sound_ends + 0.75

        async def reads() -> dict[str, Any]:
            if early is None:
                return {}
            await asyncio.sleep(max(0.0, words_at - early - now()))
            return {"in_front": {"app": "Notes"}}

        talk.work.hands.in_front = reads  # type: ignore[method-assign]
        talk.work.answer = {"did": "typed it"}
        async with _microphone(talk, lambda: begins <= now() < sound_ends):
            talk.model.push(Speaking(True))
            await passes(words_at - now())
            talk.model.push(Transcript("add one at the end", True))
            await passes(0.01)
            if now() - noted[0] > 0.35:
                talk.model.push(Speaking(False))
            await passes(0.3)
            talk.model.push(ToolCall("a", "type_text", {"text": "one", "where": "end"}))
            await passes(1.0)
            assert [name for name, *_ in talk.work.calls] == ["type_text"]
            assert "error" not in dict(talk.model.answers)["a"]

    assert _run(story) == "ok"


def test_a_sentence_whose_end_is_not_told_is_over_once_it_is_still() -> None:
    async def story(talk: _Talk) -> None:
        now = asyncio.get_running_loop().time
        ends = now() + 1
        async with _microphone(talk, lambda: now() < ends):
            talk.model.push(Speaking(True))
            await passes(1.5)
            talk.model.push(Transcript("open Notes", True))
            talk.model.push(ToolCall("a", "open_app", {"name": "Notes"}))
            await passes(0.2)
            assert talk.work.calls == [], "it can be a pause"
            await passes(1)
            assert [name for name, *_ in talk.work.calls] == ["open_app"]

    assert _run(story) == "ok"


@pytest.mark.parametrize("pause", [0.0, 0.7])
def test_words_that_go_on_after_the_first_ones_still_hold_the_step_back(pause: float) -> None:
    """The service gives the words of a part while they speak on, up to 2.8 s before the end."""

    async def story(talk: _Talk) -> None:
        now = asyncio.get_running_loop().time
        first = now() + 1
        async with _microphone(talk, lambda: now() < first or now() > first + pause):
            talk.model.push(Speaking(True))
            await passes(1)
            talk.model.push(Transcript("write to Ada", True))
            talk.model.push(ToolCall("a", "create_task", {"instruction": "Write to Ada."}))
            await passes(2.8)
            assert talk.work.calls == [], "they still speak"
            talk.model.push(Transcript("no, to Bob", True), Speaking(False))
            await passes(1)
            answer = dict(talk.model.answers)["a"]
            assert talk.work.calls == [] and answer["they_said"] == "write to Ada no, to Bob"

    assert _run(story) == "ok"


def test_a_cough_whose_end_is_not_told_holds_nothing_up() -> None:
    async def story(talk: _Talk) -> None:
        now = asyncio.get_running_loop().time
        talk.work.answer = {"did": "pressed it"}
        await talk.said("two degrees warmer")
        ends = now() + 0.3
        async with _microphone(talk, lambda: now() < ends):
            talk.model.push(Speaking(True))
            await passes(mod.NO_WORDS_SECS + 1)
            talk.model.push(ToolCall("a", "press", {"target": "Warmer"}))
            await passes(mod.NO_WORDS_SECS + 1)
            assert [name for name, *_ in talk.work.calls] == ["press"]

    assert _run(story) == "ok"


def test_a_note_that_comes_too_late_goes_along_with_the_next_sentence() -> None:
    async def story(talk: _Talk) -> None:
        go = asyncio.Event()

        async def reads() -> dict[str, Any]:
            await go.wait()
            return {"in_front": {"app": "Notes"}}

        talk.work.hands.in_front = reads  # type: ignore[method-assign]
        await talk.said("hello")
        go.set()
        await passes(1)
        assert not [text for text in talk.told if text.startswith(NOTE)]
        talk.model.push(Speaking(True))
        await passes(0.2)
        assert len([text for text in talk.told if text.startswith(NOTE)]) == 1

    assert _run(story) == "ok"


# ── what it says of a step ──


def test_a_done_that_comes_before_the_answer_of_the_step_is_heard_after_it() -> None:
    """ "Saved." came 1.7 s before the save key was sent."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "pressed cmd+s"}
        talk.work.go.clear()
        await talk.said("save it")
        talk.model.push(ToolCall("a", "press_key", {"key": "cmd+s"}))
        await passes(0.2)
        talk.model.says("Saved.")
        await passes(2)
        assert _replies(talk) == [] and talk.page.of("speech") == []
        talk.work.go.set()
        await passes(1)
        assert _replies(talk) == ["Saved."] and talk.page.of("speech")
        assert _checks(talk) == []

    assert _run(story) == "ok"


@pytest.mark.parametrize("order", ["before", "after"])
@pytest.mark.parametrize(
    "answer, says",
    [
        ({"error": "nothing took the text"}, "did not work"),
        ({"error": "that is theirs", "needs_click": "Send"}, "their own click"),
        ({"did": "typed it", "not_all_typed": "only the line one"}, "only a part"),
        ({"did": "pressed cmd+s", "not_shown_as_saved": "x"}, "nothing shows"),
        ({"did": "picked list.txt", "not_open_yet": True}, "not known whether"),
        ({"did": "pressed it", "not_seen_whether_it_worked": "it timed out"}, "not known whether"),
    ],
)
def test_a_done_that_the_step_does_not_bear_out_is_never_heard(
    order: str, answer: "dict[str, Any]", says: str
) -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = answer
        await talk.said("do it")
        if order == "before":
            talk.work.go.clear()
            talk.model.push(ToolCall("a", "press", {"target": "It"}))
            await passes(0.2)
            talk.model.says("Done.")
            await passes(0.2)
            talk.work.go.set()
        else:
            await talk.uses("press", target="It")
            talk.model.says("Done.")
        await passes(4)
        assert _replies(talk) == []
        [check] = _checks(talk)
        assert '"Done."' in check and says in check
        talk.model.says("That is not done yet.")
        await passes(1)
        assert _replies(talk) == ["That is not done yet."] and len(_checks(talk)) == 1

    assert _run(story) == "ok"


def test_a_wish_is_corrected_once() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"error": "nothing took the text"}
        await talk.said("write one")
        await talk.uses("type_text", text="one")
        for _ in range(3):
            talk.model.says("Done.")
            await passes(4)
        assert len(_checks(talk)) == 1

    assert _run(story) == "ok"


def test_what_waits_for_their_click_is_never_told_as_sent() -> None:
    """ "It is sent." stood under the line that says that Send was not pressed."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"error": "that is theirs", "outside_needs_click": 'button "Send"'}
        await talk.said("send it")
        await talk.uses("press", target="Send")
        for _ in range(3):
            talk.model.says("It is sent.")
            await passes(4)
        assert _replies(talk) == []
        assert len([one for one in _checks(talk) if "did not hear" in one]) == 1
        talk.model.says("Send is yours to press.")
        await passes(1)
        assert _replies(talk) == ["Send is yours to press."]

    assert _run(story) == "ok"


def test_a_step_that_was_skipped_after_it_does_not_make_it_sent() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"error": "that is theirs", "outside_needs_click": 'button "Send"'}
        await talk.said("send it and close the window")
        talk.model.push(ToolCall("a", "press", {"target": "Send"}))
        talk.model.push(ToolCall("b", "press_key", {"key": "cmd+w"}))
        await passes(1)
        assert "not_done" in talk.model.answers[-1][1]
        for _ in range(3):
            talk.model.says("It is sent.")
            await passes(4)
        assert _replies(talk) == []

    assert _run(story) == "ok"


@pytest.mark.parametrize(
    "asked, says, state, heard",
    [
        ("save it", "Saved.", "finished", False),
        ("write one", "Done.", "finished", True),
        ("is the report finished?", "It is done.", "finished", True),
        ("is the report finished?", "Done.", "running", False),
        ("is the report finished?", "Done.", "failed", False),
        ("write one", "Done.", "", False),
    ],
)
@pytest.mark.parametrize("tool", ["list_tasks", "get_task_status", "beside another"])
def test_a_list_of_tasks_is_no_proof_that_something_was_saved(
    asked: str, says: str, state: str, heard: bool, tool: str
) -> None:
    # And with no task in it that is finished it is no proof that one is.

    async def story(talk: _Talk) -> None:
        rows = [{"id": "task 1", "name": "Report", "state": state}] if state else []
        one = rows[0] if rows else {"error": "there is no such task"}
        if tool == "beside another":  # nobody knows which of them it is about
            rows = [*rows, {"id": "task 2", "name": "Letter", "state": "running"}]
        talk.work.rows = rows
        listed = tool != "get_task_status"
        talk.work.answer = {"tasks": rows} if listed else dict(one)
        await talk.said(asked)
        await talk.uses("list_tasks" if listed else tool)
        talk.model.says(says)
        await passes(4)
        known = heard and tool != "beside another"
        assert (_replies(talk) == [says]) is known and bool(_checks(talk)) is not known

    assert _run(story) == "ok"


def test_only_so_much_sound_of_a_claim_is_kept() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.go.clear()
        await talk.said("save it")
        talk.model.push(ToolCall("a", "press_key", {"key": "cmd+s"}))
        await passes(0.2)
        talk.model.says("Saved.")
        for _ in range(3):
            talk.model.push(OwnSpeech("", b"\0" * (duplex.MAX_PIECE_BYTES // 2), 24000))
        await passes(1)
        kept = [one for one in talk.voice._claim if isinstance(one, OwnSpeech)]
        assert 0 < sum(len(one.pcm16) for one in kept) <= duplex.MAX_PIECE_BYTES
        assert talk.page.of("speech") == [] and _replies(talk) == []
        talk.work.go.set()
        await passes(1)
        assert _replies(talk) == ["Saved."]

    assert _run(story) == "ok"


@pytest.mark.parametrize(
    "asked, says", [("type hello and save it", "Saved."), ("写上你好，然后保存", "已经保存了。")]
)
@pytest.mark.parametrize(
    "save",
    [
        None,
        ("press_key", {"key": "ctrl+s"}),
        ("press", {"target": "Save", "final": False}),
        ("choose", {"option": "Save", "menu": "File", "final": False}),
    ],
)
def test_a_text_that_was_typed_is_no_proof_that_it_was_saved(
    asked: str, says: str, save: "tuple[str, dict[str, Any]] | None"
) -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "it"}
        await talk.said(asked)
        await talk.uses("type_text", text="hello")
        if save is not None:
            await talk.uses(save[0], **save[1])
        talk.model.says(says)
        await passes(4)
        assert _replies(talk) == ([] if save is None else [says])
        assert [one for one in _checks(talk) if "did not save yet" in one] == _checks(talk)[:1]
        assert bool(_checks(talk)) is (save is None)
        talk.model.says(says)  # it hears that once: an app can save by itself
        await passes(4)
        assert _replies(talk)[-1:] == [says]

    assert _run(story) == "ok"


def test_what_it_said_goes_back_to_it_with_nothing_that_may_not_leave() -> None:
    secret = synth(60, ALNUM, 7)

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"error": "no such button"}
        await talk.said("save it")
        await talk.uses("press", target="Save")
        talk.model.says(f"Saved with Authorization: Bearer {secret}")
        await passes(6)
        check = _checks(talk)[0]
        assert "Saved with" in check and secret[:12] not in check

    assert _run(story) == "ok"


def test_a_look_is_no_proof_that_something_was_done() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"outside_text": ["milk"]}
        await talk.said("save it")
        await talk.uses("look")
        talk.model.says("Saved.")
        await passes(4)
        assert _replies(talk) == [] and "did nothing yet" in _checks(talk)[0]

    assert _run(story) == "ok"


def test_what_is_there_of_a_text_is_told_with_the_check() -> None:
    """With 72 signs in the note the check said that "nothing" was done, and so did the voice."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {
            "did": "typed into it",
            "not_all_typed": "only 8 of 12 characters went in",
            "there": "good mor",
        }
        talk.work.hands.stopped = True
        await talk.said("write good morning")
        await talk.uses("type_text", text="good morning")
        talk.model.says("Done.")
        await passes(4)
        assert 'only this is there: "good mor"' in _checks(talk)[0]

    assert _run(story) == "ok"


def test_what_it_says_better_by_itself_needs_no_check() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"error": "nothing took the text"}
        talk.work.go.clear()
        await talk.said("write one")
        talk.model.push(ToolCall("a", "type_text", {"text": "one"}))
        await passes(0.2)
        talk.model.says("Done.")
        await passes(0.2)
        talk.work.go.set()
        await passes(0.4)
        talk.model.says("I could not write that.")
        await passes(2)
        assert _replies(talk) == ["I could not write that."] and _checks(talk) == []

    assert _run(story) == "ok"


@pytest.mark.parametrize("end", ["Done.", "好了。", "It is added now.", "已经加上了。"])
def test_a_done_with_nothing_called_for_words_said_again_does_them_now(end: str) -> None:
    """The third time they asked for the same line it only said "Done."."""

    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "typed it"}
        await talk.said("add one at the end")
        await talk.uses("type_text", text="one", where="end")
        talk.model.says("Done.")
        await passes(3)
        await talk.said("add one at the end")
        talk.model.says(end)
        await passes(2)
        assert _replies(talk) == ["Done."]
        [check] = _checks(talk)
        assert '"add one at the end"' in check and "earlier request" in check
        await talk.uses("type_text", text="one", where="end")
        talk.model.says(end)
        await passes(2)
        assert len(talk.work.calls) == 2 and _replies(talk) == ["Done.", end]
        assert len(_checks(talk)) == 1

    assert _run(story) == "ok"


@pytest.mark.parametrize(
    "says", ["The bridge opened in 1932.", "这座桥是1932年建成的。", "You are welcome."]
)
def test_another_question_in_between_is_no_claim(says: str) -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer, talk.work.hands.stopped = {"error": "NOT DONE"}, True
        await talk.said("write one and two")
        await talk.uses("type_text", text="two")
        talk.model.says("The second line is not there yet.")
        await passes(3)
        await talk.said("when was that bridge built")
        talk.model.says(says)
        await passes(3)
        assert _replies(talk)[-1] == says and _checks(talk) == []

    assert _run(story) == "ok"


@pytest.mark.parametrize("called", [False, True])
def test_a_model_that_stays_silent_is_asked_twice_and_no_more(called: bool) -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "typed it"}
        await talk.said("add one at the end")
        if called:
            await talk.uses("type_text", text="one", where="end")
        await passes(12)
        asked = [text for text in talk.told if "hears nothing" in text]
        assert len(asked) == mod.MAX_TELLS
        assert all('"add one at the end"' in text for text in asked)

    assert _run(story) == "ok"


def test_a_claim_is_gone_once_they_speak_on() -> None:
    async def story(talk: _Talk) -> None:
        talk.work.answer = {"did": "typed it"}
        talk.work.go.clear()
        await talk.said("write one")
        talk.model.push(ToolCall("a", "type_text", {"text": "one"}))
        await passes(0.2)
        talk.model.push(OwnSpeech("Done.", b"", 24000), OwnSpeech("", SPEECH, 24000))
        await passes(0.2)
        talk.model.push(Speaking(True))
        await passes(0.2)
        talk.work.go.set()
        talk.model.push(Transcript("and then two", True), Speaking(False))
        await passes(1)
        assert _replies(talk) == []

    assert _run(story) == "ok"
