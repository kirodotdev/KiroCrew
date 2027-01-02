"""What one act costs on the real macOS driver, and that nothing is sent after the person.

A light step (``structured.Only.more``) has another step behind it in an app that is in front
already: the dispatcher answers it at once, with no pause and no look at the window. A full one is
looked at, and so is every act of an agent that calls a tool.

The fixture is one window on the fake frameworks that answers as an app does: a press turns the
switch over, a focus write moves the focus, and a posted character stands in the field. All the
rest is the production path, from the structured call down to the native ones, each of which
takes its time on the test's clock and is counted.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple

import pytest
from computer_use_several_attributes_fake import requests
from computer_use_snapshot_macos_helpers import (  # noqa: F401 -- the fixture is requested by name
    _APP,
    _stage_window,
    fakes_fixture,
)
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _enable
from test_computer_use_ffi import _H_ELEMENT, _FakeFn, _Fakes

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import (
    effect,
    index,
    macos_driver,
    macos_ffi,
    macos_ffi_ax,
    other_space_macos,
    served_call,
    service,
    set_value_macos,
    snapshot_macos,
    structured,
    tools,
    type_text_macos,
    what_changed,
)
from kiro_crew.computer_use.capture_identity import WindowIdentity
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent.hold import (
    CG_EVENT_KEY_DOWN,
    HANDS_QUIET_SECS,
    RUN_RUNNING,
    Hold,
)
from kiro_crew.computer_use.types import (
    STATE_KEY_DESKTOP_AGENT_SCREENSHOTS,
    TOOL_CLICK,
    TOOL_GET_STATE,
    TOOL_PRESS_KEY,
    TOOL_SET_VALUE,
    TOOL_TYPE_TEXT,
    DriverResult,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import FAKE_SECRET_VALUE

# This file installs the fake frameworks, which replace ctypes.CDLL and find_library,
# so the shared macOS handle caches are put back after each test (see conftest.py).
pytestmark = pytest.mark.usefixtures("fresh_darwin_libc_handles")

SESSION = "dashboard:chat-1-100"
#: What one native call takes on the test's clock.
CALL_SECS = 0.0001
PRESS = "AXUIElementPerformAction"
WRITE = "AXUIElementSetAttributeValue"
KEYS = "CGEventPostToPid"
#: The calls that change something for the person. The fixture has no use for the last two.
SENDING = (PRESS, WRITE, KEYS, "CGEventPost", "CGWarpMouseCursorPosition")
#: The reads of the window server and those of the person's input.
WINDOWS = ("CGWindowList",)
INPUT = ("CGEventSourceSeconds",)
#: With which tool and on what each act is done, and what the driver sends for it.
ACTS: "dict[str, tuple[str, str, dict[str, Any], list[str]]]" = {
    "switch": (TOOL_CLICK, "checkbox", {"click_method": "accessibility"}, [PRESS]),
    "button": (TOOL_CLICK, "button", {"click_method": "accessibility"}, [PRESS]),
    "row": (TOOL_CLICK, "row", {"click_method": "accessibility"}, [PRESS]),
    "text": (TOOL_TYPE_TEXT, "textfield", {"text": "Al"}, [WRITE, KEYS, KEYS]),
    "key": (TOOL_PRESS_KEY, "textfield", {"key": "tab"}, [WRITE, KEYS]),
    "value": (TOOL_SET_VALUE, "textfield", {"value": "Al"}, [WRITE]),
}


class Call(NamedTuple):
    """One native call."""

    name: str
    args: tuple
    #: When it ended.
    at: float
    #: It changes something for the person. The release of a key that is down does not: nobody
    #: wants it held.
    sends: bool


class _Heard(list):
    """The journal of a fake framework, which tells each call to *hear* as it begins."""

    def __init__(self, hear: "Callable[[str, tuple], None]") -> None:
        super().__init__()
        self._hear = hear

    def append(self, call: "tuple[str, tuple]") -> None:
        super().append(call)
        self._hear(*call)


class _FixtureMac(macos_driver.MacOSBackend):
    """The real driver, for which every name is the fixture app."""

    def resolve_app(self, query: str) -> DriverResult:
        return DriverResult(ok=True, app=_APP)


class _Desk:
    """The fixture window, the person at the Mac, and every native call of one act in order."""

    def __init__(self, fakes: _Fakes, clock: ManualClock) -> None:
        self.fakes, self.clock = fakes, clock
        self.box, self.button, self.count, self.field = (fakes.new_element() for _ in range(4))
        press = ["AXPress"]
        self.shows(
            {"handle": self.box, "role": "AXCheckBox", "title": "Dark", "actions": press},
            {"handle": self.button, "role": "AXButton", "title": "Redo", "actions": press},
            {"handle": self.count, "role": "AXStaticText"},
            {"handle": self.field, "role": "AXTextField", "title": "Name", "settable": True},
        )
        self.calls: "list[Call]" = []
        self.walks = self._slept = 0
        self._events: "dict[int, tuple[bool, str]]" = {}
        self._down = 0
        macos_ffi.event_source()  # made once in a process
        fakes.ax.calls, fakes.cg.calls = _Heard(self._hear), _Heard(self._hear)
        self.fresh()

    def shows(self, *elements: "dict[str, Any]") -> None:
        """A window with *elements* in it."""
        self.window = _stage_window(self.fakes, children=list(elements))

    def fresh(self) -> None:
        """The window as it was at first, a run that goes on, and the person's hands still."""
        attrs, fakes = self.fakes.ax.attrs, self.fakes
        attrs[(self.box, "AXTitle")] = fakes.new_string("Dark")
        attrs[(self.box, "AXValue")] = fakes.new_number(0)
        attrs[(self.count, "AXValue")] = fakes.new_string("0")
        attrs[(self.field, "AXValue")] = fakes.new_string("")
        attrs[(_H_ELEMENT, "AXFrontmost")] = fakes.new_bool(True)
        attrs.pop((_H_ELEMENT, "AXFocusedUIElement"), None)
        self._at, self._does = 0, lambda: None
        self.typed_at: "float | None" = None
        fakes.cg.idle_seconds.clear()
        fakes.cg.event_counts.clear()
        hold_mod.get_hold().reset()
        hold_mod.get_hold().start_run(SESSION)
        self.calls.clear()

    def holds(self, handle: int) -> Any:
        return self.fakes.heap.payload(self.fakes.ax.attrs[(handle, "AXValue")])

    def _hear(self, name: str, args: tuple) -> None:
        self.clock.advance(CALL_SECS)
        attrs, fakes, sends = self.fakes.ax.attrs, self.fakes, name in SENDING
        if name == PRESS and args == (self.box, "AXPress"):
            attrs[(self.box, "AXValue")] = fakes.new_number(1 - self.holds(self.box))
        elif name == PRESS and args == (self.button, "AXPress"):
            attrs[(self.count, "AXValue")] = fakes.new_string(str(int(self.holds(self.count)) + 1))
        elif name == WRITE:
            handle, attribute, value = args
            if attribute == "AXFocused":
                attrs[(_H_ELEMENT, "AXFocusedUIElement")] = handle
            else:
                attrs[(handle, attribute)] = fakes.new_string(value)
        elif name == "CGEventCreateKeyboardEvent":
            self._events[args[3]] = (args[2], "")
        elif name == "CGEventKeyboardSetUnicodeString":
            self._events[args[0]] = (self._events[args[0]][0], args[2])
        elif name == KEYS:
            down, text = self._events[args[1]]
            sends = down or not self._down
            self._down += 1 if down else -1
            if down and text:
                attrs[(self.field, "AXValue")] = fakes.new_string(self.holds(self.field) + text)
        self.calls.append(Call(name, args, self.clock.monotonic(), sends))
        if len(self.calls) == self._at:
            self._does()
        if self.typed_at is not None:
            fakes.cg.idle_seconds[CG_EVENT_KEY_DOWN] = self.clock.monotonic() - self.typed_at

    def sent(self, since: int = 0) -> "list[Call]":
        return [call for call in self.calls[since:] if call.sends]

    def paused(self) -> float:
        return sum(self.clock.sleeps[self._slept :])

    # What the app does by itself.

    def renames(self) -> None:
        """The switch is the one of another thing now, as in a list that moved up."""
        self.fakes.ax.attrs[(self.box, "AXTitle")] = self.fakes.new_string("Location")

    def turns(self) -> None:
        self.fakes.ax.attrs[(self.box, "AXValue")] = self.fakes.new_number(1)

    def fills(self) -> None:
        """A number in the field, as a form fills in an end date once it knows the start."""
        self.fakes.ax.attrs[(self.field, "AXValue")] = self.fakes.new_string("12")

    def sorts(self) -> None:
        """What is in the window turns round, as a list that is sorted the other way."""
        inside = (self.window, "AXChildren")
        rows: Any = self.fakes.heap.payload(self.fakes.ax.attrs[inside])
        self.fakes.ax.attrs[inside] = self.fakes.new_array(rows[::-1])

    # What the person does.

    def stops(self) -> None:
        hold_mod.get_hold().stop()

    def pauses(self) -> None:
        hold_mod.get_hold().pause()

    def ends(self) -> None:
        """A Stop on the chat page: it cancels the run, and the hold stays as it is."""
        if self.leave is not None:
            self.leave.close()

    def types(self) -> None:
        """A key of the person's own, in the window of the run."""
        self.typed_at = self.clock.monotonic()
        for table in macos_ffi.INPUT_SOURCE_STATES:
            self.fakes.cg.event_counts[(table, CG_EVENT_KEY_DOWN)] = 1

    # What the run does.

    def reads(self, **args: Any) -> structured.Result:
        return structured.dispatch_structured(
            TOOL_GET_STATE, {"app": _APP.name, "screenshot": False, **args}, session_key=SESSION
        )

    def acts(
        self, act: str, kind: str, *, at: int = 0, does: "Callable[[], None]" = lambda: None
    ) -> structured.Result:
        """*act* as a ``light`` or a ``full`` step of a run, or by an ``agent``'s tool call.
        :attr:`calls` are then those of the act, and while number *at* of them is under way,
        *does* is done."""
        window = self.reads().window
        assert window is not None
        tool, role, args, _sent = ACTS[act]
        row = next(row for row in window.rows if row.role == role)
        self.leave = only = leave = None
        if kind != "agent":
            alone = [one.what for one in window.rows].count(row.what) == 1
            self.leave = leave = structured.Leave(
                lambda: hold_mod.get_hold().snapshot().state == RUN_RUNNING
            )
            only = structured.Only(
                window.bundle_id,
                window.pid,
                window.window_id,
                title_mark=window.title_mark,
                rows=window.rows,
                read_at=window.read_at,
                listed=window.listed,
                by_row=None if alone else lambda rows: rows == window.rows,
                more=kind == "light",
            )
        if kind == "full":
            # Its reading is past its time, so the window is read again before it.
            self.clock.advance(2 * structured.FRESH_S)
        self.calls.clear()
        self.walks, self._slept = 0, len(self.clock.sleeps)
        self._at, self._does = at, does
        return structured.dispatch_structured(
            tool,
            {"app": _APP.name, "element_index": row.index, **args},
            session_key=SESSION,
            only=only,
            leave=leave,
        )


