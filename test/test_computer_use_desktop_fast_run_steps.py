"""How the steps of a fast desktop run follow each other: one plan for all of them, made in one go.

Nobody looks at the window after a switch or a text that another one follows at once. After the
last step it is read in full, and each switch has to be as it was asked for and each field has to
show its text. A step that can lead to another window is made by itself, and the rest is asked
about in the window as it is then; where it opened something, only what is new there counts. A
window that changed under the steps is read again and the rest goes on, a few times at most. The
fakes are those of ``desktop_fast_run_fakes``.
"""

from __future__ import annotations

import unicodedata
from dataclasses import replace
from typing import Any

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from desktop_fast_run_fakes import (  # noqa: F401 -- the fixtures are requested by name
    HALL_LAMP,
    MAIL,
    ROOMS,
    TWO_LIGHTS,
    Env,
    button,
    choice,
    clock_fixture,
    front_of,
    held_fixture,
    judge_fixture,
    label,
    mac_fixture,
    rooms,
    run_in_front,
    run_request,
    switch,
    table,
    text_field,
)

from kiro_crew.computer_use import structured
from kiro_crew.computer_use.desktop_agent import decide, loop, plan
from kiro_crew.computer_use.types import (
    TOOL_CLICK,
    TOOL_END_TURN,
    TOOL_GET_STATE,
    TRAIT_SELECTED,
)
from kiro_crew.testing.fake_computer_use import FakeNode


def _order(mac: Any) -> str:
    """The looks at the window and the acts in it, in their order."""
    names = {"snapshot": "look", "click": "press", "type_text": "type"}
    return " ".join(names[name] for name, _call in mac.calls if name in names)


# ── in one go ──


@pytest.mark.asyncio
async def test_all_steps_are_planned_once_and_made_in_one_go(mac, held, judge) -> None:
    mac.rooms["Hall"] = (*mac.rooms["Hall"], switch("Fan"))
    mac.show()
    judge.on("Hall lamp", "Porch lamp", "Fan")
    env = Env()
    outcome = await run_in_front(mac, ROOMS, f"{TWO_LIGHTS}, and the fan", env=env)
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp", "Porch lamp", "Fan"])
    assert outcome.done == ("Turned Hall lamp on.", "Turned Porch lamp on.", "Turned Fan on.")
    # One look before the first and one after the last.
    assert _order(mac) == "look press press press look"
    assert judge.kinds() == ["words", "window"]
    # Each step is one that the person sees.
    assert env.steps == [[TOOL_GET_STATE, ""], *[[TOOL_CLICK, ""]] * 3]


@pytest.mark.asyncio
@pytest.mark.parametrize("front", [None, MAIL], ids=["it does not say", "another app"])
async def test_each_step_is_looked_at_where_the_app_is_not_known_to_be_in_front(
    mac, held, judge, front: Any
) -> None:
    """A step can bring the app to the front then, and only a look after it tells."""
    mac.front = front
    outcome = await run_request(TWO_LIGHTS, front=front_of(ROOMS))
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp", "Porch lamp"])
    assert _order(mac) == "look press look press look"


@pytest.mark.asyncio
async def test_texts_go_into_their_fields_in_one_go(mac, held, judge) -> None:
    mac.rooms["Hall"] = (text_field("First name"), text_field("Last name"), switch("Member"))
    mac.show()
    judge.types("Anna", into="First name")
    judge.types("Berg", into="Last name")
    judge.on("Member")
    request = 'I want "Anna" as First name, "Berg" as Last name, and she is a Member'
    outcome = await run_in_front(mac, ROOMS, request)
    assert outcome.kind == loop.DONE
    assert outcome.done == (
        'Typed "Anna" into First name.',
        'Typed "Berg" into Last name.',
        "Turned Member on.",
    )
    assert [(node.title, node.value, node.on) for node in mac.rooms["Hall"]] == [
        ("First name", "Anna", None),
        ("Last name", "Berg", None),
        ("Member", "", True),
    ]
    assert _order(mac) == "look type type press look"


@pytest.mark.asyncio
@pytest.mark.parametrize("front", [ROOMS, None], ids=["in front", "behind"])
async def test_a_text_is_not_added_to_what_the_app_put_into_the_field_meanwhile(
    mac, held, judge, front: Any
) -> None:
    """A form can know the city by the postcode. The agent replaces that, or leaves it."""
    mac.rooms["Hall"] = (text_field("Postcode"), text_field("City"))
    mac.show()
    mac.front = front

    def fill() -> None:
        first, city = mac.rooms["Hall"]
        mac.rooms["Hall"] = (first, replace(city, value="Lisbon"))

    mac.acted = fill
    judge.types("1100", into="Postcode")
    judge.types("Porto", into="City")
    outcome = await run_request('Postcode "1100" and City "Porto"', front=front_of(ROOMS))
    held_now = [node.value for node in mac.rooms["Hall"]]
    if front is None:
        assert (outcome.kind, held_now) == (loop.HANDOVER, ["1100", "Lisbon"])
    else:
        # Nobody looks between two texts in front: the driver reads the field before it types.
        assert outcome.kind == loop.HANDOVER and held_now[1] == "Lisbon"


@pytest.mark.asyncio
async def test_a_control_goes_by_its_name_however_its_accents_are_written(mac, held, judge) -> None:
    """The name of a file has them as signs of their own, and words that are typed do not."""
    mac.rooms[unicodedata.normalize("NFD", "Café")] = (label("Six tables"),)
    mac.show()
    outcome = await run_in_front(mac, ROOMS, "open the Café")
    assert (outcome.kind, outcome.done) == (loop.DONE, ("Opened Café.",))
    assert judge.kinds() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("comes", [(), (button("Send"),)], ids=["Return sends", "a button comes"])
async def test_a_message_that_is_only_typed_is_not_told_as_sent(mac, held, judge, comes) -> None:
    """In many chats there is no button for it, or only once there is something to send."""
    mac.rooms["Hall"] = (label("See you at eight"), text_field("Message"))
    mac.show()
    mac.acted = lambda: mac.rooms.update(Hall=(*mac.rooms["Hall"][:2], *comes))
    judge.types("on my way", into="Message")
    if comes:
        judge.press("Send")
    judge.say.update(writes=0.93, here=0.9)
    judge.say["done"] = lambda state: 0.62 if "done_so_far" in state else 0.03
    outcome = await run_in_front(mac, ROOMS, 'reply "on my way"')
    assert (outcome.kind, mac.got) == (loop.HANDOVER, ["on my way"])
    assert outcome.done == ('Typed "on my way" into Message.',)
    assert outcome.left == ('button "Send"' if comes else "")


