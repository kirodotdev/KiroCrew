"""A number in an app that is behind, once the person can have changed what has it.

A number is a place in the window's tree. When the person comes to an app behind, sorts its list
and goes back to their own, the third row is another one, and its Remove reads the same. In front
the window is looked at again before the act. Behind, their hands are in another app all the time,
so no walk more is made for it: the driver walks to the number anyway, and the rows that it meets
are held to those of the reading that the number is of. So are the words beside a button that is the
only one with its name, and whose page and selected row a button or a field is for.

The real dispatcher and the real macOS driver run here on the fake frameworks, so each test tells
which element was pressed, written or typed into.
"""

from __future__ import annotations

import time
from itertools import count
from typing import Any, Callable

import pytest
from computer_use_api_helpers import home_fixture  # noqa: F401 -- requested by name
from computer_use_desktop_agent_helpers import (  # noqa: F401 -- fixtures are requested by name
    DESK,
    Idle,
    clock_fixture,
    held_fixture,
    idle_fixture,
    keystone_fixture,
)
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- requested by name
    _APP,
    _frame,
    _stage_element,
    _stage_window,
    fakes_fixture,
)
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes
from test_computer_use_macos_lookup_drift import mac_fixture  # noqa: F401 -- requested by name

from kiro_crew.computer_use import (
    chromium_page_macos,
    desktop_agent,
)
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import (
    macos_driver,
    macos_ffi,
    selection_macos,
    service,
    snapshot_macos,
    tools,
    what_changed,
)
from kiro_crew.computer_use.desktop_agent.hold import (
    CG_EVENT_KEY_DOWN,
    COUNTED_EVENT_TYPES,
    POINT_OLD,
    Hold,
)
from kiro_crew.computer_use.types import AX_PRESS_LADDER, ERROR_PREFIX, Snapshot
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# ``fakes`` replaces ctypes.CDLL and find_library, so the handle caches are put back.
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

REMOVE = {"role": "AXButton", "title": "Remove", "actions": ["AXPress"]}
AMOUNT = {"role": "AXTextField", "title": "Amount", "value": "1", "settable": True}
#: Every verb that changes what has a number, with the control of a line that it is for.
VERBS: "dict[str, tuple[dict[str, Any], dict[str, Any]]]" = {
    "click": (REMOVE, {}),
    "perform_action": (REMOVE, {"action": "AXPress"}),
    "set_value": (AMOUNT, {"value": "2"}),
    "type_text": (AMOUNT, {"text": "2"}),
    "press_key": (AMOUNT, {"key": "return"}),
}
EVERY_VERB = pytest.mark.parametrize("verb", VERBS)
SEND = dict(REMOVE, title="Send")
#: A draft, in a field that takes a press too.
MESSAGE = dict(AMOUNT, title="Message", value="Hi Ana,", actions=["AXPress"])
#: The box of a page, which marks the line that it stands in.
BOX = {"role": "AXCheckBox", "actions": ["AXPress"]}
#: More rows than the driver goes behind a number.
NOTES = [{"role": "AXStaticText", "title": f"note {n}"} for n in range(what_changed.PAST + 9)]
#: A text that no reply shows.
KEPT_BACK = "machine example.org login me password hunter2xyz9"


#: How the name of a line stands in it: as a text, or in a field of its own. Or the line says it
#: itself, and the text in it is the same in each.
TOLD = {"role": "AXStaticText"}
WRITTEN = {"role": "AXTextField", "title": "Name", "settable": True}
ITSELF: "dict[str, Any]" = {}
#: What a list is, and what one of its lines. A list of a page has no rows. A form is no list.
OUTLINE, PAGE_LIST = ("AXOutline", "AXRow"), ("AXList", "AXGroup")
FORM = ("AXGroup", "AXGroup")


class People:
    """A window behind with a list: each line has a name and a *control*, which comes *first* in
    some. *above* and *below*: what stands over the list, and under it in a group of its own. *name*
    and *kind*: how a name is given, and the roles of the list and of a line. *hint*: what stands
    with each control in a group."""

    def __init__(
        self,
        fakes: _Fakes,
        control: Any,
        *,
        first: bool = False,
        above: Any = (),
        below: Any = (),
        title: str = "",
        name: "dict[str, Any]" = TOLD,
        kind: "tuple[str, str]" = OUTLINE,
        hint: str = "",
    ) -> None:
        self.fakes, self.control, self.first, self.hint = fakes, control, first, hint
        self.name, self.line = name, kind[1]
        self.list = fakes.new_element()
        listed = {"handle": self.list, "role": kind[0], "title": "People"}
        self.lines: "dict[str, int]" = {}
        #: Whose each control is, by its handle.
        self.whose: "dict[int, str]" = {}
        #: Where each text stands: its element and the attribute.
        self.texts: "dict[str, tuple[int, str]]" = {}
        over, under = (
            [dict(one, handle=fakes.new_element()) for one in some] for some in (above, below)
        )
        self.whose |= {one["handle"]: one["title"] for one in (*over, *under)}
        self.texts |= {one["title"]: (one["handle"], "AXTitle") for one in (*over, *under)}
        group = {"role": "AXGroup", "title": "Below", "children": under}
        self.window = _stage_window(fakes, children=[*over, listed, *([group] if under else [])])
        fakes.ax.attrs[_H_ELEMENT, "AXFrontmost"] = fakes.new_bool(False)
        self.stand("Ana Ben Cem")
        self.titled(title or "People")

    def stand(self, names: str) -> None:
        """The lines are those of *names*, in this order."""
        for name in names.split():
            if name not in self.lines:
                control, text = self.fakes.new_element(), self.fakes.new_element()
                self.whose[control], self.texts[name] = name, (text, "AXValue")
                line, said = {"role": self.line}, dict(self.name, value=name, handle=text)
                if self.name is ITSELF:
                    line, said = {**said, **line}, dict(TOLD, value="Active")
                inside, own = [said], dict(self.control, handle=control)
                if self.hint:
                    beside = [dict(TOLD, value=self.hint), own]
                    own = {"role": "AXGroup", "title": "Details", "children": beside}
                inside.insert(0 if self.first else 1, own)
                self.lines[name] = _stage_element(self.fakes, dict(line, children=inside))
        rows = self.fakes.new_array([self.lines[name] for name in names.split()])
        self.fakes.ax.attrs[self.list, "AXChildren"] = rows

    def titled(self, title: str) -> None:
        self.fakes.ax.attrs[self.window, "AXTitle"] = self.fakes.new_string(title)

    def says(self, text: str, now: str) -> None:
        """What said *text* at first says this *now*."""
        self.fakes.ax.attrs[self.texts[text]] = self.fakes.new_string(now)

    def select(self, name: str) -> None:
        for one, line in self.lines.items():
            self.fakes.ax.attrs[line, "AXSelected"] = self.fakes.new_bool(one == name)

    def writes(self, text: str) -> None:
        """The draft says this now."""
        self.fakes.ax.attrs[self.texts["Message"][0], "AXValue"] = self.fakes.new_string(text)

    def tick(self, *names: str, focus: str) -> None:
        """The boxes in the lines of *names* are ticked, and the one in that of *focus* has the
        focus."""
        attrs = self.fakes.ax.attrs
        for box, name in self.whose.items():
            line = self.lines.get(name)
            if line is None:
                continue
            attrs[box, "AXValue"] = self.fakes.new_number(int(name in names))
            for one, above in ((box, line), (line, self.list), (self.list, self.window)):
                attrs[one, "AXParent"], attrs[one, "AXWindow"] = above, self.window
            if name == focus:
                attrs[_H_ELEMENT, "AXFocusedUIElement"] = box

    def focus(self, title: str) -> None:
        """What is called *title* has the focus in this window."""
        attrs, one = self.fakes.ax.attrs, self.texts[title][0]
        attrs[_H_ELEMENT, "AXFocusedUIElement"] = one
        attrs[one, "AXParent"] = attrs[one, "AXWindow"] = self.window

    def caret(self, title: str, at: "int | None") -> None:
        """They clicked in the field that is called *title*, ahead of its character *at*, or the
        app does not say where."""
        self.focus(title)
        attrs, where = self.fakes.ax.attrs, (self.texts[title][0], "AXSelectedTextRange")
        attrs.pop(where, None)
        if at is not None:
            attrs[where] = self.fakes.ax.ax_value(macos_ffi.K_AX_VALUE_CF_RANGE, at, 0)

    def reached(self) -> "list[str]":
        """Whose control was pressed, written or given the keys, each once."""
        calls = self.fakes.ax.calls
        acts = ("AXUIElementPerformAction", "AXUIElementSetAttributeValue")
        hits = [args[0] for name, args in calls if name in acts and args[0] in self.whose]
        return [self.whose[one] for one in dict.fromkeys(hits)]


