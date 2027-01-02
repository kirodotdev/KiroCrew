"""What is open and selected in the window while a desktop agent's call waits for its turn.

A toolbar's Delete names no row: it acts on the selected one, in the page that is open. So such a
press goes on only while the window has the same title and the same rows and text are selected,
whoever did something there since: the person, or another call of the agent. What is written in a
field is held to the title and the rows too, as the next contact has a field of the same name, and
to what is selected in the field itself, as it would go over that. Once the person did something
there it is for the text that the field held, too, and what sends or deletes for the text of every
field. A scroll, a click in a field, and a click that chooses a row itself are held to none of it.

They can also come to an app that is behind, select something there and go back to their own. What
is selected is then read alone, and the window only when that is something else.
"""

from __future__ import annotations

from dataclasses import replace
from itertools import chain
from typing import Any, Callable

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from computer_use_desktop_agent_helpers import (  # noqa: F401 -- fixtures are requested by name
    DESK,
    FILES,
    Person,
    _calls,
    _get_state,
    _read_and_run,
    clock_fixture,
    fake_fixture,
    held_fixture,
    idle_fixture,
    keystone_fixture,
    person_fixture,
)

from kiro_crew.computer_use import desktop_agent, served_call, tools
from kiro_crew.computer_use.desktop_agent.hold import POINT_OLD
from kiro_crew.computer_use.types import ComputerUseError, DriverResult
from kiro_crew.computer_use.what_changed import READ_ALL
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FAKE_WINDOW_BOUNDS,
    FakeNode,
    _walk,
)

SELECTED = ("selected",)


def _mail(
    fake: Any,
    names: str,
    picked: str = "",
    *,
    ticks: str = "",
    page: bool = True,
    own: bool = False,
    title: str = "Mail",
    focus: str = "",
    typed: str = "",
    button: str = "Delete",
) -> None:
    """Fake Files as a mail window: a toolbar, two tabs, and a row for each of *names*. Those at the
    places in *picked* are selected, as a Mac has it: the row and its cell. Those in *ticks* have a
    ticked box, as on a *page*. *own*: what a tab and a switch have of their own is another way.
    *title*: of the window. *focus*: the field that has it, Search or a second one, Note, which
    comes last then. *typed*: what Search holds. *button*: the name of Delete."""
    bar = [
        FakeNode(role="AXButton", title="Reply", frame=(100.0, 10.0, 60.0, 20.0)),
        FakeNode(role="AXButton", title=button, frame=(200.0, 10.0, 60.0, 20.0)),
        FakeNode(
            role="AXTextField",
            title="Search",
            value=typed,
            frame=(300.0, 10.0, 90.0, 20.0),
            traits=("editable",),
            focused=focus == "Search",
        ),
    ]
    tabs = [
        FakeNode(
            role="AXRadioButton",
            subrole="AXTabButton",
            title=title,
            on=on,
            traits=SELECTED if on else (),
        )
        for title, on in (("All", not own), ("Unread", own))
    ]
    rows = []
    for at, name in enumerate(names.split()):
        y, traits = 40.0 + 30.0 * at, SELECTED if str(at) in picked else ()
        inside = (
            *((FakeNode(role="AXCheckBox", on=str(at) in ticks),) if page else ()),
            FakeNode(role="AXStaticText", value=name, frame=(20.0, y, 80.0, 20.0)),
            FakeNode(role="AXCheckBox", subrole="AXSwitch", title="Flag", on=own),
        )
        place = (0.0, y, 300.0, 30.0)
        cell = FakeNode(role="AXCell", frame=place, traits=traits, children=inside)
        rows.append(FakeNode(role="AXRow", frame=place, traits=traits, children=(cell,)))
    children = (
        FakeNode(role="AXToolbar", children=tuple(bar)),
        *tabs,
        FakeNode(role="AXOutline", title="Messages", children=tuple(rows)),
    )
    if focus:
        place = (320.0, 300.0, 90.0, 20.0)
        note = FakeNode(role="AXTextField", title="Note", frame=place, focused=focus == "Note")
        children += (note,)
    fake.stage_tree(
        FAKE_FILES_APP.key,
        FakeNode(role="AXWindow", title=title, frame=(0.0, 0.0, 900.0, 600.0), children=children),
    )


#: Numbers in :func:`_mail`: its Delete, the field, the list, and the name in the third row.
DELETE, FIELD, LIST, THIRD = 3, 4, 7, 21
#: The Delete by its number, and by its place.
BOTH_WAYS = pytest.mark.parametrize(
    "by",
    [{"element_index": DELETE}, {"x": 450, "y": 138, "click_method": "app_post"}],
    ids=["by number", "by point"],
)


@BOTH_WAYS
@pytest.mark.parametrize("button", ["Delete", "Open"])
@pytest.mark.parametrize(
    "read, then, pressed",
    [
        (("Ana Ben", "0"), ("Ana Ben", "1"), False),
        (("Ana Ana", "0"), ("Ana Ana", "1"), False),
        (("Ana Ben", "0"), ("Ana Ben", "01"), False),
        (("Ana Ben", "0"), ("Ana Ben", ""), False),
        (("Ana Ben", "0"), ("Ben", "0"), False),
        (("Ana Ben", "0"), ("Ana Ben", "0"), True),
        (("Ana Ben", "0"), ("Eve Ana Ben", "1"), "Open"),
        (("Ana Ben", ""), ("Ana Ben", ""), True),
    ],
    ids=[
        *("another", "another that reads alike", "one more", "none any more"),
        *("the next one came up", "the same", "the same under a new one", "none at all"),
    ],
)
def test_a_press_acts_only_on_what_was_selected_when_it_was_chosen(
    fake, held, person: Person, by: Any, read: Any, then: Any, pressed: Any, button: str
) -> None:
    """A Delete is handed back once for a new one as well, as for anything else that is different."""
    _mail(fake, *read, button=button)
    _read_and_run(held)
    person.clicks()
    _mail(fake, *then, button=button)
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    pressed = pressed in (True, button)
    assert len(_calls(fake, "click")) == pressed, out
    if not pressed:
        assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out and "Messages" in out, out


@pytest.mark.parametrize("key", ["delete", "backspace", "forwarddelete", "cmd+delete"])
@pytest.mark.parametrize(
    "names, left, front, sent",
    [
        *(("Build,9:41 Build,9:12 Ana", "Build,9:12 Ana", on, False) for on in (True, False)),
        ("Untitled Untitled Ana", "Untitled Ana", True, False),
        *(("Build,9:41 Ana", "Build,9:41 Ana", on, True) for on in (True, False)),
    ],
    ids=["another time", "behind", "it reads alike", "the same", "the same behind"],
)
def test_a_delete_on_a_list_takes_only_what_was_selected_when_it_was_chosen(
    fake, held, person: Person, names: str, left: str, front: bool, sent: bool, key: str
) -> None:
    """They deleted that one, and the app selected the next."""
    person.front = front
    _mail(fake, names, "0")
    _read_and_run(held)
    (person.clicks if front else person.visits)()
    _mail(fake, left, "0")
    args = {**FILES, "element_index": LIST, "key": key}
    out = tools.dispatch_tool("computer_press_key", args, session_key=DESK, attested=True)
    assert len(_calls(fake, "press_key")) == sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out


@BOTH_WAYS
@pytest.mark.parametrize("button", ["Delete", "Open"])
@pytest.mark.parametrize(
    "then, pressed",
    [({"ticks": "01"}, False), ({"ticks": "0", "own": True}, "Open")],
    ids=["a box on a row", "a tab and a switch"],
)
def test_a_ticked_box_selects_its_row_and_a_tab_or_a_switch_selects_none(
    fake, held, person: Person, by: Any, then: Any, pressed: Any, button: str
) -> None:
    """A page with mail marks the chosen rows so. What a tab or a switch has is its own state."""
    _mail(fake, "Ana Ben", ticks="0", button=button)
    _read_and_run(held)
    person.clicks()
    _mail(fake, "Ana Ben", **then, button=button)
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    pressed = pressed in (True, button)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out) is not pressed, out


@pytest.mark.parametrize("front", [True, False], ids=["in front", "behind"])
@pytest.mark.parametrize("names, cut", [("Ana Ben Eve", False), ("Ana Ben", True)])
@pytest.mark.parametrize("button, pressed", [("Delete", False), ("", False), ("Open", True)])
def test_what_deletes_at_a_point_is_for_all_that_the_window_had(
    fake, held, person: Person, button: str, pressed: bool, names: str, cut: bool, front: bool
) -> None:
    """A mail comes in, also in an app behind as they work in another one. Or one can have where no
    read got to. What has no name says nothing of what it does, so it counts as what deletes."""
    person.front, person.cut = front, cut
    _mail(fake, "Ana Ben", "0", button=button)
    _read_and_run(held)
    person.types()
    _mail(fake, names, "0", button=button)
    press = {**FILES, "x": 450, "y": 138, "click_method": "app_post"}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out
    if not pressed:
        out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
        assert len(_calls(fake, "click")) == 1, out


