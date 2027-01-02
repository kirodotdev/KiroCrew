"""A press by element on Linux: what a part calls it, a page tab, and a part that is greyed out.

A GTK 3 tab names no action at all. Its list opens it by number, answers True whether or not the
app lets that happen, and says afterwards which tab is open. The tabs of a browser's own strip
name their press ``switch`` (Firefox) or ``dodefault`` (Chromium), and a check box of a page names
it ``check``, ``uncheck`` or ``cycle``. A part that is greyed out answers True and does nothing.
:func:`notebook` builds a window with the answers the toolkits give, and each test takes the
driver's whole click or action.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from computer_use_atspi_fake import (
    ACC,
    ACTION,
    COMP,
    FAILED,
    GTK3,
    GTK4,
    QT5,
    SELECTION,
    SHOWN,
    FakeAccessible,
)
from test_computer_use_linux_driver import (
    CALC_BOUNDS,
    FRAME,
    Desk,
    _click,
    make_desk,
)

from conftest import requires_symlinks
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import disabled_target, effect, launch_linux
from kiro_crew.computer_use.types import (
    CLICK_METHOD_AUTO,
    MOUSE_BUTTON_RIGHT,
    DriverResult,
    ElementRec,
)
from kiro_crew.dbus_client import Call
from kiro_crew.dbus_wire import Variant

#: The fake desk links its programs.
pytestmark = requires_symlinks

LIST = "/tabs"
SECOND = "/tabs/1"
CHROMIUM = ("Chromium", "1.0")
GECKO = ("Gecko", "162.0.2")
#: What a part that is greyed out does not say. GTK 4 says the second of one that is on, alone.
ON = frozenset({at.STATE_ENABLED, at.STATE_SENSITIVE})


def notebook(count: int = 3, *, role: int = at.ROLE_PAGE_TAB) -> dict[str, FakeAccessible]:
    """A window with a list of *count* page tabs, of which the first is open."""
    tabs = [f"{LIST}/{n}" for n in range(count)]
    return {
        FRAME: FakeAccessible(
            role=at.ROLE_FRAME, name="Calculator", children=[LIST], extents=CALC_BOUNDS
        ),
        LIST: FakeAccessible(
            role=at.ROLE_PAGE_TAB_LIST,
            interfaces=[ACC, COMP, SELECTION],
            children=list(tabs),
            chosen=0,
        ),
        **{tab: FakeAccessible(role=role, name=f"Page {n}") for n, tab in enumerate(tabs, 1)},
    }


def naming(*actions: str, role: int = at.ROLE_PAGE_TAB) -> dict[str, FakeAccessible]:
    """:func:`notebook` whose second tab names *actions*."""
    objects = notebook(role=role)
    objects[SECOND].interfaces.append(ACTION)
    objects[SECOND].actions = [(name, "", "") for name in actions]
    return objects


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


NewDesk = Callable[..., Desk]


@pytest.fixture
def new_desk(tmp_path: Path, request: pytest.FixtureRequest) -> NewDesk:
    return functools.partial(make_desk, tmp_path, request)


def press(desk: Desk, title: str = "Page 2", **how: Any) -> DriverResult:
    """A click on the part; *desk* keeps only the calls this made."""
    rec = desk.rec(title)
    desk.bus.calls.clear()
    result: DriverResult = _click(desk, rec, method=CLICK_METHOD_AUTO, **how)
    return result


def sent(desk: Desk) -> list[tuple[str, tuple[Any, ...]]]:
    """What the app was asked to do, and nothing by the pointer or the keyboard."""
    assert desk.display.fake_inputs == [] and desk.display.sent_events == []
    return [
        (member, args)
        for _bus, _path, _iface, member, args in desk.bus.calls
        if member in ("SelectChild", "DoAction", "GrabFocus")
    ]


# ---------------------------------------------------------------------------
# GTK 3: the list opens the tab
# ---------------------------------------------------------------------------


def test_a_click_opens_a_gtk_3_tab_and_reads_it_back(new_desk: NewDesk) -> None:
    desk = new_desk(objects=notebook(30))
    result = press(desk, "Page 23")
    assert result.ok, result.text
    assert result.text == f"pressed element {desk.rec('Page 23').index} via 'SelectChild'"
    assert effect.resolve(result.effect) == (effect.CONFIRMED, "")
    assert sent(desk) == [("SelectChild", (22,))]
    assert desk.node(LIST).chosen == 22


def test_a_tab_that_was_open_already_is_no_change(new_desk: NewDesk) -> None:
    result = press(new_desk(objects=notebook()), "Page 1")
    assert result.ok, result.text
    assert effect.resolve(result.effect) == (effect.NO_CHANGE_SEEN, "")


def test_the_number_of_a_tab_counts_the_tabs_that_do_not_show(new_desk: NewDesk) -> None:
    objects = notebook(5)
    for hidden in (f"{LIST}/0", f"{LIST}/2"):
        objects[hidden].states = set(SHOWN - {at.STATE_SHOWING, at.STATE_VISIBLE})
    desk = new_desk(objects=objects)
    assert press(desk, "Page 4").ok
    assert sent(desk) == [("SelectChild", (3,))]


def test_a_tab_that_opens_a_moment_later_is_waited_for(new_desk: NewDesk) -> None:
    desk = new_desk(objects=notebook())
    tabs = desk.node(LIST)
    tabs.lets_go = False
    opens = desk.clock.monotonic() + 0.03

    def open_late(call: Call) -> None:
        if call.member == "IsChildSelected" and desk.clock.monotonic() >= opens:
            tabs.chosen = 1

    desk.bus.on_call = open_late
    result = press(desk)
    assert result.ok, result.text
    assert effect.resolve(result.effect) == (effect.CONFIRMED, "")
    assert sent(desk) == [("SelectChild", (1,))]


def test_a_tab_the_app_keeps_closed_is_refused_and_not_asked_for_again(new_desk: NewDesk) -> None:
    desk = new_desk(objects=notebook())
    desk.node(LIST).lets_go = False
    started = desk.clock.monotonic()
    result = press(desk)
    index = desk.rec("Page 2").index
    assert not result.ok
    assert result.text.startswith(f"element {index} in gnome-calculator did not open: ")
    assert result.text.endswith("Look with computer_get_state before you try again")
    assert sent(desk) == [("SelectChild", (1,))]
    # The last look begins early enough to be answered within the 50 ms.
    assert desk.clock.monotonic() - started == pytest.approx(0.045)


def test_a_tab_list_that_goes_away_with_the_press_is_not_confirmed(new_desk: NewDesk) -> None:
    desk = new_desk(objects=notebook())

    def close(call: Call) -> None:
        if call.member == "SelectChild":
            desk.node(LIST).overrides["IsChildSelected"] = FAILED

    desk.bus.on_call = close
    result = press(desk)
    assert result.ok, result.text
    assert effect.resolve(result.effect) == (effect.COULD_NOT_CONFIRM, effect.REASON_UNREADABLE)


def test_a_tab_that_puts_another_one_in_its_place_is_not_confirmed(new_desk: NewDesk) -> None:
    # As a "+" tab does: the page that is open now has the number of the tab that was clicked.
    desk = new_desk(objects=notebook())
    tabs = desk.node(LIST)

    def make_room(call: Call) -> None:
        if call.member == "SelectChild":
            tabs.children = [f"{LIST}/0", f"{LIST}/2", SECOND]

    desk.bus.on_call = make_room
    result = press(desk)
    assert result.ok, result.text
    assert tabs.chosen == 1
    assert effect.resolve(result.effect) == (effect.COULD_NOT_CONFIRM, effect.REASON_UNREADABLE)


def test_a_tab_that_loses_its_number_during_the_reads_opens_no_other_one(
    new_desk: NewDesk,
) -> None:
    desk = new_desk(objects=notebook())

    def close_the_first(call: Call) -> None:
        if call.member == "IsChildSelected":
            desk.node(LIST).children = [SECOND, f"{LIST}/2"]

    desk.bus.on_call = close_the_first
    result = press(desk)
    assert not result.ok
    assert sent(desk) == []


@pytest.mark.parametrize("answers_for", [0.0, 0.03])
def test_an_app_that_stops_answering_after_the_press_is_not_waited_for(
    new_desk: NewDesk, answers_for: float
) -> None:
    desk = new_desk(objects=notebook())
    desk.node(LIST).lets_go = False
    started = desk.clock.monotonic()

    def hang(call: Call) -> None:
        if desk.clock.monotonic() >= started + answers_for and sent(desk):
            desk.bus.hang_members.add("IsChildSelected")

    desk.bus.on_call = hang
    result = press(desk)
    assert result.ok, result.text
    assert effect.resolve(result.effect) == (effect.COULD_NOT_CONFIRM, effect.REASON_UNREADABLE)
    # All looks together, the one that got no answer included.
    assert desk.clock.monotonic() - started == pytest.approx(0.05)


def test_an_app_that_leaves_the_bus_after_the_press_is_not_a_failed_press(
    new_desk: NewDesk,
) -> None:
    desk = new_desk(objects=notebook())

    def leave(call: Call) -> None:
        if call.member == "SelectChild":
            desk.bus.drop_after = len(desk.bus.calls)

    desk.bus.on_call = leave
    result = press(desk)
    assert result.ok, result.text
    assert effect.resolve(result.effect) == (effect.COULD_NOT_CONFIRM, effect.REASON_UNREADABLE)
    assert desk.node(LIST).chosen == 1


@pytest.mark.parametrize(
    "changes",
    [
        {SECOND: {"GetIndexInParent": ("i", (2,))}},
        {SECOND: {"GetIndexInParent": ("i", (-1,))}},
        {SECOND: {"Get:Parent": FAILED}},
        {SECOND: {"Get:Parent": ("v", (Variant("(so)", (":1.77", LIST)),))}},
        {LIST: {"GetChildAtIndex": FAILED}},
        {LIST: {"IsChildSelected": FAILED}},
        {LIST: {"IsChildSelected": ("s", ("yes",))}},
    ],
    ids=[
        *("another tab", "no number", "no list", "a list of another app"),
        *("no child", "no selection", "not yes or no"),
    ],
)
def test_a_tab_whose_list_does_not_name_it_is_left_alone(
    new_desk: NewDesk, changes: dict[str, dict[str, Any]]
) -> None:
    objects = notebook()
    for path, answers in changes.items():
        objects[path].overrides |= answers
    desk = new_desk(objects=objects)
    result = press(desk)
    assert not result.ok and "advertises no action" in result.text
    assert sent(desk) == []


@pytest.mark.parametrize(
    ("member", "text"),
    [
        ("GetIndexInParent", "stopped answering"),
        ("GetChildAtIndex", "stopped answering"),
        ("SelectChild", "the press may or may not have happened"),
    ],
)
def test_an_app_that_stops_answering_says_whether_the_press_went_out(
    new_desk: NewDesk, member: str, text: str
) -> None:
    desk = new_desk(objects=notebook())
    desk.rec("Page 2")
    desk.bus.hang_members.add(member)
    result = press(desk)
    assert not result.ok and text in result.text
    assert len(sent(desk)) == (member == "SelectChild")


@pytest.mark.parametrize("toolkit", [GTK4, QT5, ("gail", "2.24.33"), ("Other", "3.1")])
def test_only_a_gtk_3_list_is_asked_to_open_a_tab(
    new_desk: NewDesk, toolkit: tuple[str, str]
) -> None:
    desk = new_desk(objects=notebook(), toolkit=toolkit)
    result = press(desk)
    assert not result.ok and "advertises no action" in result.text
    assert sent(desk) == []


# ---------------------------------------------------------------------------
# A tab that names its press, and everything that is no tab
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("toolkit", "actions", "pressed"),
    [
        (GECKO, ("switch",), 0),
        (CHROMIUM, ("showcontextmenu", "dodefault"), 1),
        (GTK3, ("switch", "click"), 1),
    ],
    ids=["Firefox", "Chromium", "an ordinary press"],
)
def test_a_tab_is_pressed_by_the_name_it_gives(
    new_desk: NewDesk, toolkit: tuple[str, str], actions: tuple[str, ...], pressed: int
) -> None:
    desk = new_desk(objects=naming(*actions), toolkit=toolkit)
    result = press(desk)
    assert result.ok, result.text
    assert result.text.endswith(f"via '{actions[pressed]}'")
    assert result.effect is None
    assert sent(desk) == [("DoAction", (pressed,))]


@pytest.mark.parametrize("role", [at.ROLE_LIST_ITEM, at.ROLE_TABLE_CELL, at.ROLE_LABEL])
@pytest.mark.parametrize("toolkit", [GTK3, CHROMIUM])
def test_a_row_or_a_cell_is_not_taken_for_a_tab(
    new_desk: NewDesk, toolkit: tuple[str, str], role: int
) -> None:
    desk = new_desk(objects=naming("dodefault", "switch", role=role), toolkit=toolkit)
    result = press(desk)
    assert not result.ok and "advertises no action" in result.text
    assert sent(desk) == []


@pytest.mark.parametrize("name", ["check", "uncheck", "cycle"])
@pytest.mark.parametrize("role", [at.ROLE_CHECK_BOX, at.ROLE_RADIO_BUTTON, at.ROLE_TOGGLE_BUTTON])
@pytest.mark.parametrize("toolkit", [CHROMIUM, GECKO], ids=["Chromium", "Firefox"])
def test_a_check_box_of_a_page_is_pressed_by_the_name_it_gives(
    new_desk: NewDesk, toolkit: tuple[str, str], role: int, name: str
) -> None:
    desk = new_desk(objects=naming("showcontextmenu", name, role=role), toolkit=toolkit)
    assert desk.rec("Page 2").actions == ("press",)
    result = press(desk)
    assert result.ok, result.text
    assert result.text == f"pressed element {desk.rec('Page 2').index} via '{name}'"
    assert sent(desk) == [("DoAction", (1,))]


# ---------------------------------------------------------------------------
# A part that is greyed out
# ---------------------------------------------------------------------------


def refused(desk: Desk, result: DriverResult, noun: str) -> None:
    """*result* says that the part is disabled and that nothing was sent, and nothing was."""
    rec: ElementRec = desk.rec("Page 2")
    assert result == disabled_target.refusal(desk.app, rec, f"the {noun}")
    assert sent(desk) == []


@pytest.mark.parametrize(
    ("toolkit", "role", "actions"),
    [
        (GTK3, at.ROLE_PUSH_BUTTON, ("click",)),
        (GTK3, at.ROLE_TOGGLE_BUTTON, ("toggle",)),
        (GTK3, at.ROLE_COMBO_BOX, ("press",)),
        (GTK3, at.ROLE_PAGE_TAB, ()),
        (GTK4, at.ROLE_PUSH_BUTTON, ("click",)),
        (QT5, at.ROLE_PUSH_BUTTON, ("press",)),
        (QT5, at.ROLE_PAGE_TAB, ("press",)),
        (GECKO, at.ROLE_LINK, ("jump",)),
        (GECKO, at.ROLE_CHECK_BOX, ("check",)),
        (GECKO, at.ROLE_PAGE_TAB, ("switch",)),
        (CHROMIUM, at.ROLE_PAGE_TAB, ("dodefault",)),
    ],
    ids=[
        *("GTK 3 button", "GTK 3 switch", "GTK 3 combo box", "GTK 3 tab"),
        *("GTK 4 button", "Qt button", "Qt tab"),
        *("Firefox link", "Firefox check box", "Firefox tab", "Chromium tab"),
    ],
)
def test_a_part_that_turned_grey_since_the_look_is_not_pressed(
    new_desk: NewDesk, toolkit: tuple[str, str], role: int, actions: tuple[str, ...]
) -> None:
    # The app answers True to the action and does nothing, and a GTK 3 list opens its tab.
    desk = new_desk(objects=naming(*actions, role=role), toolkit=toolkit)
    assert desk.rec("Page 2").enabled
    desk.node(SECOND).states -= ON
    refused(desk, press(desk), "press")


@pytest.mark.parametrize(
    ("action", "name", "noun"),
    [
        ("press", "click", "press"),
        ("toggle", "toggle", "toggle"),
        ("select", "select", "selection"),
        ("expand", "expand or contract", "expansion"),
        ("collapse", "collapse", "collapse"),
    ],
)
def test_no_action_operates_a_part_that_is_greyed_out(
    new_desk: NewDesk, action: str, name: str, noun: str
) -> None:
    objects = naming(name, role=at.ROLE_TREE_ITEM)
    objects[SECOND].states |= {at.STATE_EXPANDABLE} if action == "expand" else set()
    objects[SECOND].states |= {at.STATE_EXPANDED} if action == "collapse" else set()
    desk = new_desk(objects=objects)
    rec = desk.rec("Page 2")
    desk.node(SECOND).states -= ON
    desk.bus.calls.clear()
    refused(desk, desk.backend.perform_action(desk.app, rec, action), noun)


def test_the_menu_of_a_part_that_is_greyed_out_opens(new_desk: NewDesk) -> None:
    objects = naming("dodefault", "showcontextmenu", role=at.ROLE_PUSH_BUTTON)
    objects[SECOND].states -= ON
    desk = new_desk(objects=objects, toolkit=CHROMIUM)
    result = press(desk, button=MOUSE_BUTTON_RIGHT)
    assert result.ok, result.text
    assert sent(desk) == [("DoAction", (1,))]


@pytest.mark.parametrize("says", sorted(ON))
def test_one_word_that_a_part_is_on_is_enough(new_desk: NewDesk, says: int) -> None:
    objects = naming("click", role=at.ROLE_PUSH_BUTTON)
    objects[SECOND].states -= ON - {says}
    desk = new_desk(objects=objects, toolkit=GTK4)
    result = press(desk)
    assert result.ok, result.text
    assert sent(desk) == [("DoAction", (0,))]


#: What a read-only part of a browser page is, and how it names its press.
READ_ONLY_PARTS = pytest.mark.parametrize(
    ("role", "name"),
    [(at.ROLE_COMBO_BOX, "open"), (at.ROLE_COMBO_BOX, "activate"), (at.ROLE_CHECK_BOX, "check")],
)


@READ_ONLY_PARTS
@pytest.mark.parametrize("toolkit", [CHROMIUM, ("Other", "3.1")], ids=["Chromium", "unknown"])
def test_a_part_that_says_read_only_in_place_of_being_on_is_pressed(
    new_desk: NewDesk, toolkit: tuple[str, str], role: int, name: str
) -> None:
    # A select box without a search field, or a control that its page calls read-only.
    objects = naming("showcontextmenu", name, role=role)
    objects[SECOND].states ^= ON | {at.STATE_READ_ONLY}
    desk = new_desk(objects=objects, toolkit=toolkit)
    assert desk.rec("Page 2").enabled, "the tree calls it disabled"
    result = press(desk)
    assert result.ok, result.text
    assert result.text == f"pressed element {desk.rec('Page 2').index} via '{name}'"
    assert sent(desk) == [("DoAction", (1,))]


@READ_ONLY_PARTS
@pytest.mark.parametrize("toolkit", [GECKO, GTK4, QT5], ids=["Firefox", "GTK 4", "Qt"])
@pytest.mark.parametrize("on", [True, False], ids=["on", "greyed out"])
def test_where_read_only_stands_beside_being_on_a_part_that_is_off_is_refused(
    new_desk: NewDesk, toolkit: tuple[str, str], role: int, name: str, on: bool
) -> None:
    objects = naming(name, role=role)
    objects[SECOND].states |= {at.STATE_READ_ONLY}
    objects[SECOND].states -= frozenset() if on else ON
    desk = new_desk(objects=objects, toolkit=toolkit)
    assert desk.rec("Page 2").enabled is on
    result = press(desk)
    if on:
        assert result.ok, result.text
        assert sent(desk) == [("DoAction", (0,))]
    else:
        refused(desk, result, "press")


@pytest.mark.parametrize("actions", [(), ("click",)], ids=["by its list", "by its name"])
def test_a_tab_whose_states_were_not_read_is_not_called_greyed_out(
    new_desk: NewDesk, actions: tuple[str, ...]
) -> None:
    desk = new_desk(objects=naming(*actions))
    desk.rec("Page 2")
    desk.node(SECOND).overrides["GetState"] = FAILED
    result = press(desk)
    assert result.ok, result.text
    assert len(sent(desk)) == 1


def test_a_part_that_names_no_press_is_not_called_disabled(new_desk: NewDesk) -> None:
    # Nothing would be sent to it, and the reply for that case names the other ways to press.
    objects = naming("tap", role=at.ROLE_LABEL)
    objects[SECOND].states -= ON
    desk = new_desk(objects=objects, toolkit=("Other", "3.1"))
    result = press(desk)
    assert not result.ok and "advertises no action" in result.text
    assert sent(desk) == []