@pytest.mark.asyncio
@pytest.mark.parametrize(("request_", "steps"), [(TWO_LIGHTS, 2), (HALL_LAMP, 1)])
@pytest.mark.parametrize("late", [1, loop.MAX_LOOKS, loop.MAX_LOOKS + 1])
async def test_the_look_after_the_last_step_is_about_every_switch_of_the_run(
    mac, held, judge, request_: str, steps: int, late: int
) -> None:
    """Each of them shows its change late. The code has a number of looks for that."""
    mac.late = late
    outcome = await run_in_front(mac, ROOMS, request_)
    assert mac.got == ["Hall lamp", "Porch lamp"][:steps]
    looks = min(late, loop.MAX_LOOKS)
    assert _order(mac) == " ".join(["look", *["press"] * steps, "look", *["look"] * looks])
    assert (outcome.kind, outcome.why) == (
        (loop.DONE, "") if late <= loop.MAX_LOOKS else (loop.HANDOVER, loop.WHY_STUCK)
    )


@pytest.mark.asyncio
async def test_a_step_that_took_the_one_before_it_back_is_not_told_as_done(
    mac, held, judge
) -> None:
    """Only one of the two can be on. Nobody looked after the first of them."""
    mac.rooms["Hall"] = (switch("Hall lamp"), switch("Porch lamp"))
    mac.show()

    def only_one() -> None:
        mac.rooms["Hall"] = (switch("Hall lamp"), switch("Porch lamp"))

    mac.acted = only_one
    outcome = await run_in_front(mac, ROOMS, TWO_LIGHTS)
    assert [node.on for node in mac.rooms["Hall"]] == [False, True]
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)


@pytest.mark.asyncio
async def test_a_second_switch_of_one_name_in_the_last_look_is_no_proof(mac, held, judge) -> None:
    def more() -> None:
        if mac.got:
            mac.rooms["Hall"] = (*mac.rooms["Hall"], switch("Hall lamp", True))

    mac.acted = more
    outcome = await run_in_front(mac, ROOMS, TWO_LIGHTS)
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)
    assert mac.got == ["Hall lamp", "Porch lamp"]


@pytest.mark.asyncio
async def test_a_text_that_its_field_does_not_show_in_the_end_is_not_told_as_done(
    mac, held, judge
) -> None:
    mac.rooms["Hall"] = (text_field("First name"), text_field("Last name"))
    mac.show()
    judge.types("Anna", into="First name")
    judge.types("Berg", into="Last name")
    mac.acted = lambda: mac.rooms.update(Hall=(text_field("First name"), text_field("Last name")))
    request = 'I want "Anna" as First name, "Berg" as Last name'
    outcome = await run_in_front(mac, ROOMS, request)
    assert mac.got == ["Anna", "Berg"]
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["2 eggs", "two eggs"])
async def test_a_number_in_what_was_typed_is_no_number_of_presses(
    mac, held, judge, text: str
) -> None:
    mac.rooms["Hall"] = (text_field("Item"), button("Add"))
    mac.show()
    judge.types(text, into="Item")
    judge.press("Add")
    outcome = await run_in_front(mac, ROOMS, f'type "{text}" into Item and press Add')
    assert (outcome.kind, mac.got) == (loop.DONE, [text, "Add"])


# ── what is so already ──


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_", ["turn on heating", "I want heating"], ids=["by the words", "by the model"]
)
async def test_a_switch_that_is_so_already_is_not_pressed_and_said_so(
    mac, held, judge, request_: str
) -> None:
    judge.on("Heating")
    env = Env()
    outcome = await run_in_front(mac, ROOMS, request_, env=env)
    assert (outcome.kind, _order(mac)) == (loop.DONE, "look")
    assert outcome.done == ("Found Heating on already.",)
    assert env.steps == [[TOOL_GET_STATE, ""]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "node",
    [
        switch("Allow notifications", True),
        switch("Send reports", True),
        replace(switch("Heating", True), actions=()),
    ],
    ids=["a grant", "it sends", "no press"],
)
async def test_what_only_the_agent_may_turn_is_told_where_it_is_so_already(
    mac, held, judge, node: FakeNode
) -> None:
    """Nothing is done to it, so what its name says and how it is pressed do not matter."""
    mac.rooms["Hall"] = (node,)
    mac.show()
    judge.on(node.title)
    outcome = await run_in_front(mac, ROOMS, f"I want {node.title.lower()}")
    found = (f"Found {node.title} on already.",)
    assert (outcome.kind, outcome.done, mac.acts()) == (loop.DONE, found, [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("risk", "kind"), [(0.02, loop.DONE), (0.9, loop.HANDOVER)], ids=["harmless", "it may do harm"]
)
async def test_what_was_so_and_is_not_any_more_is_asked_about_before_it_is_turned(
    mac, held, judge, clock, risk: float, kind: str
) -> None:
    """It was on when the model was asked, so that answer was about turning it off."""

    def show(door: bool) -> None:
        mac.rooms["Hall"] = (switch("Heating", True), switch("Side door", door))
        mac.show()

    def during(about: str) -> None:
        if about == "window" and not mac.got:
            show(False)
            clock.advance(2 * structured.FRESH_S)

    show(True)
    judge.on("Heating", "Side door")
    judge.during = during
    judge.say["risk", "Side door"] = lambda state: (
        risk if 'checkbox "Side door" (off)' in state["screen"].values() else 0.02
    )
    outcome = await run_in_front(mac, ROOMS, "I want heating, and the side door")
    assert (outcome.kind, mac.got) == (kind, ["Side door"] * (kind == loop.DONE))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_", "got"),
    [
        ("turn on heating and the hall lamp", ["Hall lamp"]),
        ("turn on the hall lamp and heating", ["Hall lamp"]),
        ("turn on the hall lamp, heating and the porch lamp", ["Hall lamp", "Porch lamp"]),
    ],
)
async def test_what_is_so_already_among_the_steps_is_left_as_it_is(
    mac, held, judge, request_: str, got: "list[str]"
) -> None:
    judge.on("Heating", *got)
    outcome = await run_in_front(mac, ROOMS, request_)
    assert (outcome.kind, mac.got) == (loop.DONE, got)
    assert [node.on for node in mac.rooms["Hall"]][::2] == [True, True]


@pytest.mark.asyncio
async def test_the_last_step_that_is_made_is_looked_at_though_others_are_so_already(
    mac, held, judge, monkeypatch
) -> None:
    """Nobody has to wait for a change that the window shows at once."""
    judge.on("Hall lamp", "Heating")
    monkeypatch.setattr(loop, "MAX_LOOKS", 0)
    outcome = await run_in_front(mac, ROOMS, "turn on the hall lamp and heating")
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp"])