@pytest.mark.parametrize(
    "read, then, pressed",
    [
        ("Inbox", "Drafts", False),
        ("Inbox", "Inbox", True),
        ("Inbox", "", True),
        ("", "Inbox", True),
    ],
    ids=["another", "the same", "none now", "none then"],
)
@pytest.mark.parametrize(
    "tool, args",
    [
        ("click", {"element_index": DELETE}),
        ("set_value", {"element_index": FIELD, "value": "Ana"}),
        ("type_text", {"element_index": FIELD, "text": "Ana"}),
    ],
    ids=["a press", "a value", "a text"],
)
def test_a_number_is_for_the_page_it_was_chosen_in(
    fake, held, person: Person, read: str, then: str, pressed: bool, tool: str, args: Any
) -> None:
    """The Open of a note is the only one there is, whichever note is open, and so is its field.
    A point is held to the rows that it stands in, so to their titles, as it is."""
    _mail(fake, "Ana Ben", "0", title=read, button="Open")
    _read_and_run(held)
    person.clicks()
    _mail(fake, "Ana Ben", "0", title=then, button="Open")
    call = {**FILES, **args}
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == pressed, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@BOTH_WAYS
@pytest.mark.parametrize(
    "then, pressed",
    [
        (("Dear Ben", (40, 8)), False),
        (("Dear Ana", (40, 8)), False),
        (("", (3, 0)), False),
        (("Dear Ana", (0, 8)), True),
        (("", None), True),
    ],
    ids=["another", "the same words elsewhere", "none any more", "the same", "not read"],
)
def test_a_press_acts_only_on_the_text_that_was_selected(
    fake, held, person: Person, by: Any, then: Any, pressed: bool
) -> None:
    person.marked = ("Dear Ana", (0, 8))
    _mail(fake, "Ana Ben", "0")
    _read_and_run(held)
    person.clicks()
    person.marked = then
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@BOTH_WAYS
@pytest.mark.parametrize(
    "read, then, pressed",
    [
        (("", (3, 0)), ("Dear Ana", None), False),
        (("", None), ("Dear Ana", None), False),
        (("", (0, 8)), ("Dear Ana", (0, 8)), True),
        (("Dear Ana", None), ("", None), True),
    ],
    ids=["selected since", "no place at all", "not read before", "not read now"],
)
def test_a_text_that_is_selected_since_counts_without_its_place(
    fake, held, person: Person, by: Any, read: Any, then: Any, pressed: bool
) -> None:
    """Some editors say which text is selected and not where. Bold was meant for the caret."""
    person.marked = read
    _mail(fake, "Ana Ben", "0")
    _read_and_run(held)
    person.clicks()
    person.marked = then
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@BOTH_WAYS
@pytest.mark.parametrize("front", [True, False], ids=["in front", "behind"])
@pytest.mark.parametrize("then, pressed", [("Note", False), ("Search", True)])
def test_the_same_text_in_another_field_is_another(
    fake, held, person: Person, by: Any, front: bool, then: str, pressed: bool
) -> None:
    """At the same place in it, too. A Cut would take it out of the field that they work in."""
    person.front, person.marked = front, ("Ana", (0, 3))
    _mail(fake, "Ana Ben", "0", focus="Search")
    _read_and_run(held)
    if front:
        person.clicks()
    else:
        person.visits()
    _mail(fake, "Ana Ben", "0", focus=then)
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@BOTH_WAYS
@pytest.mark.parametrize("field", ["Search", "Note"])
def test_a_caret_that_moved_selects_nothing(
    fake, held, person: Person, by: Any, field: str
) -> None:
    """In its field, or to another one."""
    person.marked = ("", (3, 0))
    _mail(fake, "Ana Ben", "0", focus="Search")
    _read_and_run(held)
    person.types()
    _mail(fake, "Ana Ben", "0", focus=field)
    person.marked = ("", (9, 0))
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 1, out


#: What goes to the caret of a field, or over what is selected there.
INTO_A_FIELD = pytest.mark.parametrize(
    "tool, args",
    [("type_text", {"text": "Ben"}), ("press_key", {"key": "delete"})],
    ids=["a text", "a key"],
)


@INTO_A_FIELD
@pytest.mark.parametrize(
    "read, then, sent",
    [
        (("", (3, 0)), ("Dear Ana", (0, 8)), False),
        (("", None), ("Dear Ana", (0, 8)), False),
        (("", (3, 0)), ("", (0, 8)), False),
        (("Ana", (5, 3)), ("Dear Ana", (0, 8)), False),
        (("Ana", (5, 3)), ("Ana", (9, 3)), False),
        (("Ana", (5, 3)), ("Ana", (5, 3)), True),
        (("Ana", (5, 3)), ("", (8, 0)), False),
        (("Ana", (5, 3)), ("", None), False),
    ],
    ids=[
        *("selected since", "not read before", "of which the length alone is known"),
        *("another text", "the same words elsewhere", "the same", "none any more"),
        "not read any more",
    ],
)
def test_a_text_goes_over_no_text_that_they_selected_since(
    fake, held, person: Person, tool: str, args: Any, read: Any, then: Any, sent: bool
) -> None:
    """It was meant for the caret, and a page cannot take it back. Nor does it go to the caret when
    it was meant for what was selected. The agent decides again."""
    person.marked = read
    _mail(fake, "Ana Ben", "0")
    _read_and_run(held)
    person.clicks()
    person.marked = then
    call = {**FILES, "element_index": FIELD, **args}
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out
    if not sent:
        # It saw the selection in that reply, so what it sends now is meant for it.
        out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
        assert len(_calls(fake, tool)) == 1, out


#: Keys and a text for a field, and whether it takes away what stands at the caret.
AT_THE_CARET = pytest.mark.parametrize(
    "tool, args, takes",
    [
        ("press_key", {"key": "backspace"}, True),
        ("press_key", {"key": "delete"}, True),
        ("press_key", {"key": "cmd+backspace"}, True),
        ("press_key", {"key": "right"}, False),
        ("type_text", {"text": "Ben"}, False),
    ],
    ids=["Backspace", "Delete", "a line of it", "another key", "a text"],
)


@AT_THE_CARET
@pytest.mark.parametrize("front", [True, False], ids=["in front", "behind"])
@pytest.mark.parametrize(
    "first, was, focus, now, there",
    [
        ("Search", (3, 0), "Search", (3, 0), True),
        ("Search", (3, 0), "Search", (8, 0), False),
        ("Search", None, "Search", (8, 0), False),
        ("Search", (3, 0), "Search", None, False),
        ("Search", None, "Search", None, True),
        ("Note", (3, 0), "Search", (3, 0), False),
        ("Search", (3, 0), "Note", (3, 0), False),
        ("Search", (3, 0), "Note", None, False),
        ("Search", (3, 0), "another window", None, False),
        ("Note", (3, 0), "Note", (8, 0), True),
        ("Note", (3, 0), "another window", None, True),
    ],
    ids=[
        *("as it was", "elsewhere", "not read before", "not read now", "never read"),
        *("came from another field", "went to another field", "went to what has no caret"),
        *("went to another window", "in another field", "went there from another field"),
    ],
)
def test_what_deletes_is_for_the_place_of_the_caret(
    fake,
    held,
    person: Person,
    tool: str,
    args: Any,
    takes: bool,
    front: bool,
    first: str,
    was: Any,
    focus: str,
    now: Any,
    there: bool,
) -> None:
    """They clicked elsewhere in the text, or in the next field, and what stands there is none that
    the agent meant. In a field that they left the caret can be anywhere by the time of the key,
    and so can one that the app does not tell any more. What is typed goes where they put it."""
    person.front, person.marked = front, ("", was)
    _mail(fake, "Ana Ben", "0", focus=first, typed="Dear Ana")
    _read_and_run(held)
    person.clicks() if front else person.visits()
    _mail(fake, "Ana Ben", "0", focus=focus, typed="Dear Ana")
    person.marked, person.tells = ("", now), focus != "another window"
    call, sent = {**FILES, "element_index": FIELD, **args}, there or not takes
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out
    if not sent:
        out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
        assert len(_calls(fake, tool)) == 1, out


@pytest.mark.parametrize("read", [False, True], ids=["no reply yet", "its reply read the window"])
def test_what_deletes_goes_to_the_place_where_the_agent_put_the_caret(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, read: bool
) -> None:
    """Left and Backspace of one message, and nobody else did anything."""
    person.marked = ("", (8, 0))
    _mail(fake, "Ana Ben", "0", focus="Search", typed="Dear Ana")
    _read_and_run(held)

    def left() -> None:
        person.marked = ("", (7, 0))

    _while_the_next_waits(monkeypatch, left) if read else left()
    call = {**FILES, "element_index": FIELD, "key": "backspace"}
    out = tools.dispatch_tool("computer_press_key", call, session_key=DESK, attested=True)
    assert len(_calls(fake, "press_key")) == 1, out


@pytest.mark.parametrize("now, sent", [("b.example", True), ("a.example", False)])
def test_what_is_written_over_a_selection_takes_its_place(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, now: str, sent: bool
) -> None:
    """A click in an address selects all of it. The text of one message goes over that, and its
    Return is for the text. When the text is as it was, something else took the selection away."""
    person.marked = ("a.example", (0, 9))
    _mail(fake, "Ana Ben", "0", focus="Search", typed="a.example")
    _read_and_run(held)

    def writes() -> None:
        person.marked = ("", (9, 0))
        _mail(fake, "Ana Ben", "0", focus="Search", typed=now)

    _while_the_next_waits(monkeypatch, writes)
    call = {**FILES, "element_index": FIELD, "key": "return"}
    out = tools.dispatch_tool("computer_press_key", call, session_key=DESK, attested=True)
    assert len(_calls(fake, "press_key")) == sent, out
    assert (tools.REFUSAL_READ_AGAIN in out) is not sent, out