@pytest.fixture(name="desk")
def desk_fixture(fakes: _Fakes, keystone: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Desk]:
    _enable(keystone)
    clock = ManualClock()
    for module in (
        effect,
        index,
        macos_driver,
        macos_ffi,
        macos_ffi_ax,
        served_call,
        service,
        set_value_macos,
        snapshot_macos,
        structured,
        tools,
        type_text_macos,
        what_changed,
    ):
        clock.install(monkeypatch, module)
    monkeypatch.setattr(hold_mod, "_HOLD", Hold(clock=clock.monotonic, wait=clock.sleep))
    svc = service.ComputerUseService(wait=clock.sleep)
    monkeypatch.setattr(service, "get_shared_service", lambda: svc)
    # A small window of an app that may be Electron is waited for and read again.
    monkeypatch.setattr(snapshot_macos, "_may_be_electron", lambda _pid: False)
    instance = _FixtureMac()
    cu_backend.register_computer_use_backend(lambda: instance)

    def clean() -> None:
        cu_backend.reset_shared_backend()
        service.reset_shared_service()
        index.reset_shared_index()

    clean()
    desk, walk = _Desk(fakes, clock), snapshot_macos._walk

    def walked(*args: Any, **kwargs: Any) -> Any:
        desk.walks += 1
        return walk(*args, **kwargs)

    monkeypatch.setattr(snapshot_macos, "_walk", walked)
    yield desk
    cu_backend.register_computer_use_backend(None)
    clean()


