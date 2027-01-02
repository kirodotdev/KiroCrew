"""The light step at the chokepoint: what it leaves out, and that it leaves out nothing else.

A step of a run that has another one behind it (``structured.Only.more``), in an app that is in
front already, is answered at once: no pause, no list of the app's windows, no look at the window.
And before a step the window is not read again while the reading that the step was judged in is
fresh (``structured.Only.is_fresh``). The real dispatcher runs over the shipped fake desktop here;
what a step costs and sends on a Mac is in ``test_computer_use_light_step_macos.py``.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import pytest
from computer_use_desktop_agent_helpers import (  # noqa: F401 -- fixtures are requested by name
    DESK,
    fake_fixture,
    keystone_fixture,
)
from mcp_computer_helpers import home_fixture  # noqa: F401

from kiro_crew.computer_use import (
    ax_select_macos,
    effect,
    focus_guard,
    index,
    render,
    service,
    structured,
    tools,
    what_changed,
)
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent.hold import (
    HANDS_QUIET_SECS,
    REFUSAL_NOT_RUNNING,
    REFUSAL_PAUSED,
    REFUSAL_STOPPED,
    RUN_RUNNING,
    Hold,
)
from kiro_crew.computer_use.structured import FRESH_S
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    POST_ACTION_SETTLE_SECS,
    REFUSAL_DISABLED,
    TOOL_CLICK,
    TOOL_GET_STATE,
    AppRef,
    DriverResult,
)
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.fake_computer_use import (
    FAKE_CREDENTIAL_FIXTURE,
    FAKE_FILES_APP,
    FAKE_LEAKY_TITLE,
    FAKE_TERMINAL_APP,
    FakeComputerUseBackend,
    FakeNode,
)

#: The steps of the test's clock that a float holds exactly.
TICK = 1 / 512
#: What the driver is asked for, by what the fake desktop notes.
LOOK, WINDOWS, PRESS = "snapshot", "app_windows", "click"
SAVE = FakeNode(role="AXButton", title="Save", actions=("AXPress",), frame=(54.0, 12.0, 44.0, 24.0))
NAME = FakeNode(role="AXTextField", title="Name", value="Ann", frame=(120.0, 52.0, 300.0, 24.0))
SECRET = FakeNode(role="AXTextField", subrole="AXSecureTextField", title="Password")


class _Desk:
    """A run of the desktop agent in the files app of the fake desktop, on one clock."""

    def __init__(self, fake: FakeComputerUseBackend, clock: ManualClock) -> None:
        self.fake, self.clock = fake, clock
        self.typed_at = clock.monotonic() - 3600.0
        self.in_front: "list[bool | None]" = [True]
        self.hold = Hold(
            idle_reader=lambda event: self.clock.monotonic() - self.typed_at,
            frontmost=lambda _pid: True,
            clock=clock.monotonic,
            wait=clock.sleep,
        )
        self.hold.start_run(DESK)
        self.shows(SAVE, NAME)

    # The app, and the person at it.

    def shows(self, *controls: FakeNode, title: str = "Documents", width: float = 900.0) -> None:
        frame = (0.0, 0.0, width, 600.0)
        window = FakeNode(role="AXWindow", title=title, frame=frame, children=controls)
        self.fake.stage_tree(FAKE_FILES_APP.key, window)

    def lists(self, title: str) -> None:
        """The system's list of windows has another title for the window."""
        self.fake.apps = (replace(FAKE_FILES_APP, window_title=title),)

    def types(self) -> None:
        """A key of the person's own, in the app of the run."""
        self.typed_at = self.clock.monotonic()

    def windows(self, app: AppRef, *, max_secs: "float | None" = None) -> DriverResult:
        self.fake.calls.append((WINDOWS, {}))
        return DriverResult(ok=True, apps=(app,))

    def click(self, *args: Any, **kwargs: Any) -> DriverResult:
        """As on a Mac, where the driver asks the gate right before the act."""
        structured.gate()
        return FakeComputerUseBackend.click(self.fake, *args, **kwargs)

    def frontmost(self, _app: AppRef) -> "bool | None":
        """Each answer of :attr:`in_front` once, and the last one from then on."""
        return self.in_front.pop(0) if len(self.in_front) > 1 else self.in_front[0]

    # The run.

    def reads(self) -> structured.Window:
        result = structured.dispatch_structured(
            TOOL_GET_STATE, {"app": FAKE_FILES_APP.name, "screenshot": False}, session_key=DESK
        )
        assert result.window is not None, result.text
        self.fake.calls.clear()
        return result.window

    def presses(
        self,
        window: structured.Window,
        *,
        more: bool = True,
        guarded: bool = True,
        named: bool = True,
        **judged: Any,
    ) -> structured.Result:
        """A press of Save, judged in *window*. *guarded*: as a step of the run, which has a leave
        for it. *named*: it says which window it is for. *judged*: what else is known of that
        reading."""
        only = structured.Only(
            window.bundle_id,
            window.pid,
            window.window_id,
            title_mark=window.title_mark,
            rows=window.rows,
            read_at=window.read_at,
            listed=window.listed,
            more=more,
        )
        runs = structured.Leave(lambda: self.hold.snapshot().state == RUN_RUNNING)
        return structured.dispatch_structured(
            TOOL_CLICK,
            {"app": FAKE_FILES_APP.name, "element_index": 1, "click_method": "accessibility"},
            session_key=DESK,
            only=replace(only, **judged) if named else None,
            leave=runs if guarded else None,
        )

    def asked(self) -> "list[str]":
        """What the driver was asked for since the window was read, in order."""
        return [name for name, _ in self.fake.calls if name in (LOOK, WINDOWS, PRESS)]