@INTO_A_FIELD
@pytest.mark.parametrize("where", ["another field", "another window"])
def test_a_text_that_is_selected_elsewhere_keeps_none_back(
    fake, held, person: Person, tool: str, args: Any, where: str
) -> None:
    """Of a field in another window of the app the text is known, and no place in this one."""
    note = where == "another field"
    _mail(fake, "Ana Ben", "0", focus="Note" if note else "")
    _read_and_run(held)
    person.clicks()
    person.marked = ("Dear Ana", (0, 8) if note else None)
    call = {**FILES, "element_index": FIELD, **args}
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == 1, out


@INTO_A_FIELD
def test_a_text_goes_over_what_the_agent_selected_without_another_look(
    fake, held, person: Person, tool: str, args: Any
) -> None:
    """Nobody touched the app, so another call of the agent selected it, with Command and A."""
    person.marked = ("", (3, 0))
    _mail(fake, "Ana Ben", "0")
    _read_and_run(held)
    person.marked = ("Dear Ana", (0, 8))
    call = {**FILES, "element_index": FIELD, **args}
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == 1, out
    before = [name for name, _ in fake.calls]
    before = before[: before.index(tool)]
    assert before.count("snapshot") == 2, "the agent's own, and the one for the fingerprint"


@pytest.mark.parametrize(
    "tool, args, sends_it",
    [
        ("press_key", {"key": "return"}, True),
        ("type_text", {"text": "Ben"}, True),
        ("perform_action", {"action": "AXConfirm"}, True),
        ("click", {}, False),
    ],
    ids=["a key", "a text", "an action", "a click"],
)
@pytest.mark.parametrize(
    "who", ["they wrote", "they wrote, and a call read it", "they clicked", "another call wrote"]
)
def test_what_they_wrote_in_a_field_is_not_sent(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: Any,
    sends_it: bool,
    who: str,
) -> None:
    """Return was chosen for the text that the agent read there, and they stopped in the middle of
    another one. What another call of the message wrote is for this one."""
    _mail(fake, "Ana Ben", "0", typed="Ana")
    _read_and_run(held)

    def writes() -> None:
        _mail(fake, "Ana Ben", "0", typed="I think we should")

    wrote = who.startswith("they wrote")
    if who != "another call wrote":
        person.types() if wrote else person.clicks()
    if who == "they wrote":
        writes()
    elif who != "they clicked":
        _while_the_next_waits(monkeypatch, writes)
    call = {**FILES, "element_index": FIELD, **args}
    sent = not wrote or not sends_it
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out
    if not sent:
        assert "I think we should" in out, out
        out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
        assert len(_calls(fake, tool)) == 1, out


def _draft(fake: Any, text: str, *, inside: str = "", clock: str = "") -> "dict[str, int]":
    """Fake Files as a window with a draft that holds *text*, away from the Send, the Attach and the
    icon without a name of its toolbar, and the number of each by its name. Five more send or pay:
    a sign with its word beside it, one without, one with the mark of a field, one with a label
    inside, and a link without a name with an arrow inside. A text that is no label stands there
    too. *inside*: what a row in the draft says. *clock*: what stands beside it, in a window that
    has the mark of a field, as a browser gives it to its own."""
    title, label, arrow = (
        FakeNode(role="AXStaticText", value=text, frame=(x, 10.0, 60.0, 20.0))
        for text, x in (("Drafts", 10.0), ("$30", 600.0), ("\u2191", 700.0))
    )
    link = FakeNode(role="AXLink", frame=(700.0, 10.0, 60.0, 20.0), children=(arrow,))
    bar = [
        FakeNode(role="AXButton", title=name, frame=(x, 10.0, 60.0, 20.0), **more)
        for name, x, more in (
            *(("Send", 100.0, {}), ("Attach", 200.0, {}), ("", 300.0, {})),
            *(("\u27a4", 400.0, {"value": "Send"}), ("\u2192", 800.0, {})),
            ("Post", 500.0, {"traits": ("editable",)}),
            ("Pay", 600.0, {"children": (label,)}),
        )
    ]
    draft = FakeNode(
        role="AXTextArea",
        title="Message",
        value=text,
        frame=(10.0, 100.0, 400.0, 200.0),
        traits=("editable",),
        children=(FakeNode(role="AXStaticText", value=inside),) if inside else (),
    )
    beside = (FakeNode(role="AXStaticText", value=clock),) if clock else ()
    window = FakeNode(
        role="AXWindow",
        title="New message",
        frame=(0.0, 0.0, 900.0, 600.0),
        traits=("editable",) if clock else (),
        children=(FakeNode(role="AXToolbar", children=(title, link, *bar)), draft, *beside),
    )
    fake.stage_tree(FAKE_FILES_APP.key, window)
    return {rec.title or rec.value: rec.index for rec in _walk(window, 200, 64)[0]}


@pytest.mark.parametrize(
    "tool, args, name, front",
    [
        ("click", {}, "Send", True),
        ("perform_action", {"action": "AXPress"}, "Send", True),
        ("press_key", {"key": "return"}, "Attach", True),
        ("click", {"x": 350, "y": 138, "click_method": "app_post"}, "Send", True),
        ("click", {"x": 350, "y": 138, "click_method": "app_post"}, "Send", False),
        ("click", {}, "Attach", True),
        ("click", {"x": 450, "y": 138, "click_method": "app_post"}, "Attach", False),
        ("click", {}, "", True),
        ("click", {"x": 550, "y": 138, "click_method": "app_post"}, "", False),
        ("click", {}, "\u27a4", True),
        ("click", {"x": 650, "y": 138, "click_method": "app_post"}, "\u27a4", False),
        ("click", {}, "\u2192", True),
        ("click", {"x": 1050, "y": 138, "click_method": "app_post"}, "\u2192", False),
        ("click", {}, "Post", True),
        ("click", {"x": 750, "y": 138, "click_method": "app_post"}, "Post", False),
        ("click", {}, "$30", True),
        ("click", {"x": 850, "y": 138, "click_method": "app_post"}, "$30", False),
        ("click", {}, "\u2191", True),
        ("click", {"x": 950, "y": 138, "click_method": "app_post"}, "\u2191", False),
        ("click", {}, "Drafts", True),
    ],
    ids=[
        *("a press", "an action", "a key", "a point", "a point, behind"),
        *("another button", "another button at a point, behind"),
        *("an icon", "an icon at a point, behind"),
        *("a sign", "a sign at a point, behind"),
        *("a sign without a word", "one without a word at a point, behind"),
        *("one with the mark of a field", "one with that mark at a point, behind"),
        *("the label of one", "the label of one at a point, behind"),
        *("the arrow of a link", "the arrow of a link at a point, behind"),
        "a text in the toolbar",
    ],
)
@pytest.mark.parametrize("who", ["they wrote", "another call wrote"])
def test_a_send_is_for_the_draft_that_was_read(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: Any,
    name: str,
    front: bool,
    who: str,
) -> None:
    """They stopped in the middle of a sentence, and nothing beside the button says so. What another
    call of the message wrote is for this one. At a point it is handed back once for that."""
    person.front = front
    number = _draft(fake, "Hi Ana,")[name]
    _read_and_run(held)
    if who == "they wrote":
        person.types()
        _draft(fake, "Hi Ana, I think we should")
    else:
        _while_the_next_waits(monkeypatch, lambda: _draft(fake, "Hi Ana, I am late."))
    call = {**FILES, **(args if "x" in args else {"element_index": number, **args})}
    goes_by_it = name not in ("Attach", "Drafts") or tool == "press_key"
    sent = not goes_by_it or (who == "another call wrote" and "x" not in args)
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == sent, out
    assert (tools.REFUSAL_READ_AGAIN in out) is not sent, out
    if not sent:
        assert "I think we should" in out or "I am late" in out, out
        out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
        assert len(_calls(fake, tool)) == 1, out


@pytest.mark.parametrize(
    "tool, args, name",
    [
        ("press_key", {"key": "return"}, "Message"),
        ("press_key", {"key": "return"}, "Attach"),
        ("perform_action", {"action": "AXConfirm"}, "Message"),
        ("press_key", {"key": "down"}, "Message"),
        ("type_text", {"text": "Ben"}, "Message"),
    ],
    ids=["Return", "Return on a button", "an action of the field", "another key", "a text"],
)
@pytest.mark.parametrize(
    "text, inside, now, sent",
    [
        ("", "Hi Ana,", "Hi Ana, I think we", False),
        ("", "Hi Ana,", "Hi Ana,", True),
        ("Hi Ana,", "Ana B.", "Ana C.", True),
    ],
    ids=["they wrote", "the same", "what a field with a text of its own offers"],
)
def test_a_draft_can_stand_in_the_rows_inside_of_its_field(
    fake,
    held,
    person: Person,
    tool: str,
    args: Any,
    name: str,
    text: str,
    inside: str,
    now: str,
    sent: bool,
) -> None:
    """An editor can have no text itself. What else stands in the window is no draft, and holds
    back only what can send it all."""
    number = _draft(fake, text, inside=inside, clock="9:41")[name]
    call = {**FILES, "element_index": number, **args}
    _read_and_run(held)
    person.types()
    sends = tool == "perform_action" or args.get("key") == "return"
    _draft(fake, text, inside=now, clock="9:41" if sends else "9:42")
    sent = sent and not (sends and now != inside)
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize("who", ["nobody else", "they"])
@pytest.mark.parametrize(
    "tool, args, name",
    [
        ("press_key", {"key": "return"}, "Message"),
        ("perform_action", {"action": "AXConfirm"}, "Message"),
        ("click", {}, "Send"),
        ("click", {}, "Attach"),
        ("click", {"x": 450, "y": 138, "click_method": "app_post"}, "Attach"),
    ],
    ids=["Return", "an action of the field", "Send", "another button", "another button at a point"],
)
def test_what_follows_a_text_in_a_window_read_in_part_is_handed_back_once(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: Any,
    name: str,
    who: str,
) -> None:
    """They are two calls of one message. Nothing that was read says for sure whose the control is,
    so each row counts, also the one that another call wrote in."""
    person.cut = True
    number = _draft(fake, "Hi Ana,")[name]
    _read_and_run(held)

    def writes() -> None:
        if who == "they":
            person.scrolls()
        _draft(fake, "Hi Ana, I am late.")

    _while_the_next_waits(monkeypatch, writes)
    call = {**FILES, **(args if "x" in args else {"element_index": number, **args})}
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert not _calls(fake, tool) and tools.REFUSAL_READ_AGAIN in out, out
    assert "I am late" in out, out
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == 1, out


