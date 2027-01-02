"""A web page that is on the screen and that its browser does not list.

A browser draws a page before it lists the parts of it. And while a dialog of Chromium or its search
bar has the focus, its window lists nothing else, with the page in view behind it. A password field
can be on the screen in both cases, and no walk finds it. :func:`window` builds such windows with
the answers that the browsers give, and each test takes the driver's whole way from the walk to the
picture.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from computer_use_atspi_fake import ACC, COMP, FAILED, GTK3, HANG, SHOWN, TEXT, FakeAccessible
from test_computer_use_linux_driver import BUS, CALC, CALC_BOUNDS, FRAME, Desk
from test_computer_use_linux_scrolled_page import (
    CHROMIUM,
    GECKO,
    JPEG,
    NO_ANSWER,
    NOT_LISTED,
    NewDesk,
    _no_flatpak,
    captured,
    new_desk,
    questions,
    read,
    render,
    typed,
    web_page,
)

from conftest import requires_symlinks
from kiro_crew import dbus_wire
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import floors, live_source, walk_stop, x11_capture
from kiro_crew.computer_use.types import (
    IMAGE_OMITTED_NOTES,
    OMITTED_MINIMIZED,
    TREE_COMPLETE_CLAIM,
    SnapshotRequest,
)
from kiro_crew.dbus_client import Call

__all__ = ["_no_flatpak", "captured", "new_desk"]
#: The desktop of every test has a /proc, in which a link names the program of each app.
pytestmark = requires_symlinks

#: The place for a page in a window of Firefox, and for a frame in a page of both browsers.
PLACE = 28
PAGE, WORDS, FIELD, HIDDEN = (
    at.ROLE_DOCUMENT_WEB,
    at.ROLE_LABEL,
    at.ROLE_ENTRY,
    at.ROLE_PASSWORD_TEXT,
)
#: A part and the parts below it: its role, and then theirs.
Part = tuple[Any, ...]
TABS: Part = (at.ROLE_PAGE_TAB_LIST, (at.ROLE_PAGE_TAB,))
FORM: Part = (PAGE, (WORDS,), (at.ROLE_PUSH_BUTTON,))
NOT_READ = "the web page of this window, or a frame in it, is not listed or has nothing in it"
IT_IS_MINIMIZED = IMAGE_OMITTED_NOTES[OMITTED_MINIMIZED].replace(TREE_COMPLETE_CLAIM, "")
HOME = "https://shop.example/"
#: The function that takes a picture, before a test puts another one in its place.
CAPTURE = x11_capture.capture_window


def window(*parts: Part, role: int = at.ROLE_FRAME) -> dict[str, FakeAccessible]:
    """A window with *parts* in it. The first one is at ``/f/0``, the second part below that one at
    ``/f/0/1``, and so on."""
    objects: dict[str, FakeAccessible] = {}

    def put(path: str, part: Part) -> None:
        below = [f"{path}/{place}" for place in range(len(part) - 1)]
        objects[path] = FakeAccessible(
            role=part[0], children=below, interfaces=[ACC, COMP, TEXT], extents=CALC_BOUNDS
        )
        for child, held in zip(below, part[1:], strict=True):
            put(child, held)

    put("/f", (role, *parts))
    objects[FRAME] = objects.pop("/f")
    objects[FRAME].name = "Calculator"
    return objects


Toolkit = tuple[str, str] | None
Window = tuple[Toolkit, dict[str, FakeAccessible]]
#: Windows that can show a page which is not in their tree.
UNREAD: dict[str, Callable[[], Window]] = {
    "chromium lists no page yet": lambda: (CHROMIUM, window(TABS)),
    "the page of chromium has no parts yet": lambda: (CHROMIUM, window(TABS, (PAGE,))),
    "the search bar of chromium": lambda: (CHROMIUM, window((at.ROLE_FRAME, (FIELD,)))),
    "an alert of chromium": lambda: (CHROMIUM, window((at.ROLE_DIALOG, (WORDS,)))),
    "a warning of chromium": lambda: (CHROMIUM, window((at.ROLE_ALERT, (WORDS,)))),
    "the print dialog of chromium, a page itself": lambda: (
        CHROMIUM,
        window((at.ROLE_DIALOG, (at.ROLE_PANEL, FORM))),
    ),
    "the place for the page of firefox is empty": lambda: (GECKO, window(TABS, (PLACE,))),
    "the page of firefox has no parts yet": lambda: (GECKO, window(TABS, (PLACE, (PAGE,)))),
    "a frame in a page of chromium": lambda: (
        CHROMIUM,
        window(TABS, (PAGE, (WORDS,), (PLACE,))),
    ),
    "a frame in a page of firefox": lambda: (
        GECKO,
        window(TABS, (PLACE, (PAGE, (WORDS,), (PLACE,)))),
    ),
    "the page of a frame in chromium has no parts yet": lambda: (
        CHROMIUM,
        window(TABS, (PAGE, (WORDS,), (PLACE, (PAGE,)))),
    ),
    "the page of a frame in firefox has no parts yet": lambda: (
        GECKO,
        window(TABS, (PLACE, (PAGE, (WORDS,), (PLACE, (PAGE,))))),
    ),
    "a browser that does not give its name": lambda: (None, window(TABS, (PLACE,))),
    "an app that does not say whether it is chromium": lambda: (None, window(TABS, (WORDS,))),
}
#: Windows whose page was read, and windows that have none.
KEPT: dict[str, Callable[[], Window]] = {
    "a page of chromium": lambda: (CHROMIUM, window(TABS, FORM)),
    "a page of firefox": lambda: (GECKO, window(TABS, (PLACE, FORM))),
    "two pages side by side": lambda: (CHROMIUM, window(TABS, FORM, FORM)),
    "a page beside the search bar": lambda: (
        CHROMIUM,
        window(TABS, FORM, (at.ROLE_FRAME, (FIELD,))),
    ),
    "a frame with its page": lambda: (CHROMIUM, window(TABS, (PAGE, (PLACE, FORM)))),
    "a window of firefox that is for no page": lambda: (GECKO, window(TABS, (WORDS,))),
    "a dialog window of chromium": lambda: (CHROMIUM, window((WORDS,), role=at.ROLE_DIALOG)),
    "chromium without accessibility for its pages": lambda: (CHROMIUM, window()),
    "an empty document of another toolkit": lambda: (GTK3, window(TABS, (PAGE,), (PLACE,))),
    "an app that says it has no name": lambda: (("", ""), window(TABS, (WORDS,))),
    "an app that does not give its name and lists its window alone": lambda: (None, window()),
}


@pytest.mark.parametrize("kind", UNREAD)
def test_no_picture_of_a_window_whose_page_was_not_read(
    new_desk: NewDesk, captured: list[int], kind: str
) -> None:
    toolkit, objects = UNREAD[kind]()
    snap = read(new_desk(objects=objects, toolkit=toolkit))
    assert (snap.image_jpeg, snap.has_secure, snap.truncated) == (b"", False, True)
    assert snap.walk_stop == walk_stop.NO_PAGE
    reply = render(snap)
    assert NOT_READ in reply
    assert "read the window again" in reply
    assert "Screenshot suppressed: the accessibility tree was truncated" in reply
    assert TREE_COMPLETE_CLAIM not in reply
    assert captured == []


@pytest.mark.parametrize("kind", KEPT)
def test_a_window_whose_page_was_read_keeps_its_picture(new_desk: NewDesk, kind: str) -> None:
    toolkit, objects = KEPT[kind]()
    snap = read(new_desk(objects=objects, toolkit=toolkit))
    assert (snap.image_jpeg, snap.walk_stop, snap.truncated) == (JPEG, "", False)
    assert NOT_READ not in render(snap)


@pytest.mark.parametrize(("toolkit", "kept"), [(GTK3, True), (CHROMIUM, False)], ids=["gtk", "it"])
def test_an_app_that_did_not_give_its_name_is_asked_for_it_again(
    new_desk: NewDesk, toolkit: tuple[str, str], kept: bool
) -> None:
    desk = new_desk(objects=window(TABS, (WORDS,)), toolkit=None)
    at_the_first(desk, "GetExtents", lambda desk: setattr(desk.bus.apps[BUS], "toolkit", toolkit))
    assert bool(read(desk).image_jpeg) is kept


@pytest.mark.parametrize(
    ("text", "kept"), [("It works!", True), ("", False)], ids=["words", "nothing"]
)
def test_a_page_of_words_alone_was_read_too(new_desk: NewDesk, text: str, kept: bool) -> None:
    # Firefox lists no part for them, and the words are the page's own text.
    objects = window(TABS, (PLACE, (PAGE,)))
    objects["/f/1/0"].text = text
    snap = read(new_desk(objects=objects, toolkit=GECKO))
    assert bool(snap.image_jpeg) is kept


@pytest.mark.parametrize("address", ["about:blank", "about:srcdoc", HOME, ""])
@pytest.mark.parametrize("inside", [False, True], ids=["alone", "in a frame"])
@pytest.mark.parametrize("toolkit", [CHROMIUM, GECKO], ids=["chromium", "firefox"])
def test_no_picture_of_an_empty_page_whatever_its_address_is(
    new_desk: NewDesk, captured: list[int], toolkit: tuple[str, str], inside: bool, address: str
) -> None:
    """A script can write a form into a blank page, and its address stays `about:blank`."""
    page: Part = (PAGE, (WORDS,), (PLACE, (PAGE,))) if inside else (PAGE,)
    objects = window(TABS, page)
    objects["/f/1/1/0" if inside else "/f/1"].overrides["GetAttributeValue"] = ("s", (address,))
    snap = read(new_desk(objects=objects, toolkit=toolkit))
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE


@pytest.mark.parametrize("text", ["", "\ufffc\ufffc"], ids=["no text", "a place for each part"])
def test_no_picture_of_a_page_that_counts_its_parts_and_lists_none(
    new_desk: NewDesk, captured: list[int], text: str
) -> None:
    objects = window(TABS, (PAGE,))
    objects["/f/1"].child_count, objects["/f/1"].text = 2, text
    snap = read(new_desk(objects=objects, toolkit=CHROMIUM))
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE


@pytest.mark.parametrize(
    ("away", "kept"), [("/f/1/0", True), ("/f/1/1/0", False)], ids=["a part", "a page in a frame"]
)
def test_a_page_is_read_when_its_parts_are_out_of_view_and_a_frame_shows_its_page(
    new_desk: NewDesk, away: str, kept: bool
) -> None:
    page: Part = (PAGE, (WORDS,)) if kept else (PAGE, (WORDS,), (PLACE, (PAGE, (WORDS,))))
    objects = window(TABS, page)
    objects[away].states = SHOWN - {at.STATE_SHOWING}
    snap = read(new_desk(objects=objects, toolkit=CHROMIUM))
    assert bool(snap.image_jpeg) is kept
    assert snap.walk_stop == ("" if kept else walk_stop.NO_PAGE)


#: Places of a frame in a page that is at ``CALC_BOUNDS``.
LEFT, TOP, _, HIGH = CALC_BOUNDS
SPOTS = {
    "as large as one pixel": (LEFT + 9, TOP + 9, 1, 1),
    "without a size": (LEFT + 9, TOP + 9, 0, 0),
    "below the page": (LEFT, TOP + HIGH, 300, 60),
    "not known yet": (-1, -1, -1, -1),
}


@pytest.mark.parametrize("spot", SPOTS.values(), ids=list(SPOTS))
@pytest.mark.parametrize("holds", [(), ((PLACE,),)], ids=["nothing", "a frame without a page"])
def test_no_picture_of_an_empty_page_wherever_it_is_and_however_small(
    new_desk: NewDesk, captured: list[int], holds: tuple[Part, ...], spot: tuple[int, int, int, int]
) -> None:
    """A script can move its frame or make it larger, and the browser says so later.

    Firefox says of the page in a frame that was scrolled away that it is on the screen, and
    Chromium does for a frame without a size."""
    objects = window(TABS, (PAGE, (WORDS,), (PLACE, (PAGE, *holds))))
    objects["/f/1/1"].states = SHOWN - {at.STATE_SHOWING}
    for path in objects.keys() & {"/f/1/1", "/f/1/1/0", "/f/1/1/0/0"}:
        objects[path].extents = spot
    snap = read(new_desk(objects=objects, toolkit=GECKO))
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE


@pytest.mark.parametrize(
    ("toolkit", "page"), [(CHROMIUM, FORM), (GECKO, (PLACE, FORM))], ids=["chromium", "firefox"]
)
def test_a_minimized_browser_is_told_as_minimized(
    new_desk: NewDesk, monkeypatch: pytest.MonkeyPatch, toolkit: tuple[str, str], page: Part
) -> None:
    """It says of none of its parts that it is in view, so its tree is not complete, but what its
    picture waits for is the window."""
    monkeypatch.setattr(x11_capture, "capture_window", CAPTURE)
    objects = window(TABS, page)
    for part in objects.values():
        part.states = SHOWN - {at.STATE_SHOWING}
    desk = new_desk(objects=objects, toolkit=toolkit)
    hidden = desk.display.atom("_NET_WM_STATE_HIDDEN")
    desk.display.set_property(CALC, "_NET_WM_STATE", "ATOM", 32, [hidden])
    snap = read(desk)
    assert (snap.image_jpeg, snap.image_omitted) == (b"", OMITTED_MINIMIZED)
    assert (snap.walk_stop, snap.truncated) == (walk_stop.MINIMIZED, True)
    reply = render(snap)
    assert IT_IS_MINIMIZED in reply and "it is minimized, and its app lists only what is" in reply
    assert "truncated" not in reply and TREE_COMPLETE_CLAIM not in reply
    assert floors.live_hold_reason(snap) == live_source.REASON_MINIMIZED
    assert not floors.screenshot_permitted(snap), "its walk would serve the next live frame"


def test_a_minimized_window_is_told_as_minimized_when_its_walk_was_cut_too(
    new_desk: NewDesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A larger budget gives it no pixels."""
    monkeypatch.setattr(x11_capture, "capture_window", CAPTURE)
    desk = new_desk(objects=window(TABS, (WORDS,)))
    hidden = desk.display.atom("_NET_WM_STATE_HIDDEN")
    desk.display.set_property(CALC, "_NET_WM_STATE", "ATOM", 32, [hidden])
    snap = read(desk, SnapshotRequest(want_image=True, max_nodes=2))
    assert (snap.truncated, snap.image_omitted) == (True, OMITTED_MINIMIZED)
    reply = render(snap)
    assert IT_IS_MINIMIZED in reply and "Screenshot suppressed" not in reply
    assert "tree truncated at 2 nodes" in reply and TREE_COMPLETE_CLAIM not in reply
    assert floors.live_hold_reason(snap) == live_source.REASON_MINIMIZED