@pytest.mark.asyncio
async def test_a_page_that_is_open_already_is_not_opened(mac, held, judge) -> None:
    mac.room = "Kitchen"
    mac.show()
    outcome = await run_in_front(mac, ROOMS, "open the kitchen page")
    assert (outcome.kind, mac.acts()) == (loop.DONE, [])
    assert outcome.done == ("Found Kitchen open already.",)


# ── a step that opens something ──


@pytest.mark.asyncio
async def test_what_is_not_here_is_opened_first_and_then_only_what_is_new_counts(
    mac, held, judge
) -> None:
    judge.on("Hall lamp")
    judge.on("Kitchen lamp", behind="Kitchen")
    request = "I want light from the hall lamp, and from the kitchen lamp"
    env = Env()
    outcome = await run_in_front(mac, ROOMS, request, env=env)
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp", "Kitchen", "Kitchen lamp"])
    assert outcome.done == (
        "Turned Hall lamp on.",
        "Opened Kitchen.",
        "Turned Kitchen lamp on.",
    )
    # The switch is looked at while it is there. Once the page is open nobody sees it any more.
    # The last look is the one after the answer that all is done.
    assert _order(mac) == "look press look press look press look look"
    assert env.steps == [[TOOL_GET_STATE, ""], *[[TOOL_CLICK, ""]] * 3]


@pytest.mark.asyncio
async def test_a_row_of_a_list_is_selected_and_then_what_it_shows_is_used(mac, held, judge) -> None:
    """It has no press of its own and goes by the text in it."""
    places = table((label("Porch"),), (label("Garage"),))
    mac.rooms["Hall"] = (places,)
    mac.show()
    mac.acted = lambda: mac.rooms.update(Hall=(places, switch("Ceiling lamp")))
    judge.on("Ceiling lamp", behind="Garage")
    outcome = await run_in_front(mac, ROOMS, "I want light from the ceiling lamp of the garage")
    assert outcome.kind == loop.DONE
    assert outcome.done == ("Selected Garage.", "Turned Ceiling lamp on.")
    assert mac.rooms["Hall"][1].on is True


@pytest.mark.asyncio
@pytest.mark.parametrize("one_list", [True, False], ids=["one list", "two lists"])
async def test_a_row_that_took_the_place_of_another_one_is_not_told_as_done(
    mac, held, judge, one_list: bool
) -> None:
    """A list keeps only the row that was selected last, and what comes next would be done to that
    one alone. A row of the side bar and one of the list beside it are both selected."""
    porch, garage = (label("Porch"),), (label("Garage"),)
    mac.rooms["Hall"] = (table(porch, garage),) if one_list else (table(porch), table(garage))
    mac.show()
    judge.opens("Porch", "Garage")
    outcome = await run_in_front(mac, ROOMS, "I want the porch and the garage selected")
    assert outcome.done == ("Selected Porch.", "Selected Garage.")
    ends = (loop.HANDOVER, loop.WHY_STUCK) if one_list else (loop.DONE, "")
    assert (outcome.kind, outcome.why) == ends


@pytest.mark.asyncio
@pytest.mark.parametrize("takes", [True, False])
async def test_a_switch_is_seen_to_have_turned_before_its_page_is_left(
    mac, held, judge, takes: bool
) -> None:
    mac.late = 2
    mac.turns = lambda on: takes
    judge.on("Porch lamp")
    judge.opens("Kitchen")
    outcome = await run_in_front(mac, ROOMS, "turn on the porch lamp, then open the kitchen page")
    if takes:
        assert (outcome.kind, mac.got) == (loop.DONE, ["Porch lamp", "Kitchen"])
    else:
        assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)
        assert (mac.got, mac.room) == (["Porch lamp"], "Hall")


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [0, 1, len(loop.OPENING_S) - 1, len(loop.OPENING_S)])
async def test_a_page_that_opens_slowly_is_waited_for(mac, held, judge, late: int) -> None:
    mac.late = late
    outcome = await run_in_front(mac, ROOMS, "open the kitchen page")
    assert mac.got == ["Kitchen"]
    opened = late < len(loop.OPENING_S)
    assert (outcome.kind, outcome.why) == (
        (loop.DONE, "") if opened else (loop.HANDOVER, loop.WHY_STUCK)
    )
    assert _order(mac).count("look") == 1 + min(late + 1, len(loop.OPENING_S))


@pytest.mark.asyncio
async def test_a_control_of_the_page_before_is_not_taken_for_one_of_the_new_page(
    mac, held, judge
) -> None:
    """The entry is marked as open at once and its page comes later: until then the switch of that
    name is the one of the other room."""
    mac.rooms = {"Hall": (switch("Ceiling light"),), "Kitchen": (switch("Ceiling light"),)}
    mac.show()
    judge.on("Ceiling light")
    judge.say["do", "Ceiling light"] = lambda state: "on" if mac.got else "off"
    judge.say["way"] = lambda state: plan.NONE if mac.got else "Kitchen"
    judge.say["first"] = lambda state: "Ceiling light" if mac.got else "Kitchen"
    judge.say["here"] = lambda state: 0.95 if mac.got else 0.05
    request = "I want the ceiling light in the kitchen to shine"
    outcome = await run_in_front(mac, ROOMS, request)
    assert mac.got == ["Kitchen"]
    assert (outcome.kind, outcome.done) == (loop.HANDOVER, ("Opened Kitchen.",))


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [0, 2], ids=["at once", "late"])
async def test_what_both_pages_have_is_used_once_the_new_page_is_there(
    mac, held, judge, late: int
) -> None:
    """A light in each room, a message field in each chat: it is the new page's as soon as the
    window shows that page and stands still."""
    mac.rooms = {
        "Hall": (switch("Ceiling light"), switch("Heating")),
        "Kitchen": (switch("Ceiling light"), button("Refresh")),
    }
    mac.show()
    mac.late = late
    judge.opens("Kitchen")
    judge.on("Ceiling light")
    outcome = await run_in_front(mac, ROOMS, "go to the kitchen and turn on the ceiling light")
    assert (outcome.kind, mac.got) == (loop.DONE, ["Kitchen", "Ceiling light"])
    assert [mac.rooms[room][0].on for room in ("Hall", "Kitchen")] == [False, True]