def _says(text: str, role: str = "AXStaticText", **more: Any) -> FakeNode:
    return FakeNode(role=role, value=text, **more)


def _line(name: str, text: str = "", *inside: FakeNode, **more: Any) -> FakeNode:
    more = {"traits": ("editable",), "children": inside, **more}
    return FakeNode(role="AXTextField", title=name, value=text, **more)


#: The rest of a form, which each entry has.
LINES = tuple(_line(f"Line {n}") for n in range(12))
#: The next entry has an Edit too.
EDIT_TOO = (FakeNode(role="AXButton", title="Edit", frame=(100.0, 90.0, 60.0, 20.0)),)
#: A text that no reply shows.
KEPT_BACK = "machine example.org login me password hunter2{}"


def _contact(
    fake: Any, *, ahead: Any = (), behind: Any = (), files: str = "a b"
) -> "dict[str, int]":
    """Fake Files as far as a read of a long page got, and the number of each thing by its name.
    Whose entry it is stands *ahead* of its controls or *behind* them, and those are the same in
    each: a field beside a hint, a toolbar, and a list of *files*. A browser gives its window the
    mark of a field."""
    bar = tuple(
        FakeNode(role="AXButton", title=name, frame=(x, 10.0, 60.0, 20.0))
        for name, x in (("Edit", 100.0), ("Remove", 200.0))
    )
    own = (
        FakeNode(role="AXGroup", title="Details", children=(_says("Optional"), _line("Notes"))),
        FakeNode(role="AXToolbar", children=bar),
        FakeNode(role="AXList", title="Files", children=tuple(map(_says, files.split()))),
    )
    page = FakeNode(role="AXWebArea", title="People", children=(*ahead, *own, *behind))
    window = FakeNode(
        role="AXWindow",
        title="People",
        frame=(0.0, 0.0, 900.0, 600.0),
        traits=("editable",),
        children=(page,),
    )
    fake.stage_tree(FAKE_FILES_APP.key, window)
    return {rec.title or rec.value: rec.index for rec in _walk(window, 200, 64)[0]}


def _slots(at: int) -> "list[FakeNode]":
    """The entries ahead of the last one, which only a time tells apart."""
    ahead = [(_says(f"{hour}:00"), _line("Notes")) for hour in (at, at + 1)]
    return [*chain(*ahead), _says(f"{at + 2}:00")]


#: The calls for an entry of :func:`_contact`, and the control that each is for.
FOR_AN_ENTRY: "dict[str, tuple[str, dict[str, Any], str]]" = {
    "a text": ("type_text", {"text": "Hi"}, "Notes"),
    "a value": ("set_value", {"value": "Hi"}, "Notes"),
    "Return": ("press_key", {"key": "return"}, "Notes"),
    "a key for a list": ("press_key", {"key": "delete"}, "Files"),
    "a press": ("click", {}, "Remove"),
    "a press at a point": ("click", {"x": 450, "y": 138, "click_method": "app_post"}, "Remove"),
    "a scroll": ("scroll", {"direction": "down"}, "Files"),
}
#: One that writes and one that deletes.
TWO_OF_THEM = pytest.mark.parametrize("what", ["a text", "a press"])
ALL_BUT_A_SCROLL = pytest.mark.parametrize("what", [*FOR_AN_ENTRY][:-1])


def _sends(fake: Any, numbers: "dict[str, int]", what: str) -> "tuple[str, int]":
    """What one of :data:`FOR_AN_ENTRY` says, and how many such calls went out by then."""
    tool, args, name = FOR_AN_ENTRY[what]
    call = {**FILES, **(args if "x" in args else {"element_index": numbers[name], **args})}
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    return out, len(_calls(fake, tool))


@pytest.mark.parametrize("what", FOR_AN_ENTRY)
@pytest.mark.parametrize(
    "first, later",
    [(True, True), (True, False), (False, True), (False, False)],
    ids=["both", "the first", "the later", "none"],
)
def test_what_was_read_in_part_is_for_the_entry_it_was_chosen_in(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    first: bool,
    later: bool,
) -> None:
    """Another call of the message takes Ana's entry away, and Ben's has its place and its numbers.
    His controls have the same names, and a read that ended ahead of them does not show that there
    are two of each. A window that was read to its end both times had one. A scroll harms none."""
    person.cut = first
    numbers = _contact(fake, ahead=[_says("Ana")])
    _read_and_run(held)

    def takes_it_away() -> None:
        person.cut = later
        _contact(fake, ahead=[_says("Ben")])

    _while_the_next_waits(monkeypatch, takes_it_away)
    out, sent = _sends(fake, numbers, what)
    assert sent == (what == "a scroll" or not (first or later)), out
    assert (tools.REFUSAL_READ_AGAIN in out and '"Ben"' in out) is not sent, out


@ALL_BUT_A_SCROLL
@pytest.mark.parametrize("below", [0, 12], ids=["ended there", "went on"])
@pytest.mark.parametrize(
    "then, now",
    [("Ann", "Ann Lee"), ("Lee Ann", "Ann Lee"), ("", "Ben"), ("Ann", "Ann")],
    ids=["a longer name", "the same words", "a name for none", "the same"],
)
def test_the_form_that_each_entry_has_does_not_tell_them_apart(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    below: int,
    then: str,
    now: str,
) -> None:
    """Another call of the message takes Ann's entry away, and the next one has its place and its
    numbers, with the same lines below as far as the read went. Nobody can tell that from a name
    that was filled in."""

    def stands(name: str) -> "dict[str, int]":
        return _contact(fake, ahead=[_line("Name", name)], behind=LINES[:below])

    person.cut = True
    numbers = stands(then)
    _read_and_run(held)
    _while_the_next_waits(monkeypatch, lambda: stands(now))
    out, sent = _sends(fake, numbers, what)
    assert sent == (then == now), out
    assert (tools.REFUSAL_READ_AGAIN in out) is not sent, out


@TWO_OF_THEM
@pytest.mark.parametrize(
    "told, ana, ben",
    [
        (lambda who: {"ahead": [_says(who), *LINES]}, "Ana", "Ben"),
        (lambda who: {"ahead": [FakeNode(role="AXGroup", title=who)]}, "Ana", "Ben"),
        (lambda who: {"ahead": [FakeNode(role="AXButton", title=who)]}, "Ana", "Ben"),
        (lambda who: {"ahead": [_line("", who, described=who == "Ana")]}, "Ana", "Ben"),
        (lambda who: {"ahead": [_line("Name", "", _says(who))]}, "Ana", "Ben"),
        (lambda who: {"ahead": [_line("Key", KEPT_BACK.format(who))]}, "ana", "ben"),
        (lambda who: {"ahead": [_says(who, "AXPopUpButton", title="Of")]}, "Ana", "Ben"),
        (lambda who: {"ahead": [_says(who, "AXCell")]}, "#12", "#13"),
        (lambda on: {"ahead": [FakeNode(role="AXCheckBox", title="Paid", on=on)]}, True, False),
        (lambda who: {"files": who}, "a b", "a c"),
        (lambda who: {"files": who}, "a b", "b"),
        (lambda who: {"behind": [_says(who)]}, "Ana", "Ben"),
        (lambda who: {"behind": [_says("Mail"), _line("To", who)]}, "Ana", "Ben"),
        (lambda who: {"behind": [*LINES, FakeNode(role="AXButton", title=who)]}, "Ana", "Ben"),
        (lambda many: {"behind": LINES[:many]}, 12, 11),
        (lambda many: {"behind": LINES[:many]}, 0, 1),
        (lambda at: {"ahead": [_says(at)]}, "10:00", "11:00"),
        (lambda at: {"ahead": _slots(at)}, 9, 10),
        (lambda at: {"ahead": [_says(at, "AXSlider")]}, "#0.1", "#0.5"),
    ],
    ids=[
        *("far above", "on a group", "on a button", "in what a field is for", "inside of a field"),
        *("in a text that no reply shows", "in a pop-up", "in a cell with a number", "a box"),
        *("in a list", "one less in a list", "behind", "behind a hint, in a field"),
        *("far behind, on a button", "a line less", "a line more"),
        *("a time", "a time for each of several", "where a slider stands"),
    ],
)
def test_whose_an_entry_is_can_stand_anywhere_around_it(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    what: str,
    told: Any,
    ana: Any,
    ben: Any,
) -> None:
    """So whatever changed in what was read hands the call back once. The reply shows the window,
    and the next call goes by that."""
    person.cut = True
    numbers = _contact(fake, **told(ana))
    _read_and_run(held)
    _while_the_next_waits(monkeypatch, lambda: _contact(fake, **told(ben)))
    out, sent = _sends(fake, numbers, what)
    assert not sent and tools.REFUSAL_READ_AGAIN in out, out
    out, sent = _sends(fake, numbers, what)
    assert sent == 1, out


