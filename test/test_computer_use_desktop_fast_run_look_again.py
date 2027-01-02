"""A fast run acts on what the decision model judged, and on nothing else.

Between the judgement and the step another song can play or another chat can be open under one
window title. The button or the field is the same, so only the rows around it tell. A reading that
is not fresh any more is made again right before the step, and a window that says something else by
then is judged again first.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Callable

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import (  # noqa: F401 -- the fixtures are requested by name
    ROOMS,
    Env,
    FakeMac,
    Judge,
    button,
    clock_fixture,
    held_fixture,
    judge_fixture,
    label,
    mac_fixture,
    run_in_front,
    switch,
    table,
)

from kiro_crew.computer_use import structured
from kiro_crew.computer_use.desktop_agent import decide, loop
from kiro_crew.computer_use.types import TOOL_CLICK
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import FakeNode

LIKE = "I want this song among my favorites"


@pytest.fixture
def screen(mac: FakeMac, held: Any, judge: Judge) -> "Callable[..., None]":
    """Shows a player with these texts, whose one control is pressed once."""
    judge.press("Favorite")

    def show(*texts: str) -> None:
        mac.rooms["Hall"] = (*map(label, texts), button("Favorite"))
        mac.show()

    return show


@pytest.fixture
def meanwhile(judge: Judge, clock: ManualClock) -> "Callable[[Callable[[], None]], None]":
    """Has something happen each time the model judges a window, whose reading is old by then."""

    def install(happens: "Callable[[], None]") -> None:
        def during(kind: str) -> None:
            if kind == "window":
                happens()
                clock.advance(2 * structured.FRESH_S)

        judge.during = during

    return install


def _asked_about(judge: Judge) -> "list[list[str]]":
    """The texts of the window each time the model judged it before anything was done."""
    return [
        [line for line in state["screen"].values() if line.startswith("statictext")]
        for kind, state, _questions in judge.requests
        if kind == "window" and "done_so_far" not in state
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("aged", [True, False])
async def test_a_press_judged_for_one_song_is_not_made_on_the_next(
    mac, judge, screen, clock, aged: bool
) -> None:
    """Nor on one that began a moment ago."""
    screen("Blue Morning", "2:59")

    def next_song(kind: str) -> None:
        if kind == "window":
            screen("Red Evening", "0:01")
            clock.advance(2 * structured.FRESH_S * aged)

    judge.during = next_song
    env = Env()
    outcome = await run_in_front(mac, ROOMS, LIKE, env=env)
    assert [texts[0] for texts in _asked_about(judge)] == [
        'statictext "Blue Morning"',
        'statictext "Red Evening"',
    ]
    clicks = [error for tool, error in env.steps if tool == TOOL_CLICK]
    assert clicks == [loop.ROW_CHANGED, ""]
    assert (outcome.kind, mac.got) == (loop.DONE, ["Favorite"])


@pytest.mark.asyncio
async def test_text_judged_for_one_chat_is_not_typed_into_the_next(
    mac, held, judge, meanwhile
) -> None:
    """The person's words are for the chat that was open when the model judged."""

    def chat(name: str) -> None:
        mac.rooms["Hall"] = (label(f"Chat with {name}"), FakeNode(role="AXTextArea"))
        mac.show()

    chat("Ada")
    judge.types("see you at six")
    judge.say["type", "Chat with Ben"] = decide.NONE
    meanwhile(lambda: chat("Ben"))
    outcome = await run_in_front(mac, ROOMS, 'I want "see you at six" to be in it')
    assert (mac.acts(), outcome.done, outcome.maybe) == ([], (), "")
    assert outcome.kind == loop.UNFIT
    assert len(_asked_about(judge)) == 2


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
async def test_only_words_send_the_run_back(
    mac, judge, screen, meanwhile, then: "tuple[str, ...]", looks: int
) -> None:
    screen("Blue Morning", "0:41", "73%")
    meanwhile(lambda: screen(*then))
    outcome = await run_in_front(mac, ROOMS, LIKE)
    assert len(_asked_about(judge)) == looks
    assert (outcome.kind, mac.got) == (loop.DONE, ["Favorite"])


