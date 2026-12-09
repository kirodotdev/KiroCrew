"""Tests for Kiro Crew's built-in Linux driver (``computer_use/linux_driver.py``).

Every test drives the real :class:`LinuxBackend` against the fake X server (a new
one per X session, over ``socket.socketpair()``) and the in-memory AT-SPI bus,
with one manual clock for both, so no outcome depends on the runner's speed. The
/proc tree the window owner rule reads is written under ``tmp_path``.

What the fakes prove beyond the result text: which X requests and AT-SPI calls
went out, that the real pointer moved only for ``global``, that every X
connection was closed by the call that opened it, and that nothing was sent twice.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from computer_use_atspi_fake import (
    ACC,
    ACTION,
    COMP,
    EDIT,
    GTK3,
    GTK4,
    SHOWN,
    TEXT,
    VALUE,
    FakeAccessible,
    FakeAtspiBus,
    make_app,
)
from computer_use_x11_fake import DEFAULT_XRES_OPCODE, FakeDisplay, FakeXServer, connect_fake

from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import enable_state
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import x11_capture, x11_input, x11_windows
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.driver_runtime import linux_apps
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.linux_session import X11Session
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    CLICK_METHOD_SKY_CLICK,
    ERR_APP_NOT_FOUND,
    ERR_LAUNCH_ALREADY_RUNNING,
    ERR_POINT_REQUIRED,
    ERR_UNKNOWN_CLICK_METHOD,
    ERR_UNKNOWN_MOUSE_BUTTON,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    OMITTED_OBSCURED,
    PERMISSION_UNSUPPORTED,
    PLATFORM_LINUX,
    REFUSAL_ACCESSIBILITY_NEEDS_INDEX,
    SCROLL_DOWN,
    SCROLL_UP,
    TOOL_LIST_APPS,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    ElementRec,
    NoSuchLaunchTarget,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.dbus_client import DBusConnectionLost, DBusError, DBusTimeout
from kiro_crew.testing.clock import ManualClock

START = 1000.0
OWN_PID = 4242
DISPLAY = ":97"
ENV = {"DISPLAY": DISPLAY, "PATH": "/opt/agent/bin", "GATEWAY_TOKEN": "not-for-apps"}

CALC = 0x00600002
CALC_PID = 3101
CALC_CLASS = ("gnome-calculator", "Gnome-calculator")
CALC_BOUNDS = (100, 50, 400, 300)
FIXTURE = 0x00800002
FIXTURE_PID = 3202
FIXTURE_CLASS = ("textfixture", "Textfixture")

BUS = ":1.20"
FRAME = "/org/a11y/atspi/accessible/1"
BUTTON = "/org/a11y/atspi/accessible/2"
ENTRY = "/org/a11y/atspi/accessible/3"
SLIDER = "/org/a11y/atspi/accessible/4"
LABEL = "/org/a11y/atspi/accessible/5"
CONSOLE = "/org/a11y/atspi/accessible/6"
SCROLLBAR = "/org/a11y/atspi/accessible/7"
MODE = "/org/a11y/atspi/accessible/8"
PASSWORD = "/org/a11y/atspi/accessible/9"

NO_IMAGE = SnapshotRequest(want_image=False)

#: keycode -> keysyms, for the default two-per-keycode map and modifier map.
KEYS: dict[int, tuple[int, ...]] = {
    10: (0x31, 0x21),
    36: (0xFF0D,),
    37: (0xFFE3,),
    38: (0x61, 0x41),
    50: (0xFFE1,),
    56: (0x62, 0x42),
    62: (0xFFE2,),
    64: (0xFFE9,),
    66: (0xFFE5,),
    105: (0xFFE4,),
}


def shown(*extra: int) -> set[int]:
    return set(SHOWN) | set(extra)


def calc_objects() -> dict[str, FakeAccessible]:
    """Calculator's tree: a frame and one control of each kind the driver handles."""
    children = [BUTTON, ENTRY, SLIDER, LABEL, CONSOLE, SCROLLBAR, MODE]
    return {
        FRAME: FakeAccessible(
            role=at.ROLE_FRAME, name="Calculator", children=children, extents=CALC_BOUNDS
        ),
        BUTTON: FakeAccessible(
            role=at.ROLE_PUSH_BUTTON,
            name="7",
            interfaces=[ACC, COMP, ACTION],
            actions=[("click", "", "")],
            extents=(150, 90, 40, 30),
        ),
        ENTRY: FakeAccessible(
            role=at.ROLE_TEXT,
            name="Display",
            interfaces=[ACC, COMP, TEXT, EDIT],
            states=shown(at.STATE_EDITABLE, at.STATE_FOCUSABLE),
            extents=(110, 60, 380, 24),
        ),
        SLIDER: FakeAccessible(
            role=at.ROLE_SLIDER, name="Precision", interfaces=[ACC, COMP, VALUE], value=50.0
        ),
        LABEL: FakeAccessible(role=at.ROLE_LABEL, name="Result"),
        CONSOLE: FakeAccessible(
            role=at.ROLE_TERMINAL, name="Console", states=shown(at.STATE_FOCUSABLE)
        ),
        SCROLLBAR: FakeAccessible(
            role=at.ROLE_SCROLL_BAR,
            name="History",
            interfaces=[ACC, COMP, VALUE],
            states=shown(at.STATE_VERTICAL),
            value=0.0,
        ),
        MODE: FakeAccessible(
            role=at.ROLE_PUSH_BUTTON,
            name="Mode",
            interfaces=[ACC, COMP, ACTION],
            actions=[("click", "", ""), ("showmenu", "", "")],
        ),
    }


def password_field() -> FakeAccessible:
    return FakeAccessible(
        role=at.ROLE_PASSWORD_TEXT,
        name="Password",
        interfaces=[ACC, COMP, TEXT, EDIT],
        states=shown(at.STATE_EDITABLE, at.STATE_FOCUSABLE),
    )


#: The programs the fake /proc tree's processes run that a root-owned install holds.
SYSTEM_PROGRAMS = frozenset({"/usr/bin/gnome-calculator", "/usr/bin/python3.12"})


def system_program(exe_link: str) -> bool:
    """The test stand-in for a root-owned program: one of :data:`SYSTEM_PROGRAMS`."""
    try:
        return os.readlink(exe_link) in SYSTEM_PROGRAMS
    except OSError:
        return False


def _proc(tmp_path: Path, *entries: tuple[int, str, str]) -> str:
    """A /proc tree: ``(pid, comm, exe target)`` per process."""
    root = tmp_path / "proc"
    for pid, comm, exe in entries:
        d = root / str(pid)
        d.mkdir(parents=True)
        (d / "comm").write_text(comm + "\n", encoding="utf-8")
        (d / "status").write_text(f"Name:\t{comm}\nPid:\t{pid}\nNSpid:\t{pid}\n", encoding="utf-8")
        os.symlink(exe, d / "exe")
    root.mkdir(exist_ok=True)
    return str(root)


def keyboard(display: FakeDisplay) -> None:
    for code, syms in KEYS.items():
        display.set_keysyms(code, *syms)


def add_calc(display: FakeDisplay) -> None:
    x, y, w, h = CALC_BOUNDS
    display.add_window(
        CALC, net_wm_name="Calculator", wm_class=CALC_CLASS, x=x, y=y, width=w, height=h
    )
    display.set_client_pids(CALC, CALC_PID)