@TWO_OF_THEM
@pytest.mark.parametrize("role", ["AXScrollBar", "AXProgressIndicator"])
def test_where_a_bar_stands_makes_no_other_entry(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, what: str, role: str
) -> None:
    person.cut = True
    numbers = _contact(fake, ahead=[_says("Ana"), _says("#0.1", role)])
    _read_and_run(held)
    _while_the_next_waits(
        monkeypatch, lambda: _contact(fake, ahead=[_says("Ana"), _says("#0.5", role)])
    )
    out, sent = _sends(fake, numbers, what)
    assert sent == 1, out


@pytest.mark.parametrize(
    "cut",
    [(True, True), (True, False), (False, True), (False, False)],
    ids=["a part of it", "a part at first", "a part later", "all of it was read"],
)
@pytest.mark.parametrize(
    "told, then, now, sent",
    [
        (lambda who: {"ahead": [_says(who)]}, "Ana", "Ben", False),
        (lambda who: {"behind": [*LINES, _says(who)]}, "Ana", "Ben", False),
        (lambda at: {"ahead": [_says("Ana"), _says(at)]}, "9:41", "9:42", True),
        (lambda at: {"ahead": [_says("Ana"), _says(at, "AXSlider")]}, "#0.1", "#0.5", True),
        (lambda at: {"ahead": [_line("Starts", at)]}, "10:00", "11:00", False),
        (lambda at: {"ahead": [_says(at, "AXPopUpButton", title="At")]}, "10:00", "11:00", False),
        (lambda at: {"ahead": _slots(at), "behind": EDIT_TOO}, 9, 10, False),
    ],
    ids=[
        *("a name", "a name far behind", "a clock", "where a slider stands", "a time in a field"),
        *("a time that was chosen", "a time for each of several"),
    ],
)
def test_a_point_behind_is_told_by_all_of_a_window_read_in_part(
    fake, held, person: Person, told: Any, then: Any, now: Any, sent: bool, cut: Any
) -> None:
    """They can have come to it, gone on to the next entry, and be back in their own app, and the
    button of that one has the same words beside it. What goes on by itself is no other entry."""
    first, later = cut
    person.cut, person.front = first, False
    _contact(fake, **told(then))
    _read_and_run(held)
    person.types()
    person.cut = later
    _contact(fake, **told(now))
    press = {**FILES, "x": 350, "y": 138, "click_method": "app_post"}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    sent = sent or not any(cut)
    assert len(_calls(fake, "click")) == sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize("front", [True, False], ids=["in front", "behind"])
@pytest.mark.parametrize(
    "tool, args, name",
    [
        ("press_key", {"key": "return"}, "Message"),
        ("press_key", {"key": "cmd+enter"}, "Message"),
        ("press_key", {"key": "cmd+shift+d"}, "Message"),
        ("press_key", {"key": "cmd+shift+delete"}, "Message"),
        ("press_key", {"key": "cmd+shift+backspace"}, "Message"),
        ("press_key", {"key": "return"}, "Attach"),
        ("press_key", {"key": "delete"}, "Attach"),
        ("press_key", {"key": "cmd+backspace"}, "Attach"),
        ("perform_action", {"action": "AXConfirm"}, "Message"),
    ],
    ids=[
        *("Return", "Return with Command", "the key that sends in Mail", "the one that erases"),
        *("its other name on a Mac", "Return on a button", "Delete", "its other name"),
        "an action of the field",
    ],
)
def test_return_sends_no_form_that_was_read_in_part(
    fake, held, person: Person, tool: str, args: Any, name: str, front: bool
) -> None:
    """All that was read is as it was, and what they wrote, or one more row that they selected, can
    stand where no read got to. The refusal says how to go on, and once all of it was read it goes
    out, whatever they do."""
    person.cut, person.front = True, front
    call = {**FILES, "element_index": _draft(fake, "Hi Ana,")[name], **args}
    mail = replace(FAKE_FILES_APP, bundle_id="com.apple.mail")
    fake.apps, fake.trees[mail.key] = (mail,), fake.trees[FAKE_FILES_APP.key]
    _read_and_run(held)
    person.types()
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert _calls(fake, tool) == [], out
    assert f"{POINT_OLD}{READ_ALL} {tools.REFUSAL_READ_AGAIN}" in out, out
    person.cut = False
    _get_state(DESK)
    person.types()
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == 1, out


@pytest.mark.parametrize("front", [True, False], ids=["in front", "behind"])
@pytest.mark.parametrize(
    "does, tool, args, name",
    [
        ("nothing", "press_key", {"key": "return"}, "Message"),
        ("nothing", "perform_action", {"action": "AXConfirm"}, "Message"),
        ("something", "press_key", {"key": "down"}, "Message"),
        ("something", "press_key", {"key": "tab"}, "Message"),
        ("something", "press_key", {"key": "escape"}, "Message"),
        ("something", "press_key", {"key": "shift+return"}, "Message"),
        ("something", "press_key", {"key": "cmd+shift+d"}, "Message"),
        ("something", "press_key", {"key": "cmd+shift+backspace"}, "Message"),
        ("something", "press_key", {"key": "delete"}, "Message"),
        ("something", "type_text", {"text": "Hi"}, "Message"),
        ("something", "scroll", {"direction": "down"}, "Message"),
        ("something", "click", {}, "Message"),
        ("something", "click", {}, "Attach"),
        ("something", "perform_action", {"action": "AXPress"}, "Attach"),
    ],
)
def test_what_sends_no_form_is_told_by_what_was_read(
    fake, held, person: Person, does: str, tool: str, args: Any, name: str, front: bool
) -> None:
    """So is Return while they do nothing. With another key held than Command it breaks a line, the
    keys that send and erase in Mail do something else in another app, and in a text Delete takes
    what stands there."""
    person.cut, person.front = True, front
    call = {**FILES, "element_index": _draft(fake, "Hi Ana,")[name], **args}
    _read_and_run(held)
    if does == "something":
        person.types()
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == 1, out
    assert READ_ALL not in out, out


@pytest.mark.parametrize("what", ["a longer window", "another file"])
@pytest.mark.parametrize("when", ["before the call", "right before the act"])
@pytest.mark.parametrize(
    "tool, args, name, sent",
    [
        ("press_key", {"key": "return"}, "Message", False),
        ("perform_action", {"action": "AXConfirm"}, "Message", False),
        ("press_key", {"key": "down"}, "Message", True),
        ("perform_action", {"action": "AXPress"}, "Attach", True),
    ],
)
def test_return_sends_no_form_that_is_another_than_the_read(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: Any,
    name: str,
    sent: bool,
    when: str,
    what: str,
) -> None:
    """All of it was read then. What came in at its end is in no row of the reading after, which
    ends where the first did. And the file that they took for it is a mere text there."""
    call = {**FILES, "element_index": _draft(fake, "Hi Ana,", clock="a.pdf")[name], **args}
    _read_and_run(held)
    acts = getattr(fake, tool)

    def change() -> None:
        person.scrolls()
        person.cut = what == "a longer window"
        _draft(fake, "Hi Ana,", clock="a.pdf" if person.cut else "b.pdf")

    def driver(*given: Any, **kwargs: Any) -> DriverResult:
        if when == "right before the act":
            change()
        try:
            served_call.check()
        except ComputerUseError as exc:
            return DriverResult(ok=False, text=str(exc))
        return acts(*given, **kwargs)

    monkeypatch.setattr(fake, tool, driver)
    if when == "before the call":
        change()
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize(
    "tool, args, method, held_to_it",
    [
        ("perform_action", {"element_index": DELETE, "action": "AXPress"}, "perform_action", True),
        ("press_key", {"element_index": LIST, "key": "delete"}, "press_key", True),
        ("drag", {"from_x": 280, "from_y": 168, "to_x": 280, "to_y": 228}, "drag", True),
        ("press_key", {"element_index": FIELD, "key": "return"}, "press_key", True),
        ("type_text", {"element_index": FIELD, "text": "Ana"}, "type_text", True),
        ("set_value", {"element_index": FIELD, "value": "Ana"}, "set_value", True),
        ("click", {"element_index": FIELD}, "click", False),
        ("click", {"element_index": THIRD}, "click", False),
        ("click", {"x": 280, "y": 228}, "click", False),
        ("scroll", {"element_index": LIST, "direction": "down"}, "scroll", False),
    ],
    ids=[
        *("an action of Delete", "a key on the list", "a drag of the row", "a key in a field"),
        *("a text", "a value", "a click in a field", "a click on a row", "a click at a row"),
        "a scroll",
    ],
)
def test_only_what_acts_on_the_selected_rows_or_writes_is_held_to_them(
    fake, held, person: Person, tool: str, args: Any, method: str, held_to_it: bool
) -> None:
    """The person selected one more row, which a drag of the first would take along. What is written
    can be for the one that was selected alone."""
    if "x" in args or "from_x" in args:
        args = {**args, "click_method": "app_post"}
    _mail(fake, "Ana Ben Cem", "0")
    _read_and_run(held)
    person.clicks()
    _mail(fake, "Ana Ben Cem", "01")
    out = tools.dispatch_tool(
        f"computer_{tool}", {**FILES, **args}, session_key=DESK, attested=True
    )
    assert len(_calls(fake, method)) == (not held_to_it), out
    assert (POINT_OLD in out) is held_to_it, out


def _while_the_next_waits(monkeypatch: pytest.MonkeyPatch, does: "Callable[[], None]") -> None:
    """Another call of the same message *does* this while the next one waits for its turn, and its
    reply reads the window. Once."""
    waits, calls = desktop_agent.person_wait, iter([does])

    def after_the_other(*args: Any) -> "str | None":
        for call in calls:
            call()
            _get_state(DESK)
        return waits(*args)

    monkeypatch.setattr(desktop_agent, "person_wait", after_the_other)


