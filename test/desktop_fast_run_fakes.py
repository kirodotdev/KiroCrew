"""A small fake Mac and a scripted decision model for the tests of the fast desktop run.

:class:`FakeMac` is the shipped fake driver with apps that react: a calculator whose display
follows its keys, a notes app with a New Note button and a text area, a rich text window, and
Rooms, an app for a home with a page for each room. Every call still goes through the real
dispatcher, and the driver's own lookup and gate are as on a real Mac. It counts the looks at a
window and keeps what its apps got.

:class:`Judge` stands where the decision gate's ``decide`` does. It is told what the person wants
(``judge.on("Hall lamp")``, ``judge.types("milk", into="Shopping")``) and answers each question as
a sensible model does: how things are now for what nobody asked for, and no objection. A test
overrides any answer by ``say``, drops it or holds it back. It keeps every request it was sent.

The fixtures are declared with ``name=`` so that a test module can import them and no parameter
hides an import.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, NamedTuple, Sequence

import pytest

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import lookup_drift
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import structured
from kiro_crew.computer_use.backend import run_guarded
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity, loop
from kiro_crew.computer_use.desktop_agent.decide import HERE, NONE
from kiro_crew.computer_use.desktop_agent.moves import AppName
from kiro_crew.computer_use.desktop_agent.page import Page, page_of
from kiro_crew.computer_use.desktop_agent.plan import OFF, ON, OPEN, PRESS, TYPE
from kiro_crew.computer_use.render import fingerprint
from kiro_crew.computer_use.types import (
    AX_PRESS_ACTION,
    TAB_SUBROLE,
    TRAIT_SELECTED,
    AppRef,
    ComputerUseError,
    DriverResult,
    Snapshot,
)
from kiro_crew.decisions import gate
from kiro_crew.decisions.types import Answer, Choice
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import (
    FakeComputerUseBackend,
    FakeNode,
    _rewrite_nth,
    _walk,
)
from kiro_crew.testing.wait import await_until, default_timeout, finished

CALC = AppRef("Calculator", 501, "com.apple.calculator", window_id=1, window_title="Calculator")
NOTES = AppRef("Notes", 502, "com.apple.notes", window_id=2, window_title="Notes")
MAIL = AppRef("Mail", 503, "com.apple.mail", window_id=3, window_title="Inbox")
TEXTEDIT = AppRef("TextEdit", 504, "com.apple.TextEdit", window_id=4, window_title="Untitled")
ROOMS = AppRef("Rooms", 505, "x.rooms", window_id=5, window_title="Rooms")
KEYS = "7894561230"
SECRET = "hunter2hunter2"


# ── what a window is made of ──


def window(title: str, *children: FakeNode) -> FakeNode:
    return FakeNode(role="AXWindow", title=title, children=children)


def button(title: str, **kw: Any) -> FakeNode:
    return FakeNode(role="AXButton", title=title, actions=("AXPress",), **kw)


def switch(title: str, on: "bool | None" = False) -> FakeNode:
    return FakeNode(role="AXCheckBox", title=title, actions=("AXPress",), on=on)


def choice(title: str, on: bool = False) -> FakeNode:
    """One of several, of which one is chosen."""
    return FakeNode(role="AXRadioButton", title=title, actions=("AXPress",), on=on)


def tab(title: str, on: bool = False) -> FakeNode:
    return replace(choice(title, on), subrole=TAB_SUBROLE)


def link(title: str) -> FakeNode:
    return FakeNode(role="AXLink", title=title, actions=("AXPress",))


def text_field(title: str = "", value: str = "") -> FakeNode:
    return FakeNode(role="AXTextField", title=title, value=value)


def label(value: str) -> FakeNode:
    """A text that is only to be read."""
    return FakeNode(role="AXStaticText", value=value)


def table(*rows: "tuple[FakeNode, ...]") -> FakeNode:
    """A list that has each of these in a row of its own."""
    each = tuple(FakeNode(role="AXRow", children=row) for row in rows)
    return FakeNode(role="AXTable", children=each)


def password_field() -> FakeNode:
    return FakeNode(role="AXTextField", subrole="AXSecureTextField", value=SECRET)


def calculator(display: str) -> FakeNode:
    keys = [*KEYS, "Add", "Equals", "All Clear"]
    return window("Calculator", label(display), *map(button, keys))


def notes(body: "str | None", extra: "tuple[FakeNode, ...]" = ()) -> FakeNode:
    area = () if body is None else (FakeNode(role="AXTextArea", value=body),)
    return window("Notes", button("New Note"), *area, *extra)


def text_edit(body: str = "", bold: "bool | None" = False, status: str = "") -> FakeNode:
    """The shape of a rich text window: the text and the font size have no name, and what a
    box of the bar is called is its description."""

    def box(name: str, on: "bool | None") -> FakeNode:
        return FakeNode(role="AXCheckBox", value=name, actions=("AXPress",), on=on)

    def menu(value: str) -> FakeNode:
        return FakeNode(role="AXPopUpButton", value=value, actions=("AXPress", "AXShowMenu"))

    def side(name: str, on: bool) -> FakeNode:
        return FakeNode(role="AXRadioButton", value=name, actions=("AXPress",), on=on)

    area = FakeNode(role="AXTextArea", value=body, actions=("AXShowMenu",), traits=("editable",))
    bar = (
        menu("Paragraph styles"),
        menu("Helvetica"),
        menu("Bold" if bold else "Regular"),
        FakeNode(role="AXComboBox", value="14", traits=("editable",)),
        FakeNode(role="AXColorWell", value="text color", actions=("AXPress",)),
        box("bold", bold),
        box("italic", False),
        box("underline", False),
        side("align left", True),
        side("center", False),
        side("align right", False),
        side("justify", False),
        menu("Line and paragraph spacing"),
        menu("List bullets and numbering"),
    )
    return window(
        "Untitled",
        FakeNode(role="AXScrollArea", actions=("AXShowMenu",), children=(area,)),
        FakeNode(role="AXToolbar", children=bar),
        *([label(status)] if status else []),
    )


def rooms(pages: "Mapping[str, Sequence[FakeNode]]", open_: str) -> FakeNode:
    """Rooms: a tab for each room, and below them what the open one has."""
    tabs = tuple(tab(name, name == open_) for name in pages)
    return window("Rooms", FakeNode(role="AXTabGroup", children=tabs), *pages[open_])


def window_of(root: FakeNode) -> structured.Window:
    """*root* as a structured call answers with it."""
    elements, cut, deep = _walk(root, 500, 50)
    snap = Snapshot(app=MAIL, elements=elements, truncated=cut, depth_truncated=deep)
    return structured.export(snap)


def page_from(root: FakeNode) -> Page:
    """*root* as a run reads it."""
    return page_of(window_of(root))


# ── the Mac ──


def _alone(node: FakeNode, row: FakeNode) -> FakeNode:
    """*node* with *row* as all that is selected in its list, as the lists of a real Mac do it."""
    inside = tuple(
        replace(one, traits=()) if row in node.children and one is not row else _alone(one, row)
        for one in node.children
    )
    return replace(node, children=inside)


class FakeMac(FakeComputerUseBackend):
    """Apps that react to what the driver sends them."""

    #: As on a real Mac and on Windows: the driver's own lookup compares the element.
    lookup_checks_drift = True

    def __init__(self) -> None:
        super().__init__()
        self.typed_keys = ""
        self.body: "str | None" = None
        #: TextEdit's text, and its Bold: how it is, and how the next press leaves it.
        self.text = ""
        self.bold: "bool | None" = False
        self.status = ""
        self.press_bold: "Callable[[bool | None], bool | None]" = lambda on: not on
        #: What each page of Rooms has, which one is open, and how a press leaves a switch.
        self.rooms: "dict[str, tuple[FakeNode, ...]]" = {
            "Hall": (switch("Hall lamp"), switch("Porch lamp"), switch("Heating", True)),
            "Kitchen": (switch("Kitchen lamp"), text_field("Shopping"), button("Refresh")),
        }
        self.room, self.title = "Hall", ROOMS.window_title
        self.turns: "Callable[[bool | None], bool | None]" = lambda on: not on
        self.apps = (CALC, NOTES, TEXTEDIT, ROOMS)
        self.launchable = ()
        #: The app that is in front, as the system says at each call. ``None``: it does not say.
        self.front: "AppRef | None" = None
        #: Whether the app's focus is on the field that is typed into.
        self.focused = True
        #: How many looks after an act still show the window from before it.
        self.late = 0
        self._owed = 0
        #: What the apps got, oldest first: the name of a control, or the text that was typed.
        self.got: "list[str]" = []
        #: Runs before each look at a window.
        self.at_look: "Callable[[], None]" = lambda: None
        #: Runs before each click or typed text reaches its app.
        self.before_act: "Callable[[], None]" = lambda: None
        #: Runs after the driver's own lookup, right before its gate.
        self.at_gate: "Callable[[], None]" = lambda: None
        #: Run once the gate said yes, and once the app has it.
        self.past_gate: "Callable[[], None]" = lambda: None
        self.acted: "Callable[[], None]" = lambda: None
        self.show()

    def show(self) -> None:
        self.trees = {
            CALC.key: calculator(self._display()),
            NOTES.key: notes(self.body),
            TEXTEDIT.key: text_edit(self.text, self.bold, self.status),
            ROOMS.key: replace(rooms(self.rooms, self.room), title=self.title),
            MAIL.key: window("Inbox", button("Send")),
        }

    def turn_to(self, title: str) -> None:
        """The window of Rooms has another page or document from now on, by its title."""
        self.title = title
        its = replace(ROOMS, window_title=title)
        self.apps = tuple(its if app.key == ROOMS.key else app for app in self.apps)
        self.show()

    def _display(self) -> str:
        if self.typed_keys.endswith("="):
            last = total = 0
            for part in self.typed_keys[:-1].split("+"):
                last = int(part) if part else last  # "22+=" adds the last one once more
                total += last
            return str(total)
        return self.typed_keys.rsplit("+", 1)[-1] or "0"

    def acts(self) -> "list[tuple[str, dict[str, Any]]]":
        """What reached the driver to be done, oldest first."""
        return [call for call in self.calls if call[0] in ("click", "type_text", "launch_app")]

    def after_looks(self, looks: int, then: "Callable[[], None]") -> None:
        """Have *then* happen once a window was looked at *looks* more times."""
        left = [looks]

        def count() -> None:
            left[0] -= 1
            if left[0] == -1:
                then()

        self.at_look = count

    def reads(self, app: "AppRef | None" = None) -> int:
        """How often a window was walked, of *app* alone or of any."""
        walked = [call["app"] for name, call in self.calls if name == "snapshot"]
        return len(walked) if app is None else walked.count(app.key)

    def frontmost(self, app: AppRef) -> "bool | None":
        return None if self.front is None else app.key == self.front.key

    def snapshot(self, app: AppRef, req: Any) -> DriverResult:
        self.at_look()
        seen = super().snapshot(app, req)
        if self._owed:
            self._owed -= 1
            if not self._owed:
                self.show()
        return seen

    def launch_app(
        self, query: str, *, permit: Any = None, refuse_launched: Any = None
    ) -> DriverResult:
        def last(who: Any) -> "str | None":
            """What ``backend.run_launch`` does right before it starts an app."""
            refusal = permit(who) if permit is not None else None
            if refusal is None:
                self.at_gate()
                structured.gate()
            return refusal

        start = super().launch_app
        return run_guarded(
            "launch_app", lambda: start(query, permit=last, refuse_launched=refuse_launched)
        )

    def _gate(self, app: AppRef, rec: Any, types: bool = False) -> "DriverResult | None":
        """What the macOS driver does between its own lookup and its native action."""

        def look() -> Any:
            elements, _cut, _deep = _walk(self.trees[app.key], 5000, 100)
            return next((one for one in elements if one.index == rec.index), None)

        now = look()
        if now is None or fingerprint(now) != fingerprint(rec):
            return lookup_drift.refused(rec.index, now)
        with structured.aimed(structured.Aimed(rec, look, lambda: self.focused)):
            self.at_gate()
            structured.gate(acts=not types)
            if types and not structured.may_type():
                raise ComputerUseError("typing was stopped after 0 of 1 character(s)")
        self.past_gate()
        return None

    def _did(self, what: str) -> None:
        """An app has done *what*, which its window shows now or after :attr:`late` looks."""
        self.got.append(what)
        self._owed = self.late
        if not self.late:
            self.show()

    def click(self, app: AppRef, rec: Any, req: Any, *, budget: Any = None) -> DriverResult:
        def run() -> DriverResult:
            self.before_act()
            return self._gate(app, rec) or self._click(app, rec, req, budget)

        return run_guarded("click", run)

    def _click(self, app: AppRef, rec: Any, req: Any, budget: Any) -> DriverResult:
        if rec.role == "AXRow":
            # As on a real Mac, a row of a list is selected where it has no press of its own.
            rec = replace(rec, actions=(AX_PRESS_ACTION,))
        result = super().click(app, rec, req, budget=budget)
        self.acted()
        if not result.ok:
            return result
        if app.key == CALC.key:
            self.typed_keys += {"Add": "+", "Equals": "="}.get(rec.title, rec.title)
        elif app.key == ROOMS.key:
            self._use(rec)
        elif rec.value == "bold":
            self.bold = self.press_bold(self.bold)
        elif rec.title == "New Note":
            self.body = ""
        self._did(rec.title or rec.value)
        return result

    def _use(self, rec: Any) -> None:
        """What a press on *rec* does in Rooms."""
        if rec.subrole == TAB_SUBROLE:
            self.room = rec.title
        elif rec.role == "AXRow":
            picked: "list[FakeNode]" = []
            self._change(
                rec,
                lambda node: picked.append(replace(node, traits=(TRAIT_SELECTED,))) or picked[0],
            )
            page = self.rooms[self.room]
            self.rooms[self.room] = tuple(_alone(node, picked[0]) for node in page)
        elif rec.role == "AXRadioButton":
            page = self.rooms[self.room]
            self.rooms[self.room] = tuple(
                replace(node, on=False) if node.role == rec.role else node for node in page
            )
            self._change(rec, lambda node: replace(node, on=True))
        elif rec.on is not None:
            self._change(rec, lambda node: replace(node, on=self.turns(node.on)))

    def _change(self, rec: Any, after: "Callable[[FakeNode], FakeNode]") -> None:
        """Have *after* change what the open page has at the place of *rec*."""
        changed = _rewrite_nth(rooms(self.rooms, self.room), rec.index, after)
        self.rooms[self.room] = changed.children[1:]

    def type_text(self, app: AppRef, rec: Any, text: str, *, budget: Any = None) -> DriverResult:
        def run() -> DriverResult:
            self.before_act()
            return self._gate(app, rec, True) or self._type(app, rec, text, budget)

        return run_guarded("type_text", run)

    def _type(self, app: AppRef, rec: Any, text: str, budget: Any) -> DriverResult:
        result = super().type_text(app, rec, text, budget=budget)
        self.acted()
        if not result.ok:
            return result
        if app.key == TEXTEDIT.key:
            self.text += text
        elif app.key == ROOMS.key:
            self._change(rec, lambda node: replace(node, value=node.value + text))
        else:
            self.body = (self.body or "") + text
        self._did(text)
        return result


# ── the decision model ──


class Wish(NamedTuple):
    """One thing the person wants: what to do with the control of that name."""

    how: str
    name: str
    times: int = 1
    text: str = ""


#: The requests that many tests make, and what the person wants with each.
IN_CALC = "In Calculator, 12 plus 30"
NOTE = "open Notes and write hello world"
WRITE = "in TextEdit write hello world"
NEW_NOTE = "press New Note in Notes"
BOLD_ON = "turn on bold in TextEdit"
BOLD_OFF = "turn off bold in TextEdit"
#: The same for Rooms: one switch in words that code alone can read, and one and two of them in
#: words that only the model can.
HALL_LAMP = "turn on the hall lamp"
HALL_LIGHT = "I want light from the hall lamp"
TWO_LIGHTS = "I want light from the hall lamp, and from the porch lamp"
_USUAL = {
    IN_CALC: [Wish(PRESS, key) for key in ("1", "2", "Add", "3", "0", "Equals")],
    NOTE: [Wish(TYPE, "", text="hello world")],
    WRITE: [Wish(TYPE, "", text="hello world")],
    NEW_NOTE: [Wish(PRESS, "New Note")],
    BOLD_ON: [Wish(ON, "bold")],
    BOLD_OFF: [Wish(OFF, "bold")],
    HALL_LAMP: [Wish(ON, "Hall lamp")],
    HALL_LIGHT: [Wish(ON, "Hall lamp")],
    TWO_LIGHTS: [Wish(ON, "Hall lamp"), Wish(ON, "Porch lamp")],
}
#: What is answered where nothing speaks against a run, and how sure.
_QUIET: "dict[str, Any]" = {
    "asks": 0.05,
    "later": 0.03,
    "broken": 0.03,
    "tells": 0.95,
    "back": 0.03,
    "place": HERE,
    "writes": 0.05,
    "new_text": 0.03,
    "part": 0.03,
    "hard": 0.03,
    "language": "en",
    "risk": 0.02,
    "one": 0.95,
    "two": 0.05,
    "has": 0.95,
    "in_way": 0.03,
}
SURE = 0.97
#: How the entry of a switch ends, and that of one of several.
_IS_ON = ("(on)", "(chosen)")
_IS_OFF = ("(off)", "(not chosen)")


def _name(line: str) -> str:
    """What the entry *line* of a screen is called, as a run tells it: by its name, by the text
    beside it or by its role, and with the row it is in where only that tells it from others."""
    role, _, rest = line.partition(" ")
    parts = rest.split('"')
    name = parts[1] if rest.startswith(('"', 'beside "')) else role.rstrip(",")
    if parts[2:3] == [" = "] and line.endswith(_IS_ON + _IS_OFF):
        name += f", {parts[3]}"  # one of several behind one label
    _, of, row = line.rpartition(', of "')
    return f'{name} of "{row.split(chr(34))[0]}"' if of else name


@dataclass
class Judge:
    """Answers what a sensible decision model would say."""

    #: What the person wants, in their order. ``None``: what :data:`_USUAL` has for the request.
    wishes: "list[Wish] | None" = None
    #: What leads to a control that the window does not have, by the control's name.
    behind: "dict[str, str]" = field(default_factory=dict)
    #: What is answered instead, by the question's id (``"here"``), or by the first part of it
    #: and the name of its entry (``("do", "Hall lamp")``): a value, ``(value, p)``, or a function
    #: of the request's state that gives one of them. ``None`` as the value is the sensible one. The
    #: value of a choice is an option, or the name or text that stands behind one.
    say: "dict[Any, Any]" = field(default_factory=dict)
    #: The kinds of request ("words", "window") that get no answer, and those whose answer waits
    #: for an event.
    silent: "set[str]" = field(default_factory=set)
    holds: "dict[str, asyncio.Event]" = field(default_factory=dict)
    #: Runs as each request arrives.
    during: "Callable[[str], None]" = lambda kind: None
    requests: "list[tuple[str, dict[str, Any], list[Any]]]" = field(default_factory=list)
    #: How long each request was to be waited for.
    waits: "list[float]" = field(default_factory=list)
    #: The kinds that were answered so far.
    answered: "list[str]" = field(default_factory=list)

    def on(self, *names: str, behind: str = "") -> None:
        self._want([Wish(ON, name) for name in names], behind)

    def off(self, *names: str, behind: str = "") -> None:
        self._want([Wish(OFF, name) for name in names], behind)

    def press(self, *names: str, times: int = 1, behind: str = "") -> None:
        self._want([Wish(PRESS, name, times) for name in names], behind)

    def types(self, text: str, into: str = "", behind: str = "") -> None:
        """*text* belongs into the field *into*, or into the first one."""
        self._want([Wish(TYPE, into, text=text)], behind)

    def opens(self, *names: str) -> None:
        self._want([Wish(OPEN, name) for name in names])

    def _want(self, wishes: "list[Wish]", behind: str = "") -> None:
        self.wishes = [*(self.wishes or []), *wishes]
        if behind:
            self.behind.update({wish.name: behind for wish in wishes})

    def kinds(self) -> "list[str]":
        return [kind for kind, _state, _questions in self.requests]

    def screens(self) -> "list[dict[str, str]]":
        """What each request showed of a window."""
        return [state["screen"] for _kind, state, _questions in self.requests if "screen" in state]

    def sent(self) -> str:
        """All that left for the decision model, questions included."""
        return json.dumps(self.requests, default=vars, ensure_ascii=False)

    async def decide(self, point: str, state: Any, questions: Any, **kw: Any) -> Any:
        assert point == "computer.task"
        kind = kw["extra"]["kind"]
        self.requests.append((kind, state, questions))
        self.waits.append(kw["max_wait_s"])
        self.during(kind)
        if kind in self.holds:
            await await_until(self.holds[kind], what=f"the answer about the {kind}")
        if kind in self.silent:
            return None
        self.answered.append(kind)
        return self.answers(state, questions)

    def answers(self, state: "Mapping[str, Any]", questions: "Sequence[Any]") -> "dict[str, Any]":
        asked = _Asked(self, state, questions)
        return {question.id: asked.answer(question) for question in questions}


class _Asked:
    """One request to the :class:`Judge`."""

    def __init__(
        self, judge: Judge, state: "Mapping[str, Any]", questions: "Sequence[Any]"
    ) -> None:
        self.judge, self.state = judge, state
        self.screen: "Mapping[str, str]" = state.get("screen", {})
        self.names = {key: _name(line) for key, line in self.screen.items()}
        self.fields = [q.id.removeprefix("type_") for q in questions if q.id.startswith("type_")]
        self.wishes = _USUAL.get(state["request"], []) if judge.wishes is None else judge.wishes
        self.left = self._left()

    def answer(self, question: Any) -> Answer:
        part, _, number = question.id.partition("_e")
        about = f"e{number}" if number else ""
        said = self.judge.say.get((part, self.names.get(about)), self.judge.say.get(question.id))
        if callable(said):
            said = said(self.state)
        value, p = said if isinstance(said, tuple) else (said, SURE)
        if value is None:
            value = self._sensible(question, part, about)
        if not isinstance(question, Choice):
            return Answer(question.id, value, max(value, 1.0 - value))
        return Answer(question.id, _option(question, value), p)

    def _left(self) -> "list[Wish]":
        """What is still to be done, going by the screen and by what was done so far."""
        done, left = self.state.get("done_so_far", ()), []
        pressed = Counter(name for line in done for name in _presses(line))
        for wish in self.wishes:
            if wish.how == PRESS:
                took = min(wish.times, pressed[wish.name])
                pressed[wish.name] -= took
                wish = wish._replace(times=wish.times - took)
                is_done = not wish.times
            elif wish.how == TYPE:
                is_done = any(line.startswith(f'Typed "{wish.text}" into') for line in done)
            elif wish.how == OPEN:
                is_done = self._opened(wish.name, f"Pressed {wish.name}.")
            else:
                line = self.screen.get(self._own(wish), "")
                so = {f"Turned {wish.name} {wish.how}.", f"Found {wish.name} {wish.how} already."}
                is_on = line.endswith(_IS_ON)
                is_done = is_on is (wish.how == ON) if line else not so.isdisjoint(done)
            if not is_done:
                left.append(wish)
        return left

    def _opened(self, name: str, *other: str) -> bool:
        """Whether *name* was opened, by what was done so far. *other*: what says so too."""
        said = {f"Opened {name}.", f"Selected {name}.", f"Found {name} open already.", *other}
        return not said.isdisjoint(self.state.get("done_so_far", ()))

    def _at(self, name: str, *ends: str) -> str:
        """The key of the first entry called *name* that is no text and has one of *ends*, or
        ``""``."""
        for key, its in self.names.items():
            line = self.screen[key]
            if its == name and not line.startswith("statictext") and line.endswith(ends or ""):
                return key
        return ""

    def _field(self, name: str) -> str:
        """The key of the field a text belongs into."""
        return next((key for key in self.fields if name in ("", self.names[key])), "")

    def _own(self, wish: Wish) -> str:
        """The entry that *wish* is about, where the window has it."""
        if wish.how == TYPE:
            return self._field(wish.name)
        return self._at(wish.name, *(_IS_ON + _IS_OFF if wish.how in (ON, OFF) else ()))

    def _way(self, wish: Wish) -> str:
        """The entry that *wish* needs to be opened first, or is about."""
        here = self._own(wish)
        if wish.how == OPEN:
            return here
        behind = self.judge.behind.get(wish.name, "")
        return "" if here or self._opened(behind) else self._at(behind)

    def _sensible(self, question: Any, part: str, about: str) -> Any:
        name = self.names.get(about, "")
        ways = [way for way in map(self._way, self.left) if way]
        if part in _QUIET:
            return _QUIET[part]
        if part == "do":
            return self._control(question, about)
        if part == "type":
            mine = [w for w in self.left if w.how == TYPE and self._field(w.name) == about]
            return mine[0].text if mine else NONE
        if part == "way":
            return ways[0] if ways else NONE
        if part in ("first", "other"):
            every = [self._own(wish) or self._way(wish) for wish in self.left]
            return next((key for key in every if key in question.options), NONE)
        if part == "result":
            return question.options[0]
        if part == "here":
            return 0.05 if ways or not all(map(self._own, self.left)) else 0.95
        if part == "done":
            return 0.95 if self.wishes and not self.left else 0.03
        pytest.fail(f"the fake decision model has no answer to {question.id} {name}")

    def _control(self, question: Any, about: str) -> str:
        """How the control *about* has to be in the end, or how often it is pressed."""
        mine = next((w for w in self.left if w.name == self.names[about]), None)
        if "0" in question.options:
            return str(mine.times) if mine is not None and mine.how in (PRESS, OPEN) else "0"
        if "no" in question.options:
            return ON if mine is not None and mine.how == ON else "no"
        if mine is not None and mine.how in (ON, OFF):
            return mine.how
        return ON if self.screen[about].endswith(_IS_ON) else OFF


def _presses(line: str) -> "list[str]":
    """The name of what *line* of the done tells was pressed, as often as it was."""
    if not line.startswith("Pressed "):
        return []
    said = line.removeprefix("Pressed ").removesuffix(".")
    if not said.endswith(" times"):
        return [said]
    name, _, times = said.removesuffix(" times").rpartition(" ")
    return [name] * int(times)


def _option(question: Any, value: str) -> str:
    """The option of *question* that *value* is, or that stands for the entry or text *value*."""
    if value in question.options:
        return value
    for option, said in (question.criteria or {}).items():
        if value == said or '"' in said and value == _name(said):
            return option
    pytest.fail(f"{question.id} has no option {value!r}: {question.criteria}")


# ── a run ──

DESK = "dashboard:chat-1-100"
#: The app the person had in front when they asked, for a request that names another one.
FRONT = AppName("Mail", "com.apple.mail", running=True)
OPEN_APPS = tuple(
    AppName(ref.name, ref.bundle_id, running=True) for ref in (CALC, NOTES, TEXTEDIT, ROOMS)
)
#: Far above what a busy machine needs: the tests of a limit set their own.
LONG_S = 3600.0


def front_of(ref: AppRef) -> AppName:
    """*ref* as the app that was in front when the person asked, with the window it had then."""
    return AppName(ref.name, ref.bundle_id, True, ref.pid, ref.window_id)


class Env:
    """The loop's gateway, on the real dispatcher."""

    session_key = DESK
    asks = orders = True
    start_s, wait_s = 2 * LONG_S, LONG_S

    def __init__(self, apps: "tuple[AppName, ...]" = OPEN_APPS) -> None:
        self._apps = apps
        self.steps: "list[list[str]]" = []
        self.args: "list[Mapping[str, Any]]" = []
        self.cancelled: "list[loop.Outcome]" = []
        #: Every tool dispatched, the ones without a step included.
        self.sent: "list[str]" = []
        #: Runs with the tool before each of them is dispatched.
        self.at_call: "Callable[[str], None]" = lambda tool: None
        self.open = True

    def turn_open(self) -> bool:
        return self.open

    async def call(
        self, tool: str, args: Mapping[str, Any], only: Any, leave: Any
    ) -> structured.Result:
        self.sent.append(tool)
        self.at_call(tool)
        return await structured.call(tool, args, session_key=DESK, only=only, leave=leave)

    async def apps(self) -> "tuple[AppName, ...]":
        return self._apps

    def held(self) -> hold_mod.RunState:
        return hold_mod.get_hold().snapshot()

    def step_started(self, tool: str, args: Mapping[str, Any]) -> str:
        self.steps.append([tool, "open"])
        self.args.append(args)
        return str(len(self.steps) - 1)

    def step_ended(self, step: str, *, error: str) -> None:
        self.steps[int(step)][1] = error

    def stopped(self, outcome: loop.Outcome) -> None:
        self.cancelled.append(outcome)