@pytest.mark.asyncio
@pytest.mark.parametrize("looks", range(1, loop.MAX_LOOKS + 1))
@pytest.mark.parametrize("says", [(), (label("The Kitchen cannot be reached"),)], ids=["", "why"])
async def test_a_page_that_comes_back_is_the_page_before_again(
    mac, held, judge, looks: int, says: "tuple[FakeNode, ...]"
) -> None:
    """The app empties its page to load the next one, cannot load it, and shows the old one."""
    hall = (switch("Ceiling light"), switch("Heating"))
    mac.rooms = {"Hall": hall, "Kitchen": (FakeNode(role="AXBusyIndicator"),)}
    mac.show()

    def back() -> None:
        mac.rooms["Kitchen"] = (*says, *hall)
        mac.show()

    mac.acted = lambda: None if len(mac.got) > 1 else mac.after_looks(looks, back)
    judge.opens("Kitchen")
    judge.on("Ceiling light")
    outcome = await run_in_front(mac, ROOMS, "go to the kitchen and turn on the ceiling light")
    assert (outcome.kind, mac.got) == (loop.HANDOVER, ["Kitchen"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "request_",
    ["select the task water the beans and tick it", "open water the beans and mark it completed"],
)
async def test_the_check_box_of_the_entry_that_was_opened_is_used(
    mac, held, judge, request_: str
) -> None:
    """It is that entry's, whatever page is there. Nothing else of the window changes."""
    lines = table(*((switch("Completed"), label(name)) for name in ("Water the beans", "Paint")))
    mac.rooms["Hall"] = (lines,)
    mac.show()
    judge.opens("Water the beans")
    judge.on('Completed of "Water the beans"')
    outcome = await run_in_front(mac, ROOMS, request_)
    did = ("Selected Water the beans.", 'Turned Completed of "Water the beans" on.')
    assert (outcome.kind, outcome.done) == (loop.DONE, did)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "comes",
    [
        (label("The Kitchen cannot be reached"),),
        (label("Save the changes?"), button("Save"), button("Discard")),
        (FakeNode(role="AXBusyIndicator"),),
    ],
    ids=["an error", "a question", "a loading sign"],
)
async def test_what_comes_over_the_page_before_does_not_make_it_the_new_one(
    mac, held, judge, comes: "tuple[FakeNode, ...]"
) -> None:
    """The light of the other room still stands under it, and is not the one that is meant."""
    hall = (switch("Ceiling light"), switch("Heating"))
    mac.rooms = {"Hall": hall, "Kitchen": (*comes, *hall)}
    mac.show()
    judge.opens("Kitchen")
    judge.on("Ceiling light")
    outcome = await run_in_front(mac, ROOMS, "go to the kitchen and turn on the ceiling light")
    assert (outcome.kind, mac.got) == (loop.HANDOVER, ["Kitchen"])


def _side_bar(marked: str, *badge: str) -> FakeNode:
    """The rooms in a list as a real Mac has it: the cell in a row says too that it is selected.
    *badge* stands beside the Kitchen."""

    def row(name: str, *more: str) -> FakeNode:
        traits = (TRAIT_SELECTED,) if name == marked else ()
        cell = FakeNode(role="AXCell", traits=traits, children=tuple(map(label, (name, *more))))
        return FakeNode(role="AXRow", traits=traits, children=(cell,))

    return FakeNode(role="AXOutline", children=(row("Hall"), row("Kitchen", *badge)))


@pytest.mark.asyncio
@pytest.mark.parametrize("badge", [(), ("3 new", "since noon")], ids=["its mark", "its badge too"])
async def test_what_a_list_says_of_the_entry_that_was_opened_is_not_its_page(
    mac, held, judge, badge: "tuple[str, ...]"
) -> None:
    """The list marks the row at once and takes its badge away, and the page comes too late."""
    page = (switch("Ceiling light"), switch("Heating"))
    mac.rooms, mac.room = {"House": (_side_bar("Hall", *badge), *page)}, "House"
    mac.show()
    mac.acted = lambda: mac.rooms.update(House=(_side_bar("Kitchen"), *page))
    judge.opens("Kitchen")
    judge.on("Ceiling light")
    outcome = await run_in_front(mac, ROOMS, "go to the kitchen and turn on the ceiling light")
    assert (outcome.kind, outcome.done) == (loop.HANDOVER, ("Selected Kitchen.",))


@pytest.mark.asyncio
async def test_an_entry_that_was_asked_for_is_open_whatever_switch_its_row_has(
    mac, held, judge
) -> None:
    """The check box of a row is called after it, and nobody asked for that."""
    rows = table(*((switch("Completed"), label(name)) for name in ("Water the beans", "Paint")))
    mac.rooms["Hall"] = (rows,)
    mac.show()
    judge.opens("Water the beans")
    request = "show me the task water the beans, would you"
    outcome = await run_in_front(mac, ROOMS, request)
    assert (outcome.kind, outcome.done) == (loop.DONE, ("Selected Water the beans.",))