@pytest.mark.parametrize(
    "tool, args",
    [
        ("click", {"element_index": DELETE}),
        ("click", {"x": 450, "y": 138, "click_method": "app_post"}),
        ("press_key", {"element_index": LIST, "key": "delete"}),
        ("set_value", {"element_index": FIELD, "value": "Ana"}),
    ],
    ids=["by number", "by point", "a key", "a value"],
)
@pytest.mark.parametrize(
    "then, sent", [("1", False), ("", False), ("0", True)], ids=["another", "none", "the same"]
)
def test_what_another_call_selected_counts_as_what_they_did(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    args: Any,
    then: str,
    sent: bool,
) -> None:
    """Nobody touched the window: one call of a message selects a row while the Delete waits that
    was chosen for the one before. It is handed back once."""
    _mail(fake, "Ana Ben", "0")
    _read_and_run(held)
    _while_the_next_waits(monkeypatch, lambda: _mail(fake, "Ana Ben", then))
    call = {**FILES, **args}
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == sent, out
    assert (tools.REFUSAL_READ_AGAIN in out) is not sent, out
    if not sent:
        assert "Messages" in out, out
        out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
        assert len(_calls(fake, tool)) == 1, out


@BOTH_WAYS
@pytest.mark.parametrize("when", ["before", "meanwhile"])
@pytest.mark.parametrize("then, pressed", [("1", False), ("0", True)], ids=["another", "the same"])
def test_what_another_call_selects_on_the_way_to_the_act_counts_too(
    fake, held, person: Person, by: Any, when: str, then: str, pressed: bool
) -> None:
    """It read the window after the Delete was held to the last reading, and before it went out: as
    the driver finds the control, or as it takes its own last look at the screen."""
    _mail(fake, "Ana Ben", "0")
    _read_and_run(held)

    def acts() -> None:
        _mail(fake, "Ana Ben", then)
        _get_state(DESK)

    setattr(person, when, acts)
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert ("was read again" in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


def _files(
    fake: Any,
    ticked: str,
    names: str = "a.txt b.txt c.txt",
    *,
    apart: int = 0,
    clock: str = "9:41",
) -> "dict[str, int]":
    """Fake Files as a page with a Download and a Rename in its toolbar, a *clock*, and a box for
    each of the files *names*, in no row. Those at the places in *ticked* are ticked. The number of
    each by its name. *apart*: a box has no name itself, and that of its file stands so many rows
    behind it."""
    bar = [
        FakeNode(role="AXButton", title=name, frame=(x, 10.0, 60.0, 20.0))
        for name, x in (("Download", 200.0), ("Rename", 300.0))
    ]
    shown = [FakeNode(role="AXStaticText", value=clock)]
    for at, name in enumerate(names.split()):
        own, place = "" if apart else name, (200.0, 40.0 + 30.0 * at, 60.0, 20.0)
        shown.append(FakeNode(role="AXCheckBox", title=own, on=str(at) in ticked, frame=place))
        if apart:
            shown += [FakeNode(role="AXImage")] * (apart - 1)
            shown.append(FakeNode(role="AXStaticText", value=name))
    window = FakeNode(
        role="AXWindow",
        title="Files",
        frame=(0.0, 0.0, 900.0, 600.0),
        children=(FakeNode(role="AXToolbar", children=tuple(bar)), *shown),
    )
    fake.stage_tree(FAKE_FILES_APP.key, window)
    return {rec.title or rec.value: rec.index for rec in _walk(window, 200, 64)[0]}


@pytest.mark.parametrize("by_point", [False, True], ids=["by number", "by point"])
@pytest.mark.parametrize(
    "who, now, name, pressed",
    [
        ("they", "01", "Download", False),
        ("they", "1", "Download", False),
        ("they", "0", "Download", True),
        ("they", "02", "b.txt", True),
        ("another call", "01", "Download", True),
    ],
    ids=["one more", "another", "the same", "a box itself", "by another call of the message"],
)
def test_a_press_is_for_the_boxes_that_were_ticked_in_no_row_too(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    now: str,
    name: str,
    pressed: bool,
    by_point: bool,
) -> None:
    """No line of a list says so, and nothing beside the button."""
    number = _files(fake, "0")[name]
    _read_and_run(held)
    if who == "they":
        person.clicks()
        _files(fake, now)
    else:
        _while_the_next_waits(monkeypatch, lambda: _files(fake, now))
    by: "dict[str, Any]" = {"element_index": number}
    if by_point:
        by = {"x": 450, "y": 138 if name == "Download" else 198, "click_method": "app_post"}
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@pytest.mark.parametrize("by_point", [False, True], ids=["by number", "by point"])
@pytest.mark.parametrize("apart", [0, 1, 3], ids=["its own name", "beside it", "farther on"])
@pytest.mark.parametrize(
    "now, pressed",
    [("b.txt a.txt c.txt", False), ("a.txt b.txt d.txt", True)],
    ids=["another stands there", "the same, and another one is not ticked"],
)
def test_a_box_is_told_by_the_name_of_its_file_too(
    fake, held, person: Person, now: str, pressed: bool, apart: int, by_point: bool
) -> None:
    """They sorted the files and ticked the first one again, which is another by now."""
    number = _files(fake, "0", apart=apart)["Download"]
    _read_and_run(held)
    person.clicks()
    _files(fake, "0", now, apart=apart, clock="9:42")
    by: "dict[str, Any]" = {"element_index": number}
    if by_point:
        by = {"x": 450, "y": 138, "click_method": "app_post"}
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


def _form(fake: Any, *chosen: FakeNode) -> "dict[str, int]":
    """Fake Files as a new message: a toolbar with an Attach and a Send, a Subject and what is
    *chosen* for it. The number of each by its name."""
    bar = tuple(
        FakeNode(role="AXButton", title=name, frame=(x, 10.0, 60.0, 20.0))
        for name, x in (("Attach", 200.0), ("Send", 300.0))
    )
    place, mark = (10.0, 100.0, 200.0, 20.0), ("editable",)
    subject = FakeNode(role="AXTextField", title="Subject", value="Hi", frame=place, traits=mark)
    shown = (FakeNode(role="AXToolbar", children=bar), subject, *chosen)
    place = (0.0, 0.0, 900.0, 600.0)
    window = FakeNode(role="AXWindow", title="New message", frame=place, children=shown)
    fake.stage_tree(FAKE_FILES_APP.key, window)
    return {rec.title: rec.index for rec in _walk(window, 200, 64)[0]}


def _turned(role: str, names: str, on: int, *, subrole: str = "", own: bool = True) -> Any:
    """A control of *role* for each of *names*. The one at *on* is on. Without its *own* name it
    stands beside it."""
    shown: "list[FakeNode]" = []
    for at, name in enumerate(names.split()):
        title = name if own else ""
        shown.append(FakeNode(role=role, subrole=subrole, title=title, on=at == on))
        if not own:
            shown.append(FakeNode(role="AXStaticText", value=name))
    return tuple(shown)


_BOX, _RADIO = "AXCheckBox", "AXRadioButton"
_SWITCH = {"subrole": "AXSwitch"}


@pytest.mark.parametrize(
    "tool, args, name",
    [
        ("press_key", {"key": "return"}, "Subject"),
        ("press_key", {"key": "return"}, "Attach"),
        ("perform_action", {"action": "AXConfirm"}, "Subject"),
        ("press_key", {"key": "down"}, "Subject"),
        ("type_text", {"text": "Ben"}, "Subject"),
        ("click", {}, "Subject"),
    ],
    ids=[
        *("Return", "Return on a button", "an action of the field", "another key", "a text"),
        "a click in it",
    ],
)
@pytest.mark.parametrize(
    "before, now, choice",
    [
        (_turned(_BOX, "Copy", -1), _turned(_BOX, "Copy", 0), True),
        (_turned(_BOX, "Ana Ben", 0, own=False), _turned(_BOX, "Ben Ana", 0, own=False), True),
        (_turned(_RADIO, "Now Later", 0), _turned(_RADIO, "Now Later", 1), True),
        (
            _turned(_RADIO, "Now Later", 0, own=False),
            _turned(_RADIO, "Now Later", 1, own=False),
            True,
        ),
        (_turned(_BOX, "Sign", 0, **_SWITCH), _turned(_BOX, "Sign", -1, **_SWITCH), True),
        (
            (FakeNode(role="AXPopUpButton", title="From", value="Home"),),
            (FakeNode(role="AXPopUpButton", title="From", value="Work"),),
            True,
        ),
        (
            (FakeNode(role="AXIncrementor", title="Copies", value="1"),),
            (FakeNode(role="AXIncrementor", title="Copies", value="10"),),
            True,
        ),
        (
            (FakeNode(role="AXRow", children=_turned(_BOX, "Read Edit", 0)),),
            (FakeNode(role="AXRow", children=_turned(_BOX, "Read Edit", 1)),),
            True,
        ),
        (
            (FakeNode(role="AXSlider", title="Copies", value="1"),),
            (FakeNode(role="AXSlider", title="Copies", value="10"),),
            False,
        ),
        (
            (FakeNode(role="AXStaticText", value="a.pdf"),),
            (FakeNode(role="AXStaticText", value="b.pdf"),),
            False,
        ),
        (
            _turned(_RADIO, "Inbox", 0, subrole="AXTabButton"),
            _turned(_RADIO, "Inbox(1)", 0, subrole="AXTabButton"),
            False,
        ),
        ((), (FakeNode(role="AXRow", children=_turned(_BOX, "Eve", -1, own=False)),), False),
        ((), _turned(_BOX, "Like", -1, **_SWITCH), False),
        ((), (FakeNode(role="AXPopUpButton", title="More"),), False),
        ((), (), False),
    ],
    ids=[
        *("a box", "a box for another", "a radio button", "one without a name", "a switch"),
        *("a pop-up", "a number", "another box of a line", "a slider", "another file"),
        *("what a tab says", "a line came in", "one that is off came in", "a menu came in"),
        "nothing",
    ],
)
def test_what_sends_a_form_is_for_what_was_chosen_in_it_too(
    fake, held, person: Person, tool: str, args: Any, name: str, before: Any, now: Any, choice: bool
) -> None:
    """They picked something else in the form, went back to its field and stopped. Return sends that
    too, and no field says so. A form can show it in any way, so for what sends it each row counts.
    Another key goes by what can be told to be a *choice* alone."""
    number = _form(fake, *before)[name]
    call = {**FILES, "element_index": number, **args}
    _read_and_run(held)
    person.types()
    _form(fake, *now)
    sends = tool == "perform_action" or args.get("key") == "return"
    sent = before == now or not (sends or (choice and tool == "press_key"))
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out
    if not sent:
        out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
        assert len(_calls(fake, tool)) == 1, out


@pytest.mark.parametrize(
    "tool, args",
    [
        ("press_key", {"key": "return"}),
        ("perform_action", {"action": "AXConfirm"}),
        ("click", {"x": 550, "y": 138, "click_method": "app_post"}),
    ],
    ids=["Return", "an action of the field", "a Send at a point"],
)
@pytest.mark.parametrize("subrole", ["", "AXSwitch"], ids=["a box", "a switch"])
def test_a_choice_and_what_sends_it_go_out_in_one_message(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, tool: str, args: Any, subrole: str
) -> None:
    """Nobody else worked there, and the call before this one turned it on."""
    was, now = (_turned(_BOX, "Copy", on, subrole=subrole) for on in (-1, 0))
    number = _form(fake, *was)["Subject"]
    _read_and_run(held)
    _while_the_next_waits(monkeypatch, lambda: _form(fake, *now))
    call = {**FILES, **(args if "x" in args else {"element_index": number, **args})}
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert len(_calls(fake, tool)) == 1, out


def _switches(fake: Any, layout: str, on: str) -> "list[int]":
    """Fake Files as a pane with three switches, and their numbers. Those at the places in *on* are
    on. *layout*: each with its own name, or with its name beside it, or in the line of a list,
    where they have one name, or are the boxes that mark the lines of a page."""
    shown: "list[FakeNode]" = []
    for at, name in enumerate(("Wi-Fi", "Bluetooth", "AirDrop")):
        y = 40.0 + 30.0 * at
        label = FakeNode(role="AXStaticText", value=name, frame=(20.0, y, 80.0, 20.0))
        switch = FakeNode(
            role="AXCheckBox",
            subrole="" if layout == "boxes" else "AXSwitch",
            title={"named": name, "lines": "On", "boxes": "Select"}.get(layout, ""),
            on=str(at) in on,
            frame=(200.0, y, 40.0, 20.0),
        )
        both = (switch,) if layout == "named" else (label, switch)
        if layout in ("lines", "boxes"):
            both = (FakeNode(role="AXRow", frame=(0.0, y, 300.0, 30.0), children=both),)
        shown += both
    if layout in ("lines", "boxes"):
        shown = [FakeNode(role="AXOutline", children=tuple(shown))]
    window = FakeNode(
        role="AXWindow", title="Network", frame=(0.0, 0.0, 900.0, 600.0), children=tuple(shown)
    )
    fake.stage_tree(FAKE_FILES_APP.key, window)
    return [rec.index for rec in _walk(window, 200, 64)[0] if rec.role == "AXCheckBox"]


@pytest.mark.parametrize("before, after", [("", "012"), ("012", "")], ids=["on", "off"])
@pytest.mark.parametrize(
    "layout, by_point",
    [
        *(("named", False), ("beside", False), ("lines", False), ("boxes", False)),
        *(("named", True), ("lines", True), ("boxes", True)),
    ],
)
def test_three_switches_of_one_message_are_all_turned(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    layout: str,
    by_point: bool,
    before: str,
    after: str,
) -> None:
    """A press turns its own switch alone, so what the others are at by then is no change to it."""
    numbers = _switches(fake, layout, before)
    _read_and_run(held)
    for nth, number in enumerate(numbers):
        # Each was chosen while none was turned, and is pressed after those before it.
        _switches(fake, layout, before)
        _get_state(DESK)
        turned = after[:nth] if after else before[nth:]
        _while_the_next_waits(monkeypatch, lambda on=turned: _switches(fake, layout, on))
        by: "dict[str, Any]" = {"element_index": number}
        if by_point:
            left, top = FAKE_WINDOW_BOUNDS[:2]
            by = {"x": left + 220, "y": top + 50 + 30 * nth, "click_method": "app_post"}
        out = tools.dispatch_tool(
            "computer_click", {**FILES, **by}, session_key=DESK, attested=True
        )
        assert len(_calls(fake, "click")) == nth + 1, out


@pytest.mark.parametrize("who", ["they", "another call"])
def test_a_switch_that_was_turned_by_then_is_not_turned_back(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, who: str
) -> None:
    numbers = _switches(fake, "named", "")
    _read_and_run(held)
    if who == "they":
        person.clicks()
        _switches(fake, "named", "1")
    else:
        _while_the_next_waits(monkeypatch, lambda: _switches(fake, "named", "1"))
    press = {**FILES, "element_index": numbers[1]}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert not _calls(fake, "click"), out
    assert tools.REFUSAL_READ_AGAIN in out, out


def _entry(fake: Any, says: str, name: str, *, title: str = "List", line: bool = False) -> None:
    """Fake Files with one entry in sight, which *says* this beside a button. *line*: in the row of
    a table, with the button in a cell of its own, which has a word that is in no other."""
    entry = FakeNode(role="AXStaticText", value=says, frame=(20.0, 10.0, 80.0, 20.0))
    shown = (entry, FakeNode(role="AXButton", title=name, frame=(200.0, 10.0, 60.0, 20.0)))
    if line:
        word = FakeNode(role="AXStaticText", value="Mobile", frame=(120.0, 10.0, 60.0, 20.0))
        cells = ((entry,), (word, shown[1]))
        row = FakeNode(
            role="AXRow", children=tuple(FakeNode(role="AXCell", children=one) for one in cells)
        )
        shown = (FakeNode(role="AXTable", children=(row,)),)
    fake.stage_tree(
        FAKE_FILES_APP.key,
        FakeNode(role="AXWindow", title=title, frame=(0.0, 0.0, 900.0, 600.0), children=shown),
    )


#: Who changed the window since, and how the button is named. That of a number in an app behind is
#: in ``test_computer_use_desktop_agent_behind_macos.py``, with the real driver.
BY_WHOM = pytest.mark.parametrize(
    "who, by",
    [
        ("they", {"element_index": 2}),
        ("they", {"x": 450, "y": 138, "click_method": "app_post"}),
        ("another call", {"element_index": 2}),
        ("another call", {"x": 450, "y": 138, "click_method": "app_post"}),
        ("the app", {"x": 450, "y": 138, "click_method": "app_post"}),
    ],
    ids=[
        *("they, a number", "they, a point", "another call, a number", "another call, a point"),
        "the app itself, a point",
    ],
)


@BY_WHOM
@pytest.mark.parametrize(
    "name, then, now, pressed",
    [
        ("Remove", "Ana", "Ben", False),
        ("Remove", "Invoice 12", "Invoice 13", False),
        ("Remove", "12:00", "12:01", False),
        ("Open", "Ana", "Ben", False),
        ("Open", "Invoice 12", "Invoice 13", False),
        ("Open", "12:00", "12:01", True),
        ("Open", "1:05 / 3:20", "1:06 / 3:20", True),
    ],
)
def test_the_only_one_is_told_by_one_rule(
    fake,
    held,
    person: Person,
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    by: Any,
    name: str,
    then: str,
    now: str,
    pressed: bool,
) -> None:
    """The next entry has the place, the number and the button of the one before. A time goes on by
    itself, and counts only for what deletes, sends or pays by its name."""
    _entry(fake, then, name)
    person.front = who != "the app"
    _read_and_run(held)
    if who == "another call":
        _while_the_next_waits(monkeypatch, lambda: _entry(fake, now, name))
    else:
        person.types()
        _entry(fake, now, name)
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (tools.REFUSAL_READ_AGAIN in out) is not pressed, out


#: The button of :func:`_entry` by its number when it stands in the row of a table, and by its
#: place.
IN_A_LINE = pytest.mark.parametrize(
    "by",
    [{"element_index": 7}, {"x": 450, "y": 138, "click_method": "app_post"}],
    ids=["by number", "by point"],
)


@IN_A_LINE
@pytest.mark.parametrize("name", ["Remove", "Open"])
@pytest.mark.parametrize("now, pressed", [("Ben, 9:41", False), ("Ana, 9:41", True)])
def test_the_only_one_in_a_list_is_told_by_all_of_its_line(
    fake, held, person: Person, by: Any, name: str, now: str, pressed: bool
) -> None:
    """The cell that it stands in says the same in the line of anybody."""
    _entry(fake, "Ana, 9:41", name, line=True)
    _read_and_run(held)
    person.clicks()
    _entry(fake, now, name, line=True)
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@pytest.mark.parametrize(
    "name, then, now, pressed",
    [
        ("Remove", "Ana", "Ben", False),
        ("Open", "Ana", "Ben", False),
        ("Remove", "Call 12:00", "Call 12:01", False),
        ("Open", "Call 12:00", "Call 12:01", True),
    ],
)
def test_a_point_in_an_app_behind_is_for_the_page_it_was_chosen_in(
    fake, held, person: Person, name: str, then: str, now: str, pressed: bool
) -> None:
    """The app goes to the next page by itself as they work in another one."""
    person.front = False
    _entry(fake, "Ana", name, title=then)
    _read_and_run(held)
    person.types()
    _entry(fake, "Ana", name, title=now)
    press = {**FILES, "x": 450, "y": 138, "click_method": "app_post"}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


# -- an app that is behind, which they came to and left again --


def _before(fake: Any, method: str) -> "list[str]":
    """What was asked of the backend before the first *method*."""
    asked = [name for name, _ in fake.calls]
    return asked[: asked.index(method)]


@pytest.mark.parametrize("moment", ["before the call", "as the driver finds the button"])
@BOTH_WAYS
@pytest.mark.parametrize(
    "read, then, pressed",
    [
        (("Ana Ben", "0"), ("Ana Ben", "1"), False),
        (("Ana Ana", "0"), ("Ana Ana", "1"), False),
        (("Ana Ben", "0"), ("Ana Ben", "01"), False),
        (("Ana Ben", ""), ("Ana Ben", "1"), False),
        (("Ana Ben", "0"), ("Ana Ben", ""), False),
        (("Ana Ben", "01"), ("Ana Ben", "0"), False),
        (("Ana Ben", "0"), ("Ana Ben", "0"), True),
    ],
    ids=[
        *("another", "another that reads alike", "one more", "the first one"),
        *("none any more", "one less", "the same"),
    ],
)
def test_they_come_to_an_app_behind_select_something_and_go(
    fake, held, person: Person, by: Any, read: Any, then: Any, pressed: bool, moment: str
) -> None:
    """The app is behind when it is read and when the press comes, which says nothing of that."""

    def visit() -> None:
        person.visits()
        _mail(fake, *then)

    person.front = False
    _mail(fake, *read)
    _read_and_run(held)
    if moment == "before the call":
        visit()
    else:
        person.before = visit
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out) is not pressed, out
    if not pressed and (moment == "before the call" or "x" not in by):
        assert tools.REFUSAL_READ_AGAIN in out and "Messages" in out, out