async def run_request(
    request: str,
    *,
    env: "Env | None" = None,
    front: "AppName | None" = FRONT,
    began: "hold_mod.RunState | None" = None,
    at: "float | None" = None,
) -> loop.Outcome:
    """One run of *request*, asked just now."""
    now = asyncio.get_running_loop().time()
    held = hold_mod.get_hold().snapshot() if began is None else began
    run = loop.run(request, front, env or Env(), began=held, at=now if at is None else at)
    return await finished(run, "the run")


async def run_in_front(
    mac: FakeMac, app: AppRef, request: str, *, env: "Env | None" = None
) -> loop.Outcome:
    """One run of *request* for *app*, which the person had in front and still has."""
    mac.front = app
    return await run_request(request, env=env, front=front_of(app))


class Limits:
    """The time limits of a run on the loop's clock, oldest first: the one of the whole run, then
    the one of its start. A test lets one of them run out at once, so nobody waits for it."""

    def __init__(self) -> None:
        self.kept: "list[asyncio.Timeout]" = []

    def over(self, which: int = -1) -> None:
        self.kept[which].reschedule(asyncio.get_running_loop().time())


# ── fixtures, imported by name ──


@pytest.fixture(name="clock")
def clock_fixture(monkeypatch: pytest.MonkeyPatch) -> ManualClock:
    """The clock that tells how old a reading is. It stands still unless a test moves it."""
    clock = ManualClock()
    clock.install(monkeypatch, structured)
    return clock