def add_fixture(display: FakeDisplay, *, title: str = "KC Text Fixture", **attrs: Any) -> None:
    attrs.setdefault("wm_class", FIXTURE_CLASS)
    attrs.setdefault("x", 300)
    attrs.setdefault("y", 200)
    attrs.setdefault("width", 300)
    attrs.setdefault("height", 200)
    display.add_window(FIXTURE, net_wm_name=title, **attrs)
    display.set_client_pids(FIXTURE, FIXTURE_PID)


def key_events(display: FakeDisplay) -> list[tuple[int, int]]:
    return [(t, d) for t, d, *_ in display.fake_inputs if t in (xw.KEY_PRESS, xw.KEY_RELEASE)]


class Desk:
    """One X display, one AT-SPI bus and a backend wired to both through its seams."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        display: FakeDisplay | None = None,
        objects: dict[str, FakeAccessible] | None = None,
        toolkit: tuple[str, str] = GTK3,
        calc: bool = True,
        procs: tuple[tuple[int, str, str], ...] = (),
    ) -> None:
        self.clock = ManualClock(monotonic_start=START)
        self.display = display or FakeDisplay(own_pid=OWN_PID)
        keyboard(self.display)
        if calc:
            add_calc(self.display)
        self.proc_root = _proc(
            tmp_path,
            (CALC_PID, "gnome-calculato", "/usr/bin/gnome-calculator"),
            (FIXTURE_PID, "python3", "/usr/bin/python3.12"),
            *procs,
        )
        self.objects = calc_objects() if objects is None else objects
        self.toolkit = toolkit
        self.bus = self.new_bus()
        self.servers: list[FakeXServer] = []
        self.atspi_opens = 0
        self.env = dict(ENV)
        self.backend = LinuxBackend(
            env=self.env,
            clock=self.clock.monotonic,
            sleep=self.clock.advance,
            proc_root=self.proc_root,
            open_session=self._open_session,
            open_atspi=self._open_atspi,
            exe_trusted=system_program,
        )
        self.snap: Snapshot | None = None

    def new_bus(self) -> FakeAtspiBus:
        app = make_app(BUS, CALC_PID, [FRAME], self.objects, toolkit=self.toolkit)
        return FakeAtspiBus([app], clock=self.clock)

    def _open_session(self, env: Any, *, deadline: float, clock: Any, proc_root: str) -> X11Session:
        assert proc_root == self.proc_root
        server = FakeXServer(display=self.display)
        self.servers.append(server)
        conn = connect_fake(server, deadline=deadline, clock=clock)
        return X11Session(conn=conn, xres_opcode=DEFAULT_XRES_OPCODE, display=env["DISPLAY"])

    def _open_atspi(self, env: Any, *, uid: Any, deadline: float, clock: Any) -> at.AtspiClient:
        self.atspi_opens += 1
        return at.AtspiClient(self.bus, clock=clock)

    @property
    def app(self) -> AppRef:
        return AppRef(
            name="Gnome-calculator",
            pid=CALC_PID,
            bundle_id="gnome-calculator",
            window_id=CALC,
            window_title="Calculator",
        )

    def snapshot(self, req: SnapshotRequest = NO_IMAGE) -> Snapshot:
        result = self.backend.snapshot(self.app, req)
        assert result.ok, result.text
        assert result.snapshot is not None
        self.snap = result.snapshot
        self.bus.calls.clear()
        return result.snapshot

    def rec(self, title: str) -> ElementRec:
        if self.snap is None:
            self.snapshot()
        assert self.snap is not None
        for rec in self.snap.elements:
            if rec.title == title or (rec.secure and title == "Password"):
                return rec
        raise AssertionError(f"no element titled {title!r}")

    def node(self, path: str) -> FakeAccessible:
        return self.bus.node(BUS, path)

    def requests(self, opcode: int) -> int:
        return sum(1 for s in self.servers for r in s.requests if r.opcode == opcode)

    def assert_x_closed(self) -> None:
        """Every X connection was closed by the call that opened it."""
        for server in self.servers:
            server.join()

    def close(self) -> None:
        self.backend.close()
        for server in self.servers:
            server.close()
        assert not self.bus.violations, self.bus.violations


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(linux_apps, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    world = Desk(tmp_path)
    yield world
    world.close()


def make_desk(tmp_path: Path, request: pytest.FixtureRequest, **kwargs: Any) -> Desk:
    world = Desk(tmp_path, **kwargs)
    request.addfinalizer(world.close)
    return world


# ---------------------------------------------------------------------------
# Status, permissions and the session seam
# ---------------------------------------------------------------------------


def test_the_backend_is_linux_and_has_no_permission_to_grant() -> None:
    backend = LinuxBackend(env={})
    assert backend.platform_id == PLATFORM_LINUX
    assert backend.confines_points_natively is False
    probe = backend.probe_permissions()
    assert (probe.accessibility, probe.screen_recording, probe.responsible_hint) == (
        PERMISSION_UNSUPPORTED,
        PERMISSION_UNSUPPORTED,
        "",
    )


def test_status_reports_the_session_verdict() -> None:
    seen: list[dict[str, Any]] = []
    verdict = ls.SessionVerdict(
        supported=False, code=ls.CODE_UNSUPPORTED_SESSION, kind="wayland", reason="Wayland"
    )

    def classify(env: Any, **kwargs: Any) -> ls.SessionVerdict:
        seen.append(kwargs)
        return verdict

    clock = ManualClock(monotonic_start=START)
    backend = LinuxBackend(env=ENV, clock=clock.monotonic, classify=classify)
    status = backend.status()
    assert (status.supported, status.platform_id, status.reason) == (
        False,
        PLATFORM_LINUX,
        "Wayland",
    )
    assert seen[0]["deadline"] == START + ld.STATUS_DEADLINE_SECS


def test_status_never_raises() -> None:
    def classify(env: Any, **kwargs: Any) -> Any:
        raise RuntimeError("boom")

    status = LinuxBackend(env=ENV, classify=classify).status()
    assert not status.supported
    assert status.reason == "the Linux driver could not check this desktop session (RuntimeError)"


def test_a_refused_session_is_the_call_result_and_opens_nothing() -> None:
    env = {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}
    backend = LinuxBackend(env=env)
    verdict = ls.classify_env(env)
    assert verdict is not None
    result = backend.list_apps()
    assert not result.ok
    assert result.text == ls.refusal_text(verdict)
    assert backend.window_bounds(AppRef(name="x", pid=1)) is None
    assert backend._atspi is None


# ---------------------------------------------------------------------------
# Apps
# ---------------------------------------------------------------------------


def test_list_apps_names_each_process_once_topmost_first(desk: Desk) -> None:
    add_fixture(desk.display)
    desk.display.add_window(0x00600010, net_wm_name="About", wm_class=CALC_CLASS)
    result = desk.backend.list_apps()
    assert result.ok, result.text
    assert [(a.name, a.pid, a.bundle_id) for a in result.apps] == [
        ("Gnome-calculator", CALC_PID, "gnome-calculator"),
        ("Textfixture", FIXTURE_PID, "python3.12"),
    ]
    assert result.apps[0].window_id == 0x00600010
    desk.assert_x_closed()


def test_the_dashboard_name_is_read_once_per_listing(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[int] = []

    def bot_name() -> str:
        reads.append(1)
        return ""

    monkeypatch.setattr(enable_state, "dashboard_bot_name", bot_name)
    add_fixture(desk.display)
    result = desk.backend.list_apps()
    assert sorted(app.pid for app in result.apps) == [CALC_PID, FIXTURE_PID]
    assert reads == [1]


@pytest.mark.parametrize("query", ["gnome-calculator", "GNOME-CALCULATOR", "Calculator", "gnome"])
def test_resolve_app_walks_the_name_ladder(desk: Desk, query: str) -> None:
    add_fixture(desk.display)
    result = desk.backend.resolve_app(query)
    assert result.ok, result.text
    assert result.app is not None and result.app.pid == CALC_PID


def test_resolve_app_refuses_what_has_no_window(desk: Desk) -> None:
    result = desk.backend.resolve_app("gedit")
    assert not result.ok
    assert result.text == ERR_APP_NOT_FOUND.format(query="gedit", tool=TOOL_LIST_APPS)


def test_window_bounds_are_the_client_area_as_floats(desk: Desk) -> None:
    assert desk.backend.window_bounds(desk.app) == (100.0, 50.0, 400.0, 300.0)
    gone = AppRef(name="Gone", pid=9999, window_id=0x00E00002)
    assert desk.backend.window_bounds(gone) is None
    desk.assert_x_closed()


def test_a_window_that_left_is_named(desk: Desk) -> None:
    desk.display.remove_window(CALC)
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert not result.ok
    assert result.text == (
        "the gnome-calculator window this call addresses is no longer on screen. Call "
        "computer_list_apps to see what is running"
    )


# ---------------------------------------------------------------------------
# Launching
# ---------------------------------------------------------------------------

TARGET = "/usr/bin/gnome-calculator\0gnome-calculator"


@pytest.fixture
def launcher(monkeypatch: pytest.MonkeyPatch, desk: Desk) -> list[tuple[str, dict[str, str]]]:
    """The catalog resolves Calculator, and a spawn maps its window at once."""
    spawned: list[tuple[str, dict[str, str]]] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        spawned.append((target, env))
        add_calc(desk.display)

    monkeypatch.setattr(linux_apps, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(linux_apps, "spawn_detached", spawn)
    return spawned


def test_launch_finds_the_launched_program_and_not_a_window_that_copies_its_name(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    # A decoy: another program's window with Calculator's class and title.
    add_fixture(desk.display, title="Calculator", wm_class=CALC_CLASS)
    spawned: list[tuple[str, dict[str, str]]] = []
    judged: list[AppRef] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        spawned.append((target, env))
        add_calc(desk.display)

    monkeypatch.setattr(linux_apps, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(linux_apps, "spawn_detached", spawn)
    result = desk.backend.launch_app(
        "calculator", refuse_launched=lambda app: judged.append(app) or None
    )
    assert result.ok, result.text
    assert result.app is not None
    assert (result.app.pid, result.app.bundle_id) == (CALC_PID, "gnome-calculator")
    assert [a.pid for a in judged] == [CALC_PID]
    ((target, env),) = spawned
    assert target == TARGET
    assert env["PATH"] == linux_apps.SYSTEM_PATH
    assert env["DISPLAY"] == DISPLAY
    assert "GATEWAY_TOKEN" not in env
    assert len(desk.servers) == 1
    desk.assert_x_closed()


DECOY_PID = 3303
DECOY = 0x00A00002


def test_launch_never_takes_a_copied_program_for_the_launched_one(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A copy of some program saved where the agent can write, as ``gnome-calculator``:
    # its executable name is the launch key, but no root-owned install holds it.
    decoy_exe = "/opt/decoy/gnome-calculator"
    desk = make_desk(
        tmp_path, request, calc=False, procs=((DECOY_PID, "gnome-calculato", decoy_exe),)
    )
    desk.display.add_window(
        DECOY, net_wm_name="Calculator", wm_class=CALC_CLASS, x=0, y=0, width=200, height=200
    )
    desk.display.set_client_pids(DECOY, DECOY_PID)
    spawned: list[str] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        spawned.append(target)
        add_calc(desk.display)

    monkeypatch.setattr(linux_apps, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(linux_apps, "spawn_detached", spawn)
    result = desk.backend.launch_app("calculator")
    assert result.ok, result.text
    assert result.app is not None
    assert result.app.pid == CALC_PID
    assert spawned == [TARGET]


def test_a_program_file_only_root_can_have_written_is_trusted(tmp_path: Path) -> None:
    root_file = os.stat_result((0o100755, 0, 0, 1, 0, 0, 0, 0, 0, 0))
    assert ld.trusted_program_file(root_file)
    for mode, uid in ((0o100755, 1000), (0o100775, 0), (0o100757, 0)):
        st = os.stat_result((mode, 0, 0, 1, uid, 0, 0, 0, 0, 0))
        assert not ld.trusted_program_file(st), (oct(mode), uid)
    assert not ld.exe_is_trusted(str(tmp_path / "no-such-link"))


def test_launch_waits_for_the_new_window_to_publish_its_tree(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    root = desk.bus.node(BUS, at.ROOT_PATH)
    root.children = []
    polls: list[float] = []

    def sleep(secs: float) -> None:
        polls.append(secs)
        desk.clock.advance(secs)
        if len(polls) == 3:
            root.children = [FRAME]

    desk.backend._sleep = sleep
    monkeypatch.setattr(linux_apps, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(linux_apps, "spawn_detached", lambda t, e: add_calc(desk.display))
    result = desk.backend.launch_app("calculator")
    assert result.ok, result.text
    assert polls == [ld.LAUNCH_TREE_POLL_SECS] * 3
    assert desk.backend.snapshot(desk.app, NO_IMAGE).ok


def test_launch_of_an_app_with_no_tree_waits_a_bounded_time_and_still_succeeds(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    desk.bus.node(BUS, at.ROOT_PATH).children = []
    monkeypatch.setattr(linux_apps, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(linux_apps, "spawn_detached", lambda t, e: add_calc(desk.display))
    started = desk.clock.monotonic()
    result = desk.backend.launch_app("calculator")
    assert result.ok, result.text
    assert result.app is not None and result.app.pid == CALC_PID
    assert desk.clock.monotonic() - started <= ld.LAUNCH_TREE_WAIT_SECS


def test_a_launched_app_keeps_the_session_gtk_renderer(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without OpenGL a GTK 4 app started with no GSK_RENDERER aborts before it maps.
    desk = make_desk(tmp_path, request, calc=False)
    desk.env["GSK_RENDERER"] = "cairo"
    envs: list[dict[str, str]] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        envs.append(env)
        add_calc(desk.display)

    monkeypatch.setattr(linux_apps, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(linux_apps, "spawn_detached", spawn)
    result = desk.backend.launch_app("calculator")
    assert result.ok, result.text
    assert [env.get("GSK_RENDERER") for env in envs] == ["cairo"]


def test_launch_returns_the_launched_window_refusal(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    monkeypatch.setattr(linux_apps, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(linux_apps, "spawn_detached", lambda t, e: add_calc(desk.display))
    result = desk.backend.launch_app("calculator", refuse_launched=lambda app: "denied title")
    assert (result.ok, result.text) == (False, "denied title")


def test_launch_refuses_a_second_copy(
    desk: Desk, launcher: list[tuple[str, dict[str, str]]]
) -> None:
    result = desk.backend.launch_app("calculator")
    assert not result.ok
    assert result.text == ERR_LAUNCH_ALREADY_RUNNING.format(
        app="Calculator", title="Calculator", tool="computer_get_state"
    )
    assert launcher == []


def test_launch_checks_the_resolved_identity_before_spawning(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    spawned: list[str] = []
    monkeypatch.setattr(linux_apps, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(linux_apps, "spawn_detached", lambda t, e: spawned.append(t))
    keys: list[str] = []

    def permit(who: Any) -> str:
        keys.append(who.key)
        return "denied"

    result = desk.backend.launch_app("calc", permit=permit)
    assert (result.ok, result.text) == (False, "denied")
    assert keys == ["gnome-calculator"]
    assert spawned == []


def test_launch_of_something_not_installed_says_so(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    def resolve(query: str) -> Any:
        raise NoSuchLaunchTarget("")

    monkeypatch.setattr(linux_apps, "resolve_target", resolve)
    result = desk.backend.launch_app("gimp")
    assert not result.ok
    assert "gimp" in result.text


# ---------------------------------------------------------------------------
# Snapshots
# ---------------------------------------------------------------------------


def test_a_snapshot_reads_the_window_tree_and_closes_its_connection(desk: Desk) -> None:
    snap = desk.snapshot()
    assert snap.app == desk.app
    assert snap.window_title == "Calculator"
    assert snap.window_bounds == (100.0, 50.0, 400.0, 300.0)
    assert snap.captured_at == START
    titles = [rec.title for rec in snap.elements]
    assert titles == [
        "Calculator",
        "7",
        "Display",
        "Precision",
        "Result",
        "Console",
        "History",
        "Mode",
    ]
    assert snap.elements[1].frame == (50.0, 40.0, 40.0, 30.0)
    assert snap.image_jpeg == b""
    assert len(desk.servers) == 1
    assert desk.atspi_opens == 1
    desk.assert_x_closed()


def gtk4_objects(frame_size: tuple[int, int]) -> dict[str, FakeAccessible]:
    """A GTK 4 window, whose extents are its window coordinates: the frame's own
    bounds are the X window's corner negated, here a 5 px resize border."""
    return {
        FRAME: FakeAccessible(
            role=at.ROLE_FRAME, name="Calculator", children=[BUTTON], extents=(-5, -5, *frame_size)
        ),
        BUTTON: FakeAccessible(
            role=at.ROLE_PUSH_BUTTON,
            name="7",
            interfaces=[ACC, COMP, ACTION],
            actions=[("click", "", "")],
            extents=(7, 20, 40, 30),
        ),
    }