def test_the_number_of_the_role_is_the_one_of_an_internal_frame() -> None:
    assert at.ROLE_NAMES[PLACE] == "internal frame"


# ---------------------------------------------------------------------------
# What happens while the walk runs
# ---------------------------------------------------------------------------


def goes_behind(desk: Desk) -> None:  # another tab is in front
    desk.node("/f/1").states.discard(at.STATE_SHOWING)


def loses_its_page(desk: Desk) -> None:
    desk.node("/f/1").children.clear()


def loses_its_parts(desk: Desk) -> None:  # and is still the page on the screen
    desk.node("/f/1/0").children.clear()


def gets(desk: Desk, holder: str, *roles: int) -> None:
    """A new part below *holder*, and the next one of *roles* inside it."""
    for place, role in enumerate(roles):
        path = f"/new{place}"
        desk.bus.apps[BUS].objects[path] = FakeAccessible(role=role)
        desk.node(holder).children.append(path)
        holder = path


def gets_another_page(desk: Desk) -> None:
    loses_its_page(desk)
    gets(desk, "/f/1", PAGE, WORDS)


def gets_a_page_beside(desk: Desk) -> None:  # the browser shows two at once
    gets(desk, FRAME, PAGE, WORDS)


def gets_a_frame(desk: Desk) -> None:
    gets(desk, "/f/1/0", PLACE)