@pytest.fixture(name="desk")
def desk_fixture(fake: FakeComputerUseBackend, monkeypatch: pytest.MonkeyPatch) -> _Desk:
    clock = ManualClock()
    for module in (index, service, structured, tools, what_changed):
        clock.install(monkeypatch, module)
    desk = _Desk(fake, clock)
    svc = service.ComputerUseService(wait=clock.sleep)
    monkeypatch.setattr(service, "get_shared_service", lambda: svc)
    monkeypatch.setattr(hold_mod, "_HOLD", desk.hold)
    monkeypatch.setattr(fake, "app_windows", desk.windows)
    monkeypatch.setattr(fake, "click", desk.click)
    monkeypatch.setattr(fake, "frontmost", desk.frontmost)
    # As on a Mac: the driver finds the element itself, so nobody reads the window for that.
    monkeypatch.setattr(fake, "lookup_checks_drift", True)
    return desk


# ── what is left out, and when ──


def test_a_step_with_another_one_behind_it_is_answered_at_once(desk: _Desk) -> None:
    result = desk.presses(desk.reads())
    assert result.ok and result.said.startswith("pressed element 1")
    assert result.text == tools.ACTION_RESULT_HEADER.format(detail=result.said)
    assert result.window is None
    assert desk.asked() == [PRESS]
    assert desk.clock.sleeps == ()


@pytest.mark.parametrize(
    "step, in_front",
    [
        pytest.param({"more": False}, True, id="the last step"),
        pytest.param({}, False, id="its app is behind"),
        pytest.param({}, None, id="nobody knows what is in front"),
        pytest.param({"guarded": False}, True, id="no step of a run"),
        pytest.param({"named": False}, True, id="it names no window"),
    ],
)
def test_every_other_call_waits_and_looks_at_the_window(
    desk: _Desk, step: "dict[str, bool]", in_front: "bool | None"
) -> None:
    desk.in_front = [in_front]
    result = desk.presses(desk.reads(), **step)
    assert result.ok and result.said.startswith("pressed element 1")
    assert result.window is not None and 'button "Save"' in result.text
    at = desk.asked().index(PRESS)
    assert desk.asked()[at - 1 : at + 3] == [WINDOWS, PRESS, WINDOWS, LOOK]
    assert desk.clock.sleeps[0] == POST_ACTION_SETTLE_SECS