@INTO_A_FIELD
def test_they_come_to_an_app_behind_select_a_text_and_go(
    fake, held, person: Person, tool: str, args: Any
) -> None:
    person.front, person.marked = False, ("", (3, 0))
    _mail(fake, "Ana Ben", "0")
    _read_and_run(held)
    person.visits()
    person.marked = ("Dear Ana", (0, 8))
    call = {**FILES, "element_index": FIELD, **args}
    out = tools.dispatch_tool(f"computer_{tool}", call, session_key=DESK, attested=True)
    assert not _calls(fake, tool), out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out, out


@pytest.mark.parametrize("theirs", [True, False], ids=["they work", "nobody is there"])
@pytest.mark.parametrize(
    "tool, args",
    [
        ("click", {"element_index": DELETE}),
        ("press_key", {"element_index": LIST, "key": "delete"}),
        ("type_text", {"element_index": FIELD, "text": "Ben"}),
    ],
    ids=["a press", "a key", "a text"],
)
def test_while_they_work_in_another_app_only_what_is_selected_is_read(
    fake, held, person: Person, tool: str, args: Any, theirs: bool
) -> None:
    """So the agent is not slower for it, and not at all when nobody did anything."""
    person.front = False
    _mail(fake, "Ana Ben", "0")
    _read_and_run(held)
    if theirs:
        person.types()
    out = tools.dispatch_tool(
        f"computer_{tool}", {**FILES, **args}, session_key=DESK, attested=True
    )
    assert len(_calls(fake, tool)) == 1, out
    shots = _before(fake, tool).count("snapshot")
    assert shots == 2, "the agent's own, and the one for the fingerprint"
    assert bool(person.asked) is theirs