def gets_a_password_field(desk: Desk) -> None:
    gets(desk, "/f/1/0", HIDDEN)


def gets_a_password_field_beside(desk: Desk) -> None:
    gets(desk, FRAME, PAGE, HIDDEN)


def at_the_first(desk: Desk, member: str, change: Callable[[Desk], None], *, turn: int = 1) -> None:
    """*change* happens once, right before the app answers the first *member*, or the one at
    *turn*."""
    left = [turn]

    def watch(call: Call) -> None:
        if call.member == member:
            left[0] -= 1
            if not left[0]:
                change(desk)

    desk.bus.on_call = watch


@pytest.mark.parametrize(
    ("change", "secure"),
    [
        (goes_behind, False),
        (loses_its_page, False),
        (loses_its_parts, False),
        (gets_another_page, False),
        (gets_a_page_beside, False),
        (gets_a_frame, False),
        (gets_a_password_field, True),
        (gets_a_password_field_beside, True),
    ],
)
def test_no_picture_of_a_page_that_changes_after_the_walk_has_passed_it(
    new_desk: NewDesk, captured: list[int], change: Callable[[Desk], None], secure: bool
) -> None:
    desk = new_desk(objects=window(TABS, (PLACE, FORM)), toolkit=GECKO)
    # The places of the parts are asked for once the walk knows all of them.
    at_the_first(desk, "GetExtents", change)
    snap = read(desk)
    assert captured == []
    assert (snap.walk_stop, snap.has_secure) == (walk_stop.NO_PAGE, secure)