def test_the_call_of_an_agent_is_looked_at_right_after_a_light_step(desk: _Desk) -> None:
    assert desk.presses(desk.reads()).window is None
    desk.fake.calls.clear()
    args = {"app": FAKE_FILES_APP.name, "element_index": 1}
    text = tools.dispatch_tool(TOOL_CLICK, args, session_key=DESK, attested=True)
    assert 'button "Save"' in text
    assert desk.asked()[:4] == [WINDOWS, PRESS, WINDOWS, LOOK]
    assert desk.clock.sleeps[0] == POST_ACTION_SETTLE_SECS


# ── the reading that the step was judged in ──


def _waits(secs: float) -> "Callable[[_Desk], Any]":
    return lambda desk: desk.clock.advance(secs)


@pytest.mark.parametrize(
    "meanwhile, judged, again",
    [
        pytest.param(_waits(0), {}, False, id="the clock stands still"),
        pytest.param(_waits(FRESH_S), {}, False, id="as old as it may be"),
        pytest.param(_waits(FRESH_S + TICK), {}, True, id="a tick older"),
        pytest.param(_waits(0), {"read_at": 0.0}, True, id="nobody knows when it was read"),
        pytest.param(
            _waits(0), {"by_row": lambda _rows: True}, True, id="only its row tells it from others"
        ),
        pytest.param(lambda desk: desk.lists("Drafts"), {}, True, id="another title in the list"),
        pytest.param(
            lambda desk: desk.lists("Drafts"), {"listed": None}, False, id="no title was kept"
        ),
        pytest.param(_waits(0), {"rows": None}, False, id="no rows were kept"),
        # The press goes to the element, wherever it is.
        pytest.param(
            lambda desk: desk.shows(
                replace(SAVE, frame=(9.0, 90.0, 20.0, 12.0)), NAME, width=640.0
            ),
            {},
            False,
            id="the window moved and got smaller",
        ),
    ],
)
def test_the_window_is_read_again_unless_its_reading_is_fresh(
    desk: _Desk, meanwhile: "Callable[[_Desk], Any]", judged: "dict[str, Any]", again: bool
) -> None:
    window = desk.reads()
    meanwhile(desk)
    result = desk.presses(window, **judged)
    assert result.ok, result.text
    assert desk.asked() == ([LOOK, PRESS] if again else [PRESS])


@pytest.mark.parametrize("age", [0.0, 2 * FRESH_S], ids=["fresh", "old"])
@pytest.mark.parametrize(
    "other",
    [
        pytest.param({"bundle_id": "com.example.other"}, id="another app"),
        pytest.param({"pid": 1}, id="another process"),
        pytest.param({"window_id": 1}, id="another window"),
    ],
)
def test_a_fresh_reading_of_another_window_stands_for_nothing(
    desk: _Desk, other: "dict[str, Any]", age: float
) -> None:
    window = desk.reads()
    desk.clock.advance(age)
    result = desk.presses(window, **other)
    assert (result.ok, result.refusal) == (False, structured.OTHER_WINDOW)
    assert desk.asked() == []


def test_one_of_two_with_the_same_name_is_looked_up_in_a_new_reading(desk: _Desk) -> None:
    """The driver finds the element by its number, and the one beside it says the same."""
    desk.shows(SAVE, SAVE, NAME)
    result = desk.presses(desk.reads())
    assert (result.refusal, desk.asked()) == (structured.OTHER_CONTROL, [LOOK])