#: What two chats show. Each has a field for a message.
_BOB = (label("Dinner at eight?"), label("Bring the blue bowl"), text_field("Message"))
_ANNA = (label("Where are you?"), text_field("Message"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("looks", "kind", "text"),
    [
        ((_BOB, _BOB, _ANNA), loop.DONE, "I am late"),
        ((_BOB, _BOB[2:], _ANNA), loop.DONE, "I am late"),
        ((_BOB,) * loop.MAX_LOOKS + (_ANNA,), loop.HANDOVER, ""),
    ],
    ids=["late", "his field goes last", "too late"],
)
async def test_a_text_is_typed_only_once_the_chat_it_is_for_is_there(
    mac, held, judge, looks: "tuple[tuple[FakeNode, ...], ...]", kind: str, text: str
) -> None:
    """The list marks Anna at once, and each look at her chat shows the next of *looks*. Until hers
    is there, the words would go to Bob."""
    mac.rooms, mac.room = {"Bob": _BOB, "Anna": _BOB}, "Bob"
    mac.show()
    shows = iter(looks)

    def look() -> None:
        if mac.room == "Anna" and (page := next(shows, None)):
            mac.rooms["Anna"] = page
            mac.show()

    mac.at_look = look
    judge.opens("Anna")
    judge.types("I am late", into="Message")
    request = 'open the chat with Anna and put "I am late" into Message'
    outcome = await run_in_front(mac, ROOMS, request)
    assert (outcome.kind, mac.got) == (kind, ["Anna", text] if text else ["Anna"])
    assert mac.rooms["Anna"][-1].value == text


@pytest.mark.asyncio
async def test_an_error_in_place_of_a_part_of_the_page_before_is_asked_about(
    mac, held, judge
) -> None:
    """The light that is left there can still be the one of the other room."""
    mac.rooms = {
        "Hall": (switch("Ceiling light"), switch("Heating")),
        "Kitchen": (switch("Ceiling light"), label("The Kitchen cannot be reached")),
    }
    mac.show()
    judge.opens("Kitchen")
    judge.on("Ceiling light")
    judge.say["in_way"] = 0.95
    outcome = await run_in_front(mac, ROOMS, "go to the kitchen and turn on the ceiling light")
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, plan.WHY_IN_WAY)
    assert mac.got == ["Kitchen"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("risk", "kind"), [(0.02, loop.DONE), (0.9, loop.UNFIT)], ids=["it only opens", "hard to undo"]
)
async def test_an_entry_far_from_the_words_is_asked_about_before_it_is_opened(
    mac, held, judge, risk: float, kind: str
) -> None:
    """Only the entries nearest to the words have a question about what a press of them does.
    Another one that is meant gets its own in a second request."""
    near = [f"Garden bed {number}" for number in range(decide.WAYS)]
    mac.rooms = {name: (label(f"All of {name}"),) for name in ("Hall", *near, "Greenhouse")}
    mac.show()
    judge.opens("Greenhouse")
    judge.say["risk", "Greenhouse"] = risk
    outcome = await run_in_front(mac, ROOMS, "I want to see what grows under glass in the garden")
    assert (outcome.kind, mac.got) == (kind, ["Greenhouse"] * (kind == loop.DONE))
    asked = [
        any("Greenhouse" in question.prompt for question in questions)
        for about, _state, questions in judge.requests
        if about == "window"
    ]
    assert asked[:2] == [False, True]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("looks", "kind"), [(1, loop.DONE), (2, loop.DONE), (loop.MAX_LOOKS, loop.HANDOVER)]
)
async def test_the_switch_of_the_page_before_is_no_proof_that_all_is_done(
    mac, held, judge, looks: int, kind: str
) -> None:
    """The entry is marked as open at once, and for a moment the other room's light, which is on,
    stands under it. Where that takes too long the agent goes on."""
    mac.rooms = {"Hall": (switch("Ceiling light", True),), "Kitchen": ()}
    mac.rooms["Kitchen"] = mac.rooms["Hall"]
    mac.show()

    def come() -> None:
        mac.rooms["Kitchen"] = (switch("Ceiling light"), button("Refresh"))
        mac.show()

    mac.acted = lambda: None if mac.got else mac.after_looks(looks, come)
    judge.opens("Kitchen")
    judge.on("Ceiling light")
    outcome = await run_in_front(mac, ROOMS, "turn on the ceiling light in the kitchen")
    assert outcome.kind == kind
    assert mac.got == ["Kitchen", "Ceiling light"][: 2 if kind == loop.DONE else 1]


@pytest.mark.asyncio
@pytest.mark.parametrize("looks", range(loop.MAX_LOOKS))
async def test_a_page_that_stands_still_while_it_loads_is_looked_at_again(
    mac, held, judge, looks: int
) -> None:
    """It is open, and says "Loading" for so many looks more, with nothing in it that moves."""
    mac.rooms["Kitchen"] = (label("Loading"),)
    judge.on("Kitchen lamp", behind="Kitchen")

    def loaded() -> None:
        mac.rooms["Kitchen"] = (switch("Kitchen lamp"),)
        mac.show()

    mac.acted = lambda: mac.got or mac.after_looks(1 + looks, loaded)
    outcome = await run_in_front(mac, ROOMS, "I want light from the kitchen lamp")
    assert (outcome.kind, mac.got) == (loop.DONE, ["Kitchen", "Kitchen lamp"])


@pytest.mark.asyncio
async def test_each_page_that_loads_gets_looks_of_its_own(mac, held, judge) -> None:
    mac.rooms = {"Hall": (), "Attic": (label("Loading"),), "Loft": (label("Loading"),)}
    mac.show()
    judge.on("Attic lamp", behind="Attic")
    judge.on("Loft lamp", behind="Loft")
    # While nothing is there yet the model does not say what to open next.
    judge.say["way"] = judge.say["first"] = lambda state: (
        plan.NONE if "Loading" in str(state["screen"]) else None
    )

    def loaded() -> None:
        mac.rooms[mac.room] = (switch(f"{mac.room} lamp"),)
        mac.show()

    mac.acted = lambda: len(mac.got) % 2 or mac.after_looks(loop.MAX_LOOKS, loaded)
    outcome = await run_in_front(mac, ROOMS, "I want light in the attic and in the loft")
    assert (outcome.kind, mac.got) == (loop.DONE, ["Attic", "Attic lamp", "Loft", "Loft lamp"])


@pytest.mark.asyncio
async def test_a_request_that_is_not_clear_goes_to_the_agent_after_one_look(
    mac, held, judge
) -> None:
    """The person waits for the agent, and a window that nothing was done in does not load."""
    judge.on("Hall lamp")
    judge.say.update(one=0.05, two=0.95)
    outcome = await run_in_front(mac, ROOMS, "I want light from the lamp")
    assert (outcome.kind, _order(mac)) == (loop.UNFIT, "look")


@pytest.mark.asyncio
async def test_a_page_that_was_used_and_stands_still_is_looked_at_once_more(
    mac, held, judge
) -> None:
    mac.rooms["Hall"] = (button("Refresh"), label("Ready"))
    mac.show()
    judge.press("Refresh")
    judge.say["done"] = 0.1
    outcome = await run_in_front(mac, ROOMS, "I want a Refresh of it")
    assert (outcome.kind, _order(mac)) == (loop.HANDOVER, "look press look look")


@pytest.mark.asyncio
async def test_a_time_that_runs_on_is_no_sign_that_a_page_opened(mac, held, judge) -> None:
    """The entry leads nowhere, and a player beside it goes on."""

    def tick() -> None:
        pages = {"Hall": (label(f"0:{10 + mac.reads()}"), switch("Hall lamp")), "Kitchen": ()}
        mac.trees[ROOMS.key] = rooms(pages, "Hall")

    mac.at_look = tick
    outcome = await run_in_front(mac, ROOMS, "open the kitchen page")
    assert mac.got == ["Kitchen"]
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)


@pytest.mark.asyncio
async def test_a_line_that_ran_on_before_is_no_sign_that_a_page_opened(
    mac, held, judge, clock
) -> None:
    """The words of a song. The press was refused once for them, so they are known by then."""
    lines = iter(["first the light", "then the leaves", "slowly the river", "over the hill"] * 9)

    def sings() -> None:
        pages = {"Hall": (label(next(lines)), switch("Hall lamp")), "Kitchen": ()}
        mac.trees[ROOMS.key] = rooms(pages, "Hall")

    mac.at_look = sings
    env = Env()
    env.at_call = lambda tool: clock.advance(2 * structured.FRESH_S)
    outcome = await run_in_front(mac, ROOMS, "open the kitchen page", env=env)
    assert mac.got == ["Kitchen"]
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)