@pytest.mark.parametrize(
    "tool, args, method",
    [
        ("click", {"element_index": THIRD}, "click"),
        ("click", {"element_index": FIELD}, "click"),
        ("scroll", {"element_index": LIST, "direction": "down"}, "scroll"),
    ],
    ids=["a click on a row", "a click in a field", "a scroll"],
)
def test_what_acts_on_no_choice_asks_for_none(
    fake, held, person: Person, tool: str, args: Any, method: str
) -> None:
    person.front = False
    _mail(fake, "Ana Ben Cem", "0")
    _read_and_run(held)
    person.visits()
    _mail(fake, "Ana Ben Cem", "1")
    out = tools.dispatch_tool(
        f"computer_{tool}", {**FILES, **args}, session_key=DESK, attested=True
    )
    assert len(_calls(fake, method)) == 1, out
    assert not person.asked


@pytest.mark.parametrize("then, pressed", [("1", False), ("0", True)], ids=["another", "the same"])
def test_when_the_app_does_not_say_it_in_time_the_window_tells(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch, then: str, pressed: bool
) -> None:
    """It is walked once more for the call, however long they go on in their own app."""

    def late(*_args: Any) -> None:
        raise TimeoutError

    monkeypatch.setattr(fake, "chosen", late)
    person.front = False
    _mail(fake, "Ana Ben", "0")
    _read_and_run(held)
    person.visits()
    _mail(fake, "Ana Ben", then)
    person.before = person.types
    press = {**FILES, "element_index": DELETE}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out) is not pressed, out


@BOTH_WAYS
@pytest.mark.parametrize(
    "read, then, pressed",
    [
        *(("8", "9", False), ("8", "8", True), ("0", "09", False), ("0", "0", True)),
        *(("", "9", False), ("", "", True)),
    ],
    ids=["another", "the same", "one more", "the same, near", "the first one", "none at all"],
)
@pytest.mark.parametrize("where", ["in a field", "in another window"])
@pytest.mark.parametrize("button", ["Delete", ""], ids=["Delete", "an icon"])
def test_a_selected_row_that_nothing_else_shows_is_looked_for(
    fake,
    held,
    person: Person,
    by: Any,
    read: str,
    then: str,
    pressed: bool,
    where: str,
    button: str,
) -> None:
    """They select a row in an app behind, and give the focus to something else there before they
    go. The list goes on so far from the button that the driver does not come by all of it. One look
    for a call, however long they go on in their own app."""
    names, focus = "Cem " * 8 + "Ana Ben", "Search" if where == "in a field" else ""
    person.front, person.tells = False, bool(focus)
    _mail(fake, names, read, focus=focus, button=button)
    _read_and_run(held)
    person.visits()
    _mail(fake, names, then, focus=focus, button=button)
    person.before = person.types
    out = tools.dispatch_tool("computer_click", {**FILES, **by}, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == pressed, out
    assert (POINT_OLD in out) is not pressed, out
    if pressed and "x" not in by:
        shots = _before(fake, "click").count("snapshot")
        assert shots == 3, "the agent's own, the look, and the one for the fingerprint"


def test_a_row_selected_after_the_reply_to_another_call_is_looked_for_too(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The call goes by the reading of that reply by then, and nothing else shows the row there
    either."""
    names = "Cem " * 8 + "Ana Ben"
    person.front = person.tells = False
    _mail(fake, names, "8")
    _read_and_run(held)
    _while_the_next_waits(monkeypatch, lambda: _mail(fake, f"{names} Eve", "8"))

    def comes() -> None:
        person.visits()
        _mail(fake, f"{names} Eve", "9")

    person.before = comes
    press = {**FILES, "element_index": DELETE}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert not _calls(fake, "click") and POINT_OLD in out, out


@pytest.mark.parametrize(
    "where, names, picked",
    [
        *(("in a field", "Ana Ben", "0"), ("in another window", "Ana Ben", "0")),
        *(("in the list", "Cem " * 20 + "Ana", "8"), ("in the list", "Cem " * 20 + "Ana", "")),
    ],
)
def test_a_selected_row_that_is_seen_anyway_costs_no_look(
    fake, held, person: Person, where: str, names: str, picked: str
) -> None:
    """The driver holds one that it comes by to the reading itself, and one of the list with the
    focus is read alone."""
    person.front, person.tells = False, where != "in another window"
    focus = "Search" if where == "in a field" else ""
    button = "Delete" if names == "Ana Ben" else "Open"  # A Delete is for each row of a long list.
    _mail(fake, names, picked, page=False, focus=focus, button=button)
    _read_and_run(held)
    person.types()
    press = {**FILES, "element_index": DELETE}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 1, out
    shots = _before(fake, "click").count("snapshot")
    assert shots == 2, "the agent's own, and the one for the fingerprint"


def test_when_more_is_selected_than_was_read_the_window_tells(
    fake, held, person: Person, monkeypatch: pytest.MonkeyPatch
) -> None:
    chosen = fake.chosen
    monkeypatch.setattr(fake, "chosen", lambda *args: replace(chosen(*args), truncated=True))
    person.front = False
    _mail(fake, "Ana Ben", "01")
    _read_and_run(held)
    person.visits()
    press = {**FILES, "element_index": DELETE}
    out = tools.dispatch_tool("computer_click", press, session_key=DESK, attested=True)
    assert len(_calls(fake, "click")) == 1, out
    assert _before(fake, "click").count("snapshot") > 2, "the window was looked at again"