# ── what one act costs ──


class Cost(NamedTuple):
    """Walks of the window, requests to the app, reads of the list of windows and of the person's
    input, and the seconds that the call stood still."""

    walks: int
    app: int
    windows: int
    input: int
    pause: float


#: A light row is a step with another one behind it, right after the window was read. A full one is
#: the last step of a run, a while after that. A number that grows is work that each such act does
#: from then on. One that gets smaller is a gain: write it down here.
COSTS = {
    ("switch", "full"): Cost(walks=3, app=77, windows=6, input=278, pause=0.15),
    ("switch", "light"): Cost(walks=1, app=15, windows=0, input=278, pause=0),
    ("button", "full"): Cost(walks=3, app=81, windows=6, input=278, pause=0.15),
    ("button", "light"): Cost(walks=1, app=19, windows=0, input=278, pause=0),
    ("text", "full"): Cost(walks=3, app=120, windows=6, input=406, pause=0.1497),
    ("text", "light"): Cost(walks=1, app=57, windows=0, input=406, pause=0),
    ("switch", "agent"): Cost(walks=2, app=49, windows=5, input=192, pause=0.15),
    ("button", "agent"): Cost(walks=2, app=53, windows=5, input=192, pause=0.15),
    ("text", "agent"): Cost(walks=2, app=78, windows=4, input=234, pause=0.1497),
}