@pytest.mark.asyncio
async def test_another_switch_that_turned_is_something_else(mac, held, judge, meanwhile) -> None:
    """A press beside it does another thing then, and its words are the same."""

    def show(on: bool) -> None:
        mac.rooms["Hall"] = (label("Blue Morning"), switch("Repeat", on), button("Favorite"))
        mac.show()

    show(False)
    judge.press("Favorite")
    meanwhile(lambda: show(True))
    await run_in_front(mac, ROOMS, LIKE)
    assert (len(_asked_about(judge)), mac.got) == (2, ["Favorite"])


@pytest.mark.asyncio
async def test_a_row_that_never_rests_is_looked_at_again_once(
    mac, judge, screen, meanwhile
) -> None:
    """The line of the song's words. The second time it is known to change by itself."""
    lines = iter(["first the light", "then the leaves", "slowly the river", "over the hill"] * 9)
    screen("Blue Morning", next(lines))
    meanwhile(lambda: screen("Blue Morning", next(lines)))
    outcome = await run_in_front(mac, ROOMS, LIKE)
    assert len(_asked_about(judge)) == 2
    assert (mac.got, outcome.done) == (["Favorite"], ("Pressed Favorite.",))


@pytest.mark.asyncio
async def test_a_place_that_ran_on_counts_again_once_a_row_came_before_it(
    mac, judge, screen, meanwhile
) -> None:
    """It is the place of another row then, such as the name of the next song."""
    shows = iter(
        [
            ("Blue Morning", "then the leaves"),
            ("Liked by Ada", "Blue Morning", "then the leaves"),
            ("Liked by Ada", "Red Evening", "then the leaves"),
        ]
    )
    screen("Blue Morning", "first the light")
    meanwhile(lambda: screen(*next(shows)))
    outcome = await run_in_front(mac, ROOMS, LIKE)
    assert (outcome.why, mac.got) == (loop.WHY_STUCK, [])


@pytest.mark.asyncio
async def test_what_changed_by_itself_on_one_page_says_nothing_of_the_next(
    mac, held, judge, meanwhile
) -> None:
    """The same place is another row there. A song that began on the new page while the model
    judged is seen, as it is on a page that nothing led to."""
    mac.rooms = {
        "Hall": (label("Now: Anna"), switch("Hall lamp")),
        "Studio": (label("Now: Berg"), switch("Repeat")),
    }
    mac.show()
    judge.on("Hall lamp")
    judge.on("Repeat", behind="Studio")
    begins = {"Hall": "Now: Carl", "Studio": "Now: Dora"}

    def another_song() -> None:
        mac.rooms[mac.room] = (label(begins[mac.room]), *mac.rooms[mac.room][1:])
        mac.show()

    meanwhile(another_song)
    env = Env()
    request = "I want the hall lamp to shine, and my song to repeat"
    outcome = await run_in_front(mac, ROOMS, request, env=env)
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp", "Studio", "Repeat"])
    # Each of the two switches was refused once, and judged again with the new song beside it.
    clicks = [error for tool, error in env.steps if tool == TOOL_CLICK]
    assert clicks == [loop.ROW_CHANGED, "", "", loop.ROW_CHANGED, ""]


@pytest.mark.asyncio
async def test_a_window_that_gets_other_rows_each_time_goes_to_the_agent(
    mac, judge, screen, meanwhile
) -> None:
    """Nothing says which row is which, so nothing is pressed, and the run does not go round."""
    rows = [1]

    def grows() -> None:
        rows[0] += 1
        screen(*["Blue Morning"] * rows[0])

    screen("Blue Morning")
    meanwhile(grows)
    outcome = await run_in_front(mac, ROOMS, LIKE)
    assert (outcome.kind, outcome.why, mac.acts()) == (loop.UNFIT, loop.WHY_STUCK, [])
    assert len(_asked_about(judge)) == loop.MAX_AGAIN + 1


@pytest.mark.asyncio
async def test_a_row_more_below_the_button_is_judged_too(mac, held, judge, meanwhile) -> None:
    """The button keeps its place, and the new row may say what the press does now."""

    def show(*below: str) -> None:
        mac.rooms["Hall"] = (button("Favorite"), *map(label, ("Blue Morning", *below)))
        mac.show()

    show()
    judge.press("Favorite")
    meanwhile(lambda: show("Seen by all your friends"))
    await run_in_front(mac, ROOMS, LIKE)
    assert [texts[1:] for texts in _asked_about(judge)] == [
        [],
        ['statictext "Seen by all your friends"'],
    ]
    assert mac.got == ["Favorite"]


