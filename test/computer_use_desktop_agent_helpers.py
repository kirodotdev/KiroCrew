"""What the tests of the desktop agent's calls through the real dispatcher share.

``test_computer_use_desktop_agent_dispatch.py``, ``test_computer_use_desktop_agent_old_read.py``
and ``test_computer_use_desktop_agent_selected.py`` import these by name: the desktop chats and
their sub-agents, a hold on an injected clock with the idle times the test sets (``held``), the
fake desktop behind the shared service (``fake``), and the person at it (``person``). The
fixtures a test requests by parameter are declared ``name=`` on ``*_fixture`` functions, so no
parameter shadows an import. They need ``home`` of ``computer_use_api_helpers``.
"""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterator

import pytest

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools
from kiro_crew.computer_use.desktop_agent import hold as hold_mod
from kiro_crew.computer_use.desktop_agent import identity
from kiro_crew.computer_use.desktop_agent.hold import (
    CG_EVENT_KEY_DOWN,
    CG_EVENT_LEFT_MOUSE_DOWN,
    CG_EVENT_LEFT_MOUSE_UP,
    CG_EVENT_SCROLL_WHEEL,
    COUNTED_EVENT_TYPES,
    Hold,
)
from kiro_crew.computer_use.point_click import PointHit
from kiro_crew.computer_use.types import (
    ROW_BEARING_ROLES,
    ComputerUseError,
    DriverResult,
    Snapshot,
)
from kiro_crew.testing.fake_computer_use import (
    FAKE_FILES_APP,
    FAKE_WINDOW_BOUNDS,
    FakeComputerUseBackend,
    FakeNode,
    _walk,
)

DESK = "dashboard:chat-1-100"
OTHER = "dashboard:chat-2-100"
#: A background ``spawn_run`` child of the desktop chat.
CHILD = "subagent:child-1"
#: A second desktop chat (New request), and a child of it.
DESK_B = "dashboard:chat-3-100"
CHILD_B = "subagent:child-b"
#: A sub-agent whose parent the lookup cannot read.
LOST = "subagent:lost"
DESKTOP_SLOTS = (DESK, DESK_B)
PARENTS: dict[str, "str | None"] = {CHILD: DESK, CHILD_B: DESK_B, LOST: None}
FILES = {"app": "Fake Files"}
PRESS = ("computer_click", {**FILES, "element_index": 4}, "click")
#: On the Save button of Fake Files, and on a part of its window with no control.
ON_SAVE = {"x": 294, "y": 140}
ON_NO_CONTROL = {"x": 300, "y": 200}


class Clock:
    def __init__(self) -> None:
        self.now = time.monotonic()  # a reading has the real time, so it comes after this

    def __call__(self) -> float:
        return self.now


class Idle:
    def __init__(self) -> None:
        self.by_type: dict[int, float] = {}

    def __call__(self, event_type: int) -> float:
        return self.by_type.get(event_type, 3600.0)


@pytest.fixture(name="keystone")
def keystone_fixture(home: Path):
    def write(**extra: Any) -> None:
        body = {"enabled": True, **extra}
        (home / "computer_use.json").write_text(json.dumps(body), encoding="utf-8")

    write()
    return write