@pytest.mark.asyncio
@pytest.mark.parametrize("late", [loop.MAX_LOOKS, loop.MAX_LOOKS + 1], ids=["shows", "too late"])
@pytest.mark.parametrize("what", ["a switch", "a text"])
async def test_a_press_follows_only_once_the_step_before_it_shows(
    mac, held, judge, what: str, late: int
) -> None:
    """Behind the press nobody can see any more what was done before it."""
    mac.rooms["Hall"] = (switch("Gift wrap"), text_field("New item"), button("Add"))
    mac.show()
    if what == "a switch":
        judge.on("Gift wrap")
        request, first = "I want the gift wrap, and then Add", "Gift wrap"
    else:
        judge.types("milk", into="New item")
        request, first = 'I want "milk" as New item, and then Add', "milk"
    judge.press("Add")
    mac.late = late
    outcome = await run_in_front(mac, ROOMS, request)
    shows = late == loop.MAX_LOOKS
    assert mac.got == [first, "Add"][: 1 + shows]
    assert (outcome.kind, outcome.why) == (
        (loop.DONE, "") if shows else (loop.HANDOVER, loop.WHY_STUCK)
    )


@pytest.mark.asyncio
async def test_a_press_may_lead_away_from_what_was_switched_before_it(mac, held, judge) -> None:
    """The switch was seen to be on before the press, in the look that came with its own step. The
    next page does not have it, and that says nothing against it."""
    mac.rooms["Hall"] = (switch("Newsletter"), button("Next page"))
    mac.show()
    judge.on("Newsletter")
    judge.press("Next page")
    mac.acted = lambda: mac.got and mac.rooms.update(Hall=(label("Thank you"),))
    env = Env()
    request = "I want the newsletter, and then the next page"
    outcome = await run_in_front(mac, ROOMS, request, env=env)
    assert (outcome.kind, mac.got) == (loop.DONE, ["Newsletter", "Next page"])
    assert outcome.done == ("Turned Newsletter on.", "Pressed Next page.")
    looks, presses = [TOOL_GET_STATE], [TOOL_CLICK] * 2
    assert env.sent == [*looks, *presses, *looks, TOOL_END_TURN]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("wishes", "then", "kind", "got"),
    [
        (["Save", "Compose"], (), loop.DONE, ["Newsletter", "Save", "Compose"]),
        (["Save"], (), loop.DONE, ["Newsletter", "Save"]),
        (
            ["Save", "Compose"],
            (switch("Newsletter", False),),
            loop.HANDOVER,
            ["Newsletter", "Save"],
        ),
    ],
    ids=["a press follows", "it was the last", "it is off again"],
)
async def test_what_was_switched_may_go_some_time_after_the_press(
    mac, held, judge, wishes: "list[str]", then: "tuple[Any, ...]", kind: str, got: "list[str]"
) -> None:
    """A sheet closes while the next question is asked, and its switch with it. One that is still
    shown, and is not as it was asked for, is another matter."""
    mac.rooms["Hall"] = (switch("Newsletter"), button("Save"), button("Compose"))
    mac.show()
    judge.on("Newsletter")
    judge.press(*wishes)

    def closes(_kind: str) -> None:
        if mac.got == ["Newsletter", "Save"]:
            mac.rooms["Hall"] = (*then, button("Compose"))
            mac.show()

    judge.during = closes
    request = ", and then ".join(["I want the newsletter", *wishes])
    outcome = await run_in_front(mac, ROOMS, request)
    assert (outcome.kind, mac.got) == (kind, got)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("said", "keys", "total"),
    [
        ("2 plus 2", "2+2=", "4"),
        ("eleven plus ten", "11+10=", "21"),
        ("one hundred and two plus two", "102+2=", "104"),
    ],
)
async def test_a_key_that_a_sum_needs_twice_is_pressed_where_it_belongs(
    mac, held, judge, said: str, keys: str, total: str
) -> None:
    """How often it is needed in all does not say where."""
    judge.press(*({"+": "Add", "=": "Equals"}.get(key, key) for key in keys))
    for digit in {*keys} - {"+", "="}:
        judge.say["do", digit] = lambda _state, digit=digit: (
            str(max(keys.count(digit) - mac.typed_keys.count(digit), 0)),
            0.97,
        )
    outcome = await run_request(f"In Calculator, {said}")
    assert (outcome.kind, mac.typed_keys, mac._display()) == (loop.DONE, keys, total)


@pytest.mark.asyncio
async def test_a_press_may_take_the_text_that_was_typed_before_it(mac, held, judge) -> None:
    """The field was seen to show it. The press moves it into a list and leaves the field empty,
    and it is not offered for a text again."""
    empty = (text_field("New item"), button("Add"))
    mac.rooms["Hall"] = empty
    mac.show()
    judge.types("milk", into="New item")
    judge.press("Add")
    mac.acted = lambda: mac.got and mac.rooms.update(Hall=(*empty, label("milk")))
    outcome = await run_in_front(mac, ROOMS, 'I want "milk" as New item, and then Add')
    assert (outcome.kind, mac.got) == (loop.DONE, ["milk", "Add"])
    assert outcome.done == ('Typed "milk" into New item.', "Pressed Add.")
    ids = [question.id for _kind, _state, asked in judge.requests for question in asked]
    assert len([one for one in ids if one.startswith("type_")]) == 1


@pytest.mark.asyncio
async def test_a_page_that_does_not_have_it_hands_over_what_was_opened(mac, held, judge) -> None:
    judge.on("Garden lamp", behind="Kitchen")
    outcome = await run_in_front(mac, ROOMS, "I want light from the garden lamp")
    assert (outcome.kind, outcome.done) == (loop.HANDOVER, ("Opened Kitchen.",))
    assert mac.got == ["Kitchen"]


# ── nothing is used twice ──


@pytest.mark.asyncio
async def test_a_button_is_not_used_again_on_the_same_page(mac, held, judge) -> None:
    """Its press showed nothing, and the model asks for it once more."""
    mac.rooms["Hall"] = (button("Refresh"), button("Details"))
    mac.show()
    judge.press("Refresh", "Refresh", "Details")
    outcome = await run_in_front(mac, ROOMS, "I want a Refresh, and the Details")
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, plan.WHY_UNSURE)
    assert (mac.got, outcome.done) == (["Refresh"], ("Pressed Refresh.",))


@pytest.mark.asyncio
async def test_a_number_is_for_one_button_only(mac, held, judge) -> None:
    mac.rooms["Hall"] = (button("Louder"), button("Next song"))
    mac.show()
    judge.press("Louder", times=2)
    judge.press("Next song")
    outcome = await run_in_front(mac, ROOMS, "I want it louder 2 times, then the next song")
    assert (outcome.kind, mac.got) == (loop.DONE, ["Louder", "Louder", "Next song"])