@pytest.mark.asyncio
@pytest.mark.parametrize("aged", [False, True])
@pytest.mark.parametrize(
    ("make", "name", "says_all"),
    [(button, "Pause", True), (switch, "Repeat", True), (button, "Favorite", False)],
)
async def test_a_reading_is_made_again_only_once_it_is_old(
    mac,
    held,
    judge,
    clock,
    make: "Callable[[str], FakeNode]",
    name: str,
    says_all: bool,
    aged: bool,
) -> None:
    """A fresh one stands for the window: what the driver finds at the control is compared either
    way. That is most of the time a step takes. What a press of "Favorite" is for stands in the
    rest of the window alone."""
    mac.rooms["Hall"] = (label("Blue Morning"), make(name))
    mac.show()
    (judge.on if make is switch else judge.press)(name)
    judge.during = lambda kind: clock.advance(structured.FRESH_S * (1.01 if aged else 0.99))
    mac.before_act = lambda: looks.append(mac.reads())
    looks: "list[int]" = []
    outcome = await run_in_front(mac, ROOMS, LIKE)
    assert (outcome.kind, mac.got) == (loop.DONE, [name])
    assert looks == [1 if says_all and not aged else 2]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("then", "told"),
    [(True, "Found Heating on already."), (False, "Turned Heating on.")],
    ids=["it stayed on", "it was turned off"],
)
async def test_what_was_so_already_is_told_as_it_is_after_the_answer(
    mac, held, judge, meanwhile, then: bool, told: str
) -> None:
    """Somebody can turn the heating off while the model answers. It is turned on again then."""

    def show(on: bool) -> None:
        mac.rooms["Hall"] = (switch("Heating", on),)
        mac.show()

    show(True)
    judge.on("Heating")
    meanwhile(lambda: show(then))
    outcome = await run_in_front(mac, ROOMS, "I want heating")
    assert (outcome.kind, outcome.done) == (loop.DONE, (told,))
    assert mac.rooms["Hall"][0].on is True


# ── a control that only its row tells from others ──


@pytest.fixture
def lights(mac: FakeMac, held: Any) -> "Callable[..., None]":
    """Shows a list of places, each with a switch that is called like all the others."""

    def show(*places: str, called: str = "Light") -> None:
        mac.rooms["Hall"] = (table(*((label(place), switch(called)) for place in places)),)
        mac.show()

    return show


def _sort(mac: FakeMac, *, on_first: bool) -> None:
    """Have the list begin with the switches that are on, or that are off."""
    [places] = mac.rooms["Hall"]
    rows = sorted(places.children, key=lambda row: row.children[1].on is not on_first)
    mac.rooms["Hall"] = (replace(places, children=tuple(rows)),)
    mac.show()


def _lit(mac: FakeMac) -> "set[str]":
    """The places whose switch is on."""
    [places] = mac.rooms["Hall"]
    return {place.value for place, light in (row.children for row in places.children) if light.on}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("called", "told"),
    [("Light", 'Light of "Garage"'), ("", "Garage")],
    ids=["one name", "no name"],
)
async def test_the_switch_in_the_row_that_is_meant_is_turned_and_told(
    mac, judge, lights, called: str, told: str
) -> None:
    lights("Porch", "Garage", called=called)
    judge.on(told)
    outcome = await run_in_front(mac, ROOMS, "I want light in the garage")
    assert (outcome.kind, outcome.done) == (loop.DONE, (f"Turned {told} on.",))
    assert _lit(mac) == {"Garage"}