def test_a_number_that_the_reading_did_not_show_is_looked_up_in_a_new_one(desk: _Desk) -> None:
    window = desk.reads()
    result = desk.presses(window, rows=window.rows[:1])
    assert (result.refusal, desk.asked()) == (structured.OTHER_CONTROL, [LOOK])


def test_a_reading_says_how_deep_each_row_is(desk: _Desk) -> None:
    """What is in a row comes right after it, one deeper. Nothing else says that it is in it."""
    desk.shows(FakeNode(role="AXRow", children=(SAVE, SECRET)), NAME)
    said = [(row.role, row.secure, row.depth) for row in desk.reads().rows]
    assert said == [
        ("window", False, 0),
        ("row", False, 1),
        ("button", False, 2),
        ("textfield", True, 2),
        ("textfield", False, 1),
    ]


def test_a_call_that_names_no_element_has_no_fresh_reading(desk: _Desk) -> None:
    only = structured.Only(FAKE_FILES_APP.bundle_id, read_at=desk.clock.monotonic())
    assert not only.is_fresh(FAKE_FILES_APP, None)


@pytest.mark.parametrize(
    "now, refusal",
    [
        pytest.param({"controls": (SAVE, NAME, SECRET)}, structured.PASSWORD, id="a password"),
        pytest.param({"title": "Drafts"}, structured.OTHER_CONTROL, id="another title"),
        # Its rows say the same: a number in them can move by itself.
        pytest.param({"title": "Documents 2"}, structured.OTHER_CONTROL, id="the next document"),
        pytest.param(
            {"controls": (SAVE, replace(NAME, value="Bob"))}, structured.OTHER_CONTROL, id="a text"
        ),
        pytest.param({"controls": (SAVE,)}, structured.OTHER_CONTROL, id="a control less"),
        pytest.param({"controls": (SAVE,) * 5000}, structured.TOO_BIG, id="too many controls"),
    ],
)
def test_past_its_time_the_whole_window_is_compared_also_before_a_light_step(
    desk: _Desk, now: "dict[str, Any]", refusal: str
) -> None:
    window = desk.reads()
    desk.clock.advance(FRESH_S + TICK)
    now = {"controls": (SAVE, NAME), **now}
    desk.shows(*now.pop("controls"), **now)
    result = desk.presses(window)
    assert (result.ok, result.refusal) == (False, refusal)
    assert desk.asked() == [LOOK]


def test_a_step_that_waited_for_the_person_is_judged_in_a_new_reading(desk: _Desk) -> None:
    """They type in the app, so the call waits until they rested. The reading is old by then."""
    window = desk.reads()
    desk.types()
    result = desk.presses(window)
    assert result.ok and result.window is None, result.text
    assert desk.clock.monotonic() - desk.typed_at >= HANDS_QUIET_SECS
    assert desk.asked() == [LOOK, PRESS]


# ── what is asked of a light step all the same ──


@pytest.mark.parametrize(
    "meanwhile, refusal",
    [
        pytest.param(lambda desk, _: desk.hold.stop(), REFUSAL_STOPPED, id="Stop"),
        pytest.param(lambda desk, _: desk.hold.pause(), REFUSAL_PAUSED, id="Pause"),
        pytest.param(
            lambda desk, _: desk.hold.turn_ended(DESK), REFUSAL_NOT_RUNNING, id="the run is over"
        ),
        pytest.param(
            lambda _, owner: owner(enabled=False), REFUSAL_DISABLED, id="Computer Use is off"
        ),
        pytest.param(
            lambda _, owner: owner(extra_denied_apps=["Fake Files"]),
            FAKE_FILES_APP.bundle_id,
            id="an app on the owner's list of closed ones",
        ),
        pytest.param(
            lambda _, owner: owner(allowed_apps=["Fake Draw"]),
            FAKE_FILES_APP.bundle_id,
            id="an app that is not on the owner's list",
        ),
        pytest.param(
            lambda desk, _: setattr(
                desk.fake, "apps", (replace(FAKE_TERMINAL_APP, name=FAKE_FILES_APP.name),)
            ),
            FAKE_TERMINAL_APP.bundle_id,
            id="an app that is closed for everybody",
        ),
    ],
)
def test_a_light_step_is_refused_as_every_other_one(
    desk: _Desk, keystone: "Callable[..., None]", meanwhile: Any, refusal: str
) -> None:
    window = desk.reads()
    meanwhile(desk, keystone)
    app = desk.fake.apps[0]
    result = desk.presses(window, bundle_id=app.bundle_id, pid=app.pid, window_id=app.window_id)
    assert not result.ok and refusal in result.text, result.text
    assert PRESS not in desk.asked()