@pytest.fixture(autouse=True)
def _in_time(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """What is selected is read in time, however busy the host is."""
    _floor_monkeypatch.setattr(selection_macos, "MAX_SECS", FALLBACK_TIMEOUT_SECS)


@pytest.fixture(name="works")
def works_fixture(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    idle: Idle,  # noqa: F811
    keystone: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[], None]:
    """The person does something in another app, which is in front from the start to the end."""
    made, reads = dict.fromkeys(COUNTED_EVENT_TYPES, 7), count(1)
    # It goes on with each read, since one of Windows stands still for 15 ms.
    held._clock = lambda: time.monotonic() + next(reads) / 1e6
    held._frontmost = lambda _pid: False
    held.count_presses = lambda: tuple(made.values()) * 2
    monkeypatch.setattr(macos_driver, "count_presses", held.count_presses)
    monkeypatch.setattr(what_changed, "WAIT_SECS", 0.0)

    def works() -> None:
        made[CG_EVENT_KEY_DOWN] += 1
        idle.by_type[CG_EVENT_KEY_DOWN] = 0.0

    return works


def _look(**args: Any) -> None:
    asked = {"app": _APP.name, "screenshot": False, **args}
    said = tools.dispatch_tool("computer_get_state", asked, session_key=DESK, attested=True)
    assert not said.startswith(ERROR_PREFIX), said


def _read(held: Hold, **args: Any) -> None:
    _look(**args)
    held.start_run(DESK)


def _reading() -> Snapshot:
    read = cu_index.get_shared_index().get(_APP.window_key, session_key=DESK)
    assert read is not None and read.in_front is False
    return read


def _number(title: str, nth: int = 0) -> int:
    return [rec.index for rec in _reading().elements if rec.title == title][nth]


def _call(verb: str, number: int) -> str:
    asked = {"app": _APP.name, "element_index": number, **VERBS[verb][1]}
    return tools.dispatch_tool(f"computer_{verb}", asked, session_key=DESK, attested=True)


@pytest.fixture(name="walks")
def walks_fixture(monkeypatch: pytest.MonkeyPatch) -> "list[int]":
    """How many rows each walk of the window met."""
    walks: "list[int]" = []
    real = snapshot_macos._walk

    def walk(*args: Any, **kwargs: Any) -> Any:
        out = real(*args, **kwargs)
        walks.append(len(out[0]))
        return out

    monkeypatch.setattr(snapshot_macos, "_walk", walk)
    return walks


@EVERY_VERB
@pytest.mark.parametrize("first", [False, True], ids=["after its name", "ahead of its name"])
def test_a_sorted_list_gives_a_number_to_another_line(
    mac: _Fakes, held: Hold, works: Callable[[], None], verb: str, first: bool  # noqa: F811
) -> None:
    """Refused, and the window is shown as it is now."""
    control = VERBS[verb][0]
    people = People(mac, control, first=first)
    _read(held)
    number = _number(control["title"])
    people.stand("Ben Ana Cem")
    works()

    out = _call(verb, number)

    assert people.reached() == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out, out
    assert out.index('"Ben"') < out.index('"Ana"'), out


@EVERY_VERB
@pytest.mark.parametrize("nth, whose", enumerate(["Ana", "Ben", "Cem"]))
def test_a_list_that_stands_as_it_did_keeps_its_numbers(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    verb: str,
    nth: int,
    whose: str,
) -> None:
    control = VERBS[verb][0]
    people = People(mac, control)
    _read(held)
    works()

    out = _call(verb, _number(control["title"], nth))

    assert people.reached() == [whose], out
    assert POINT_OLD not in out, out


@EVERY_VERB
def test_the_only_one_with_its_name_is_still_itself(
    mac: _Fakes, held: Hold, works: Callable[[], None], verb: str  # noqa: F811
) -> None:
    """Whatever the list above it does, which is no part of what it stands in."""
    only = dict(VERBS[verb][0], title="All")
    people = People(mac, VERBS[verb][0], below=[{"role": "AXStaticText", "title": "Show"}, only])
    _read(held)
    number = _number("All")
    people.stand("Cem Ben Ana")
    works()

    out = _call(verb, number)

    assert people.reached() == ["All"], out
    assert POINT_OLD not in out, out


def test_a_second_one_that_came_in_on_top_has_the_number(
    mac: _Fakes, held: Hold, works: Callable[[], None]  # noqa: F811
) -> None:
    """There was one Remove, and there are two."""
    people = People(mac, REMOVE)
    people.stand("Ana")
    _read(held)
    number = _number("Remove")
    people.stand("Ben Ana")
    works()

    out = _call("click", number)

    assert people.reached() == [], out
    assert POINT_OLD in out, out


@pytest.mark.parametrize("verb", ["set_value", "type_text", "press_key"])
@pytest.mark.parametrize("names, sent", [("Ben Ana Cem", False), ("Ana Cem Ben", True)])
def test_the_only_field_that_was_read_can_be_one_of_several(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    verb: str,
    names: str,
    sent: bool,
) -> None:
    """The read ended after the first line, so nothing says that the others have a field of that
    name too. They all hold the same amount. Return can send what they wrote in one of them."""
    people = People(mac, AMOUNT)
    _read(held, max_tree_nodes=6)
    number = _number("Amount")
    people.stand(names)
    works()

    out = _call(verb, number)

    sends = verb == "press_key"
    assert people.reached() == (["Ana"] if sent and not sends else []), out
    assert (POINT_OLD in out) is (sends or not sent), out
    assert (what_changed.READ_ALL in out) is sends, out


@pytest.mark.parametrize("verb", ["set_value", "type_text", "press_key"])
@pytest.mark.parametrize("now, sent", [("Ben, 9:41", False), ("Ana, 9:42", True)])
@pytest.mark.parametrize(
    "name, kind",
    [(TOLD, OUTLINE), (WRITTEN, OUTLINE), (TOLD, PAGE_LIST), (WRITTEN, PAGE_LIST)],
    ids=["a text", "a field", "a text, no rows", "a field, no rows"],
)
def test_a_field_is_for_the_line_that_it_stands_in(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    verb: str,
    now: str,
    sent: bool,
    name: Any,
    kind: Any,
) -> None:
    """The list shows one line, and another one by then, with the same amount in its field. Whose it
    is can stand in a field too, which Return sends along, so there each word counts."""
    sent = sent and not (verb == "press_key" and name is WRITTEN)
    people = People(mac, AMOUNT, name=name, kind=kind)
    people.stand("Ana")
    people.says("Ana", "Ana, 9:41")
    _read(held)
    number = _number("Amount")
    people.says("Ana", now)
    works()

    out = _call(verb, number)

    assert people.reached() == (["Ana"] if sent else []), out
    assert (POINT_OLD in out) is not sent, out


@pytest.mark.parametrize("kind", [OUTLINE, PAGE_LIST], ids=["a row", "no row"])
@pytest.mark.parametrize(
    "verb, control",
    [*VERBS.items(), ("click", (dict(REMOVE, title="Open"), {}))],
    ids=[*VERBS, "a click that deletes nothing"],
)
def test_a_line_can_have_its_name_on_itself(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    verb: str,
    control: Any,
    kind: Any,
) -> None:
    """Ben has the place of Ana after a sync, and all that stands in his line reads the same."""
    people = People(mac, control[0], name=ITSELF, kind=kind)
    people.stand("Ana")
    _read(held)
    number = _number(control[0]["title"])
    people.says("Ana", "Ben")
    works()

    out = _call(verb, number)

    assert people.reached() == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out and '"Ben"' in out, out


@pytest.mark.parametrize("name", ["Remove", "Open"])
def test_a_name_that_stands_over_the_list_too_still_tells_the_line(
    mac: _Fakes, held: Hold, works: Callable[[], None], name: str  # noqa: F811
) -> None:
    """So no word of the window stands nowhere else in it, and both are another's by then."""
    people = People(mac, dict(REMOVE, title=name), above=[dict(TOLD, title="", value="Ana")])
    people.stand("Ana")
    del mac.ax.attrs[people.list, "AXTitle"]
    _read(held)
    number = _number(name)
    people.says("Ana", "Ben")
    mac.ax.attrs[people.texts[""][0], "AXValue"] = mac.new_string("Ben")
    works()

    out = _call("click", number)

    assert people.reached() == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out, out


def _while_it_waits(monkeypatch: pytest.MonkeyPatch, does: Callable[[], Any]) -> None:
    """Another call of the same message *does* this while the next one waits for its turn. Nobody
    else does anything."""
    waits, others = desktop_agent.person_wait, iter([does])

    def after_the_other(*args: Any) -> "str | None":
        for other in others:
            other()
        return waits(*args)

    monkeypatch.setattr(desktop_agent, "person_wait", after_the_other)


@pytest.mark.parametrize(
    "name, kind",
    [(TOLD, OUTLINE), (ITSELF, OUTLINE), (ITSELF, ("AXGrid", "AXCell"))],
    ids=["in the line", "on the line", "on a cell of a grid"],
)
@pytest.mark.parametrize("button", ["Remove", "Open"])
def test_two_presses_on_one_number_take_one_line_away(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    button: str,
    name: Any,
    kind: Any,
) -> None:
    """Of one message. The first takes Ana out of the list, and Ben comes up to her place."""
    people = People(mac, dict(REMOVE, title=button), name=name, kind=kind)
    people.stand("Ana")
    _read(held)
    number, press = _number(button), mac.ax.AXUIElementPerformAction

    def takes_it_away(*args: Any) -> Any:
        people.stand("Ben")
        return press(*args)

    mac.ax.AXUIElementPerformAction = _FakeFn(takes_it_away)
    _while_it_waits(monkeypatch, lambda: _call("click", number))
    out = _call("click", number)

    assert people.reached() == ["Ana"], out
    assert tools.REFUSAL_READ_AGAIN in out and '"Ben"' in out, out


@pytest.mark.parametrize("who", ["another call", "they"])
@pytest.mark.parametrize("verb", ["type_text", "set_value"])
@pytest.mark.parametrize(
    "name, then, sent",
    [(TOLD, "Ben Cem", False), (WRITTEN, "Ana Lee", False), (TOLD, "Ana Ben Cem", True)],
    ids=["gone", "a longer name", "there"],
)
def test_a_field_of_a_form_read_in_part_is_for_the_entry_it_was_chosen_in(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    who: str,
    verb: str,
    name: "dict[str, Any]",
    then: str,
    sent: bool,
) -> None:
    """The read ended ahead of Ben's field, so it does not show that there are two of that name.
    Ana's entry goes, and his comes up to its place, with the same hint beside the field. So a
    name ahead of it that has more words now can be that of another too."""
    people = People(mac, AMOUNT, kind=FORM, hint="Optional", name=name)
    _read(held)
    number = _number("Amount")
    most = {"max_tree_nodes": number + 3}  # a row is held for each of the two entries behind
    _look(**most)
    assert _reading().truncated and _number("Amount") == number

    def happens() -> None:
        if name is WRITTEN:
            people.says("Ana", then)
        else:
            people.stand(then)

    if who == "they":
        happens()
        works()
    else:
        _while_it_waits(monkeypatch, lambda: (happens(), _look(**most)))  # the reply to it
    out = _call(verb, number)

    assert people.reached() == (["Ana"] if sent else []), out
    assert (tools.REFUSAL_READ_AGAIN in out and then.split()[0] in out) is not sent, out


@pytest.mark.parametrize("verb", ["type_text", "set_value"])
@pytest.mark.parametrize(
    "then", ["a longer name", "the same words", "no label behind it yet", "the same"]
)
def test_a_field_of_a_form_read_in_part_is_for_all_that_was_read_there(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    verb: str,
    then: str,
) -> None:
    """They switch to another payment and go back to their own app. Its Amount has the number of the
    one before, with the same hint beside it and the same notes below. So the other words ahead of
    it count, and so does the label behind it, which is missing when the window ends there now."""
    amount = dict(AMOUNT, value="", handle=mac.new_element())
    group = {"role": "AXGroup", "title": "Details", "children": [dict(TOLD, value="USD"), amount]}
    name = dict(WRITTEN, value="Lee Ann" if then == "the same words" else "Ann")
    people = People(mac, REMOVE, above=[name, group, dict(TOLD, title="For rent"), *NOTES])
    people.whose[amount["handle"]] = "Amount"
    mac.ax.attrs[amount["handle"], "AXValue"] = mac.new_string("")
    _read(held)
    number = _number("Amount")
    _look(max_tree_nodes=number + 20)
    assert _reading().truncated and _number("Amount") == number
    if then == "no label behind it yet":
        left = [people.texts[title][0] for title in ("Name", "Details")]
        mac.ax.attrs[people.window, "AXChildren"] = mac.new_array(left)
    elif then != "the same":
        mac.ax.attrs[people.texts["Name"][0], "AXValue"] = mac.new_string("Ann Lee")
    works()

    out = _call(verb, number)

    sent = then == "the same"
    assert people.reached() == (["Amount"] if sent else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize("part", [False, True], ids=["all of it was read", "a part of it"])
def test_a_text_and_the_send_of_one_message_both_go_out(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    part: bool,
) -> None:
    """Nobody else did anything there, so the press is not handed back for what the agent wrote.
    When only a part of the window was read it is, once: there each row counts."""
    send, attach = (
        dict(one, handle=mac.new_element()) for one in (SEND, dict(SEND, title="Attach"))
    )
    bar = {"role": "AXGroup", "title": "Tools", "children": [send, attach]}
    people = People(mac, AMOUNT, above=[bar], below=[MESSAGE, *NOTES])
    people.whose[send["handle"]] = "Send"
    _read(held)
    number, message = _number("Send"), _number("Message")
    most = {"max_tree_nodes": message + 9} if part else {}
    _look(**most)
    assert _reading().truncated is part

    def writes() -> None:
        _call("type_text", message)
        people.writes("Hi Ana, I am late.")
        _look(**most)  # its reply

    _while_it_waits(monkeypatch, writes)
    out = _call("click", number)

    assert (tools.REFUSAL_READ_AGAIN in out) is part, out
    if part:
        assert people.reached() == ["Message"], out
        out = _call("click", number)
    assert people.reached() == ["Message", "Send"], out


@pytest.mark.parametrize(
    "happens, sent",
    [
        ("a call writes", True),
        ("they work, a call writes", False),
        ("they write", False),
        ("they write, a call reads", False),
        ("a call writes, they write", False),
    ],
)
@pytest.mark.parametrize("verb", ["type_text", "press_key", "perform_action", "click"])
def test_only_what_the_agent_wrote_in_a_field_is_sent(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    verb: str,
    happens: str,
    sent: bool,
) -> None:
    """A text and Return of one message: Return sends the text. But they can have come to the app,
    stopped in the middle of a sentence there, and gone back, before the reply to the text read the
    window or after it. No app says who wrote what, so a text is the agent's only when they did
    nothing at all since the read. Else the Return is handed back once, with the text."""
    people = People(mac, AMOUNT, below=[dict(MESSAGE, value="")])
    _read(held)
    number, waits, steps = _number("Message"), desktop_agent.person_wait, iter(happens.split(", "))

    def meanwhile(*args: Any) -> "str | None":
        for step in steps:
            if step.startswith("they"):
                works()
            if step.endswith("writes"):
                people.writes("Hi Ana,")
            if step == "they write":
                people.writes("Hi Ana, I think we should")
            if step.startswith("a call"):
                _look()  # its reply
        return waits(*args)

    monkeypatch.setattr(desktop_agent, "person_wait", meanwhile)
    out = _call(verb, number)

    sent = sent or verb == "click"
    assert people.reached() == (["Message"] if sent else []), out
    assert out.startswith(ERROR_PREFIX) is not sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out
    if not sent:
        assert ("I think we should" if "they write" in happens else "Hi Ana,") in out, out
        out = _call(verb, number)
        assert people.reached() == ["Message"], out


@pytest.mark.parametrize("far", [False, True], ids=["near it", "farther than the driver goes"])
@pytest.mark.parametrize(
    "verb, name, pressed",
    [
        ("click", "Send", False),
        ("perform_action", "Send", False),
        ("press_key", "Attach", False),
        ("type_text", "Attach", False),
        ("click", "Attach", True),
        ("press_key", "Subject", False),
        ("perform_action", "Subject", False),
        ("type_text", "Subject", True),
        ("click", "Subject", True),
    ],
)
@pytest.mark.parametrize(
    "drawn",
    [{"role": "AXButton"}, {"role": "AXStaticText"}, {"role": "AXButton", "settable": True}],
    ids=["a button", "a text", "a button with the mark of a field"],
)
def test_a_send_goes_by_the_draft_wherever_it_stands(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    drawn: "dict[str, Any]",
    verb: str,
    name: str,
    pressed: bool,
    far: bool,
) -> None:
    """They came to the draft, stopped in the middle of a sentence, and went back to their own app.
    Return in the subject sends the draft too, and so can a key for what is no field. An app can
    draw its buttons as texts."""
    buttons = [
        {**REMOVE, **drawn, "title": one, "handle": mac.new_element()} for one in ("Send", "Attach")
    ]
    bar = {"role": "AXGroup", "title": "Tools", "children": buttons}
    subject = dict(MESSAGE, title="Subject", value="Hi")
    people = People(mac, AMOUNT, above=[bar, subject], below=[*(NOTES if far else ()), MESSAGE])
    people.whose |= {one["handle"]: one["title"] for one in buttons}
    _read(held)
    number = _number(name)
    people.writes("Hi Ana, I think we should")
    works()

    out = _call(verb, number)

    assert people.reached() == ([name] if pressed else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out
    assert pressed or "I think we should" in out, out


@pytest.mark.parametrize(
    "far, rows",
    [(False, 1000), (True, 1000), (True, 20)],
    ids=["near it", "farther than the driver goes", "where the reading did not get to"],
)
@pytest.mark.parametrize(
    "name, pressed", [("Pay", False), ("Delete", False), ("", False), ("Open", True)]
)
def test_what_deletes_sends_or_pays_is_for_all_that_the_window_had(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    name: str,
    pressed: bool,
    far: bool,
    rows: int,
) -> None:
    """They came to the app, chose another account, and went back to their own. Nothing beside the
    button says so, and no name of it says what it goes by. It is handed back once, and so is a
    button that has none. Of a window that was not read to its end nobody can tell."""
    bar = {"role": "AXGroup", "title": "Tools"}
    button, close = (dict(REMOVE, title=one, handle=mac.new_element()) for one in (name, "Close"))
    account = {"role": "AXPopUpButton", "title": "Account", "value": "Home"}
    above = [dict(bar, children=[button, close]), *(NOTES if far else ()), account]
    people = People(mac, REMOVE, above=above)
    people.stand("")  # A line of a list that nobody read would ask for a look by itself.
    people.whose[button["handle"]] = "it"
    _read(held, max_tree_nodes=rows)
    assert _reading().truncated is (rows == 20)
    number = _number(name)
    mac.ax.attrs[people.texts["Account"][0], "AXValue"] = mac.new_string("Work")
    works()

    out = _call("click", number)

    assert people.reached() == (["it"] if pressed else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out
    if not pressed:
        part = rows == 20
        assert ('"Work"' in out) is not part and (what_changed.READ_ALL in out) is part, out
        if part:  # So it is as long as they work, until all of it was read.
            out = _call("click", number)
            assert people.reached() == [] and what_changed.READ_ALL in out, out
            _look(max_tree_nodes=1000)
        out = _call("click", number)
        assert people.reached() == ["it"], out


@pytest.mark.parametrize("far", [False, True], ids=["near it", "farther than the driver goes"])
@pytest.mark.parametrize(
    "chosen, was, now",
    [
        ({"role": "AXCheckBox"}, 0, 1),
        ({"role": "AXCheckBox", "subrole": "AXSwitch"}, 0, 1),
        ({"role": "AXPopUpButton"}, "Home", "Work"),
        ({"role": "AXIncrementor"}, 1, 10),
        ({"role": "AXSlider"}, 1, 10),
        ({"role": "AXStaticText"}, "Hi", "Bye"),
        ({"role": "AXPopUpButton"}, "Home", "Home"),
    ],
    ids=[
        *("a box", "a switch", "a pop-up", "a number", "where a song is", "what a chat says"),
        "the same",
    ],
)
@pytest.mark.parametrize("verb, sent", [("press_key", False), ("type_text", True)])
def test_return_is_for_what_was_chosen_in_the_form_wherever_it_stands(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    chosen: "dict[str, Any]",
    was: Any,
    now: Any,
    verb: str,
    sent: bool,
    far: bool,
) -> None:
    """They came to the app, picked something else for the message, and went back to their own. A
    text goes into its field all the same. A slider can be that of a song, and a text the last one
    of a chat: these would keep each Return back for as long as they work beside it."""
    sent = sent or was == now or chosen["role"] in ("AXSlider", "AXStaticText")
    above = [AMOUNT, *(NOTES if far else ())]
    people = People(mac, REMOVE, above=above, below=[dict(chosen, title="For it")])
    people.stand("")  # A line of a list that nobody read would ask for a look by itself.
    made = mac.new_string if isinstance(now, str) else mac.new_number
    at = (people.texts["For it"][0], "AXValue")
    mac.ax.attrs[at] = made(was)
    _read(held)
    number = _number("Amount")
    mac.ax.attrs[at] = made(now)
    works()

    out = _call(verb, number)

    assert people.reached() == (["Amount"] if sent else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize("name", ["Pay", ""], ids=["with a name", "without a name"])
@pytest.mark.parametrize(
    "now, pressed", [("Work", False), ("Home", True)], ids=["another account", "the same"]
)
def test_a_press_of_its_label_is_one_of_the_button(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    now: str,
    pressed: bool,
    name: str,
) -> None:
    """The label takes no press, so the driver goes on to the Pay around it, and for that all of
    the window counts, also when it has no name itself."""
    place = {"frame": (10.0, 10.0, 60.0, 20.0)}
    label = {"role": "AXStaticText", "title": "$30", "handle": mac.new_element(), **place}
    pay = {**REMOVE, "title": name, "handle": mac.new_element(), "children": [label], **place}
    account = {"role": "AXPopUpButton", "title": "Account", "value": "Home"}
    bar = {"role": "AXGroup", "title": "Tools", "children": [pay, {**REMOVE, "title": "Close"}]}
    people = People(mac, REMOVE, above=[bar, account])
    people.whose[pay["handle"]] = "Pay"
    _frame(mac, people.window, 0.0, 0.0, 800.0, 600.0)
    mac.ax.attrs[label["handle"], "AXParent"] = pay["handle"]
    for verb in AX_PRESS_LADDER:
        mac.ax.perform_results[label["handle"], verb] = macos_ffi.AX_ERR_ACTION_UNSUPPORTED
    _read(held)
    number = _number("$30")
    mac.ax.attrs[people.texts["Account"][0], "AXValue"] = mac.new_string(now)
    works()

    out = _call("click", number)

    assert people.reached() == (["Pay"] if pressed else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@pytest.mark.parametrize("names", ["Ana Ben", "Ana Ben Cem Dan"], ids=["one less", "one more"])
@pytest.mark.parametrize(
    "name, whose, pressed",
    [("Send", "Send", False), ("Remove", "Ben", False), ("Open", "Open", True)],
)
def test_the_end_of_the_window_tells_too(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    name: str,
    whose: str,
    pressed: bool,
    names: str,
) -> None:
    """They took the last file off a mail, or put one more on it. No other row comes in its place,
    and the next Remove was the last thing in the window."""
    buttons = [dict(REMOVE, title=one, handle=mac.new_element()) for one in ("Send", "Open")]
    people = People(mac, REMOVE, above=[{"role": "AXGroup", "title": "Tools", "children": buttons}])
    people.whose |= {one["handle"]: one["title"] for one in buttons}
    _read(held)
    number = _number(name, nth=int(name == "Remove"))
    people.stand(names)
    works()

    out = _call("click", number)

    assert people.reached() == ([whose] if pressed else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@pytest.mark.parametrize("more", [True, False], ids=["one more", "the same"])
@pytest.mark.parametrize(
    "verb, what, most",
    [
        ("click", SEND, ""),
        ("click", SEND, "max_tree_nodes"),
        ("press_key", MESSAGE, "max_tree_nodes"),
        ("click", SEND, "max_tree_depth"),
    ],
    ids=[
        *("as far as the driver goes", "as many as may be read", "as many, and Return"),
        "as deep as may be read",
    ],
)
def test_a_window_that_ends_just_where_a_walk_stops_can_have_more(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    verb: str,
    what: Any,
    most: str,
    more: bool,
) -> None:
    """One more row comes in right behind the last one, inside of it. The driver goes no farther
    than that one, or a read went as far as it may, so neither says that there is another."""
    people = People(mac, AMOUNT, above=[what, *NOTES[: 0 if most else what_changed.PAST - 10]])
    _read(held)
    number, rows = _number(what["title"]), _reading().elements
    assert most or rows[-1].index == number + what_changed.PAST
    if most:
        deepest = max(one.depth for one in rows)
        _look(**{most: deepest if most == "max_tree_depth" else len(rows)})
    read = _reading()
    assert len(read.elements) == len(rows) and not (read.truncated or read.depth_truncated)
    if more:
        inside = mac.new_array([_stage_element(mac, dict(TOLD, value="late.pdf"))])
        mac.ax.attrs[next(reversed(people.whose)), "AXChildren"] = inside
    works()

    out = _call(verb, number)

    sent = not (more or most)
    assert people.reached() == ([what["title"]] if sent else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out
    assert (what_changed.READ_ALL in out) is bool(most), out


@pytest.mark.parametrize("far", [False, True], ids=["near it", "farther than the driver goes"])
@pytest.mark.parametrize("role, says", [("AXStaticText", "value"), ("AXLink", "title")])
@pytest.mark.parametrize("now, sent", [("@Ben", False), ("@Ana", True)], ids=["Ben", "the same"])
def test_the_text_of_an_editor_can_stand_in_the_rows_inside_of_it(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    now: str,
    sent: bool,
    role: str,
    says: str,
    far: bool,
) -> None:
    """It has none itself then. Return sends what stands there, also what a link is called."""
    last = mac.new_element()
    lines = [*(NOTES if far else ()), {"role": role, says: "@Ana", "handle": last}]
    people = People(mac, REMOVE, below=[dict(MESSAGE, value="", children=lines)])
    _read(held)
    number = _number("Message")
    mac.ax.attrs[last, f"AX{says.title()}"] = mac.new_string(now)
    works()

    out = _call("press_key", number)

    assert people.reached() == (["Message"] if sent else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize("name", ["Reply", ""], ids=["named as an act", "no name"])
@pytest.mark.parametrize("verb", ["click", "type_text", "press_key", "perform_action"])
def test_a_field_is_known_by_itself_whatever_it_is_called(
    mac: _Fakes, held: Hold, works: Callable[[], None], verb: str, name: str  # noqa: F811
) -> None:
    """Far from it a mail came in, as they work in another app. A box that was ticked is nothing to
    a click in it and to a text."""
    unread, answer = dict(TOLD, title="1 unread"), dict(TOLD, title="Your answer")
    above, below = [unread, dict(BOX, title="Urgent")], [answer, dict(MESSAGE, title=name)]
    people = People(mac, REMOVE, above=above, below=below)
    people.whose[people.texts[name][0]] = "it"
    _read(held)
    number = next(rec.index for rec in _reading().elements if rec.value == MESSAGE["value"])
    people.says("1 unread", "2 unread")
    if verb in ("click", "type_text"):  # What can send the form sends that too.
        mac.ax.attrs[people.texts["Urgent"][0], "AXValue"] = mac.new_number(1)
    works()

    out = _call(verb, number)

    assert people.reached() == ["it"], out


@pytest.mark.parametrize("dialog", [False, True])
def test_a_window_that_opens_while_the_app_is_asked_gets_no_key(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    dialog: bool,
) -> None:
    """Right before the key the app is asked what is selected. Return would press the first button
    of a dialog that takes its keys by then."""
    people = People(mac, AMOUNT, below=[dict(AMOUNT, title="Message")])
    _read(held)
    number, chosen = _number("Message"), selection_macos.chosen
    works()

    def opens(*args: Any) -> Any:
        if dialog and people.reached():  # the field has the focus, and the key is next
            mac.ax.attrs[_H_ELEMENT, "AXFocusedWindow"] = mac.new_element()
        return chosen(*args)

    monkeypatch.setattr(selection_macos, "chosen", opens)
    out = _call("press_key", number)

    posted = mac.calls_named(mac.cg, "CGEventPostToPid")
    assert people.reached() == ["Message"] and len(posted) == (0 if dialog else 2), out


@pytest.mark.parametrize("verb", ["click", "perform_action"])
@pytest.mark.parametrize("name", ["Remove", "Open"])
@pytest.mark.parametrize("then, now", [("Ana", "Ben"), ("Invoice 12", "Invoice 13")])
def test_the_line_of_the_only_one_gave_way_to_another(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    verb: str,
    name: str,
    then: str,
    now: str,
) -> None:
    """The list shows one line, and another one by then: its button has the name and the number."""
    people = People(mac, dict(REMOVE, title=name))
    people.stand("Ana")
    people.says("Ana", then)
    _read(held)
    number = _number(name)
    people.says("Ana", now)
    works()

    out = _call(verb, number)

    assert people.reached() == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out and f'"{now}"' in out, out


@pytest.mark.parametrize("part", [False, True], ids=["all of it was read", "a part of it"])
@pytest.mark.parametrize("name, pressed", [("Pause", True), ("Remove", False), ("Send", False)])
@pytest.mark.parametrize("where", ["beside it", "in the title"])
@pytest.mark.parametrize(
    "then, now",
    [("12:00", "12:01"), ("45%", "46%"), ("1:05 / 3:20", "1:06 / 3:20")],
    ids=["a clock", "a percentage", "the time of a song"],
)
def test_what_goes_on_by_itself_counts_only_for_what_deletes_or_sends(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    name: str,
    pressed: bool,
    where: str,
    then: str,
    now: str,
    part: bool,
) -> None:
    """As they work in another app. It would keep the button from being pressed for good."""
    runs = {"role": "AXStaticText", "title": then}
    people = People(mac, AMOUNT, below=[runs, dict(REMOVE, title=name), *NOTES], title=then)
    _read(held)
    number = _number(name)
    _look(**({"max_tree_nodes": number + 20} if part else {}))
    assert _reading().truncated is part
    if where == "beside it":
        people.says(then, now)
    else:
        people.titled(now)
    works()

    out = _call("click", number)

    assert people.reached() == ([name] if pressed else []), out
    assert (POINT_OLD in out) is not pressed, out


def _types(mac: _Fakes, number: int, key: str) -> "tuple[bool, str]":  # noqa: F811
    """Press *key* in the field that has this *number*, or type a text there: whether it went out,
    and the reply."""
    tool, what = ("press_key", {"key": key}) if key else ("type_text", {"text": "3"})
    asked = {"app": _APP.name, "element_index": number, **what}
    out = tools.dispatch_tool(f"computer_{tool}", asked, session_key=DESK, attested=True)
    return bool(mac.calls_named(mac.cg, "CGEventPostToPid")), out


@pytest.mark.parametrize("key", ["backspace", "right", ""], ids=["Backspace", "Right", "a text"])
@pytest.mark.parametrize("sent", [False, True], ids=["another", "the same"])
@pytest.mark.parametrize("then, now", [("10:00", "12:00"), ("45%", "54%")], ids=["time", "percent"])
def test_a_time_that_they_wrote_goes_on_by_no_clock(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    key: str,
    sent: bool,
    then: str,
    now: str,
) -> None:
    """The text of an editor can stand in a row inside of it. They changed it in a window read in
    part, and left the caret where it was. The clock beside it is nothing to the field."""
    text, clock = mac.new_element(), dict(TOLD, title="09:41")
    inside = [dict(TOLD, value=then, handle=text)]
    fields = [clock, dict(MESSAGE, value="", children=inside), *NOTES]
    people = People(mac, REMOVE, below=fields)
    people.caret("Message", 2)
    _read(held)
    number = _number("Message")
    _look(max_tree_nodes=number + 20)
    assert _reading().truncated and _reading().caret == (2, 0)
    people.says("09:41", "09:42")
    if not sent:
        mac.ax.attrs[text, "AXValue"] = mac.new_string(now)
    works()

    went, out = _types(mac, number, key)

    assert went is sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize("then", ["10:00", "Free at 10:00"])
@pytest.mark.parametrize("sent", [False, True], ids=["another", "the same"])
def test_a_time_that_names_what_is_pressed_is_its_name(
    mac: _Fakes, held: Hold, works: Callable[[], None], then: str, sent: bool  # noqa: F811
) -> None:
    """A page that was read in part shows when there is room, and they went on to the next day."""
    slot = dict(REMOVE, role="AXStaticText", title="", value=then)
    people = People(mac, AMOUNT, below=[slot, *NOTES])
    people.whose[people.texts[""][0]] = "it"
    _read(held)
    number = next(rec.index for rec in _reading().elements if rec.value == then)
    _look(max_tree_nodes=number + 20)
    assert _reading().truncated
    if not sent:
        later = mac.new_string(then.replace("10", "12"))
        mac.ax.attrs[people.texts[""][0], "AXValue"] = later
    works()

    out = _call("click", number)

    assert people.reached() == (["it"] if sent else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize("part", [False, True], ids=["all of it was read", "a part of it"])
@pytest.mark.parametrize(
    "then, now, sent",
    [
        (("Subject", 3), ("Notes", 3), False),
        (("Notes", 3), ("Subject", 3), False),
        (("Notes", 3), ("Notes", 4), False),
        (("Notes", 3), ("Notes", None), False),
        (("Notes", 3), ("Notes", 3), True),
        (("Subject", 3), ("Subject", 3), True),
    ],
    ids=[
        *("into this field", "out of it", "elsewhere in it", "not told any more"),
        *("as it was", "in the other one"),
    ],
)
def test_backspace_is_for_the_field_that_the_caret_was_in(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    then: "tuple[str, int]",
    now: "tuple[str, int | None]",
    sent: bool,
    part: bool,
) -> None:
    """They came to the app behind, clicked in one of two fields and went back to their own. It is
    handed back once, also when the reading ended ahead of the other field."""
    notes, subject = (
        dict(AMOUNT, title=title, value="Hello", frame=(0.0, y, 90.0, 20.0))
        for title, y in (("Notes", 200.0), ("Subject", 400.0))
    )
    people = People(mac, REMOVE, below=[notes, *NOTES, subject])
    _frame(mac, people.window, 0.0, 0.0, 800.0, 600.0)
    people.caret(*then)
    _read(held)
    number = _number("Notes")
    _look(**({"max_tree_nodes": number + 20} if part else {}))
    assert _reading().truncated is part and _reading().caret == (then[1], 0)
    people.caret(*now)
    works()

    went, out = _types(mac, number, "backspace")

    assert went is sent, out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not sent, out
    works()
    went, out = _types(mac, number, "backspace")
    assert went, out


@EVERY_VERB
@pytest.mark.parametrize("part", [False, True], ids=["all of it was read", "a part of it"])
def test_a_time_can_be_all_that_tells_a_line_from_the_next(
    mac: _Fakes, held: Hold, works: Callable[[], None], verb: str, part: bool  # noqa: F811
) -> None:
    """They took the first one off, so each of the others has the number of the one before."""
    title = VERBS[verb][0]["title"]
    people = People(mac, VERBS[verb][0], kind=FORM)
    people.stand("9:00 10:00 11:00 12:00")
    _read(held)
    number = _number(title)
    _look(**({"max_tree_nodes": number + 5} if part else {}))
    assert _reading().truncated is part and _number(title) == number
    people.stand("10:00 11:00 12:00 13:00")
    works()

    out = _call(verb, number)

    assert people.reached() == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out, out


@EVERY_VERB
@pytest.mark.parametrize("what", ["the title", "the row"])
def test_the_only_one_is_for_the_chat_that_is_open(
    mac: _Fakes, held: Hold, works: Callable[[], None], verb: str, what: str  # noqa: F811
) -> None:
    """The next chat has a button and an empty field of the same names."""
    people = People(mac, AMOUNT, below=[dict(VERBS[verb][0], title="Reply")], title="Ana")
    people.select("Ana")
    _read(held)
    number = _number("Reply")
    if what == "the title":
        people.titled("Ben")
    else:
        people.select("Ben")
    works()

    out = _call(verb, number)

    assert people.reached() == [], out
    assert POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out, out


@pytest.mark.parametrize(
    "first, then, pressed",
    [("Ana", "Ben", False), ("Ana", "Ana", True), ("", "Ben", False), ("", "", True)],
    ids=["another", "the same", "the first one", "none at all"],
)
@pytest.mark.parametrize("drawn", ["AXButton", "AXStaticText"])
def test_a_selected_row_that_neither_the_focus_nor_the_way_shows_is_looked_for(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    drawn: str,
    first: str,
    then: str,
    pressed: bool,
) -> None:
    """They select another one, go to the search field, and back to their own app. The list stands
    farther behind the Delete than the driver goes. An app can draw that as a text."""
    search = {"role": "AXTextField", "title": "Search"}
    delete = dict(REMOVE, role=drawn, title="Delete")
    people = People(mac, AMOUNT, above=[delete, search, *NOTES])
    people.select(first)
    people.focus("Search")
    _read(held)
    number = _number("Delete")
    people.select(then)
    works()

    out = _call("click", number)

    assert people.reached() == (["Delete"] if pressed else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@pytest.mark.parametrize("focus", ["Search", "Folders"], ids=["in a field", "in another list"])
@pytest.mark.parametrize("line, name", [("AXCell", TOLD), ("AXGroup", ITSELF)])
@pytest.mark.parametrize(
    "first, then, pressed",
    [("Ana", "Ben", False), ("Ana", "Ana", True), ("", "Ben", False), ("", "", True)],
    ids=["another", "the same", "the first one", "none at all"],
)
def test_a_selected_cell_of_a_list_with_no_rows_is_looked_for(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    first: str,
    then: str,
    pressed: bool,
    line: str,
    name: Any,
    focus: str,
) -> None:
    """As of icons, and for a button that goes by no field, so that nothing else asks for a look."""
    search, folders = {"role": "AXTextField", "title": "Search"}, {"role": "AXOutline"}
    above = [dict(REMOVE, title="Open"), search, dict(folders, title="Folders"), *NOTES]
    people = People(mac, AMOUNT, above=above, kind=("AXList", line), name=name)
    for one, place in ((people.window, 0), (people.list, 300), (people.texts["Folders"][0], 20)):
        _frame(mac, one, 0, place, 200, 200)
    people.select(first)
    people.focus(focus)
    _read(held)
    number = _number("Open")
    people.select(then)
    works()

    out = _call("click", number)

    assert people.reached() == (["Open"] if pressed else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@pytest.fixture(name="types_on")
def types_on_fixture(
    works: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> Callable[[], None]:
    """They do something in their own app before the call, and go on as the window is looked at."""
    look = service.ComputerUseService.look_again

    def looks(*args: Any) -> Any:
        now = look(*args)
        works()
        return now

    monkeypatch.setattr(service.ComputerUseService, "look_again", looks)
    return works


@pytest.mark.parametrize("name", ["Delete", "Open"])
@pytest.mark.parametrize("kind", [OUTLINE, PAGE_LIST], ids=["rows", "no rows"])
@pytest.mark.parametrize("far", [False, True], ids=["near it", "farther than the driver goes"])
@pytest.mark.parametrize("first", ["", "Ana Ben"], ids=["none", "two"])
@pytest.mark.parametrize("more", ["", " Cem"], ids=["the same", "one more"])
def test_the_lines_that_are_ticked_in_a_page_are_looked_for(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    types_on: Callable[[], None],
    first: str,
    more: str,
    far: bool,
    kind: Any,
    name: str,
) -> None:
    """No list says which of its lines have a ticked box, also when the focus is in it: they tick
    one, go to the box of another line, and back to their own app."""
    button = mac.new_element()
    both = [dict(REMOVE, title=name, handle=button), dict(REMOVE, title="Rename")]
    bar = {"role": "AXToolbar", "title": "Tools", "children": both}
    people = People(mac, BOX, above=[bar, *(NOTES if far else ())], kind=kind)
    people.whose[button] = name
    people.tick(*first.split(), focus="Ana")
    _read(held)
    number, pressed = _number(name), not more
    people.tick(*(first + more).split(), focus="Ben")
    types_on()

    out = _call("click", number)

    assert people.reached() == ([name] if pressed else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@pytest.mark.parametrize("name", ["Delete", "Open"])
@pytest.mark.parametrize("then, pressed", [("Ana", False), ("", True)], ids=["ticked", "as it was"])
def test_a_box_behind_the_last_row_that_the_driver_comes_by_is_looked_for(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    name: str,
    then: str,
    pressed: bool,
) -> None:
    """The driver gets to the line, and its box is the next row. They ticked it and went back."""
    between = NOTES[: what_changed.PAST - 2]
    people = People(mac, BOX, first=True, above=[dict(REMOVE, title=name), *between])
    people.stand("Ana")
    people.tick(focus="Ana")
    _read(held)
    number, (line, box) = _number(name), (
        next(rec.index for rec in _reading().elements if rec.role == role)
        for role in ("AXRow", "AXCheckBox")
    )
    assert (line, box) == (number + what_changed.PAST, line + 1)
    people.tick(then, focus="Ana")
    works()

    out = _call("click", number)

    assert people.reached() == ([name] if pressed else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@pytest.mark.parametrize("now, pressed", [("b.txt", False), ("a.txt", True)], ids=["b", "a"])
def test_the_name_of_a_box_behind_the_last_row_that_the_driver_comes_by_is_looked_for(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    now: str,
    pressed: bool,
) -> None:
    """The driver gets to the box of a file, and its name stands behind the next row. They sorted
    the files, and another one is ticked in the same place."""
    box, said = mac.new_element(), mac.new_element()
    name = {"role": "AXStaticText", "title": "a.txt", "handle": said}
    file = {"role": "AXGroup", "title": "File"}
    file["children"] = [dict(BOX, handle=box), {"role": "AXImage"}, name]
    above = [dict(REMOVE, title="Open"), *NOTES[: what_changed.PAST - 3], file]
    people = People(mac, REMOVE, above=above)
    people.stand("")  # A line of a list that nobody read would ask for a look by itself.
    mac.ax.attrs[box, "AXValue"] = mac.new_number(1)
    _read(held)
    number = _number("Open")
    at = next(rec.index for rec in _reading().elements if rec.role == "AXCheckBox")
    assert at == number + what_changed.PAST - 1
    mac.ax.attrs[said, "AXTitle"] = mac.new_string(now)
    works()

    out = _call("click", number)

    assert people.reached() == (["Open"] if pressed else []), out
    assert (POINT_OLD in out and tools.REFUSAL_READ_AGAIN in out) is not pressed, out


@pytest.mark.parametrize("who", ["they", "another call"])
@pytest.mark.parametrize("kind", [OUTLINE, PAGE_LIST], ids=["rows", "no rows"])
@pytest.mark.parametrize("named", [False, True], ids=["no name", "a name of its own"])
@pytest.mark.parametrize("key, sent", [("delete", False), ("", True)], ids=["a key", "a press"])
def test_a_key_on_one_box_is_for_all_that_are_ticked(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    sent: bool,
    named: bool,
    kind: Any,
    who: str,
) -> None:
    """Delete on the box of Ana takes each message that is ticked, and one more is by then. A press
    turns its own box alone."""
    people = People(mac, BOX, kind=kind)
    for box, name in people.whose.items() if named else ():
        mac.ax.attrs[box, "AXTitle"] = mac.new_string(f"Select {name}")
    people.tick("Ana", focus="Ana")
    _read(held)
    number = next(rec.index for rec in _reading().elements if rec.role == "AXCheckBox")

    def ticks() -> None:
        people.tick("Ana", "Cem", focus="Ana")
        if who == "another call":
            _look()  # its reply

    if who == "they":
        ticks()
        works()
    else:
        _while_it_waits(monkeypatch, ticks)
    asked = {"app": _APP.name, "element_index": number, **({"key": key} if key else {})}
    tool = "computer_press_key" if key else "computer_click"
    out = tools.dispatch_tool(tool, asked, session_key=DESK, attested=True)

    assert people.reached() == (["Ana"] if sent else []), out
    assert (tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize("who", ["they", "another call"])
@pytest.mark.parametrize("kind", [OUTLINE, PAGE_LIST], ids=["rows", "no rows"])
@pytest.mark.parametrize("far", [False, True], ids=["near it", "farther than the driver goes"])
@pytest.mark.parametrize(
    "had, has, turned, sent",
    [
        *(("Ana", "Ana Cem", False, False), ("Ana", "Cem", False, False)),
        *(("Ana", "Cem", True, False), ("Ana", "Ana", False, True), ("", "", False, True)),
    ],
    ids=["one more", "another", "another at its place", "the same", "none, and a mail came in"],
)
def test_a_key_on_the_list_is_for_all_that_are_ticked_in_it(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    had: str,
    has: str,
    turned: bool,
    sent: bool,
    far: bool,
    kind: Any,
    who: str,
) -> None:
    """E, which archives in a page, with the box of Ana ticked or none. In a page no row of the list
    says so. *turned*: the list is sorted the other way by then."""
    people = People(mac, BOX, kind=kind)
    between = (f"Eve{n}" for n in range(what_changed.PAST if far else 1))
    names = " ".join(("Ana", *between, "Cem"))
    people.stand(names)
    people.tick(had, focus="Ana")
    people.whose[people.list] = "the list"
    _read(held)
    number = _number("People", 1)  # after the window

    def ticks() -> None:
        order = " ".join(reversed(names.split())) if turned else names
        people.stand(order if had else f"Dan {names}")
        people.tick(*has.split(), focus="Ana")
        if who == "another call":
            _look()  # its reply

    if who == "they":
        ticks()
        works()
    else:
        _while_it_waits(monkeypatch, ticks)
    asked = {"app": _APP.name, "element_index": number, "key": "e"}
    out = tools.dispatch_tool("computer_press_key", asked, session_key=DESK, attested=True)

    assert people.reached() == (["the list"] if sent else []), out
    assert (tools.REFUSAL_READ_AGAIN in out) is not sent, out


@pytest.mark.parametrize("key", ["delete", "cmd+delete"])
@pytest.mark.parametrize("gone, sent", [("Cem", False), ("", True)], ids=["one", "none"])
@pytest.mark.parametrize("far", [False, True], ids=["near it", "farther than the driver goes"])
@pytest.mark.parametrize("kind", [OUTLINE, PAGE_LIST], ids=["rows", "no rows"])
def test_a_delete_on_a_list_is_for_all_that_the_window_had(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    kind: Any,
    far: bool,
    gone: str,
    sent: bool,
    key: str,
) -> None:
    """They deleted one of its lines, and went back to their own app. This one names no line as
    selected, so only its rows tell it."""
    people = People(mac, REMOVE, kind=kind)
    names = ["Ana", *(f"Eve{n}" for n in range(what_changed.PAST if far else 1)), "Cem"]
    people.stand(" ".join(names))
    people.whose[people.list] = "the list"
    _read(held)
    number = _number("People", 1)  # after the window
    people.stand(" ".join(name for name in names if name != gone))
    works()
    asked = {"app": _APP.name, "element_index": number, "key": key}
    out = tools.dispatch_tool("computer_press_key", asked, session_key=DESK, attested=True)

    assert people.reached() == (["the list"] if sent else []), out
    assert (tools.REFUSAL_READ_AGAIN in out) is not sent, out


def test_three_boxes_of_one_message_are_all_ticked_while_they_work(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    types_on: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each was chosen while none was ticked, and is pressed after those before it."""
    people = People(mac, BOX)
    people.tick(focus="Ana")
    _read(held)
    read, waits = _reading(), desktop_agent.person_wait
    numbers = [rec.index for rec in read.elements if rec.role == "AXCheckBox"]
    before = ("Ana", "Ben")

    def meanwhile(*args: Any) -> "str | None":
        people.tick(*before, focus=before[-1])
        _look()  # the reply to the one before
        types_on()
        return waits(*args)

    monkeypatch.setattr(desktop_agent, "person_wait", meanwhile)
    out = _call("click", numbers[2])

    assert people.reached() == ["Cem"], out


@pytest.mark.parametrize("name", ["Open", "Remove"])
@pytest.mark.parametrize("theirs", [False, True], ids=["nobody did anything", "they work"])
def test_no_more_of_the_window_is_walked_than_tells(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    walks: "list[int]",
    theirs: bool,
    name: str,
) -> None:
    """To the number as before. Once they did something, as far as to the next Open, and all of
    the window once, since they can have selected a line that stands farther down. On the way to a
    Remove the driver comes by every row of a window of this size, so nothing else looks."""
    people = People(mac, dict(REMOVE, title=name))
    _read(held)
    number, following = _number(name), _number(name, 1)
    rows = len(_reading().elements)
    walks.clear()
    if theirs:
        works()

    out = _call("click", number)

    assert people.reached() == ["Ana"], out
    # The look, the driver's own walk, and the one that the reply shows.
    worked = [rows, following + 1, rows] if name == "Open" else [rows, rows]
    assert walks == (worked if theirs else [number + 1, rows])


@pytest.mark.parametrize("moved", [False, True], ids=["as it was", "sorted"])
def test_one_far_from_the_next_with_its_name_is_held_to_what_is_ahead_of_it(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    walks: "list[int]",
    moved: bool,
) -> None:
    """The driver goes some rows behind the number, and not as far as to the other Open."""
    button = dict(REMOVE, title="Open")
    people = People(mac, AMOUNT, below=[button, *NOTES, button])
    _read(held)
    number = _number("Open")
    walks.clear()
    if moved:
        people.stand("Ben Ana Cem")
    works()

    out = _call("click", number)

    assert people.reached() == ([] if moved else ["Open"]), out
    assert (POINT_OLD in out) is moved, out
    assert walks[0] == number + 1 + what_changed.PAST


@pytest.mark.parametrize("rows", [20, 1000], ids=["a part was read", "all of it was read"])
def test_a_clock_makes_the_only_one_no_other(
    mac: _Fakes, held: Hold, works: Callable[[], None], rows: int  # noqa: F811
) -> None:
    clock = {"role": "AXStaticText", "title": "12:00"}
    people = People(mac, AMOUNT, below=[clock, dict(REMOVE, title="Pause"), *NOTES])
    _read(held, max_tree_nodes=rows)
    number = _number("Pause")
    people.says("12:00", "12:01")
    works()

    out = _call("click", number)

    assert people.reached() == ["Pause"], out
    assert POINT_OLD not in out, out


def test_a_line_that_no_reply_shows_is_compared_by_what_the_app_says(
    mac: _Fakes, held: Hold, works: Callable[[], None]  # noqa: F811
) -> None:
    people = People(mac, REMOVE)
    people.says("Ben", KEPT_BACK)
    _read(held)
    number = _number("Remove", 1)
    read = cu_index.get_shared_index().get(_APP.window_key, session_key=DESK)
    assert read is not None and KEPT_BACK not in [rec.value for rec in read.elements]
    works()

    out = _call("click", number)

    assert people.reached() == ["Ben"], out


def test_a_line_that_no_reply_shows_makes_the_only_one_no_other(
    mac: _Fakes, held: Hold, works: Callable[[], None]  # noqa: F811
) -> None:
    """It has a time in it, and the clock beside it goes on."""
    hidden, clock = (
        {"role": "AXStaticText", "title": said} for said in (f"12:30 {KEPT_BACK}", "12:00")
    )
    people = People(mac, AMOUNT, below=[hidden, clock, dict(REMOVE, title="Pause")])
    _read(held)
    read = cu_index.get_shared_index().get(_APP.window_key, session_key=DESK)
    assert read is not None and hidden["title"] not in [rec.title for rec in read.elements]
    number = _number("Pause")
    people.says("12:00", "12:01")
    works()

    out = _call("click", number)

    assert people.reached() == ["Pause"], out


def test_a_page_that_is_made_to_take_a_press_first_is_told_by_the_element(
    mac: _Fakes,  # noqa: F811
    held: Hold,  # noqa: F811
    works: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It takes seconds and shows more by itself. The second look finds the same element."""
    people = People(mac, REMOVE)
    _read(held)
    works()
    asleep = iter([True, False])
    monkeypatch.setattr(
        macos_driver,
        "_page_state",
        lambda _app, _rec, one: macos_driver._PageState(one, page=True, asleep=next(asleep)),
    )
    monkeypatch.setattr(
        chromium_page_macos, "ready", lambda _app, _one: people.says("Ana", "Ana, online")
    )

    out = _call("click", _number("Remove"))

    assert people.reached() == ["Ana"], out
    assert next(asleep, None) is None, "it was looked up twice"