def gets_a_frame_with_its_page(desk: Desk) -> None:
    gets(desk, "/f/1/0", PLACE, PAGE, WORDS)


def gets_it_in_a_new_part(desk: Desk) -> None:
    gets(desk, "/f/1/0", at.ROLE_PANEL, PLACE, PAGE, WORDS)


def shows_what_was_out_of_view(desk: Desk) -> None:
    for path, part in desk.bus.apps[BUS].objects.items():
        if path.startswith("/f/1/0/1"):
            part.states = set(SHOWN)


@pytest.mark.parametrize(
    "change",
    [
        gets_a_page_beside,
        gets_a_frame_with_its_page,
        gets_it_in_a_new_part,
        shows_what_was_out_of_view,
    ],
)
@pytest.mark.parametrize("toolkit", [CHROMIUM, GECKO], ids=["chromium", "firefox"])
def test_no_picture_of_a_frame_that_comes_before_the_browser_looks_for_itself(
    new_desk: NewDesk,
    captured: list[int],
    toolkit: tuple[str, str],
    change: Callable[[Desk], None],
) -> None:
    """A browser whose page has parts out of view is asked for all that it shows, and names it too,
    but the walk had passed its place."""
    objects = window(TABS, (PLACE, (PAGE, (WORDS,), (at.ROLE_PANEL, (PLACE, FORM)))))
    for path, part in objects.items():
        if path.startswith("/f/1/0/1"):
            part.states = SHOWN - {at.STATE_SHOWING}
    desk = new_desk(objects=objects, toolkit=toolkit)
    at_the_first(desk, "GetMatches", change)
    snap = read(desk)
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE


@pytest.mark.parametrize("text", ["", "One moment"], ids=["nothing", "words"])
@pytest.mark.parametrize("toolkit", [CHROMIUM, GECKO], ids=["chromium", "firefox"])
def test_no_picture_of_a_page_that_has_lost_its_parts_as_the_window_names_it(
    new_desk: NewDesk, captured: list[int], toolkit: tuple[str, str], text: str
) -> None:
    """What comes in their place can be on the screen before the browser lists it."""
    desk = new_desk(objects=window(TABS, (PLACE, FORM)), toolkit=toolkit)

    def change(desk: Desk) -> None:
        loses_its_parts(desk)
        desk.node("/f/1/0").text = text

    at_the_first(desk, "GetMatches", change)
    snap = read(desk)
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE


def loses_its_words(desk: Desk) -> None:
    desk.node("/f/1/0").text = ""


def does_not_say_how_much_it_holds(desk: Desk) -> None:
    desk.node("/f/1/0").overrides["Get:CharacterCount"] = FAILED


@pytest.mark.parametrize("change", [loses_its_words, does_not_say_how_much_it_holds])
def test_no_picture_of_a_page_of_words_that_are_gone_after_the_walk(
    new_desk: NewDesk, captured: list[int], change: Callable[[Desk], None]
) -> None:
    objects = window(TABS, (PLACE, (PAGE,)))
    objects["/f/1/0"].text = "One moment"
    desk = new_desk(objects=objects, toolkit=GECKO)
    at_the_first(desk, "GetExtents", change)
    snap = read(desk)
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE


def test_a_field_that_comes_by_now_is_not_taken_for_words_of_an_empty_page(
    new_desk: NewDesk, captured: list[int]
) -> None:
    """A page counts each of its parts as one of its characters."""
    desk = new_desk(objects=window(TABS, (PLACE, (PAGE,))), toolkit=GECKO)
    asked: list[str] = []

    def comes(call: Call) -> None:
        asked.append(call.member)
        if "GetMatches" in asked and "CharacterCount" in call.args and not desk.node("/f/1/0").text:
            gets_a_password_field(desk)
            desk.node("/f/1/0").text = "\ufffc"

    desk.bus.on_call = comes
    snap = read(desk)
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE


def hides_its_text(desk: Desk, path: str) -> None:
    desk.node(path).role = HIDDEN


def test_a_listed_field_that_hides_its_text_at_the_last_question_keeps_none_of_it(
    new_desk: NewDesk, captured: list[int]
) -> None:
    objects = window(TABS, (PAGE, (FIELD,), (FIELD,)))
    objects["/f/1/0"] = field = typed("quiet harbour", at.STATE_FOCUSED)
    objects["/f/1/1"] = typed("ada")
    field.selection = (0, len("quiet"))
    desk = new_desk(objects=objects, toolkit=CHROMIUM)
    at_the_first(desk, "GetMatches", lambda desk: hides_its_text(desk, "/f/1/0"))
    snap = read(desk)
    assert captured == []
    assert snap.has_secure
    assert (snap.selected_text, snap.selected_from) == ("", "")
    reply = render(snap)
    assert "quiet" not in reply and "harbour" not in reply
    assert "ada" in reply  # the field beside it keeps its own


@pytest.mark.parametrize("by_then", ["hides its text", "does not say what it is"])
def test_no_picture_when_a_field_that_was_named_before_changes_at_the_last_question(
    new_desk: NewDesk, captured: list[int], by_then: str
) -> None:
    """In a dialog that stays in its place while the part that holds it was scrolled away."""
    desk = new_desk(objects=web_page(field=FIELD), toolkit=CHROMIUM)
    field = next(path for path, part in desk.bus.apps[BUS].objects.items() if part.role == FIELD)

    def change(desk: Desk) -> None:
        hides_its_text(desk, field)
        if by_then != "hides its text":
            desk.node(field).overrides["GetRole"] = HANG

    at_the_first(desk, "GetMatches", change, turn=2)
    snap = read(desk)
    assert captured == []
    assert snap.has_secure is (by_then == "hides its text")
    assert snap.walk_stop == walk_stop.NO_PAGE


#: A frame that is part of a dialog in front of a page: what is in it, its text, and whether it was
#: read.
IN_A_DIALOG: dict[str, tuple[tuple[int, ...], str, bool]] = {
    "a page with parts": ((PAGE, WORDS), "", True),
    "a page of words alone": ((PAGE,), "It works!", True),
    "a page without parts": ((PAGE,), "", False),
    "no page yet": ((), "", False),
}


@pytest.mark.parametrize("toolkit", [CHROMIUM, GECKO], ids=["chromium", "firefox"])
@pytest.mark.parametrize("kind", IN_A_DIALOG)
def test_a_frame_in_a_part_that_was_scrolled_away_is_held_to_the_same_rule(
    new_desk: NewDesk, captured: list[int], kind: str, toolkit: tuple[str, str]
) -> None:
    held, text, kept = IN_A_DIALOG[kind]
    desk = new_desk(objects=web_page(field=FIELD), toolkit=toolkit)
    gets(desk, "/dialog", PLACE, *held)
    if held:
        desk.node("/new1").interfaces, desk.node("/new1").text = [ACC, COMP, TEXT], text
    snap = read(desk)
    assert (len(captured), snap.truncated) == (kept, True)
    assert (NOT_LISTED if kept else NOT_READ) in render(snap)


@pytest.mark.parametrize("path", ["/new0", "/dialog"], ids=["the frame", "what it lies in"])
@pytest.mark.parametrize(
    "answer",
    [
        FAILED,
        ("v", (dbus_wire.Variant("(so)", (BUS, at.NULL_PATH)),)),
        ("v", (dbus_wire.Variant("(so)", (":1.99", "/header")),)),
        ("v", (dbus_wire.Variant("(so)", (BUS, "/new0")),)),
    ],
    ids=["no answer", "nothing", "a part of another app", "a part below itself"],
)
def test_no_picture_when_such_a_frame_does_not_say_what_it_is_in(
    new_desk: NewDesk, captured: list[int], answer: Any, path: str
) -> None:
    """It can be in a part that the walk went into."""
    desk = new_desk(objects=web_page(field=FIELD), toolkit=CHROMIUM)
    gets(desk, "/dialog", PLACE, PAGE, WORDS)
    desk.node(path).overrides["Get:Parent"] = answer
    snap = read(desk)
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE
    assert ":1.99" not in {bus for bus, *_ in desk.bus.calls}, "a part of another app was asked"