@pytest.mark.asyncio
@pytest.mark.parametrize("under_the_driver", [False, True])
@pytest.mark.parametrize(
    "places", [("Porch", "Garage"), ("Room 1", "Room 2")], ids=["words", "numbers"]
)
async def test_a_list_in_another_order_gets_no_switch_of_another_row_turned(
    mac, judge, lights, meanwhile, places: "tuple[str, str]", under_the_driver: bool
) -> None:
    """Another row can be there as the model answers, or as the driver looks for the switch."""
    lights(*places)
    judge.on(f'Light of "{places[1]}"')
    if under_the_driver:
        mac.before_act = lambda: lights(*reversed(places))
    else:
        meanwhile(lambda: lights(*reversed(places)))
    env = Env()
    outcome = await run_in_front(mac, ROOMS, f"I want light in the {places[1]}", env=env)
    clicks = [error for tool, error in env.steps if tool == TOOL_CLICK]
    assert (outcome.kind, clicks) == (loop.DONE, [loop.ROW_CHANGED, ""])
    assert _lit(mac) == {places[1]}


@pytest.mark.asyncio
async def test_a_row_that_took_the_place_of_the_one_that_is_meant_is_left_as_it_is(
    mac, judge, lights
) -> None:
    """The list has one row, whose switch has no name: only the text beside it says whose it is."""
    lights("Porch", called="")
    judge.on("Porch")
    mac.before_act = lambda: lights("Garage", called="")
    env = Env()
    outcome = await run_in_front(mac, ROOMS, "I want light on the porch", env=env)
    clicks = [error for tool, error in env.steps if tool == TOOL_CLICK]
    assert (outcome.kind, clicks) == (loop.UNFIT, [loop.ROW_CHANGED])
    assert _lit(mac) == set()


@pytest.mark.asyncio
async def test_a_list_that_moves_a_row_as_it_is_used_gets_the_next_one_in_its_own_row(
    mac, judge, lights
) -> None:
    """What is on goes to the end, so the place of the second light is that of the first by then."""
    lights("Attic", "Porch", "Garage")
    judge.on('Light of "Porch"', 'Light of "Garage"')
    mac.at_look = lambda: _sort(mac, on_first=False)
    outcome = await run_in_front(mac, ROOMS, "I want light on the porch and in the garage")
    assert outcome.kind == loop.DONE
    assert set(outcome.done) == {'Turned Light of "Porch" on.', 'Turned Light of "Garage" on.'}
    assert (_lit(mac), len(mac.got)) == ({"Porch", "Garage"}, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("moves", [False, True])
async def test_each_of_some_presses_goes_to_the_row_that_is_meant(
    mac, held, judge, moves: bool
) -> None:
    """Where another row is there by then, nobody can say how many of them are still to be made."""
    rows = [(label("Apples"), button("More")), (label("Pears"), button("More"))]
    mac.rooms["Hall"] = (table(*rows),)
    mac.show()
    judge.press('More of "Pears"', times=2)
    if moves:
        mac.acted = lambda: mac.rooms.update(Hall=(table(*reversed(rows)),))
    outcome = await run_in_front(mac, ROOMS, "I want More of the pears 2 times")
    assert (outcome.kind, len(mac.got)) == ((loop.HANDOVER, 1) if moves else (loop.DONE, 2))
    assert outcome.done == (f'Pressed More of "Pears"{"" if moves else " 2 times"}.',)


@pytest.mark.asyncio
async def test_a_line_that_never_rests_keeps_no_row_from_being_used(
    mac, judge, lights, meanwhile
) -> None:
    """It is known to change by itself the second time, here too."""
    lines = iter(["first the light", "then the leaves", "slowly the river", "over the hill"] * 9)

    def sings() -> None:
        lights("Porch", "Garage")
        mac.rooms["Hall"] = (*mac.rooms["Hall"], label(next(lines)))
        mac.show()

    sings()
    judge.on('Light of "Garage"')
    meanwhile(sings)
    outcome = await run_in_front(mac, ROOMS, "I want light in the garage")
    assert outcome.done == ('Turned Light of "Garage" on.',)
    assert len(_asked_about(judge)) == 2


@pytest.mark.asyncio
async def test_a_switch_is_found_by_its_row_where_that_moved(mac, judge, lights) -> None:
    """What is on comes first, so its row has another place in the look after the press."""
    lights("Porch", "Garage")
    judge.on('Light of "Garage"')
    mac.at_look = lambda: _sort(mac, on_first=True)
    outcome = await run_in_front(mac, ROOMS, "I want light in the garage")
    assert (outcome.kind, outcome.done) == (loop.DONE, ('Turned Light of "Garage" on.',))
    assert (_lit(mac), len(mac.got)) == ({"Garage"}, 1)