@pytest.fixture(name="mac")
def mac_fixture(
    home: Path, clock: ManualClock, monkeypatch: pytest.MonkeyPatch
) -> Iterator[FakeMac]:
    (home / "computer_use.json").write_text(json.dumps({"enabled": True}), encoding="utf-8")
    backend = FakeMac()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    monkeypatch.setattr(cu_backend, "_shared_backend", backend)
    monkeypatch.setattr("kiro_crew.computer_use.tools.POST_ACTION_SETTLE_SECS", 0.0)
    monkeypatch.setattr(loop, "DEFAULT_SECONDS", default_timeout())
    monkeypatch.setattr(loop, "WAIT_S", 0.0)
    monkeypatch.setattr(loop, "OPENING_S", (0.0,) * len(loop.OPENING_S))  # flake-ok: never waits
    yield backend
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


@pytest.fixture(name="held")
def held_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[hold_mod.Hold]:
    fresh = hold_mod.Hold(
        idle_reader=lambda _type: LONG_S, frontmost=lambda _pid: False, clock=lambda: 1000.0
    )
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    identity.install_lookups(
        slot_origin=lambda key: "desktop_agent" if key == DESK else "", parent_of=lambda _key: ""
    )
    fresh.start_run(DESK)
    yield fresh
    fresh.reset()
    identity.clear_lookups()


@pytest.fixture(name="judge")
def judge_fixture(monkeypatch: pytest.MonkeyPatch) -> Judge:
    fake = Judge()
    monkeypatch.setattr(gate, "decide", fake.decide)
    return fake


@pytest.fixture(name="limits")
def limits_fixture(monkeypatch: pytest.MonkeyPatch) -> Limits:
    limits, timeout_at = Limits(), asyncio.timeout_at

    def kept(when: "float | None") -> asyncio.Timeout:
        limits.kept.append(timeout_at(when))
        return limits.kept[-1]

    monkeypatch.setattr(asyncio, "timeout_at", kept)
    return limits