@pytest.mark.parametrize("act, kind", COSTS)
def test_what_one_act_costs(desk: _Desk, act: str, kind: str) -> None:
    result = desk.acts(act, kind)
    assert result.ok, result.text
    names = [call.name for call in desk.calls]
    app = len(requests([(call.name, call.args) for call in desk.calls]))
    windows, hands = (sum(name.startswith(whom) for name in names) for whom in (WINDOWS, INPUT))
    cost = Cost(desk.walks, app, windows, hands, round(desk.paused(), 4))
    assert cost._asdict() == COSTS[act, kind]._asdict()


# ── what the person does while an act is under way ──


def _places(calls: "list[Call]") -> "list[int]":
    """Where to try it, as numbers of *calls*: each thing sent, and the first and the last call of
    each stretch in between, which is a look at the person's input or has none in it. What is done
    in the middle of a stretch is there for longer than what is done at its last call."""
    first, last = 1, {1: 1}
    for at, (before, call) in enumerate(zip(calls, calls[1:]), 2):
        looks = before.name.startswith(INPUT), call.name.startswith(INPUT)
        if before.sends or call.sends or looks[0] != looks[1]:
            first = at
        last[first] = at
    return sorted({*last, *last.values()})


def _row(act: str, text: str, handle: int) -> "dict[str, Any]":
    """A row of a list that says *text*, with what *act* presses in it, or as that itself."""
    name = {"role": "AXStaticText", "value": text}
    pressed = {"handle": handle, "actions": ["AXPress"]}
    if act == "row":
        return {**pressed, "role": "AXRow", "children": [name]}
    own = {"role": "AXCheckBox"} if act == "switch" else {"role": "AXButton", "title": "Mute"}
    return {"role": "AXRow", "children": [name, {**pressed, **own}]}


def _rooms(desk: _Desk, act: str) -> "tuple[int, int]":
    """A list of two rows that differ in a figure, and what *act* presses in each of them."""
    first, second = desk.fakes.new_element(), desk.fakes.new_element()
    desk.shows(_row(act, "Room 1", first), _row(act, "Room 2", second))
    return first, second