@pytest.fixture(name="fake")
def fake_fixture(keystone, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    shots = tmp_path / "shots"
    shots.mkdir()
    monkeypatch.setattr(cu_service, "_shot_dir", lambda: str(shots))

    def fresh() -> None:
        cu_backend.reset_shared_backend()
        cu_service.reset_shared_service()
        cu_index.reset_shared_index()

    fresh()
    backend = cu_backend.get_shared_backend()
    assert isinstance(backend, FakeComputerUseBackend)
    backend.shots = shots  # type: ignore[attr-defined]
    monkeypatch.setattr(backend, "frontmost", lambda _app: True)
    try:
        yield backend
    finally:
        fresh()


@pytest.fixture(name="idle")
def idle_fixture() -> Idle:
    return Idle()


@pytest.fixture(name="clock")
def clock_fixture() -> Clock:
    return Clock()


@pytest.fixture(name="held")
def held_fixture(idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Iterator[Hold]:
    def passes(secs: float) -> None:
        # The wait for the person passes the time on the injected clock, not the real one.
        clock.now += secs
        for event_type in idle.by_type:
            idle.by_type[event_type] += secs

    fresh = Hold(idle_reader=idle, frontmost=lambda pid: True, clock=clock, wait=passes)
    monkeypatch.setattr(hold_mod, "_HOLD", fresh)
    identity.install_lookups(
        slot_origin=lambda key: "desktop_agent" if key in DESKTOP_SLOTS else "",
        parent_of=lambda key: PARENTS.get(key, ""),
    )
    try:
        yield fresh
    finally:
        fresh.reset()
        identity.clear_lookups()


def _calls(backend: Any, name: str) -> list[dict[str, Any]]:
    return [kwargs for method, kwargs in backend.calls if method == name]


def _get_state(key: str) -> str:
    return tools.dispatch_tool(
        "computer_get_state", {**FILES, "screenshot": True}, session_key=key, attested=True
    )


def _shows(fake: Any, title: str, *, at: float = 54.0) -> None:
    """Fake Files with one button, on the place of Save or beside it."""
    button = FakeNode(role="AXButton", title=title, frame=(at, 12.0, 44.0, 24.0))
    window = FakeNode(
        role="AXWindow", title="Documents", frame=(0.0, 0.0, 900.0, 600.0), children=(button,)
    )
    fake.stage_tree(FAKE_FILES_APP.key, window)


def _as_a_mac(fake: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """A point is bound to its reading, and the Save button at it is pressed as that control."""
    control = PointHit("AXButton", "Save", (54.0, 12.0, 44.0, 24.0), True)
    monkeypatch.setattr(fake, "binds_points_to_snapshot", True)
    monkeypatch.setattr(fake, "point_click_roles", frozenset({"AXButton"}))
    monkeypatch.setattr(fake, "posts_points", True)
    monkeypatch.setattr(fake, "window_bounds", lambda _app: FAKE_WINDOW_BOUNDS)
    monkeypatch.setattr(fake, "point_target", lambda *_args, **_kwargs: control)


class Person:
    """The person at this Mac: each thing they do shows in the idle times and in the count of
    presses, and the reads of the window are on the hold's clock."""

    def __init__(self, fake: Any, held: Hold, idle: Idle, clock: Clock) -> None:
        self.held, self.idle, self.clock = held, idle, clock
        self.made = dict.fromkeys(COUNTED_EVENT_TYPES, 7)
        self.told = self.front = True
        self.rows: Any = None  # the part of a long list that a read gives
        self.cut = False  # whether a read ends before the window does
        self.marked: Any = ("", None)  # the text that is selected, and where it is
        self.tells = True  # whether what is selected can be read alone
        self.asked = 0  # how often it was
        self.before = self.meanwhile = lambda: None
        clock.now = time.monotonic() - 20  # all they do is over before the call
        held.count_presses = self.count
        held._frontmost = lambda _pid: self.front
        self._read, self._send, self.trees = fake.snapshot, fake.click, fake.trees
        fake.snapshot, fake.click = self.snapshot, self.sends
        fake.chosen = self.chosen

    def count(self) -> "tuple[int, ...]":
        return tuple(self.made.values()) * 2 if self.told else ()

    def snapshot(self, *args: Any) -> DriverResult:
        def as_read(rec: Any) -> Any:
            if rec.value[:1] == "#":  # "#101" is a cell with that number
                return replace(rec, value="", number=float(rec.value[1:]))
            return rec if rec.on is None else replace(rec, number=float(rec.on))  # as on a Mac

        out = self._read(*args)
        rows = tuple(map(as_read, out.snapshot.elements))
        at = {"captured_at": self.clock.now, "presses": self.count(), "in_front": self.front}
        at |= {"rows": self.rows, "truncated": self.cut or self.rows is not None}
        at |= dict(zip(("selected_text", "caret"), self.marked))
        return replace(out, snapshot=replace(out.snapshot, elements=rows, **at))

    def chosen(self, app: Any, _read: Any) -> "Snapshot | None":
        """As a driver reads it alone: where the field stands that has the focus, or else where the
        list does, and its selected rows, each with what is in it."""
        self.asked += 1
        walked = _walk(self.trees[app.key], 200, 64)[0]
        rows: list[Any] = [replace(rec, title="", value="") for rec in walked if rec.focused]
        top = -1  # how deep the selected row is that the walk is in
        for rec in () if rows else walked:
            if rec.role in ROW_BEARING_ROLES:
                rows.append(replace(rec, title="", value=""))
            elif rec.depth <= top or top < 0:
                top = rec.depth if rec.role == "AXRow" and "selected" in rec.traits else -1
            if top >= 0:
                rows.append(rec)
        said = dict(zip(("selected_text", "caret"), self.marked))
        return Snapshot(app=app, elements=tuple(rows), **said) if self.tells else None

    def sends(self, *args: Any, **kwargs: Any) -> DriverResult:
        """As a driver does it: with a last look at whether the call may still act."""
        from kiro_crew.computer_use import served_call

        self.before()  # as the driver finds the control
        try:
            served_call.check()
            self.meanwhile()  # as the driver takes its own last look at the screen
            served_call.check_over()
        except ComputerUseError as exc:
            return DriverResult(ok=False, text=str(exc))
        return self._send(*args, **kwargs)

    def scrolls(self) -> None:
        self._does(CG_EVENT_SCROLL_WHEEL)

    def types(self) -> None:
        self._does(CG_EVENT_KEY_DOWN)

    def clicks(self, *, panel: bool = False) -> None:
        self._does(CG_EVENT_LEFT_MOUSE_DOWN, CG_EVENT_LEFT_MOUSE_UP)
        if panel:
            self.held.note_panel_input()

    def visits(self) -> None:
        """They come to the app, which is behind, click in it, and go back to their own."""
        self.front = True
        self.clicks()
        self.front = False
        self.clicks()

    def _does(self, *kinds: int) -> None:
        self.held._wait(2.0)  # the last thing they did is over
        for kind in kinds:
            self.idle.by_type[kind] = 0.0
            if kind in self.made:
                self.made[kind] += 1


@pytest.fixture(name="person")
def person_fixture(fake, held, idle: Idle, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> Person:
    for name in ("snapshot", "click"):
        monkeypatch.setattr(fake, name, getattr(fake, name))  # put back afterwards
    return Person(fake, held, idle, clock)


def _read_and_run(held: Hold) -> None:
    _get_state(DESK)
    held.start_run(DESK)