@pytest.mark.asyncio
async def test_a_way_is_not_opened_twice(mac, held, judge) -> None:
    """Two pages that each seem to lead to it: the run does not go to and fro between them."""
    judge.on("Garden lamp")
    judge.say["way"] = lambda state: "Hall" if mac.room == "Kitchen" else "Kitchen"
    outcome = await run_in_front(mac, ROOMS, "I want light from the garden lamp")
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)
    assert mac.got == ["Kitchen", "Hall"]


# ── a window that changed under the steps ──


@pytest.mark.asyncio
async def test_what_a_step_changed_itself_is_no_change_for_the_next(
    mac, held, judge, clock
) -> None:
    """The first press took so long that the window is compared again before the second. All that
    is not as it was is the switch that this run turned."""
    mac.acted = lambda: clock.advance(2 * structured.FRESH_S)
    env = Env()
    outcome = await run_in_front(mac, ROOMS, TWO_LIGHTS, env=env)
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp", "Porch lamp"])
    assert ([error for _tool, error in env.steps], len(judge.screens())) == (["", "", ""], 1)


@pytest.mark.asyncio
async def test_presses_go_on_though_each_changes_what_the_window_says(
    mac, held, judge, clock
) -> None:
    """Each takes so long that the window is compared again before the next."""
    says = iter(["low", "middle", "high", "loud"])

    def pressed() -> None:
        mac.rooms["Hall"] = (label(f"Volume {next(says)}"), button("Louder"))
        clock.advance(2 * structured.FRESH_S)

    pressed()
    mac.show()
    mac.acted = pressed
    judge.press("Louder", times=3)
    outcome = await run_in_front(mac, ROOMS, "I want it louder 3 times")
    assert (outcome.kind, mac.got) == (loop.DONE, ["Louder"] * 3)


@pytest.mark.asyncio
async def test_a_step_of_the_words_goes_on_by_the_words(mac, held, judge, clock) -> None:
    """A row came right before the press, so that is refused once. The words say what to do in any
    window: nobody is asked about this one, and nothing of it leaves the computer."""

    def brighter(tool: str) -> None:
        if tool == TOOL_CLICK and len(mac.rooms["Hall"]) == 3:
            mac.rooms["Hall"] = (*mac.rooms["Hall"], label("Brightness 80"))
            mac.show()
            clock.advance(2 * structured.FRESH_S)

    env = Env()
    env.at_call = brighter
    outcome = await run_in_front(mac, ROOMS, HALL_LAMP, env=env)
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp"])
    assert [error for _tool, error in env.steps] == ["", loop.ROW_CHANGED, ""]
    assert judge.kinds() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("comes_back", [True, False])
async def test_a_control_that_is_gone_for_a_moment_is_waited_for(
    mac, held, judge, clock, comes_back: bool
) -> None:
    """A list that loads again has no rows while it does. Nothing else is taken for the lamp."""
    its = mac.rooms["Hall"]
    env = Env()

    def loads_again(tool: str) -> None:
        if tool != TOOL_CLICK:
            return
        env.at_call = lambda tool: None
        mac.rooms["Hall"] = (label("Loading"), button("Refresh"))
        mac.show()
        clock.advance(2 * structured.FRESH_S)
        if comes_back:
            # Two looks miss it: the one that refuses the press, and the one after that.
            mac.after_looks(2, lambda: (mac.rooms.update(Hall=its), mac.show()))

    env.at_call = loads_again
    outcome = await run_in_front(mac, ROOMS, HALL_LAMP, env=env)
    assert mac.got == ["Hall lamp"] * comes_back
    assert (outcome.kind, outcome.why) == (
        (loop.DONE, "") if comes_back else (loop.UNFIT, loop.WHY_STUCK)
    )
    assert judge.kinds() == []


@pytest.mark.asyncio
async def test_after_a_change_the_model_is_asked_about_the_window_as_it_is_now(
    mac, held, judge, clock
) -> None:
    """What was made is not made again, and the rest is planned anew."""

    def brighter() -> None:
        if not mac.got:
            mac.rooms["Hall"] = (*mac.rooms["Hall"], label("Brightness 80"))
            clock.advance(2 * structured.FRESH_S)

    mac.acted = brighter
    env = Env()
    outcome = await run_in_front(mac, ROOMS, TWO_LIGHTS, env=env)
    assert (outcome.kind, mac.got) == (loop.DONE, ["Hall lamp", "Porch lamp"])
    assert outcome.done == ("Turned Hall lamp on.", "Turned Porch lamp on.")
    assert ["Brightness" in str(screen) for screen in judge.screens()[:2]] == [False, True]
    assert [error for _tool, error in env.steps] == ["", "", loop.ROW_CHANGED, ""]


@pytest.mark.asyncio
async def test_after_a_change_too_a_page_is_not_left_before_its_switch_has_turned(
    mac, held, judge, clock
) -> None:
    """Nobody had looked at the first switch, since a second one was to follow. That one is refused,
    and what is planned then begins with another page."""
    mac.turns = lambda on: False

    def brighter() -> None:
        mac.rooms["Hall"] = (*mac.rooms["Hall"], label("Brightness 80"))
        clock.advance(2 * structured.FRESH_S)

    mac.acted = brighter
    for name in ("Hall lamp", "Porch lamp"):
        judge.say["do", name] = lambda state: "off" if mac.got else "on"
    judge.say["way"] = lambda state: "Kitchen" if mac.got else plan.NONE
    judge.say["first"] = lambda state: "Kitchen" if mac.got else "Hall lamp"
    outcome = await run_in_front(mac, ROOMS, TWO_LIGHTS)
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)
    assert (mac.got, mac.room) == (["Hall lamp"], "Hall")