@pytest.mark.parametrize(
    "kind, person",
    [
        *(
            (kind, person)
            for kind in ("full", "light")
            for person in ("stops", "pauses", "types", "ends")
        ),
        ("agent", "stops"),
    ],
)
@pytest.mark.parametrize("act", ["switch", "row", "text", "key", "value"])
def test_nothing_is_sent_after_the_person(desk: _Desk, act: str, kind: str, person: str) -> None:
    """A Stop, a Pause or a key of their own at one native call of an act after the other. What is
    sent after it is late: a press, a focus, a value, a key. After their own key that is so until
    they rested."""
    if act == "row":
        _rooms(desk, act)  # the last question before its press has a look at the window in it
    assert desk.acts(act, kind).ok
    clean = list(desk.calls)
    assert [call.name for call in desk.sent()] == ACTS[act][3]
    late = {}
    for at in _places(clean):
        desk.fresh()
        desk.acts(act, kind, at=at, does=getattr(desk, person))
        assert [call.name for call in desk.calls[:at]] == [call.name for call in clean[:at]]
        sent = desk.sent(at)
        if desk.typed_at is not None:
            sent = [call for call in sent if call.at - desk.typed_at < HANDS_QUIET_SECS]
        if sent:
            late[at, clean[at - 1].name] = [call.name for call in sent]
    assert late == {}


@pytest.mark.parametrize(
    "act, change", [("switch", "renames"), ("switch", "turns"), ("text", "fills")]
)
def test_a_light_step_is_for_the_control_that_was_judged(
    desk: _Desk, act: str, change: str
) -> None:
    """Nobody reads the window again before a light step, so the control itself is read right
    before it. One that is another one, is on already or holds something by then is left alone."""
    assert desk.acts(act, "light").ok
    role = ("AXUIElementCopyAttributeValue", ({"switch": desk.box}.get(act, desk.field), "AXRole"))
    clean = desk.calls[: desk.calls.index(desk.sent()[0])]
    look = max(at for at, call in enumerate(clean, 1) if call[:2] == role)
    done = []
    for at in _places(clean[: look - 1]):
        desk.fresh()
        result = desk.acts(act, "light", at=at, does=getattr(desk, change))
        if desk.sent() or result.ok:
            done.append(at)
    assert done == []


@pytest.mark.parametrize("kind", ["full", "light"])
@pytest.mark.parametrize("act", ["row", "switch", "button"])
def test_what_only_its_row_tells_apart_is_pressed_in_that_row(
    desk: _Desk, act: str, kind: str
) -> None:
    """A row has no name of its own, nor has the switch in it, and the button in it has the name
    of all the others. The rows, which differ in a figure, change places at one native call after
    the other: the press is for the row that was judged, or for none, and the run is told so."""
    first, second = _rooms(desk, act)
    result = desk.acts(act, kind)
    assert result.ok and [call.args[0] for call in desk.sent()] == [first], result.text
    wrong = {}
    for at in _places(desk.calls):
        desk.fresh()
        result = desk.acts(act, kind, at=at, does=desk.sorts)
        desk.sorts()
        end = ([call.args[0] for call in desk.sent()], result.refusal)
        if end not in (([first], ""), ([], structured.OTHER_CONTROL)):
            wrong[at] = end
    assert wrong == {}


@pytest.mark.parametrize("kind", ["full", "light"])
def test_a_picture_that_the_app_replaces_makes_no_other_window_of_it(
    desk: _Desk, kind: str
) -> None:
    """A list of people draws the round pictures in its rows anew while it is read. The one that
    the walk holds by then says nothing any more, not even what it is."""
    first, picture = desk.fakes.new_element(), desk.fakes.new_element()
    row = _row("row", "Ada", first)
    row["children"].insert(0, {"handle": picture, "role": "AXUnknown"})
    desk.shows(row, _row("row", "Ben", desk.fakes.new_element()))
    assert desk.acts("row", kind).ok
    missed = []
    for at in _places(desk.calls[: desk.calls.index(desk.sent()[0])]):
        desk.fresh()
        role = desk.fakes.ax.attrs[(picture, "AXRole")]
        desk.acts("row", kind, at=at, does=lambda: desk.fakes.ax.attrs.pop((picture, "AXRole")))
        desk.fakes.ax.attrs[(picture, "AXRole")] = role
        if [call.args[0] for call in desk.sent()] != [first]:
            missed.append(at)
    assert missed == []


