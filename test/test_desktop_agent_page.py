"""How a quick desktop task reads a window: what each row is for, and what a person calls it."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from desktop_agent_windows import (
    PRESS,
    a_page,
    a_window,
    area,
    bar,
    box,
    button,
    calculator,
    choice,
    field,
    group,
    held_by,
    home,
    item_of,
    label,
    line,
    link,
    mail,
    menu,
    player,
    rooms,
    rows,
    switch,
    tab,
)

from kiro_crew.computer_use.desktop_agent.page import (
    BUTTON,
    CHOICE,
    FIELD,
    LINK,
    SWITCH,
    TEXT,
    WAY,
    Item,
    Page,
    by_nearness,
    named,
    named_whole,
    page_left,
    page_of,
    words_of,
)
from kiro_crew.computer_use.structured import Row, Window
from kiro_crew.testing.fake_computer_use import FakeNode


def a_row(**more: Any) -> Row:
    """One row as the tool layer gives it, with its name as its label."""
    row = Row(**{"index": 1, "role": "button", "name": "Lamp", "actions": PRESS, **more})
    return replace(row, label=row.label or row.name, words=row.words or f'{row.role} "{row.name}"')


def page_with(*lines: Row) -> Page:
    return page_of(Window("Larkhouse", "org.example.app", 1, 1, "Hall", lines))


def kind_of(**more: Any) -> str:
    [item] = page_with(a_row(**more)).items
    return item.kind


# ── what a row is for ──


@pytest.mark.parametrize(
    ("kind", "row"),
    [
        (BUTTON, {"role": "button"}),
        (BUTTON, {"role": "image"}),  # a picture that can be pressed
        # A press of the head of a column sorts the list.
        (BUTTON, {"role": "columnheader"}),
        (BUTTON, {"role": "button", "subrole": "AXSortButton"}),
        (SWITCH, {"role": "checkbox", "toggles": True, "on": False}),
        (SWITCH, {"role": "button", "subrole": "AXToggle", "toggles": True, "on": True}),
        (CHOICE, {"role": "radiobutton", "toggles": True, "on": True}),
        # A tab is one of several radio buttons on a Mac, and has a role of its own elsewhere.
        (WAY, {"role": "radiobutton", "subrole": "AXTabButton", "toggles": True, "on": True}),
        (WAY, {"role": "tab", "actions": ("click",)}),
        (WAY, {"role": "tabitem", "actions": ("select",)}),
        (WAY, {"role": "popupbutton"}),
        # These can open something or do something, as their names say.
        (LINK, {"role": "link"}),
        (LINK, {"role": "menuitem"}),
        (LINK, {"role": "menubaritem"}),
        # The lines of a list, a table or a tree.
        (WAY, {"role": "row", "actions": ()}),
        (WAY, {"role": "listitem", "actions": ("select",)}),
        (WAY, {"role": "treeitem", "actions": ()}),
        (FIELD, {"role": "textfield", "actions": ()}),
        (FIELD, {"role": "textarea", "actions": ()}),
        (FIELD, {"role": "combobox", "actions": ()}),
        (FIELD, {"role": "edit", "actions": ("set_value",)}),
        (TEXT, {"role": "statictext", "actions": ()}),
        (TEXT, {"role": "button", "actions": ()}),
        (TEXT, {"role": "columnheader", "actions": ()}),
    ],
)
def test_each_row_is_for_one_thing(kind: str, row: "dict[str, Any]") -> None:
    assert kind_of(**row) == kind


@pytest.mark.parametrize(
    "row",
    [
        {"role": "textfield", "secure": True},
        {"role": "button", "enabled": False},
        {"role": "textfield", "enabled": False},
        # It does not say whether it is on, so a press could turn it the wrong way.
        {"role": "checkbox", "toggles": True, "on": None},
        {"role": "radiobutton", "toggles": True, "on": None},
        # Linux and Windows have other words for a press, which no run uses yet.
        {"role": "button", "actions": ("click",)},
        {"role": "checkbox", "toggles": True, "on": None, "actions": ("toggle",)},
    ],
)
def test_what_must_not_be_used_is_only_read(row: "dict[str, Any]") -> None:
    assert kind_of(**row) == TEXT


def test_the_head_of_a_column_says_what_a_press_of_it_does() -> None:
    """Its name is only that of the column."""
    lines = {
        row["role"]: page_with(a_row(name="Date", **row)).items[0].line
        for row in (
            {"role": "columnheader"},
            {"role": "button", "subrole": "AXSortButton"},
            {"role": "image"},
        )
    }
    sorts = "(the head of a column: a press sorts by it)"
    assert lines == {
        "columnheader": f'columnheader "Date" {sorts}',
        "button": f'button "Date" {sorts}',
        "image": 'image "Date"',
    }
    assert sorts not in page_with(a_row(role="columnheader", actions=())).items[0].line


def test_only_a_switch_and_a_choice_say_whether_they_are_on() -> None:
    page = a_page(
        "Larkhouse", "Hall", switch("Lamp", True), choice("Blue", False), tab("All", True)
    )
    states = {item.name: (item.on, item.selected) for item in page.items[1:]}
    assert states == {"Lamp": (True, False), "Blue": (False, False), "All": (None, True)}
    assert item_of(mail(), "Milo Arden").selected and not item_of(mail(), "Ines Tarn").selected


# ── what it is called ──


def test_the_buttons_of_the_window_itself_are_for_nobody_to_press() -> None:
    """A Mac gives them no name, and closing a window can lose what is in it."""
    subroles = ("AXCloseButton", "AXMinimizeButton", "AXFullScreenButton")
    page = a_page(
        "Larkhouse", "Hall", *(FakeNode("AXButton", subrole=one, actions=PRESS) for one in subroles)
    )
    assert [(item.name, item.single) for item in page.of(BUTTON)] == [("", False)] * 3


def test_a_name_that_is_not_shown_in_full_names_nothing() -> None:
    """What is left of it does not say what a press does."""
    cut = page_with(a_row(name="Lamp of a long name", label="Lamp of"))
    assert [(item.name, item.single) for item in cut.items] == [("", False)]
    key = "sk-ant-api03-" + "a1B2" * 12
    page = a_page("Larkhouse", "Hall", button(f"Copy {key}"), button("  Two \n words "))
    assert [item.name for item in page.of(BUTTON)] == ["", "Two words"]
    assert key not in "".join(item.line for item in page.items)


def test_a_line_of_a_list_goes_by_the_texts_in_it() -> None:
    page = a_page(
        "Fernpost",
        "Inbox",
        rows(
            line("Milo Arden", "Roof repair", "Tuesday", "2 pages", chosen=True),
            line("Ines Tarn", name="Letter from Ines"),
            line("Anna Berg"),
        ),
    )
    first, second, third = page.of(WAY)
    assert first.name == "Milo Arden"
    assert first.line == 'row "Milo Arden" ("Roof repair", "Tuesday") (selected)'
    # Its own name counts for more, and where there is one text it is the name.
    assert (second.name, third.line) == ("Letter from Ines", 'row "Anna Berg"')


def test_a_control_without_a_name_goes_by_the_text_before_it() -> None:
    page = a_page(
        "Larkhouse",
        "Hall",
        group(label("Brightness"), box("", False)),
        group(label("Volume"), FakeNode("AXImage"), button("")),
        group(label("Title"), field("")),
        group(label("Colour"), button("Blue"), button("")),
        group(switch("", True), label("Fairy lights")),
    )
    beside = [(item.kind, item.name, item.beside) for item in page.items if item.kind != TEXT]
    assert beside == [
        (SWITCH, "", "Brightness"),
        (BUTTON, "", "Volume"),
        (FIELD, "", "Title"),
        (BUTTON, "Blue", ""),
        (BUTTON, "", ""),  # the text before it is that of the other button
        (SWITCH, "", ""),
    ]
    brightness, lights = page.of(SWITCH)
    assert brightness.line == 'checkbox, beside "Brightness" (off)'
    # Where the text comes after it, it is told by what it stands in.
    assert (lights.called, lights.line) == ("Fairy lights", 'checkbox, of "Fairy lights" (on)')


def test_controls_of_one_name_are_told_apart_by_the_line_they_are_in() -> None:
    lamps = [item for item in rooms().of(SWITCH) if item.name == "Lamp"]
    assert [(item.of, item.line) for item in lamps] == [
        ("Bedroom", 'checkbox "Lamp", of "Bedroom" (off)'),
        ("Kitchen", 'checkbox "Lamp", of "Kitchen" (on)'),
    ]
    assert [item.called for item in lamps] == ["Lamp Bedroom", "Lamp Kitchen"]
    # What the row holds in a group of its own, or as a text that can be changed, is part of it.
    page = a_page(
        "Larkhouse",
        "Lists",
        rows(
            line("Shopping", group(button("Open"), button("Hide"))),
            line(field("", "Milk"), button("Open")),
        ),
    )
    assert [item.of for item in page.of(BUTTON)] == ["Shopping", "", "Milk"]
    assert [item.of for item in page.of(FIELD)] == [""]  # what it holds is no name of it
    page = a_page("Shop", "Basket", rows(line(field("Amount", "Two")), line(field("", "Plums"))))
    assert [item.name for item in page.items if item.role == "row"] == ["Amount", "Plums"]
    # Of two cards, one in the other, it is the one that the other control is not in.
    cards = (group(label(one), button("Open")) for one in ("Attic", "Cellar"))
    page = a_page("Larkhouse", "House", group(label("All rooms"), *cards))
    assert [item.of for item in page.of(BUTTON)] == ["Attic", "Cellar"]
    # The name of a line counts before the texts in it, and a text that only says the name of the
    # control again tells nothing.
    named_lines = (line("Ready", button("Open"), name=one) for one in ("Attic", "Cellar"))
    page = a_page("Larkhouse", "House", rows(*named_lines))
    assert [item.of for item in page.of(BUTTON)] == ["Attic", "Cellar"]
    cards = (group(label("Lamp"), label(one), switch("Lamp", False)) for one in ("Attic", "Cellar"))
    assert [item.of for item in a_page("Larkhouse", "House", *cards).of(SWITCH)] == [
        "Attic",
        "Cellar",
    ]
    # The start of a long text is enough to tell two lines apart.
    letter = "We had rain all day and the roof is still not repaired. " * 3
    lines = rows(line(letter, button("Open")), line("Ines Tarn", button("Open")))
    long, short = page_of(a_window("Fernpost", "Inbox", lines)).of(BUTTON)
    assert letter.startswith(long.of) and 20 < len(long.of) < len(letter) / 2
    assert short.of == "Ines Tarn"
    # Nothing is added where the name is enough, and a row that has ended lends its name no more.
    page = a_page(
        "Larkhouse",
        "Hall",
        rows(line("Bedroom", switch("Fan", True))),
        bar(button("Edit")),
        bar(button("Edit")),
    )
    assert [item.of for item in page.of(SWITCH, BUTTON)] == ["", "", ""]


def test_a_line_whose_name_can_be_changed_in_it_goes_by_that_field() -> None:
    """A list in the side bar of Reminders: its name is that of a field, beside a count."""
    lists = rows(line(field("Garden"), "7"), line(field("Shopping"), "12"))
    page = a_page("Fernpost", "Lists", lists)
    assert [item.name for item in page.of(WAY)] == ["Garden", "Shopping"]
    assert page.of(WAY)[0].line == 'row "Garden" ("7")'


def test_the_nearest_card_that_says_something_tells_which_control_it_is() -> None:
    """Two cards in each column: the first text of the column is that of the other card."""
    page = a_page(
        "Larkhouse",
        "House",
        group(
            group(label("Bedside lamp"), label("Offline")),
            group(label("Ceiling light"), switch("Power", False)),
        ),
        group(group(label("Oven"), switch("Power", True)), group(label("Fridge"))),
    )
    assert [item.of for item in page.of(SWITCH)] == ["Ceiling light", "Oven"]


def alarms(*of: "tuple[str, str]", on: bool = True) -> Page:
    """Alarms as Clock has them: a button that says all of one, and in it the texts again and a
    switch without a name."""
    each = (
        button(
            f"{time}, {name}, {'On' if on else 'Off'}",
            children=(label(time), label(name), label("Sound: Radial"), switch("", on)),
        )
        for time, name in of
    )
    return a_page("Tonewell", "Alarms", *each)


def test_two_lines_that_begin_alike_are_told_apart_by_their_next_text() -> None:
    each = (("6:38AM", "Garden club"), ("6:38AM", "Water the garden"), ("6:38PM", "Dentist"))
    page = alarms(*each)
    assert [item.line for item in page.of(SWITCH)] == [
        'checkbox, beside "Sound: Radial", of "6:38AM, Garden club" (on)',
        'checkbox, beside "Sound: Radial", of "6:38AM, Water the garden" (on)',
        'checkbox, beside "Sound: Radial", of "6:38PM" (on)',
    ]
    # The name of the button around one holds its state, and that is not a part of what it is.
    off = alarms(*each, on=False)
    for was, now in zip(page.of(SWITCH), off.of(SWITCH)):
        assert was.single and off.same(was) == now
    # Two mails of one person, with a button of one name in each.
    mails = ("Roof repair", "Choir on Thursday")
    page = a_page("Fernpost", "Inbox", rows(*(line("Ines Tarn", m, button("Flag")) for m in mails)))
    assert [item.of for item in page.of(BUTTON)] == [f"Ines Tarn, {one}" for one in mails]
    # The same again, and nobody can tell which.
    page = alarms(each[0], each[0])
    assert [item.single for item in page.of(SWITCH)] == [False, False]


def test_a_text_beside_it_that_no_other_one_has_is_enough() -> None:
    [alarm] = alarms(("6:38AM", "Garden club")).of(SWITCH)
    assert (alarm.line, alarm.single) == ('checkbox, beside "Sound: Radial" (on)', True)


def test_the_state_of_a_control_is_in_what_the_model_reads() -> None:
    page = a_page(
        "Guestbook", "Guest", box("Dog", True), choice("Lunch", True), choice("Tea", False)
    )
    assert [item.line for item in page.of(SWITCH, CHOICE)] == [
        'checkbox "Dog" (on)',
        'radiobutton "Lunch" (chosen)',
        'radiobutton "Tea" (not chosen)',
    ]


# ── what may be used ──


def test_a_control_counts_only_when_nothing_else_could_be_taken_for_it() -> None:
    page = a_page(
        "Larkhouse",
        "Hall",
        switch("Lamp", False),
        switch("Lamp", True),
        button("Lamp"),
        button(""),
        field(""),
    )
    single = [(item.kind, item.single) for item in page.items[1:]]
    # The button has the name of the two switches, and is no switch. A field without a name can
    # only be the one there is, a button without one could be any.
    assert single == [
        (SWITCH, False),
        (SWITCH, False),
        (BUTTON, True),
        (BUTTON, False),
        (FIELD, True),
    ]
    page = a_page("Larkhouse", "Hall", field(""), field(""))
    assert [item.single for item in page.of(FIELD)] == [False, False]


def rooms_with_a_lamp(*names: str) -> "tuple[FakeNode, ...]":
    """A list with a line for each room, and a switch "Lamp" in each line."""
    return (rows(*(line(name, switch("Lamp", False)) for name in names)),)


def test_one_of_several_with_one_name_counts_where_its_line_tells_it_from_the_others() -> None:
    def single(*inside: FakeNode) -> "list[bool]":
        return [item.single for item in a_page("Larkhouse", "Hall", *inside).of(SWITCH, BUTTON)]

    assert single(*rooms_with_a_lamp("Bedroom", "Kitchen")) == [True, True]
    # Two lines read the same, or one line has two of them.
    assert single(*rooms_with_a_lamp("Bedroom", "Bedroom")) == [False, False]
    lamp = switch("Lamp", False)
    assert single(rows(line("Bedroom", lamp, lamp), line("Kitchen", lamp))) == [False, False, True]
    # A card does the same as a line, and so it does for a switch that has no name at all. What a
    # button without a name does, nobody can tell.
    card = group(label("Bedroom"), switch("", False), button(""))
    assert single(card, group(label("Kitchen"), switch("", False))) == [True, False, True]


def test_a_text_in_another_card_says_nothing_of_a_control() -> None:
    last = group(label("Fairy lights"), label("All rooms"))
    page = a_page("Larkhouse", "Hall", last, group(switch("", False), label("Radio")))
    assert [item.called for item in page.of(SWITCH)] == ["Radio"]


def test_what_was_in_the_window_before_a_page_was_opened_does_not_count() -> None:
    """Until the new page is there the old one stands in the window."""
    inside = (tab("Kitchen"), link("Help"), switch("Lamp", False), button("Warmer"))
    window = a_window("Larkhouse", "Hall", *inside)
    old = {item.what for item in page_of(window).items}
    page = page_of(window, old)
    counts = {item.name: (item.single, item.before) for item in page.of(WAY, LINK, SWITCH, BUTTON)}
    # An entry of the window leads to the same place as before.
    assert counts == {
        "Kitchen": (True, False),
        "Help": (True, False),
        "Lamp": (False, True),
        "Warmer": (False, True),
    }
    # The one lamp of the page before can be either of two that there are now.
    two = a_window("Larkhouse", "All rooms", *rooms_with_a_lamp("Kitchen", "Hall"))
    assert [item.single for item in page_of(two, old).of(SWITCH)] == [False, False]


def test_a_press_that_does_not_end_at_once_or_is_not_there_is_known() -> None:
    page = a_page(
        "Larkhouse",
        "Hall",
        menu("Scenes"),
        button("Back"),
        rows(line("Bedroom"), line("Attic", actions=PRESS)),
        tab("Hall"),
    )
    does = {item.name: (item.presses, item.selects) for item in page.of(WAY, BUTTON)}
    assert does == {
        "Scenes": (False, False),
        "Back": (True, False),
        "Bedroom": (True, True),  # a line with no press of its own is selected
        "Attic": (True, False),
        "Hall": (True, False),
    }
    # On a web page no line can be selected from outside.
    lines = rows(line("Bedroom"), line("Attic", actions=PRESS))
    page = a_page("Larkhouse", "Hall", held_by("AXWebArea", lines), rows(line("Cellar")))
    does = {item.name: (item.presses, item.selects) for item in page.of(WAY)}
    assert does == {"Bedroom": (False, False), "Attic": (True, False), "Cellar": (True, True)}


def test_a_field_that_holds_a_text_is_full() -> None:
    """What is typed would stand right behind the last word of it."""
    page = a_page(
        "Guestbook",
        "Guest",
        field("Name"),
        field("City", "Porto"),
        area("Note", "Comes by train."),
        field("Country", "Portugal", role="AXComboBox"),
    )
    filled = {item.name: item.filled for item in page.of(FIELD)}
    assert filled == {"Name": False, "City": True, "Note": True, "Country": True}


def test_a_keypad_has_a_button_for_each_digit() -> None:
    assert calculator().keypad
    nine = a_page("Ledgerly", "Pages", *(button(str(one)) for one in range(1, 10)))
    assert not nine.keypad
    rated = a_page("Ledgerly", "Pages", *(tab(str(one)) for one in range(10)))
    assert not rated.keypad


def test_a_players_buttons_are_those_side_by_side_with_its_play_or_pause() -> None:
    def players(*pages: Page) -> "list[str]":
        return [item.name for page in pages for item in page.items if item.player]

    assert players(player()) == ["Previous", "Pause", "Next"]
    # A page or a line of that name plays nothing.
    talk = a_page("Ledgerly", "Talk", tab("Pause"), rows(line("Play")), button("Next"))
    assert players(home(), mail(), talk) == []
    # A video says nothing of the button under it, whatever stands between the two.
    video = group(button("Play"), button("Mute"))
    near = a_page("Ledgerly", "Survey", video, button("Next"))
    below = a_page("Ledgerly", "Survey", button("Play"), field("Name"), button("Next"))
    assert players(near, below) == ["Play", "Mute", "Play"]


def test_an_item_is_found_again_in_another_reading() -> None:
    lamp = item_of(home(), "Hall light")
    moved = a_page("Larkhouse", "Room", label("New"), button("Back"), switch("Hall light", True))
    found = moved.same(lamp)
    assert found is not None and (found.on, found.index != lamp.index) == (True, True)
    twice = a_page("Larkhouse", "Room", switch("Hall light", True), switch("Hall light", True))
    assert twice.same(lamp) is None
    assert a_page("Larkhouse", "Room", button("Hall light")).same(lamp) is None
    # One that only its line tells from others is found by its line, also where two lines
    # differ in a figure alone.
    for was, now in (
        (("Bedroom", "Kitchen"), ("Attic", "Kitchen", "Bedroom")),
        (("Room 1", "Room 2"), ("Room 2", "Room 1")),
    ):
        before, after = (
            a_page("Larkhouse", "Rooms", *rooms_with_a_lamp(*names)) for names in (was, now)
        )
        again = after.same(item_of(before, f"Lamp/{was[0]}"))
        assert again is not None and again.of == was[0]
    # A row without a name has the state in it too, and is the same one when that has changed.
    hall, other = (
        a_page("Larkhouse", "Room", rows(line(label("Lamp"), label(state))), label("x"))
        for state in ("On", "Off")
    )
    assert other.same(hall.of(WAY)[0]) == other.of(WAY)[0]
    # A field does not go by what the one beside it holds: that can have been typed just now.
    empty, full = (
        a_page("Guestbook", "Guest", group(field(""), field("", held, role="AXComboBox")))
        for held in ("", "Portugal")
    )
    assert full.same(empty.of(FIELD)[0]) == full.of(FIELD)[0]


# ── whether the page before is gone ──


def heading(name: str) -> FakeNode:
    return FakeNode("AXHeading", title=name)


#: Two pages of one app with things of the same kinds. Only the light has one name in both.
HALL = (
    heading("Hall"),
    label("21.5 °C inside"),
    label("8.0 °C outside"),
    switch("Light", True),
    switch("Fan", True),
    button("Ring"),
)
KITCHEN = (
    heading("Kitchen"),
    label("Dinner at six"),
    switch("Light", True),
    switch("Kettle", True),
    button("Timer"),
)


def listed(opened: str, *news: str) -> FakeNode:
    """A list of the pages, with *news* in each line."""
    return rows(*(line(name, *news, chosen=name == opened) for name in ("Hall", "Kitchen")))


def tabbed(opened: str, kitchen: str, *news: str) -> FakeNode:
    """The same as tabs, each in a group of its own. *kitchen*: what its tab says."""
    new = (tab(kitchen, opened == "Kitchen"), *map(label, news))
    return held_by("AXTabGroup", group(tab("Hall", opened == "Hall")), group(*new))


def left(before: "tuple[FakeNode, ...]", now: "tuple[FakeNode, ...]", title: str = "Rooms") -> bool:
    """Whether the page *before* is gone in *now*, after its entry for the kitchen was opened."""
    window = a_window("Larkhouse", "Rooms", *before)
    [entry] = [one for one in page_of(window).of(WAY) if one.name.startswith("Kitchen")]
    return page_left(window, entry.index, a_window("Larkhouse", title, *now))


@pytest.mark.parametrize(
    ("now", "title"),
    [
        (HALL, "Rooms"),
        (HALL, "Kitchen"),
        ((label("The kitchen does not answer"), *HALL), "Rooms"),
        ((*HALL, held_by("AXSheet", label("Save?"), button("Yes"))), "Rooms"),
        ((HALL[0], label("Loading"), *HALL[2:]), "Rooms"),
        ((HALL[0], label("21.6 °C inside"), label("7.9 °C outside"), *HALL[3:]), "Rooms"),
    ],
    ids=["the list", "the title", "an error", "a question", "a text", "its figures"],
)
def test_the_page_before_is_not_gone_while_its_controls_still_stand_there(
    now: "tuple[FakeNode, ...]", title: str
) -> None:
    """Else the light of the hall would be taken for the one in the kitchen."""
    before = (listed("Hall", "3 new", "since noon"), *HALL)
    assert not left(before, (listed("Kitchen"), *now), title)


@pytest.mark.parametrize(
    ("before", "now"),
    [
        (tabbed("Hall", "Kitchen, unread", "since noon", "by Anna"), tabbed("Kitchen", "Kitchen")),
        (rows(line("Kitchen", "3 new", "since noon")), rows(line("Kitchen", chosen=True))),
    ],
    ids=["a tab", "the only line"],
)
def test_the_page_before_is_not_gone_when_the_entry_that_is_opened_says_something_else(
    before: FakeNode, now: FakeNode
) -> None:
    assert not left((before, *HALL), (now, *HALL))


@pytest.mark.parametrize(
    ("before", "now"),
    [
        (HALL, KITCHEN),
        (HALL, KITCHEN[:1]),
        # A page can be a list too, beside the one that the entry is in.
        ((rows(line("Oak"), line("Ash")),), (rows(line("Tea"), line("Rice")),)),
        # Each page is a card with the same fields.
        ((field("City", "Porto"), field("Gate", "blue")), (field("City", "Turin"), field("Gate"))),
    ],
    ids=["all of it", "its heading", "its lines", "what its fields hold"],
)
def test_the_page_before_is_gone_once_another_one_stands_there(
    before: "tuple[FakeNode, ...]", now: "tuple[FakeNode, ...]"
) -> None:
    assert left((listed("Hall"), *before), (listed("Kitchen"), *now))


def browser(opened: str, *page: FakeNode, loads: bool = False) -> "tuple[FakeNode, ...]":
    """A web page with the list of its pages in it, and what a browser has around it."""
    around = (button("Stop" if loads else "Reload"), field("Address", f"{opened}.example"))
    return (*around, held_by("AXWebArea", listed(opened), *page))


def test_what_a_browser_has_around_its_page_says_nothing_of_the_page() -> None:
    """Stop comes in place of Reload, and the address is that of the next page at once."""
    assert not left(browser("Hall", *HALL), browser("Kitchen", *HALL, loads=True))
    assert left(browser("Hall", *HALL), browser("Kitchen", *KITCHEN))


@pytest.mark.parametrize(
    ("things", "gone", "is_left"), [(24, 8, False), (24, 9, True), (6, 2, False), (6, 3, True)]
)
def test_a_web_page_is_gone_once_more_of_it_went_than_changes_by_itself(
    things: int, gone: int, is_left: bool
) -> None:
    """A message, a card or the next offer changes while the page of the hall still stands there."""
    offers = [link(f"Offer {chr(ord('a') + one)}") for one in range(things + gone)]
    before, now = offers[:things], offers[gone:]
    assert left(browser("Hall", *before), browser("Kitchen", *now)) is is_left


# ── what a person says ──


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("Turn on the Hall-Light, please!", "turn hall light please"),
        ("Milo's lamp", "milo s lamp"),
        ("把走廊灯打开", "把 走 廊 灯 打 开"),
        ("打开 Wi-Fi 6", "打 开 wi fi 6"),
        ("廊下のライト", "廊 下 の ラ イ ト"),
        ("रसोई की बत्ती", "रसोई की बत्ती"),  # the signs above and below belong to the word
        ("the a of to", ""),
    ],
)
def test_the_words_of_a_text_are_those_that_name_something(text: str, words: str) -> None:
    assert words_of(text) == frozenset(words.split())


def an_item(name: str, **more: Any) -> Item:
    return Item(index=1, role="button", kind=BUTTON, name=name, words="", **more)


@pytest.mark.parametrize(
    ("item", "request_text", "says", "says_all"),
    [
        (an_item("Hall light"), "light on", True, False),
        (an_item("Hall light"), "the LIGHT in the hall", True, True),
        (an_item("Hall light"), "lights on", False, False),
        (an_item("Of the"), "of the", True, False),  # a name of small words, said as it is
        (an_item("", beside="Brightness"), "brightness up", True, True),
        (an_item("Lamp", of="Kitchen"), "the lamp", True, False),
        (an_item("Lamp", of="Kitchen"), "the kitchen lamp", True, True),
        # One sign that two names share says nothing.
        (an_item("走廊灯"), "打开台灯", False, False),
        (an_item("走廊灯"), "打开走廊灯", True, True),
        (an_item(""), "打开走廊灯", False, False),
    ],
)
def test_a_request_names_an_item_by_its_words(
    item: Item, request_text: str, says: bool, says_all: bool
) -> None:
    assert (named(item, request_text), named_whole(item, request_text)) == (says, says_all)


def test_a_word_that_is_said_for_something_else_names_no_item() -> None:
    light, kitchen = an_item("Light"), "Kitchen"
    assert named(light, "the light in the kitchen", kitchen)
    assert named(light, "the lights in the kitchen", kitchen)  # as the whole name in another word
    assert not named(light, "open the kitchen light", "Kitchen light")
    assert not named(an_item("Lamp", of="Kitchen"), "show me the kitchen", kitchen)
    assert not named(an_item("灯"), "打开厨房灯", "厨房灯")


def test_the_controls_that_the_words_speak_of_come_first() -> None:
    controls = (SWITCH, CHOICE, BUTTON, LINK)
    said = "the garden lights, and the reading one"
    near = [item.name for item in by_nearness(home(), said, *controls)]
    assert near[:2] == ["Garden lights", "Reading lamp"]
    # Another form of the word counts a little, and a longer name has to share more of itself.
    page = a_page(
        "Larkhouse",
        "Hall",
        button("Back"),
        switch("Heating of the hall", False),
        switch("Heater", False),
        switch("Heat", False),
    )
    near = [item.name for item in by_nearness(page, "more heat", *controls)]
    assert near == ["Heat", "Heater", "Heating of the hall", "Back"]
    page = a_page("Larkhouse", "Hall", held_by("AXTabGroup", tab("Hall")))
    assert by_nearness(page, "hall", *controls) == []