@pytest.mark.asyncio
async def test_a_row_that_comes_with_each_step_does_not_end_the_run(
    mac, held, judge, clock
) -> None:
    """Each lamp that is on has a line for how bright it is, so each step changes the window under
    the next one. The run gets further each time."""
    lamps = [f"{place} lamp" for place in ("Desk", "Floor", "Wall", "Door")]
    assert len(lamps) > loop.MAX_AGAIN + 1
    mac.rooms["Hall"] = tuple(map(switch, lamps))
    mac.show()
    judge.on(*lamps)

    def brighter() -> None:
        mac.rooms["Hall"] = (*mac.rooms["Hall"], label(f"Brightness {80 + len(mac.got)}"))
        clock.advance(2 * structured.FRESH_S)

    mac.acted = brighter
    request = "I want light from the desk lamp, the floor lamp, the wall lamp and the door lamp"
    outcome = await run_in_front(mac, ROOMS, request)
    assert (outcome.kind, mac.got) == (loop.DONE, lamps)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_", "made"),
    [(HALL_LAMP, 0), (TWO_LIGHTS, 0), (TWO_LIGHTS, 1)],
    ids=["by the words", "by the model", "after a step"],
)
async def test_a_window_that_changes_under_each_try_is_given_up(
    mac, held, judge, clock, request_: str, made: int
) -> None:
    """A run that did something never ends as if it had not been."""
    tries: "list[int]" = []

    def moves(tool: str) -> None:
        if tool == TOOL_CLICK and len(mac.got) == made:
            tries.append(1)
            mac.rooms["Hall"] = (*mac.rooms["Hall"], label(f"Line {len(tries)}"))
            mac.show()
            clock.advance(2 * structured.FRESH_S)

    env = Env()
    env.at_call = moves
    outcome = await run_in_front(mac, ROOMS, request_, env=env)
    # A step that was made may start the count anew.
    assert loop.MAX_AGAIN < len(tries) <= loop.MAX_AGAIN + 1 + made
    assert mac.got == ["Hall lamp"][:made]
    assert (outcome.kind, outcome.why) == (
        loop.HANDOVER if made else loop.UNFIT,
        loop.WHY_STUCK,
    )
    assert outcome.done == ("Turned Hall lamp on.",)[:made]


@pytest.mark.asyncio
async def test_a_change_between_two_presses_of_one_button_ends_the_run(mac, held, judge) -> None:
    """Nobody can say then how many of them are still to be made."""
    mac.rooms["Hall"] = (button("Louder"),)
    mac.show()
    judge.press("Louder", times=3)
    mac.acted = lambda: mac.rooms.update(Hall=(button("Loudest"),))
    outcome = await run_in_front(mac, ROOMS, "I want it Louder 3 times")
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)
    assert (mac.got, outcome.done) == (["Louder"], ("Pressed Louder.",))


@pytest.mark.asyncio
@pytest.mark.parametrize("front", [False, True])
async def test_a_button_of_another_page_is_not_pressed_for_the_rest(
    mac, held, judge, front: bool
) -> None:
    """The first press leads to the next product, which has a button of that name too. Only the
    title of the window tells."""
    mac.rooms["Hall"] = (button("Add to basket"),)
    mac.show()
    mac.acted = lambda: mac.turn_to("Red mug")
    judge.press("Add to basket", times=2)
    words = "I want two of it, so Add to basket 2 times"
    outcome = await (run_in_front(mac, ROOMS, words) if front else run_request(f"in Rooms {words}"))
    assert (mac.got, outcome.done) == (["Add to basket"], ("Pressed Add to basket.",))
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)


@pytest.mark.asyncio
@pytest.mark.parametrize("front", [False, True])
async def test_a_button_that_its_press_moves_is_pressed_again_where_it_is(
    mac, held, judge, front: bool
) -> None:
    """In an app behind each press is looked at. Its number is another one's in that reading, here
    that of a button no run presses. In front nobody looks, and the refusal shows where it is."""

    def adds() -> None:
        mac.rooms["Hall"] = (button(f"Delete {'ABC'[len(mac.got)]}"), *mac.rooms["Hall"])

    mac.rooms["Hall"] = (button("Add"),)
    mac.show()
    mac.acted = adds
    judge.press("Add", times=3)
    words = "press Add and do so 3 times"
    outcome = await (run_in_front(mac, ROOMS, words) if front else run_request(f"in Rooms {words}"))
    assert mac.got == ["Add"] * 3
    assert (outcome.kind, outcome.done) == (loop.DONE, ("Pressed Add 3 times.",))


@pytest.mark.asyncio
async def test_a_button_that_is_gone_after_a_press_is_not_pressed_again(mac, held, judge) -> None:
    mac.rooms["Hall"] = (button("Add"), button("Undo"))
    mac.show()
    mac.acted = lambda: mac.rooms.update(Hall=(button("Undo"),))
    judge.press("Add", times=3)
    outcome = await run_request("in Rooms press Add and do so 3 times")
    assert mac.got == ["Add"]
    assert (outcome.kind, outcome.why) == (loop.HANDOVER, loop.WHY_STUCK)
    assert outcome.done == ("Pressed Add.",)


@pytest.mark.asyncio
async def test_one_of_several_behind_one_label_goes_by_its_own_text_too(mac, held, judge) -> None:
    """System Settings gives each of them the label as its title."""
    mac.rooms["Hall"] = tuple(
        replace(choice("Show scroll bars", on), value=text, described=True)
        for text, on in (("Automatically", True), ("When scrolling", False), ("Always", False))
    )
    mac.show()
    judge.on("Show scroll bars, When scrolling")
    outcome = await run_in_front(mac, ROOMS, "I want the scroll bars only while I scroll")
    assert outcome.kind == loop.DONE
    assert outcome.done == ("Turned Show scroll bars, When scrolling on.",)
    assert [node.on for node in mac.rooms["Hall"]] == [False, True, False]


@pytest.mark.asyncio
async def test_another_title_alone_says_that_the_entry_opened_something(mac, held, judge) -> None:
    """Two empty weeks are the same but for the title, and no entry says that it is open."""
    empty, show = (label("Nothing planned"),), mac.show
    mac.rooms, mac.room = {"Week 12": empty, "Week 13": empty}, "Week 12"

    def titled() -> None:
        show()
        tree = mac.trees[ROOMS.key]
        weeks = tree.children[0]
        unmarked = tuple(replace(week, on=None) for week in weeks.children)
        mac.trees[ROOMS.key] = replace(
            tree,
            title=mac.room,
            children=(replace(weeks, children=unmarked), *tree.children[1:]),
        )

    mac.show = titled
    mac.show()
    judge.opens("Week 13")
    outcome = await run_in_front(mac, ROOMS, "I want to see what comes a week later")
    assert (outcome.kind, mac.got) == (loop.DONE, ["Week 13"])


@pytest.mark.asyncio
async def test_one_of_several_is_chosen_and_the_others_are_not_touched(mac, held, judge) -> None:
    sizes = tuple(choice(name, name == "Small") for name in ("Small", "Medium", "Large"))
    mac.rooms["Hall"] = (*sizes, switch("Hall lamp"))
    mac.show()
    judge.on("Large", "Hall lamp")
    outcome = await run_in_front(mac, ROOMS, "I want it Large, with light from the hall lamp")
    assert (outcome.kind, mac.got) == (loop.DONE, ["Large", "Hall lamp"])
    assert [node.on for node in mac.rooms["Hall"]] == [False, False, True, True]