@pytest.mark.parametrize("kind", ["full", "light"])
def test_a_press_that_got_no_answer_is_looked_at(desk: _Desk, kind: str) -> None:
    perform = desk.fakes.ax.AXUIElementPerformAction

    def hangs(element: Any, action: Any) -> int:
        perform(element, action)
        desk.clock.advance(macos_ffi.AX_MESSAGING_TIMEOUT_SECS)
        return macos_ffi.AX_ERR_CANNOT_COMPLETE

    desk.fakes.ax.AXUIElementPerformAction = _FakeFn(hangs)
    result = desk.acts("button", kind)
    assert (result.ok, result.unsure) == (True, True), result.text
    assert result.window is not None, "nobody saw the press end, and nobody looks at the window"


# ── a window with a filled password field ──


@pytest.fixture(name="pictures")
def pictures_fixture(
    desk: _Desk, keystone: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> "list[int]":
    """The windows that a picture was taken of, where macOS and the owner allow one of each."""
    _enable(keystone, **{STATE_KEY_DESKTOP_AGENT_SCREENSHOTS: True})
    taken: "list[int]" = []

    def take(window_id: int, **_how: Any) -> "tuple[bytes, int, int]":
        taken.append(window_id)
        return b"picture", 10, 10

    here = WindowIdentity(pid=_APP.pid, layer=0, bounds=(0.0, 0.0, 100.0, 100.0))
    monkeypatch.setattr(macos_ffi, "capture_window_jpeg", take)
    monkeypatch.setattr(macos_ffi, "window_identity", lambda _window_id: here)
    monkeypatch.setattr(macos_ffi, "preflight_screen_capture", lambda: True)
    monkeypatch.setattr(macos_ffi, "shots_dir_default", lambda: str(tmp_path / "shots"))
    monkeypatch.setattr(other_space_macos, "target_may_be_driven", lambda *_: True)
    return taken


@pytest.mark.parametrize("subrole", ["", "AXSecureTextField"], ids=["a code", "a password"])
def test_a_password_in_the_window_is_read_out_nowhere(
    desk: _Desk,
    pictures: "list[int]",
    home: Path,
    sel_private_root: Path,
    caplog: pytest.LogCaptureFixture,
    subrole: str,
) -> None:
    """In the reading with its picture, on a light step beside it, and on a full one, which reads
    the window again and is refused. In a field that is none for a password the same text is there,
    so each place that is looked at here would have shown it."""
    caplog.set_level(logging.DEBUG)
    secret = {"role": "AXTextField", "subrole": subrole, "title": "Code", "settable": True}
    desk.shows(
        {"handle": desk.box, "role": "AXCheckBox", "title": "Dark", "actions": ["AXPress"]},
        {**secret, "value": FAKE_SECRET_VALUE},
    )
    reading = desk.reads(screenshot=True)
    light = desk.acts("switch", "light")
    desk.fresh()
    full = desk.acts("switch", "full")
    trail = (Path(sel_private_root) / "security_events.jsonl").read_text("utf-8")
    shown = [repr(result) for result in (reading, light, full)]
    shown += [trail, caplog.text, *(path.read_text("utf-8", "replace") for path in _files(home))]
    assert reading.ok and light.ok and reading.window is not None and TOOL_CLICK in trail
    if not subrole:
        assert pictures == [_APP.window_id]
        assert [FAKE_SECRET_VALUE in text for text in shown[:3]] == [True, False, True]
        return
    assert reading.window.secure
    assert (full.refusal, desk.sent()) == (structured.PASSWORD, [])
    assert pictures == []
    assert [text for text in shown if FAKE_SECRET_VALUE in text] == []


def _files(home: Path) -> "list[Path]":
    return [path for path in home.rglob("*") if path.is_file()]