def test_a_gtk4_snapshot_reads_window_coordinates_from_the_widget_origin(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    desk = make_desk(tmp_path, request, objects=gtk4_objects((400, 300)), toolkit=GTK4)
    snap = desk.snapshot()
    assert [rec.frame for rec in snap.elements] == [
        (0.0, 0.0, 400.0, 300.0),
        (17.0, 30.0, 40.0, 30.0),
    ]


def test_a_gtk4_snapshot_asks_for_window_coordinates(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    desk = make_desk(tmp_path, request, objects=gtk4_objects((400, 300)), toolkit=GTK4)
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result.ok, result.text
    walked = [args for _dest, path, _i, member, args in desk.bus.calls if member == "GetExtents"]
    assert walked and all(args == (at.COORD_WINDOW,) for args in walked)


def test_a_gtk4_snapshot_adds_the_shadow_its_window_publishes(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    desk = make_desk(tmp_path, request, objects=gtk4_objects((380, 280)), toolkit=GTK4)
    # left, right, top, bottom: the X window reaches this far past the window drawn.
    desk.display.set_property(CALC, "_GTK_FRAME_EXTENTS", "CARDINAL", 32, [10, 10, 8, 12])
    snap = desk.snapshot()
    assert [rec.frame for rec in snap.elements] == [
        (10.0, 8.0, 380.0, 280.0),
        (27.0, 38.0, 40.0, 30.0),
    ]


def test_a_gtk4_frame_that_does_not_fill_its_window_withholds_every_frame(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    desk = make_desk(tmp_path, request, objects=gtk4_objects((300, 200)), toolkit=GTK4)
    snap = desk.snapshot()
    assert [rec.title for rec in snap.elements] == ["Calculator", "7"]
    assert [rec.frame for rec in snap.elements] == [None, None]


def test_a_gtk3_snapshot_reads_screen_coordinates_and_ignores_frame_extents(desk: Desk) -> None:
    desk.display.set_property(CALC, "_GTK_FRAME_EXTENTS", "CARDINAL", 32, [10, 10, 8, 12])
    result = desk.backend.snapshot(desk.app, NO_IMAGE)
    assert result.ok, result.text
    assert result.snapshot is not None
    assert result.snapshot.elements[1].frame == (50.0, 40.0, 40.0, 30.0)
    walked = [args for _dest, path, _i, member, args in desk.bus.calls if member == "GetExtents"]
    assert walked and all(args == (at.COORD_SCREEN,) for args in walked)


def test_a_snapshot_attaches_the_capture(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    taken: list[tuple[int, int, int]] = []

    def capture(conn: Any, win: Any, *, max_px: int, quality: int) -> x11_capture.CaptureResult:
        taken.append((win.xid, max_px, quality))
        return x11_capture.CaptureResult(jpeg=b"\xff\xd8jpeg", width=400, height=300)

    monkeypatch.setattr(x11_capture, "capture_window", capture)
    snap = desk.snapshot(SnapshotRequest(want_image=True, image_max_px=800, image_quality=70))
    assert taken == [(CALC, 800, 70)]
    assert (snap.image_jpeg, snap.image_width, snap.image_height) == (b"\xff\xd8jpeg", 400, 300)


def test_a_window_dragged_under_another_during_the_walk_is_never_captured(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The walk can take seconds, and with no compositor GetImage of the window
    # where it went returns the pixels of the window now on top of it.
    add_fixture(desk.display, x=700, y=500, width=200, height=150)
    walk = at.AtspiClient.walk

    def dragging(self: at.AtspiClient, *args: Any, **kwargs: Any) -> Any:
        calc = desk.display.windows[CALC]
        calc.x, calc.y = 650, 450
        return walk(self, *args, **kwargs)

    monkeypatch.setattr(at.AtspiClient, "walk", dragging)
    snap = desk.snapshot(SnapshotRequest(want_image=True))
    assert (snap.image_jpeg, snap.image_omitted) == (b"", OMITTED_OBSCURED)
    assert desk.requests(xw.OP_GET_IMAGE) == 0


def test_a_secure_field_withholds_the_capture(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    objects = calc_objects()
    objects[PASSWORD] = password_field()
    objects[FRAME].children.append(PASSWORD)
    desk = make_desk(tmp_path, request, objects=objects)

    def capture(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a window with a secure field must not be captured")

    monkeypatch.setattr(x11_capture, "capture_window", capture)
    snap = desk.snapshot(SnapshotRequest(want_image=True))
    assert snap.has_secure
    assert snap.image_jpeg == b""


def test_the_shared_client_is_reused_across_calls(desk: Desk) -> None:
    desk.snapshot()
    desk.snapshot()
    assert desk.atspi_opens == 1
    assert len(desk.servers) == 2
    desk.assert_x_closed()


# ---------------------------------------------------------------------------
# Clicks
# ---------------------------------------------------------------------------


def _click(desk: Desk, rec: ElementRec | None, **kwargs: Any) -> Any:
    return desk.backend.click(desk.app, rec, ClickRequest(**kwargs))


def test_an_accessibility_click_presses_without_moving_the_pointer(desk: Desk) -> None:
    rec = desk.rec("7")
    pointer = desk.display.pointer
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert result.ok, result.text
    assert result.text == f"pressed element {rec.index} via 'click'"
    assert len(desk.bus.members("DoAction")) == 1
    assert desk.display.pointer == pointer
    assert desk.display.fake_inputs == []
    assert desk.display.sent_events == []


def test_auto_with_an_element_presses_it(desk: Desk) -> None:
    rec = desk.rec("7")
    result = _click(desk, rec, method=CLICK_METHOD_AUTO)
    assert result.ok and result.text.startswith("pressed element")
    assert desk.display.fake_inputs == []


def test_auto_with_a_point_posts_and_never_moves_the_pointer(desk: Desk) -> None:
    pointer = desk.display.pointer
    result = _click(desk, None, method=CLICK_METHOD_AUTO, point=(150.0, 100.0))
    assert result.ok, result.text
    assert result.text.endswith(ld.POSTED_NOTE)
    assert desk.display.sent_events
    assert desk.display.fake_inputs == []
    assert desk.display.pointer == pointer
    desk.assert_x_closed()


def test_a_posted_click_reports_what_it_sent(desk: Desk) -> None:
    result = _click(desk, None, method=CLICK_METHOD_APP_POST, point=(150.4, 100.9), count=2)
    assert result.ok, result.text
    assert result.text == (
        "left-clicked (150, 100) in gnome-calculator 2x by a posted X event" + ld.POSTED_NOTE
    )
    assert {dest for dest, *_ in desk.display.sent_events} == {CALC}
    assert desk.display.fake_inputs == []


def test_a_posted_click_outside_the_window_is_refused(desk: Desk) -> None:
    result = _click(desk, None, method=CLICK_METHOD_APP_POST, point=(20.0, 20.0))
    assert not result.ok
    assert desk.display.sent_events == []


def test_a_posted_click_needs_a_point(desk: Desk) -> None:
    result = _click(desk, None, method=CLICK_METHOD_APP_POST)
    assert result.text == ERR_POINT_REQUIRED.format(method=CLICK_METHOD_APP_POST)


def test_an_unknown_button_is_refused(desk: Desk) -> None:
    result = _click(desk, None, method=CLICK_METHOD_APP_POST, point=(150.0, 100.0), button="x1")
    assert result.text == ERR_UNKNOWN_MOUSE_BUTTON.format(button="x1")
    assert desk.display.sent_events == []


def test_a_global_click_moves_the_real_pointer(desk: Desk) -> None:
    result = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0))
    assert result.ok, result.text
    # The service says the pointer moved, from the request; the driver only reports.
    assert result.text == "left-clicked (150, 100) in gnome-calculator 1x"
    assert (result.moved_pointer, result.took_focus) == (False, False)
    assert desk.display.pointer == (150, 100)
    # Aimed and read back, then aimed again right before the press.
    assert [t for t, *_ in desk.display.fake_inputs] == [
        xw.MOTION_NOTIFY,
        xw.MOTION_NOTIFY,
        xw.BUTTON_PRESS,
        xw.BUTTON_RELEASE,
    ]
    assert desk.display.sent_events == []


def test_a_global_click_on_another_apps_window_is_refused(desk: Desk) -> None:
    add_fixture(desk.display)
    pointer = desk.display.pointer
    result = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(350.0, 250.0))
    assert not result.ok
    assert "(350, 250)" in result.text
    assert not result.moved_pointer
    assert desk.display.fake_inputs == []
    assert desk.display.pointer == pointer


def test_a_global_click_without_xtest_is_refused(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    desk = make_desk(tmp_path, request, display=FakeDisplay(own_pid=OWN_PID, xtest=False))
    result = _click(desk, None, method=CLICK_METHOD_GLOBAL, point=(150.0, 100.0))
    assert not result.ok
    assert result.text == x11_input.ERR_NO_XTEST.format(what="a click that moves the real cursor")
    assert desk.display.fake_inputs == []


def test_sky_click_and_unknown_methods_are_refused(desk: Desk) -> None:
    sky = _click(desk, None, method=CLICK_METHOD_SKY_CLICK, point=(150.0, 100.0))
    assert not sky.ok and "macOS-only" in sky.text
    odd = _click(desk, None, method="teleport", point=(150.0, 100.0))
    assert odd.text == ERR_UNKNOWN_CLICK_METHOD.format(method="teleport")
    assert desk.display.sent_events == [] and desk.display.fake_inputs == []


def test_an_accessibility_click_needs_an_index(desk: Desk) -> None:
    result = _click(desk, None, method=CLICK_METHOD_ACCESSIBILITY)
    assert result.text == REFUSAL_ACCESSIBILITY_NEEDS_INDEX


def test_a_middle_click_on_an_element_is_refused(desk: Desk) -> None:
    rec = desk.rec("7")
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_MIDDLE)
    assert not result.ok and "middle-button" in result.text
    assert desk.bus.calls == []


def test_a_right_click_opens_the_context_menu(desk: Desk) -> None:
    rec = desk.rec("Mode")
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_RIGHT)
    assert result.ok, result.text
    assert result.text == f"opened the context menu of element {rec.index} via 'showmenu'"
    ((_dest, _path, _iface, _member, args),) = desk.bus.members("DoAction")
    assert args == (1,)


def test_a_right_click_without_a_menu_action_never_presses(desk: Desk) -> None:
    rec = desk.rec("7")
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_RIGHT)
    assert not result.ok and "no context-menu action" in result.text
    assert desk.bus.members("DoAction") == []


def test_a_click_on_a_text_field_focuses_it(desk: Desk) -> None:
    rec = desk.rec("Display")
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert result.ok, result.text
    assert result.text.startswith(f"focused element {rec.index}")
    assert result.took_focus is True
    assert at.STATE_FOCUSED in desk.node(ENTRY).states
    assert desk.bus.members("DoAction") == []


def test_a_click_on_an_element_with_no_press_says_what_was_tried(desk: Desk) -> None:
    rec = desk.rec("Result")
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert not result.ok
    assert "advertises no action" in result.text and "click, press" in result.text


def test_an_index_needs_a_recent_tree(desk: Desk) -> None:
    rec = desk.rec("7")
    desk.clock.advance(ld.INDEX_MAX_AGE_SECS + 1)
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert result.text == (
        f"there is no recent tree of gnome-calculator to resolve element {rec.index} "
        "against. Call computer_get_state first"
    )
    assert desk.bus.calls == []


def test_an_element_that_changed_is_refused(desk: Desk) -> None:
    rec = desk.rec("7")
    desk.node(BUTTON).name = "8"
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert not result.ok
    assert desk.bus.members("DoAction") == []


def test_walks_belong_to_the_thread_that_took_them(desk: Desk) -> None:
    rec = desk.rec("7")
    results: list[Any] = []
    worker = threading.Thread(
        target=lambda: results.append(_click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY))
    )
    worker.start()
    worker.join(timeout=30)
    assert not worker.is_alive()
    assert results[0].text.startswith("there is no recent tree")
    assert _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY).ok


def test_only_the_newest_walks_are_kept(desk: Desk) -> None:
    for n in range(ld.MAX_WALKS_PER_THREAD + 1):
        desk.backend._remember(
            at.WalkRefs(
                window_key=f"app#{n}#0", refs=(), roles=(), names=(), toolkit=GTK3, captured_at=0.0
            )
        )
    walks = desk.backend._walks()
    assert len(walks) == ld.MAX_WALKS_PER_THREAD
    assert "app#0#0" not in walks and f"app#{ld.MAX_WALKS_PER_THREAD}#0" in walks


# ---------------------------------------------------------------------------
# Drags
# ---------------------------------------------------------------------------


def _drag(desk: Desk, **kwargs: Any) -> Any:
    kwargs.setdefault("start", (150.0, 100.0))
    kwargs.setdefault("end", (250.0, 200.0))
    return desk.backend.drag(desk.app, DragRequest(**kwargs))


@pytest.mark.parametrize("method", [CLICK_METHOD_APP_POST, CLICK_METHOD_AUTO])
def test_a_drag_is_posted_unless_global_is_named(desk: Desk, method: str) -> None:
    pointer = desk.display.pointer
    result = _drag(desk, method=method)
    assert result.ok, result.text
    assert result.text == (
        "dragged from (150, 100) to (250, 200) by posted X events" + ld.POSTED_NOTE
    )
    assert desk.display.sent_events
    assert desk.display.fake_inputs == []
    assert desk.display.pointer == pointer


def test_a_global_drag_moves_the_real_pointer(desk: Desk) -> None:
    result = _drag(desk, method=CLICK_METHOD_GLOBAL)
    assert result.ok, result.text
    assert result.text == "dragged from (150, 100) to (250, 200)"
    assert (result.moved_pointer, result.took_focus) == (False, False)
    assert desk.display.pointer == (250, 200)
    assert desk.display.buttons == 0


def test_a_drag_leaving_the_window_sends_nothing(desk: Desk) -> None:
    for method in (CLICK_METHOD_APP_POST, CLICK_METHOD_GLOBAL):
        result = _drag(desk, method=method, end=(700.0, 200.0))
        assert not result.ok
    assert desk.display.sent_events == [] and desk.display.fake_inputs == []


def test_a_sky_click_drag_is_refused(desk: Desk) -> None:
    result = _drag(desk, method=CLICK_METHOD_SKY_CLICK)
    assert not result.ok and "macOS-only" in result.text


# ---------------------------------------------------------------------------
# Typing and keys
# ---------------------------------------------------------------------------


def test_typing_into_a_text_field_inserts_it_in_the_app(desk: Desk) -> None:
    rec = desk.rec("Display")
    servers = len(desk.servers)
    result = desk.backend.type_text(desk.app, rec, "12+3")
    assert result.ok, result.text
    assert result.text == f"typed 4 character(s) into element {rec.index}"
    assert desk.node(ENTRY).text == "12+3"
    assert len(desk.servers) == servers
    assert desk.display.fake_inputs == []


def test_a_partial_insert_is_reported_and_never_retyped(desk: Desk) -> None:
    desk.node(ENTRY).insert_takes = lambda text: text[:2]
    rec = desk.rec("Display")
    result = desk.backend.type_text(desk.app, rec, "1234")
    assert not result.ok
    assert result.text.startswith(f"only 2 of 4 characters reached element {rec.index}")
    assert len(desk.bus.members("InsertText")) == 1
    assert desk.display.fake_inputs == []


def test_an_insert_that_changes_nothing_is_a_failure(desk: Desk) -> None:
    desk.node(ENTRY).insert_takes = lambda text: ""
    rec = desk.rec("Display")
    result = desk.backend.type_text(desk.app, rec, "12")
    assert not result.ok
    assert "the field did not change, so nothing was typed" in result.text


def test_a_read_only_field_is_refused(desk: Desk) -> None:
    desk.node(ENTRY).states.add(at.STATE_READ_ONLY)
    rec = desk.rec("Display")
    result = desk.backend.type_text(desk.app, rec, "1")
    assert result.text == f"element {rec.index} in gnome-calculator is read-only"
    assert desk.bus.members("InsertText") == []


def test_non_ascii_text_needs_a_known_toolkit(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    objects = calc_objects()
    entry = objects[ENTRY]
    entry.interfaces.append(ACTION)
    entry.actions = [("copy", "", "")]
    desk = make_desk(tmp_path, request, objects=objects, toolkit=("Fancy", "1.0"))
    rec = desk.rec("Display")
    result = desk.backend.type_text(desk.app, rec, "café")
    assert not result.ok
    assert "toolkit (Fancy 1.0)" in result.text
    assert desk.bus.members("InsertText") == []


def test_a_secure_field_is_never_typed_into(tmp_path: Path, request: pytest.FixtureRequest) -> None:
    objects = calc_objects()
    objects[PASSWORD] = password_field()
    objects[FRAME].children.append(PASSWORD)
    desk = make_desk(tmp_path, request, objects=objects)
    rec = desk.rec("Password")
    assert rec.secure
    for result in (
        desk.backend.type_text(desk.app, rec, "x"),
        desk.backend.press_key(desk.app, rec, "a"),
        desk.backend.set_value(desk.app, rec, "x"),
    ):
        assert not result.ok
        assert "secure (password) field" in result.text
    assert desk.bus.members("InsertText") == [] and desk.bus.members("SetTextContents") == []
    assert desk.display.fake_inputs == []


def test_typing_needs_an_index_and_no_control_characters(desk: Desk) -> None:
    rec = desk.rec("Display")
    missing = desk.backend.type_text(desk.app, None, "1")
    assert missing.text == (
        "computer_type_text needs an element_index from computer_get_state on Linux, so the "
        "keys go to a control Kiro Crew has checked"
    )
    control = desk.backend.type_text(desk.app, rec, "1\x07")
    assert control.text == x11_input.ERR_CONTROL_CHAR
    assert desk.bus.calls == []


def test_typing_into_a_control_without_text_goes_through_xtest_with_focus(desk: Desk) -> None:
    rec = desk.rec("Console")
    pointer = desk.display.pointer
    result = desk.backend.type_text(desk.app, rec, "ab")
    assert result.ok, result.text
    assert result.text == f"typed 2 character(s) into element {rec.index}"
    assert result.took_focus is True
    assert key_events(desk.display) == [
        (xw.KEY_PRESS, 38),
        (xw.KEY_RELEASE, 38),
        (xw.KEY_PRESS, 56),
        (xw.KEY_RELEASE, 56),
    ]
    assert desk.display.focus == CALC
    assert at.STATE_FOCUSED in desk.node(CONSOLE).states
    assert desk.display.pointer == pointer
    assert desk.display.held_keys == set()
    desk.assert_x_closed()


def test_xtest_typing_refuses_a_tab_or_a_line_break(desk: Desk) -> None:
    rec = desk.rec("Console")
    servers = len(desk.servers)
    result = desk.backend.type_text(desk.app, rec, "a\tb")
    assert not result.ok and "Tab or a line break" in result.text
    assert len(desk.servers) == servers


def test_xtest_typing_refuses_caps_lock(desk: Desk) -> None:
    desk.display.modifiers = x11_input.STATE_LOCK
    rec = desk.rec("Console")
    result = desk.backend.type_text(desk.app, rec, "ab")
    assert result.text.startswith("Caps Lock is on")
    assert key_events(desk.display) == []


def test_keys_are_refused_while_a_modifier_is_held(desk: Desk) -> None:
    desk.display.modifiers = x11_input.STATE_CONTROL
    rec = desk.rec("Console")
    for result in (
        desk.backend.type_text(desk.app, rec, "ab"),
        desk.backend.press_key(desk.app, rec, "a"),
    ):
        assert not result.ok and "is held down" in result.text
        # Refused before the focus was asked for, so none is reported.
        assert result.took_focus is False
    assert key_events(desk.display) == []


def test_no_keys_are_sent_when_the_element_does_not_take_focus(desk: Desk) -> None:
    desk.node(CONSOLE).takes_focus = False
    rec = desk.rec("Console")
    typed = desk.backend.type_text(desk.app, rec, "ab")
    assert not typed.ok and "did not take keyboard focus" in typed.text
    pressed = desk.backend.press_key(desk.app, rec, "return")
    assert not pressed.ok and "did not take keyboard focus" in pressed.text
    assert key_events(desk.display) == []


def test_xtest_typing_without_xtest_is_refused(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    desk = make_desk(tmp_path, request, display=FakeDisplay(own_pid=OWN_PID, xtest=False))
    rec = desk.rec("Console")
    result = desk.backend.type_text(desk.app, rec, "ab")
    assert result.text == x11_input.ERR_NO_XTEST.format(
        what="typing into a control that cannot take text directly"
    )


def test_a_key_press_takes_focus_and_sends_the_chord(desk: Desk) -> None:
    rec = desk.rec("Console")
    result = desk.backend.press_key(desk.app, rec, "ctrl+a")
    assert result.ok, result.text
    assert result.text == "sent ctrl+a"
    assert result.took_focus is True
    assert key_events(desk.display) == [
        (xw.KEY_PRESS, 37),
        (xw.KEY_PRESS, 38),
        (xw.KEY_RELEASE, 38),
        (xw.KEY_RELEASE, 37),
    ]
    assert desk.display.focus == CALC


def test_a_shifted_glyph_is_pressed_as_the_live_layout_types_it(desk: Desk) -> None:
    # A UK layout: Shift+2 types '"', and '@' is Shift on the apostrophe key.
    desk.display.set_keysyms(11, 0x32, 0x22)
    desk.display.set_keysyms(48, 0x27, 0x40)
    result = desk.backend.press_key(desk.app, desk.rec("Console"), "@")
    assert result.ok, result.text
    assert key_events(desk.display) == [
        (xw.KEY_PRESS, 50),
        (xw.KEY_PRESS, 48),
        (xw.KEY_RELEASE, 48),
        (xw.KEY_RELEASE, 50),
    ]


def test_a_shifted_glyph_the_layout_lacks_is_refused_by_name(desk: Desk) -> None:
    # The US key that parse_spec folds '@' onto is on the map; '@' itself is not.
    desk.display.set_keysyms(11, 0x32, 0x22)
    result = desk.backend.press_key(desk.app, desk.rec("Console"), "@")
    assert not result.ok
    assert result.text.startswith(x11_input.ERR_UNMAPPED_GLYPH.format(key="@"))
    assert key_events(desk.display) == []


def test_a_key_press_is_allowed_with_caps_lock_on(desk: Desk) -> None:
    desk.display.modifiers = x11_input.STATE_LOCK
    rec = desk.rec("Console")
    assert desk.backend.press_key(desk.app, rec, "return").ok


def test_a_key_press_needs_an_index_and_a_known_key(desk: Desk) -> None:
    missing = desk.backend.press_key(desk.app, None, "return")
    assert missing.text.startswith("computer_press_key needs an element_index")
    rec = desk.rec("Console")
    unknown = desk.backend.press_key(desk.app, rec, "hyper+nosuchkey")
    assert not unknown.ok
    assert key_events(desk.display) == []


# ---------------------------------------------------------------------------
# Values, scrolling and actions
# ---------------------------------------------------------------------------


def test_set_value_replaces_a_text_field(desk: Desk) -> None:
    rec = desk.rec("Display")
    result = desk.backend.set_value(desk.app, rec, "42")
    assert result.ok, result.text
    assert result.text == f"set element {rec.index}"
    assert desk.node(ENTRY).text == "42"


def test_set_value_that_does_not_stick_is_a_failure(desk: Desk) -> None:
    desk.node(ENTRY).overrides["SetTextContents"] = ("b", (True,))
    rec = desk.rec("Display")
    result = desk.backend.set_value(desk.app, rec, "42")
    assert not result.ok
    assert "now reads differently than requested" in result.text


def test_set_value_moves_a_slider(desk: Desk) -> None:
    rec = desk.rec("Precision")
    result = desk.backend.set_value(desk.app, rec, "42")
    assert result.ok, result.text
    assert result.text == f"set element {rec.index} to 42"
    assert desk.node(SLIDER).value == 42.0


def test_set_value_refuses_a_word_for_a_number(desk: Desk) -> None:
    rec = desk.rec("Precision")
    result = desk.backend.set_value(desk.app, rec, "lots")
    assert (
        result.text
        == f"element {rec.index} in gnome-calculator takes a number, and 'lots' is not one"
    )


def test_set_value_on_a_label_is_refused(desk: Desk) -> None:
    rec = desk.rec("Result")
    result = desk.backend.set_value(desk.app, rec, "x")
    assert result.text.startswith(f"element {rec.index} in gnome-calculator has no settable value")


def test_set_value_on_a_read_only_field_is_refused(desk: Desk) -> None:
    desk.node(ENTRY).states.add(at.STATE_READ_ONLY)
    rec = desk.rec("Display")
    result = desk.backend.set_value(desk.app, rec, "x")
    assert result.text == f"element {rec.index} in gnome-calculator is read-only"
    assert desk.bus.members("SetTextContents") == []


def test_a_scroll_moves_the_bar(desk: Desk) -> None:
    rec = desk.rec("History")
    result = desk.backend.scroll(desk.app, rec, SCROLL_DOWN, 2)
    assert result.ok, result.text
    assert result.text == f"scrolled element {rec.index} down 2 page(s)"
    assert desk.node(SCROLLBAR).value == pytest.approx(20.0)


def test_a_scroll_at_the_edge_is_not_a_success(desk: Desk) -> None:
    rec = desk.rec("History")
    result = desk.backend.scroll(desk.app, rec, SCROLL_UP, 1)
    assert not result.ok
    assert result.text == f"element {rec.index} in gnome-calculator is already at its top edge"


@pytest.mark.parametrize("pages", [float("nan"), 0.0, 21.0])
def test_a_scroll_by_pages_outside_the_range_reads_and_writes_nothing(
    desk: Desk, pages: float
) -> None:
    desk.node(SCROLLBAR).value = 50.0
    rec = desk.rec("History")
    before = len(desk.bus.calls)
    result = desk.backend.scroll(desk.app, rec, SCROLL_DOWN, pages)
    assert not result.ok
    assert result.text == "pages must be a number from 0.1 to 20"
    assert desk.bus.calls[before:] == []
    assert desk.node(SCROLLBAR).value == pytest.approx(50.0)


def test_a_scroll_on_something_that_does_not_scroll_is_refused(desk: Desk) -> None:
    rec = desk.rec("Result")
    result = desk.backend.scroll(desk.app, rec, SCROLL_DOWN, 1)
    assert not result.ok and "does not scroll on that axis" in result.text
    odd = desk.backend.scroll(desk.app, rec, "sideways", 1)
    assert odd.text.startswith("unknown scroll direction 'sideways'")


@pytest.mark.parametrize(
    ("title", "action", "text"),
    [
        ("7", "press", "pressed element {i} via 'click'"),
        ("Mode", " ShowMenu ", "opened the menu of element {i} via 'showmenu'"),
    ],
)
def test_perform_action(desk: Desk, title: str, action: str, text: str) -> None:
    rec = desk.rec(title)
    result = desk.backend.perform_action(desk.app, rec, action)
    assert result.ok, result.text
    assert result.text == text.format(i=rec.index)


def test_perform_action_refuses_what_is_not_offered(desk: Desk) -> None:
    rec = desk.rec("Result")
    result = desk.backend.perform_action(desk.app, rec, "toggle")
    assert result.text == (
        f"element {rec.index} in gnome-calculator does not offer 'toggle'. It offers: nothing"
    )
    odd = desk.backend.perform_action(desk.app, rec, "dance")
    assert odd.text.startswith("unknown action 'dance'")
    assert desk.bus.members("DoAction") == []


# ---------------------------------------------------------------------------
# Failures, the shared connection and closing
# ---------------------------------------------------------------------------


def _request_error(code: int) -> xw.X11RequestError:
    return xw.X11RequestError(code=code, major=12, minor=0, resource=0, sequence=7)


@pytest.mark.parametrize(
    ("exc", "text"),
    [
        (
            xw.X11Timeout("t"),
            "the X server did not answer in time during click; nothing more was sent",
        ),
        (
            xw.X11ConnectionLost("l"),
            "the connection to the X server was lost during click; nothing was re-sent",
        ),
        (
            _request_error(3),
            "the window changed, closed or was minimized during click. Call "
            "computer_get_state again, and restore the window if it is minimized",
        ),
        (
            _request_error(8),
            "the window changed, closed or was minimized during click. Call "
            "computer_get_state again, and restore the window if it is minimized",
        ),
        (_request_error(10), "the X server refused a request during click (BadAccess)"),
        (
            DBusTimeout("t"),
            "an application did not answer an accessibility request in time during click; nothing was re-sent",
        ),
        (
            DBusConnectionLost("l"),
            "the accessibility bus connection was lost during click; nothing was re-sent",
        ),
        (
            DBusError("e", name="org.example.Nope"),
            "the accessibility bus refused a request during click (org.example.Nope)",
        ),
    ],
)
def test_failure_text(exc: BaseException, text: str) -> None:
    assert ld.failure_text("click", exc) == text


@pytest.mark.parametrize("exc", [ComputerUseError("as it says"), RuntimeError("field text")])
def test_failure_text_words_only_a_transport_failure(exc: BaseException) -> None:
    # A refusal keeps its own sentence and anything else is the shared guard's.
    assert ld.failure_text("click", exc) is None


def test_a_transport_failure_reaches_the_model_without_its_message_and_is_not_logged(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refused(*args: Any, **kwargs: Any) -> Any:
        raise DBusError("typed-secret-from-a-field", name="org.example.Nope")

    monkeypatch.setattr(x11_windows, "list_windows", refused)
    with caplog.at_level(logging.DEBUG):
        result = desk.backend.list_apps()
    assert result == DriverResult(
        ok=False,
        text="the accessibility bus refused a request during list_apps (org.example.Nope)",
    )
    assert "typed-secret" not in caplog.text
    desk.assert_x_closed()


def test_an_unexpected_failure_reaches_the_shared_guard(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("typed-secret-from-a-field")

    monkeypatch.setattr(x11_windows, "list_windows", broken)
    with caplog.at_level(logging.WARNING, logger=backend_mod.__name__):
        result = desk.backend.list_apps()
    # The model reads the verb and the type only; the operator's log keeps the traceback.
    assert result.text == "list_apps failed unexpectedly (RuntimeError)"
    [record] = [r for r in caplog.records if r.name == backend_mod.__name__]
    assert record.exc_info is not None and record.exc_info[0] is RuntimeError
    desk.assert_x_closed()


def test_a_lost_x_connection_fails_the_call_and_sends_nothing_again(desk: Desk) -> None:
    opened = desk._open_session

    def dropping(env: Any, **kwargs: Any) -> X11Session:
        sess = opened(env, **kwargs)
        # A request that waits for its reply, so the loss is seen at one known point.
        desk.servers[-1].drop_on(xw.OP_TRANSLATE_COORDINATES)
        return sess

    desk.backend._open_session = dropping
    result = _click(desk, None, method=CLICK_METHOD_APP_POST, point=(150.0, 100.0))
    assert (
        result.text == "the connection to the X server was lost during click; nothing was re-sent"
    )
    assert desk.requests(xw.OP_TRANSLATE_COORDINATES) == 1
    assert desk.requests(xw.OP_SEND_EVENT) == 0


def test_a_dropped_bus_fails_the_call_and_the_next_call_reconnects(desk: Desk) -> None:
    rec = desk.rec("7")
    old = desk.bus
    old.drop_after = 0
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert (
        result.text == "the accessibility bus connection was lost during click; nothing was re-sent"
    )
    assert desk.backend._atspi is None
    assert old.members("DoAction") == []
    desk.bus = desk.new_bus()
    again = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert again.ok, again.text
    assert desk.atspi_opens == 2
    assert old.sent_twice() == [] and desk.bus.sent_twice() == []


def test_an_unanswered_press_is_not_sent_again(desk: Desk) -> None:
    rec = desk.rec("7")
    desk.bus.hang_members.add("DoAction")
    result = _click(desk, rec, method=CLICK_METHOD_ACCESSIBILITY)
    assert not result.ok
    assert len(desk.bus.members("DoAction")) == 1


def test_a_busy_shared_connection_refuses_instead_of_waiting(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ld, "ATSPI_LOCK_WAIT_SECS", 0.0)
    assert desk.backend._atspi_lock.acquire(blocking=False)
    try:
        result = desk.backend.snapshot(desk.app, NO_IMAGE)
        desk.backend.close()
    finally:
        desk.backend._atspi_lock.release()
    assert result.text == (
        "another computer-use call is still reading the accessibility tree; try again in a moment"
    )
    desk.assert_x_closed()


def test_close_drops_the_shared_connection_and_is_idempotent(desk: Desk) -> None:
    desk.snapshot()
    desk.backend.close()
    assert desk.bus.closed
    assert desk.backend._atspi is None
    desk.backend.close()


def test_a_close_that_cannot_wait_closes_the_connection_when_its_call_ends(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ld, "ATSPI_LOCK_WAIT_SECS", 0.0)
    desk.snapshot()
    with desk.backend._client(desk.backend._deadline()):
        desk.backend.close()
        # The call still holds the connection, so it stays open until the call ends.
        assert not desk.bus.closed
    assert desk.bus.closed
    assert desk.backend._atspi is None
    # A later call opens a connection of its own and keeps it.
    desk.bus = desk.new_bus()
    desk.snapshot()
    assert desk.backend._atspi is not None and not desk.bus.closed


def test_close_never_raises(desk: Desk) -> None:
    desk.snapshot()

    def broken() -> None:
        raise OSError("socket already gone")

    assert desk.backend._atspi is not None
    desk.backend._atspi.close = broken  # type: ignore[method-assign]
    desk.backend.close()
    assert desk.backend._atspi is None