@pytest.mark.parametrize(
    "states", [SHOWN, {at.STATE_DEFUNCT}, None], ids=["in view", "gone", "does not say"]
)
@pytest.mark.parametrize("toolkit", [CHROMIUM, GECKO], ids=["chromium", "firefox"])
def test_no_picture_when_the_part_around_such_a_frame_is_not_out_of_view_by_the_last_question(
    new_desk: NewDesk, captured: list[int], toolkit: tuple[str, str], states: set[int] | None
) -> None:
    desk = new_desk(objects=web_page(field=FIELD), toolkit=toolkit)
    gets(desk, "/dialog", PLACE, PAGE, WORDS)

    def change(desk: Desk) -> None:
        if states is None:
            desk.node("/header").overrides["GetState"] = FAILED
        else:
            desk.node("/header").states = set(states)

    at_the_first(desk, "GetMatches", change, turn=2)
    snap = read(desk)
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE


@pytest.mark.parametrize("toolkit", [CHROMIUM, GECKO], ids=["chromium", "firefox"])
def test_no_picture_when_such_a_frame_holds_a_page_that_is_not_on_the_screen(
    new_desk: NewDesk, captured: list[int], toolkit: tuple[str, str]
) -> None:
    desk = new_desk(objects=web_page(field=FIELD), toolkit=toolkit)
    gets(desk, "/dialog", PLACE, PAGE, WORDS)
    frame = desk.node("/new0")
    frame.interfaces, frame.text = [ACC, COMP, TEXT], "\ufffc"  # a character for what it holds
    desk.node("/new1").states = SHOWN - {at.STATE_SHOWING}
    snap = read(desk)
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE


# ---------------------------------------------------------------------------
# What is asked
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("answer", NO_ANSWER.values(), ids=list(NO_ANSWER))
def test_no_picture_when_the_browser_does_not_say_what_it_shows_by_now(
    new_desk: NewDesk, captured: list[int], answer: Any
) -> None:
    objects = window(TABS, FORM)
    objects[FRAME].overrides["GetMatches"] = answer
    desk = new_desk(objects=objects, toolkit=CHROMIUM)
    snap = read(desk)
    assert captured == []
    assert snap.walk_stop == walk_stop.NO_PAGE
    assert ":1.99" not in {bus for bus, *_ in desk.bus.calls}, "a part of another app was asked"


@pytest.mark.parametrize(
    ("toolkit", "parts", "asked"),
    [
        (CHROMIUM, (TABS, FORM), 1),
        (CHROMIUM, (TABS, (PAGE, (PLACE, FORM), (PLACE, FORM))), 1),
        (CHROMIUM, (TABS, FORM, FORM), 1),
        (GECKO, (TABS, (PLACE, FORM)), 1),
        (GECKO, (TABS, (WORDS,)), 0),
        (CHROMIUM, (TABS,), 0),
        (CHROMIUM, (TABS, (PAGE, (HIDDEN,))), 0),
        (GTK3, (TABS, FORM), 0),
    ],
    ids=[
        "a page",
        "a page with frames",
        "two pages",
        "a page of firefox",
        "no place for a page",
        "no page yet",
        "a password field",
        "another toolkit",
    ],
)
def test_a_window_with_a_page_is_asked_once_and_no_other_one(
    new_desk: NewDesk, toolkit: tuple[str, str], parts: tuple[Part, ...], asked: int
) -> None:
    desk = new_desk(objects=window(*parts), toolkit=toolkit)
    read(desk)
    assert questions(desk) == asked


def test_a_walk_that_was_cut_is_told_as_cut(new_desk: NewDesk, captured: list[int]) -> None:
    desk = new_desk(objects=window(TABS, (PLACE, FORM)), toolkit=GECKO)
    snap = read(desk, SnapshotRequest(want_image=True, max_nodes=2))
    assert snap.truncated and NOT_READ not in render(snap)
    assert questions(desk) == 0 and captured == []


def test_an_empty_page_in_another_tab_does_not_count(new_desk: NewDesk) -> None:
    objects = window(TABS, (PLACE, FORM), (PLACE,))
    objects["/f/2"].states = SHOWN - {at.STATE_SHOWING}
    snap = read(new_desk(objects=objects, toolkit=GECKO))
    assert snap.image_jpeg == JPEG
    assert NOT_READ not in render(snap)