def _reports(desk: _Desk, monkeypatch: pytest.MonkeyPatch, **facts: Any) -> None:
    """The driver says *facts* of each press."""
    click = desk.fake.click
    monkeypatch.setattr(desk.fake, "click", lambda *a, **kw: replace(click(*a, **kw), **facts))


@pytest.mark.parametrize("took", [True, None, False])
def test_the_trail_of_a_light_step_is_that_of_a_full_one(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch, sel_private_root: Path, took: "bool | None"
) -> None:
    """With the keyboard focus that the driver says it took."""
    _reports(desk, monkeypatch, took_focus=took)
    trail = Path(sel_private_root) / "security_events.jsonl"
    rows = []
    for more in (True, False):
        window = desk.reads()
        before = len(trail.read_text(encoding="utf-8").splitlines())
        assert desk.presses(window, more=more).ok
        lines = trail.read_text(encoding="utf-8").splitlines()[before:]
        fields = ("tool_name", "tool_kind", "outcome", "resources", "session_key")
        rows.append([[json.loads(line).get(name) for name in fields] for line in lines])
    light, full = rows
    assert light == full
    taken = [row[3].split()[0] for row in light if row[1] == "computer_use_focus"]
    assert taken == {True: ["focus=taken"], None: ["focus=possible"], False: []}[took]


def test_an_app_that_came_to_the_front_is_told_also_when_another_step_follows(
    desk: _Desk,
) -> None:
    desk.in_front = [False, True]
    result = desk.presses(desk.reads())
    assert result.ok and focus_guard.NOTE_CAME_TO_FRONT in result.said
    assert focus_guard.NOTE_CAME_TO_FRONT in result.text


def test_a_light_step_that_failed_is_answered_with_what_went_wrong(desk: _Desk) -> None:
    window = desk.reads()
    desk.fake.force_error = "the app said no"
    result = desk.presses(window)
    assert not result.ok and result.text.startswith(f"{ERROR_PREFIX}the app said no")
    assert result.window is None


@pytest.mark.parametrize(
    "reported",
    [
        {"effect": effect.TIMED_OUT},
        {"text": f"selected element 3{ax_select_macos.OTHERS_SELECTED}"},
    ],
    ids=["no answer in time", "a row beside others"],
)
def test_a_step_that_is_not_known_to_have_done_it_is_looked_at(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch, reported: "dict[str, Any]"
) -> None:
    _reports(desk, monkeypatch, **reported)
    result = desk.presses(desk.reads())
    assert (result.ok, result.unsure) == (True, True)
    assert result.window is not None and desk.asked()[-1] == LOOK


def test_a_light_answer_is_freed_of_keys_and_cut_to_its_limit(
    desk: _Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What an app calls itself is in the driver's words."""
    name = FAKE_LEAKY_TITLE + "!" * render.AHEAD_LIMIT
    _reports(desk, monkeypatch, text=f"pressed Save in {name}")
    result = desk.presses(desk.reads())
    assert result.ok and result.text.startswith("pressed Save in deploy notes")
    assert FAKE_CREDENTIAL_FIXTURE not in result.text
    assert len(result.text) < render.AHEAD_LIMIT + len(tools.ACTION_RESULT_HEADER)
