"""A fast run acts on what the decision model judged, and on nothing else.

Between the judgement and the move another song can play or another chat can be open under one
window title. The button or the field is the same, so only the rows around it tell. The window is
read right before each move, and one that says something else by then is judged again first.
"""

from __future__ import annotations

from typing import Any, Callable

import pytest
import test_computer_use_desktop_fast_run as fast_run
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import NOTES, FakeMac, Judge, button
from test_computer_use_desktop_fast_run import NOTE, OPEN, Env, _named, _pressed, _run

from kiro_crew.computer_use.desktop_agent import loop
from kiro_crew.testing.fake_computer_use import FakeNode

mac, held, judge = fast_run.mac, fast_run.held, fast_run.judge

LIKE = "in Notes press favorite"


def _texts(*values: str) -> "tuple[FakeNode, ...]":
    return tuple(FakeNode(role="AXStaticText", value=value) for value in values)


def _show(mac: FakeMac, *children: FakeNode) -> None:
    mac.trees[NOTES.key] = FakeNode(role="AXWindow", title="Player", children=children)


@pytest.fixture
def screen(mac: FakeMac, held: Any, judge: Judge) -> "Callable[..., None]":
    """Shows a player with these texts, whose one control is pressed once."""
    mac.show = lambda: None  # type: ignore[method-assign]
    judge.say[("step", "op")] = lambda state: "none" if _pressed(state) else "press"
    judge.say[("step", "press_target")] = _named('button "Favorite"')
    judge.say[("step", "done")] = lambda state: 0.98 if _pressed(state) else 0.03
    return lambda *texts: _show(mac, *_texts(*texts), button("Favorite"))


def _asked_about(judge: Judge) -> "list[str]":
    """What the first text said each time the model judged a move."""
    return [state["screen"]["e1"] for kind, state, _ in judge.requests if kind == "risk"]


@pytest.mark.asyncio
async def test_a_press_judged_for_one_song_is_not_made_on_the_next(mac, judge, screen) -> None:
    screen("Blue Morning", "2:59")
    judge.during = lambda kind: screen("Red Evening", "0:01") if kind == "risk" else None
    env = Env(OPEN)
    outcome = await _run(LIKE, env=env)
    assert _asked_about(judge) == ['statictext "Blue Morning"', 'statictext "Red Evening"']
    clicks = [error for tool, error in env.steps if tool == "computer_click"]
    assert clicks == [loop.ROW_CHANGED, ""]
    assert (outcome.kind, len(mac.acts())) == (loop.DONE, 1)


@pytest.mark.asyncio
async def test_text_judged_for_one_chat_is_not_typed_into_the_next(mac, held, judge) -> None:
    """The person's words are for the chat that was open when the model judged."""
    mac.show = lambda: None  # type: ignore[method-assign]
    field = FakeNode(role="AXTextArea", traits=("editable",))
    _show(mac, *_texts("Chat with Ada"), field)
    judge.say[("step", "op")] = "type"
    judge.say[("step", "type_target")] = "e2"

    def other_chat(kind: str) -> None:
        if kind == "risk":
            _show(mac, *_texts("Chat with Ben"), field)
            judge.say[("step", "op")] = "none"

    judge.during = other_chat
    outcome = await _run(NOTE)
    assert mac.acts() == [] and outcome.done == ()
    assert outcome.kind == loop.HANDOVER


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("then", "looks"),
    [
        (("Blue Morning", "0:42", "73.2%"), 1),
        (("Blue Morning", "3:01", "0%"), 1),
        (("Blau", "0:41", "73%"), 2),
        (("蓝色的早晨", "0:41", "73%"), 2),
        (("Blue Morning", "Paused", "73%"), 2),
    ],
    ids=["a time and a level", "a jump", "another name", "one in Chinese", "words for a time"],
)
async def test_only_words_send_the_run_back(mac, judge, screen, then: Any, looks: int) -> None:
    screen("Blue Morning", "0:41", "73%")
    judge.during = lambda kind: screen(*then) if kind == "risk" else None
    outcome = await _run(LIKE)
    assert len(_asked_about(judge)) == looks
    assert (outcome.kind, len(mac.acts())) == (loop.DONE, 1)


@pytest.mark.asyncio
async def test_another_switch_that_turned_is_something_else(mac, judge, screen) -> None:
    """A press beside it does another thing then, and its words are the same."""

    def show(on: bool) -> None:
        box = FakeNode(role="AXCheckBox", title="For everyone", actions=("AXPress",), on=on)
        _show(mac, *_texts("Blue Morning"), box, button("Favorite"))

    show(False)
    judge.during = lambda kind: show(True) if kind == "risk" else None
    await _run(LIKE)
    assert (len(_asked_about(judge)), len(mac.acts())) == (2, 1)


@pytest.mark.asyncio
async def test_a_row_that_never_rests_is_looked_at_again_once(mac, judge, screen) -> None:
    """The line of the song's words. The second time it is known to change by itself."""
    lines = iter(["first the light", "then the leaves", "slowly the river", "over the hill"] * 9)
    screen("Blue Morning", next(lines))
    judge.during = lambda _kind: screen("Blue Morning", next(lines))
    outcome = await _run(LIKE)
    assert len(_asked_about(judge)) == 2
    assert len(mac.acts()) == 1 and outcome.done == ('Pressed button "Favorite"',)


@pytest.mark.asyncio
async def test_a_window_that_gets_other_rows_each_time_goes_to_the_agent(
    mac, judge, screen
) -> None:
    """Nothing says which row is which, so nothing is pressed, and the run does not go round."""
    rows = [1]

    def grows(kind: str) -> None:
        if kind == "risk":
            rows[0] += 1
            screen(*["Blue Morning"] * rows[0])

    screen("Blue Morning")
    judge.during = grows
    outcome = await _run(LIKE)
    assert (outcome.kind, outcome.why, mac.acts()) == (loop.HANDOVER, "stuck", [])
    assert len(_asked_about(judge)) == loop.MAX_IDLE + 1


@pytest.mark.asyncio
async def test_a_row_more_below_the_button_is_judged_too(mac, judge, screen) -> None:
    """The button keeps its place, and the new row may say what the press does now."""

    def show(*below: str) -> None:
        _show(mac, button("Favorite"), *_texts("Blue Morning", *below))

    show()
    judge.during = lambda kind: show("Shared with everyone") if kind == "risk" else None
    await _run(LIKE)
    looks = [state["screen"].get("e3") for kind, state, _ in judge.requests if kind == "risk"]
    assert looks == [None, 'statictext "Shared with everyone"']
    assert len(mac.acts()) == 1
