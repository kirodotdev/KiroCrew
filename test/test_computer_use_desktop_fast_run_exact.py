"""A fast desktop run for an exact order: the whole name of one control in front, and words that code
knows.

No model is asked about such an order, so nothing of its words or its window leaves the computer.
Where the decision model may not be asked, these orders are all that a run does. Which requests they
are is held in ``test_desktop_agent_words.py``, and the fakes are those of
``desktop_fast_run_fakes``.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from typing import Iterator

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import (  # noqa: F401 -- the fixtures are requested by name
    CALC,
    HALL_LAMP,
    HALL_LIGHT,
    ROOMS,
    SURE,
    Env,
    button,
    clock_fixture,
    front_of,
    held_fixture,
    judge_fixture,
    label,
    mac_fixture,
    run_in_front,
    run_request,
    switch,
    table,
)

from kiro_crew.computer_use import structured
from kiro_crew.computer_use.desktop_agent import loop
from kiro_crew.computer_use.types import TOOL_CLICK, TOOL_END_TURN, TOOL_GET_STATE
from kiro_crew.testing.fake_computer_use import FakeNode
from kiro_crew.testing.wait import default_timeout


class Alone(Env):
    """A gateway in which the decision model may not be asked."""

    asks = False


# ── what the model is asked ──


@pytest.mark.asyncio
async def test_no_model_is_asked_about_the_one_control_that_the_words_name(
    mac, held, judge
) -> None:
    """It would take an exact order for a question or for a wish for later now and then."""
    judge.say["asks"] = SURE
    outcome = await run_in_front(mac, ROOMS, HALL_LAMP)
    assert (outcome.kind, mac.got, outcome.language) == (loop.DONE, ["Hall lamp"], "en")
    assert (outcome.done, judge.requests) == (("Turned Hall lamp on.",), [])


@pytest.mark.asyncio
@pytest.mark.parametrize("asks", [0.05, SURE])
async def test_a_name_that_the_window_does_not_have_goes_by_the_answers(
    mac, held, judge, asks: float
) -> None:
    """Before the window is read, "the lamp in the hall" can be the name of a control."""
    judge.on("Hall lamp")
    judge.say["asks"] = asks
    env = Env()
    outcome = await run_in_front(mac, ROOMS, "turn on the lamp in the hall", env=env)
    if asks == SURE:
        assert (outcome.kind, outcome.why, mac.acts(), env.steps) == (loop.UNFIT, "asks", [], [])
        assert judge.screens() == []
    else:
        assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp"])
        assert judge.kinds() == ["words", "window"]


@pytest.fixture(name="shown")
def shown_fixture(mac) -> "Iterator[threading.Event]":
    """An app that is slow: each look at its window ends only once this is set."""
    shown = threading.Event()

    def look() -> None:
        assert shown.wait(default_timeout())

    mac.at_look = look
    yield shown
    shown.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("env", [Env, Alone])
async def test_a_slow_window_has_all_the_time_of_the_start(
    mac, held, judge, shown: threading.Event, env: "type[Env]"
) -> None:
    """No model is asked meanwhile: with its no the run would end before the window could tell
    that the order is an exact one. And no time is kept for its answer."""
    judge.say["asks"] = SURE
    gateway = env()
    gateway.start_s = gateway.wait_s
    asyncio.get_running_loop().call_later(0.05, shown.set)
    outcome = await run_in_front(mac, ROOMS, HALL_LAMP, env=gateway)
    assert (outcome.kind, mac.got, judge.requests) == (loop.DONE, ["Hall lamp"], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("env", [Env, Alone])
async def test_a_window_that_has_not_come_by_then_leaves_an_exact_order_to_the_agent(
    mac, held, judge, shown: threading.Event, env: "type[Env]"
) -> None:
    """Still with no question to a model, and with no more time than any start has."""
    gateway = env()
    gateway.start_s = 0.05
    run = run_in_front(mac, ROOMS, HALL_LAMP, env=gateway)
    outcome = await asyncio.wait_for(run, default_timeout())
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_NO_ANSWER)
    assert (outcome.done, mac.acts(), gateway.steps, judge.requests) == ((), [], [], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("in_front", [True, False])
async def test_the_words_alone_settle_it_in_the_app_in_front_only(
    mac, held, judge, in_front: bool
) -> None:
    """ "go to Rooms" names the app and one of its tabs. Where the person does not see that
    window, the model judges the words."""
    mac.rooms["Rooms"] = (label("All of them"),)
    mac.show()
    judge.say["asks"] = SURE
    request = "go to Rooms"
    outcome = await (run_in_front(mac, ROOMS, request) if in_front else run_request(request))
    assert (outcome.kind, mac.got) == ((loop.DONE, ["Rooms"]) if in_front else (loop.UNFIT, []))
    assert judge.kinds() == ([] if in_front else ["words"])


@pytest.mark.asyncio
async def test_in_an_app_behind_the_window_is_asked_about_for_an_exact_name_too(
    mac, held, judge
) -> None:
    """ "open Rooms" means that app, and a tab in it has the same name."""
    mac.rooms["Rooms"] = (label("All of them"),)
    mac.front = CALC
    mac.show()
    await run_request("open Rooms", front=front_of(CALC))
    assert judge.kinds()[:2] == ["words", "window"]


@pytest.mark.asyncio
@pytest.mark.parametrize("presses", [(), ("AXPress",)], ids=["it is selected", "it is pressed"])
async def test_a_row_is_not_taken_where_a_button_of_its_own_can_be_meant(
    mac, held, judge, presses: "tuple[str, ...]"
) -> None:
    """ "Open Ink" can be the button "Open" in the row Ink, which does something else than the row
    itself. So the model is asked."""
    rows = table(*((label(name), button("Open"), button("Remove")) for name in ("Ink", "Paint")))
    rows = replace(rows, children=tuple(replace(row, actions=presses) for row in rows.children))
    mac.rooms["Hall"] = (rows,)
    mac.show()
    judge.press('Open of "Ink"')
    outcome = await run_in_front(mac, ROOMS, "open Ink")
    assert (outcome.kind, outcome.done) == (loop.DONE, ('Pressed Open of "Ink".',))
    assert mac.got == ["Open"]


@pytest.mark.asyncio
@pytest.mark.parametrize("asks", [0.05, SURE])
async def test_where_the_words_alone_may_not_do_it_the_answers_count(
    mac, held, judge, asks: float
) -> None:
    """A rule of the operator is about the calls: then it goes as any other request does."""
    judge.say["asks"] = asks
    env = Env()
    env.orders = False
    outcome = await run_in_front(mac, ROOMS, HALL_LAMP, env=env)
    assert outcome.kind == (loop.UNFIT if asks == SURE else loop.DONE)
    assert judge.kinds() == ["words", "window"][: 1 if asks == SURE else 2]


# ── in a window that changed ──


def _card(name: str, *inside: FakeNode) -> FakeNode:
    return FakeNode("AXGroup", children=(label(name), *inside))


_LAMP = switch("Lamp", False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("now", "title", "goes_on"),
    [
        ((_card("Hall", _LAMP), label("Good evening")), "Rooms", True),
        ((_card("Hall", _LAMP), _card("Porch", _LAMP)), "Rooms", False),
        ((_card("Hall", _LAMP), button("Lamp", enabled=False)), "Rooms", False),
        ((_card("Smoke alarm", _LAMP),), "Rooms", False),
        ((_card("Porch", _LAMP),), "Rooms", False),
        ((_card("Hall", _LAMP),), "Garden house", False),
    ],
    ids=["a line more", "two of them", "a grey one", "an alarm", "another room", "another house"],
)
async def test_the_words_have_to_say_the_same_in_a_window_that_changed(
    mac, held, judge, clock, now: "tuple[FakeNode, ...]", title: str, goes_on: bool
) -> None:
    """It changes right before the press, which is refused once. Nobody is asked whether the lamp
    that is there now is the one that they mean."""
    mac.rooms["Hall"], env = (_card("Hall", _LAMP),), Env()
    mac.show()

    def changes(tool: str) -> None:
        if tool == TOOL_CLICK:
            env.at_call = lambda _tool: None
            mac.rooms["Hall"] = now
            mac.turn_to(title)
            clock.advance(2 * structured.FRESH_S)

    env.at_call = changes
    outcome = await run_in_front(mac, ROOMS, "turn on the lamp", env=env)
    assert (mac.got, judge.kinds()) == (["Lamp"] * goes_on, [])
    ended = (loop.DONE, "") if goes_on else (loop.UNFIT, loop.WHY_STUCK)
    assert (outcome.kind, outcome.why) == ended


@pytest.mark.asyncio
async def test_a_tab_is_waited_for_while_a_button_has_its_name(mac, held, judge, clock) -> None:
    """A page that loads again can show another control of that name for a moment."""
    env, hall = Env(), mac.rooms["Hall"]
    mac.rooms["Details"] = (label("All of them"),)
    mac.show()

    def changes(tool: str) -> None:
        if tool == TOOL_CLICK:
            env.at_call = lambda _tool: None
            there = mac.rooms.pop("Details")
            mac.rooms["Hall"] = (button("Details"),)
            mac.show()
            clock.advance(2 * structured.FRESH_S)
            mac.after_looks(2, lambda: (mac.rooms.update(Hall=hall, Details=there), mac.show()))

    env.at_call = changes
    outcome = await run_in_front(mac, ROOMS, "press details", env=env)
    assert (outcome.kind, mac.room, judge.kinds()) == (loop.DONE, "Details", [])


@pytest.mark.asyncio
@pytest.mark.parametrize("order", ["Open the Notes tab", "please switch to the Notes page"])
async def test_a_tab_with_the_name_of_an_app_is_opened(mac, held, judge, order: str) -> None:
    """The app Notes is there as well, and is left alone."""
    mac.rooms["Notes"] = (label("All of them"),)
    mac.show()
    outcome = await run_in_front(mac, ROOMS, order)
    assert (outcome.kind, mac.room, judge.kinds()) == (loop.DONE, "Notes", [])
    assert outcome.app == ROOMS.name


@pytest.mark.asyncio
async def test_a_lamp_that_somebody_else_turned_on_is_not_turned_off_again(
    mac, held, judge, clock
) -> None:
    """ "Press" was to turn it on, since it was off when they said so."""
    env = Env()

    def changes(tool: str) -> None:
        if tool == TOOL_CLICK:
            mac.rooms["Hall"] = (switch("Hall lamp", True), *mac.rooms["Hall"][1:])
            mac.show()
            clock.advance(2 * structured.FRESH_S)

    env.at_call = changes
    outcome = await run_in_front(mac, ROOMS, "press the hall lamp", env=env)
    assert (outcome.kind, mac.got, judge.kinds()) == (loop.DONE, [], [])


# ── when it is done ──


@pytest.mark.asyncio
async def test_a_press_is_all_of_such_a_request(mac, held, judge) -> None:
    """What it brings up is no part of it, so nobody looks at it and nobody is asked about it."""
    mac.room = "Kitchen"
    mac.show()
    mac.acted = lambda: mac.rooms.update(Kitchen=(*mac.rooms["Kitchen"], label("All is new")))
    outcome = await run_in_front(mac, ROOMS, "press refresh")
    assert (outcome.kind, outcome.done) == (loop.DONE, ("Pressed Refresh.",))
    assert (outcome.result, mac.reads(), judge.requests) == ("", 1, [])


@pytest.mark.asyncio
async def test_what_comes_up_with_a_switch_is_for_the_person_to_read(mac, held, judge) -> None:
    """The model would have to be sent the window to say what the new line is."""
    mac.acted = lambda: mac.rooms.update(Hall=(*mac.rooms["Hall"], label("All is new")))
    outcome = await run_in_front(mac, ROOMS, HALL_LAMP)
    assert (outcome.kind, outcome.done) == (loop.DONE, ("Turned Hall lamp on.",))
    assert (outcome.result, judge.requests) == ("", [])


@pytest.mark.asyncio
@pytest.mark.parametrize("shows", ["its page", "nothing", "a question"])
async def test_a_tab_is_open_once_it_says_so_and_something_else_shows(
    mac, held, judge, shows: str
) -> None:
    """Nobody is asked what a question says that comes up in place of the page."""
    if shows != "its page":
        asked = (label("Keep what you wrote?"), button("Keep"), button("Discard"))
        hall = asked if shows == "a question" else mac.rooms["Hall"]
        mac.acted = lambda: setattr(mac, "_use", lambda _rec: mac.rooms.update(Hall=hall))
    outcome = await run_in_front(mac, ROOMS, "open the kitchen")
    opens = shows == "its page"
    assert (outcome.kind, judge.requests) == (loop.DONE if opens else loop.HANDOVER, [])
    assert outcome.why == ("" if opens else loop.WHY_STUCK)
    assert (outcome.done, mac.got) == (("Opened Kitchen.",), ["Kitchen"])


# ── where the model may not be asked ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_", "got"), [(HALL_LAMP, ["Hall lamp"]), ("open the kitchen", ["Kitchen"])]
)
async def test_an_exact_order_needs_no_model(
    mac, held, judge, request_: str, got: "list[str]"
) -> None:
    env = Alone()
    outcome = await run_in_front(mac, ROOMS, request_, env=env)
    assert (outcome.kind, mac.got, judge.requests) == (loop.DONE, got, [])
    # The person sees the same steps as with one.
    assert [tool for tool, _error in env.steps] == [TOOL_GET_STATE, TOOL_CLICK]


@pytest.mark.asyncio
@pytest.mark.parametrize("request_", [HALL_LIGHT, "turn on the firewall", "go to Rooms"])
async def test_any_other_request_is_the_agents_with_no_look(
    mac, held, judge, request_: str
) -> None:
    """Words that are no order of this kind, one for a switch whose name does not say what it
    does, and one for an app that is not in front."""
    mac.rooms |= {"Hall": (switch("Firewall"), switch("Hall lamp")), "Rooms": ()}
    mac.show()
    env = Alone()
    asked = run_request(request_, env=env)
    if "Rooms" not in request_:
        asked.close()
        asked = run_in_front(mac, ROOMS, request_, env=env)
    outcome = await asked
    assert (outcome.kind, outcome.why, judge.requests) == (loop.UNFIT, loop.WHY_UNCLEAR, [])
    assert (outcome.done, mac.acts(), env.steps, env.sent) == ((), [], [], [])


@pytest.mark.asyncio
@pytest.mark.parametrize("name", ["Porch lights", "Send", "Light", "Warmer"])
async def test_what_the_words_do_not_settle_is_the_agents_as_if_there_had_been_no_run(
    mac, held, judge, name: str
) -> None:
    """A name that is not there, a button on the closed list, a light that is a part of something
    else, and a button whose name does not say all that it does."""
    alarm = table((label("Smoke alarm"), switch("Light")))
    mac.rooms["Hall"] = (button("Send"), button("Warmer"), alarm)
    mac.show()
    env = Alone()
    verb = "press" if name in ("Send", "Warmer") else "turn on"
    outcome = await run_in_front(mac, ROOMS, f"{verb} {name}", env=env)
    assert (outcome.kind, outcome.why) == (loop.UNFIT, loop.WHY_UNCLEAR)
    assert (outcome.done, mac.acts(), env.steps, judge.requests) == ((), [], [], [])
    assert env.sent == [TOOL_GET_STATE, TOOL_END_TURN]


# ── an app that hides its window ──


@pytest.fixture(name="turned_on")
def turned_on_fixture(mac, monkeypatch) -> "list[str]":
    """Rooms shows its window only once that is turned on in it, as a browser does with its page.
    It stays on. Whether it was."""
    turned: "list[str]" = []

    def look() -> None:
        if not turned:
            structured.as_it_is()
            turned.append("on")

    mac.at_look = look
    return turned


@pytest.mark.asyncio
@pytest.mark.parametrize("request_", [HALL_LAMP, HALL_LIGHT])
@pytest.mark.parametrize("asks", [0.05, SURE], ids=["an order", "a question"])
async def test_nothing_is_turned_on_in_an_app_for_a_question(
    mac, held, judge, turned_on, request_: str, asks: float
) -> None:
    """The window is read ahead of the answer about the words, and what would be turned on in the
    app stays on. What it shows then is not sent where the words are enough."""
    judge.say["asks"] = asks
    judge.on("Hall lamp")
    outcome = await run_in_front(mac, ROOMS, request_)
    does = asks != SURE
    assert outcome.kind == (loop.DONE if does else loop.UNFIT)
    assert turned_on == ["on"] * does
    assert judge.kinds() == ["words", "window"][: 1 + (does and request_ == HALL_LIGHT)]


@pytest.mark.asyncio
@pytest.mark.parametrize("shown", [True, False])
async def test_without_a_model_an_order_for_a_hidden_window_is_the_agents(
    mac, held, judge, turned_on, shown: bool
) -> None:
    """To show it takes seconds, and the request can turn out to be for something else."""
    turned_on += ["before"] * shown
    outcome = await run_in_front(mac, ROOMS, HALL_LAMP, env=Alone())
    assert (outcome.kind, mac.got) == ((loop.DONE, ["Hall lamp"]) if shown else (loop.UNFIT, []))
    assert (turned_on, judge.requests) == (["before"] * shown, [])
