"""A small fake Mac and a scripted decision model for the fast desktop run's tests.

:class:`FakeMac` is the shipped fake driver with two apps that react: a calculator whose
display follows its keys, and a notes app with a New Note button and a text area. Every
call still goes through the real dispatcher. :class:`Judge` stands where the decision
gate's ``decide`` does: it answers each question from what the request says, after a set
delay, and a test overrides any answer, or drops it. It keeps every request it was sent.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Callable

from kiro_crew.computer_use import lookup_drift, structured
from kiro_crew.computer_use.backend import run_guarded
from kiro_crew.computer_use.render import fingerprint
from kiro_crew.computer_use.types import AppRef, ComputerUseError, DriverResult
from kiro_crew.decisions.types import Answer, Choice
from kiro_crew.testing.fake_computer_use import FakeComputerUseBackend, FakeNode, _walk

CALC = AppRef("Calculator", 501, "com.apple.calculator", window_id=1, window_title="Calculator")
NOTES = AppRef("Notes", 502, "com.apple.notes", window_id=2, window_title="Notes")
TEXTEDIT = AppRef("TextEdit", 504, "com.apple.TextEdit", window_id=4, window_title="Untitled")
MAIL = AppRef("Mail", 503, "com.apple.mail", window_id=3, window_title="Inbox")
KEYS = "7894561230"


def button(title: str, **kw: Any) -> FakeNode:
    return FakeNode(role="AXButton", title=title, actions=("AXPress",), **kw)


def calculator(display: str) -> FakeNode:
    keys = [*KEYS, "Add", "Equals", "All Clear"]
    return FakeNode(
        role="AXWindow",
        title="Calculator",
        children=(FakeNode(role="AXStaticText", value=display), *(button(k) for k in keys)),
    )


def notes(body: "str | None", extra: "tuple[FakeNode, ...]" = ()) -> FakeNode:
    area = () if body is None else (FakeNode(role="AXTextArea", value=body),)
    return FakeNode(role="AXWindow", title="Notes", children=(button("New Note"), *area, *extra))


def text_edit(body: str = "", bold: "bool | None" = False, status: str = "") -> FakeNode:
    """The shape of a rich text window: the text and the font size have no name, and what a
    box of the bar is called is its description."""

    def box(name: str, on: "bool | None") -> FakeNode:
        return FakeNode(role="AXCheckBox", value=name, actions=("AXPress",), on=on)

    def menu(value: str) -> FakeNode:
        return FakeNode(role="AXPopUpButton", value=value, actions=("AXPress", "AXShowMenu"))

    def side(name: str, on: bool) -> FakeNode:
        return FakeNode(role="AXRadioButton", value=name, actions=("AXPress",), on=on)

    return FakeNode(
        role="AXWindow",
        title="Untitled",
        children=(
            FakeNode(
                role="AXScrollArea",
                actions=("AXShowMenu",),
                children=(
                    FakeNode(
                        role="AXTextArea", value=body, actions=("AXShowMenu",), traits=("editable",)
                    ),
                ),
            ),
            FakeNode(
                role="AXToolbar",
                children=(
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
                ),
            ),
            *([FakeNode(role="AXStaticText", value=status)] if status else []),
        ),
    )


class FakeMac(FakeComputerUseBackend):
    """Calculator and Notes that react to what the driver sends them."""

    def __init__(self) -> None:
        super().__init__()
        self.typed_keys = ""
        self.body: "str | None" = None
        #: TextEdit's text, and its Bold: how it is, and how the next press leaves it.
        self.text = ""
        self.bold: "bool | None" = False
        self.status = ""
        self.press_bold: "Callable[[bool | None], bool | None]" = lambda on: not on
        self.apps = (CALC, NOTES, TEXTEDIT)
        self.launchable = ()
        #: Whether the app's focus is on the field that is typed into.
        self.focused = True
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
            MAIL.key: FakeNode(role="AXWindow", title="Inbox", children=(button("Send"),)),
        }

    def _display(self) -> str:
        if self.typed_keys.endswith("="):
            return str(sum(int(part) for part in self.typed_keys[:-1].split("+")))
        return self.typed_keys.rsplit("+", 1)[-1] or "0"

    def acts(self) -> "list[tuple[str, dict[str, Any]]]":
        return [call for call in self.calls if call[0] in ("click", "type_text", "launch_app")]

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

    def click(self, app: AppRef, rec: Any, req: Any, *, budget: Any = None) -> DriverResult:
        def run() -> DriverResult:
            self.before_act()
            return self._gate(app, rec) or self._click(app, rec, req, budget)

        return run_guarded("click", run)

    def _click(self, app: AppRef, rec: Any, req: Any, budget: Any) -> DriverResult:
        result = super().click(app, rec, req, budget=budget)
        self.acted()
        if result.ok and app.key == CALC.key:
            self.typed_keys += {"Add": "+", "Equals": "="}.get(rec.title, rec.title)
            self.show()
        elif result.ok and rec.value == "bold":
            self.bold = self.press_bold(self.bold)
            self.show()
        elif result.ok and rec.title == "New Note":
            self.body = ""
            self.show()
        return result

    def type_text(self, app: AppRef, rec: Any, text: str, *, budget: Any = None) -> DriverResult:
        def run() -> DriverResult:
            self.before_act()
            return self._gate(app, rec, True) or self._type(app, rec, text, budget)

        return run_guarded("type_text", run)

    def _type(self, app: AppRef, rec: Any, text: str, budget: Any) -> DriverResult:
        result = super().type_text(app, rec, text, budget=budget)
        self.acted()
        if result.ok and app.key == TEXTEDIT.key:
            self.text += text
            self.show()
        elif result.ok:
            self.body = (self.body or "") + text
            self.show()
        return result


@dataclass
class Judge:
    """Answers a request the way a sensible decision model would, for the tests' two apps."""

    #: What each kind of request ("fit", "text", "step", "risk", "result") waits.
    delay: "dict[str, float]" = field(default_factory=dict)
    #: ``(kind, question id)`` -> the answer's value, its ``(value, p)``, or a function of
    #: the request's state that gives either.
    say: "dict[tuple[str, str], Any]" = field(default_factory=dict)
    #: Kinds that get no answer, or a function of the request's number.
    silent: "set[str]" = field(default_factory=set)
    requests: "list[tuple[str, dict[str, Any], list[Any]]]" = field(default_factory=list)
    during: "Callable[[str], None]" = lambda kind: None

    def kinds(self) -> "list[str]":
        return [kind for kind, _state, _questions in self.requests]

    async def decide(self, point: str, state: Any, questions: Any, **kw: Any) -> Any:
        assert point == "computer.task"
        kind = kw["extra"]["kind"]
        self.requests.append((kind, state, questions))
        self.during(kind)
        wait = self.delay.get(kind, 0.0)
        if wait:
            try:
                await asyncio.wait_for(asyncio.sleep(wait), timeout=kw["max_wait_s"])
            except asyncio.TimeoutError:
                return None
        if kind in self.silent:
            return None
        return {q.id: self._one(kind, q, state) for q in questions}

    def _one(self, kind: str, question: Any, state: Any) -> Answer:
        said = self.say.get((kind, question.id), self._sensible(kind, question, state))
        if callable(said):
            said = said(state)
        value, p = said if isinstance(said, tuple) else (said, 0.95)
        if isinstance(question, Choice) and value not in question.options:
            value, p = question.options[0], 0.1
        return Answer(question.id, value, p)

    def _sensible(self, kind: str, question: Any, state: Any) -> Any:
        request = state["request"]
        if kind == "fit":
            types = "write" in request
            return {
                "short": 0.95,
                "wants_words": 0.05,
                "new_text": 0.05,
                "types": 0.95 if types else 0.05,
                "language": "en",
            }[question.id]
        if kind == "text":
            return 0.95
        if kind == "risk":
            return (
                "off"
                if question.id == "wanted" and " off " in request
                else ("on" if question.id == "wanted" else 0.02)
            )
        if kind == "result":
            return next(iter(state["new_lines"]))
        return self._step(question.id, state)

    def _step(self, qid: str, state: Any) -> Any:
        done, screen = state["done_so_far"], state["screen"]
        if qid in ("off_path",):
            return 0.02
        if qid == "as_expected":
            return 0.95
        want = self._next(
            state["request"], len([d for d in done if d.startswith("Pressed")]), state
        )
        if qid == "done":
            return 0.98 if want is None else 0.03
        if want is None:
            return "none"
        op, name = want
        if qid == "op":
            return op
        found = [key for key, words in screen.items() if f'"{name}"' in words or name == words]
        return found[0] if found else "none"

    def _next(self, request: str, pressed: int, state: Any) -> "tuple[str, str] | None":
        if state["app"] == "Calculator":
            keys = ["1", "2", "Add", "3", "0", "Equals"]
            return ("press", keys[pressed]) if pressed < len(keys) else None
        if "bold" in request:
            wanted = " (off)" if " off " in request else " (on)"
            return (
                None
                if f'checkbox "bold"{wanted}' in state["screen"].values()
                else ("press", "bold")
            )
        if "text_to_type" not in state:
            return None
        if not any(words.startswith("textarea") for words in state["screen"].values()):
            return ("press", "New Note")
        return ("type", next(w for w in state["screen"].values() if w.startswith("textarea")))
