"""Route ``wa`` of the built-in Linux driver: native Wayland windows read as AT-SPI frames.

Every test drives the real :class:`LinuxBackend` on a Wayland environment with no
``DISPLAY``, against the in-memory AT-SPI bus and one manual clock, so no outcome
depends on the runner's speed. The X session seam fails any test that reaches it:
route ``wa`` has no X server to open. The /proc tree the listing reads is written
under ``tmp_path``.
"""

from __future__ import annotations

import functools
import json
import os
import posixpath
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest
from computer_use_atspi_fake import (
    ACC,
    ACTION,
    COMP,
    EDIT,
    FAILED,
    GTK4,
    HANG,
    NAME_HAS_NO_OWNER,
    SHOWN,
    TEXT,
    VALUE,
    FakeAccessible,
    FakeApp,
    FakeAtspiBus,
    make_app,
)

from kiro_crew import platform_compat
from kiro_crew.computer_use import atspi_bus as ab
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import desktop_check, desktop_peer
from kiro_crew.computer_use import index as cu_index
from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use import linux_session, linux_wayland, policy, render
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.policy import PolicyConfig
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_AUTO,
    CLICK_METHOD_GLOBAL,
    DEFAULT_TEXT_LIMIT,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    NO_CAPTURE_ROUTE_CUT_NOTE,
    NO_CAPTURE_ROUTE_NOTE,
    OMITTED_NO_CAPTURE_ROUTE,
    SCROLL_DOWN,
    SECURE_WINDOW_NOTE,
    STATE_FILE_NAME,
    TOOL_GET_STATE,
    TOOL_LIST_APPS,
    TRUNCATED_WINDOW_NOTE,
    WINDOW_ORIGIN_NOTE,
    AppRef,
    ClickRequest,
    ComputerUseError,
    DragRequest,
    DriverResult,
    ElementRec,
    Snapshot,
    SnapshotRequest,
)
from kiro_crew.dbus_client import DBusRemoteError
from kiro_crew.dbus_wire import Variant
from kiro_crew.testing.clock import ManualClock

START = 1000.0
ENV = {"WAYLAND_DISPLAY": "wayland-0", "PATH": "/opt/agent/bin", "GATEWAY_TOKEN": "not-for-apps"}

EDITOR_BUS = ":1.30"
EDITOR_PID = 4101
EDITOR_EXE = "/usr/bin/gnome-text-editor"
BROWSER_BUS = ":1.31"
BROWSER_PID = 4202
BROWSER_EXE = "/usr/lib/firefox/firefox"
SYSTEM_PROGRAMS = frozenset({EDITOR_EXE, BROWSER_EXE})

FRAME = "/org/a11y/atspi/accessible/1"
SAVE = "/org/a11y/atspi/accessible/2"
DOC = "/org/a11y/atspi/accessible/3"
ZOOM = "/org/a11y/atspi/accessible/4"
HISTORY = "/org/a11y/atspi/accessible/5"
STATUS = "/org/a11y/atspi/accessible/6"
TAB = "/org/a11y/atspi/accessible/11"
PAGE = "/org/a11y/atspi/accessible/12"

EDITOR_TITLE = "notes.txt - Text Editor"
NO_IMAGE = SnapshotRequest(want_image=False)
WITH_IMAGE = SnapshotRequest(want_image=True)


def shown(*extra: int) -> set[int]:
    return set(SHOWN) | set(extra)


def editor_objects(origin: tuple[int, int]) -> dict[str, FakeAccessible]:
    """A text editor's frame at *origin*, and one control of each kind the verbs handle."""
    ox, oy = origin
    return {
        at.ROOT_PATH: FakeAccessible(
            role=at.ROLE_APPLICATION, name="gnome-text-editor", children=[FRAME]
        ),
        FRAME: FakeAccessible(
            role=at.ROLE_FRAME,
            name=EDITOR_TITLE,
            states=shown(at.STATE_ACTIVE),
            children=[SAVE, DOC, ZOOM, HISTORY, STATUS],
            extents=(ox, oy, 640, 480),
        ),
        SAVE: FakeAccessible(
            role=at.ROLE_PUSH_BUTTON,
            name="Save",
            interfaces=[ACC, COMP, ACTION],
            actions=[("click", "", "")],
            extents=(ox + 20, oy + 10, 60, 24),
        ),
        DOC: FakeAccessible(
            role=at.ROLE_TEXT,
            name="Document",
            interfaces=[ACC, COMP, TEXT, EDIT],
            states=shown(at.STATE_EDITABLE, at.STATE_FOCUSABLE),
            extents=(ox + 20, oy + 50, 600, 400),
        ),
        ZOOM: FakeAccessible(
            role=at.ROLE_SLIDER,
            name="Zoom",
            interfaces=[ACC, COMP, VALUE],
            value=50.0,
            extents=(ox + 100, oy + 10, 120, 24),
        ),
        HISTORY: FakeAccessible(
            role=at.ROLE_SCROLL_BAR,
            name="History",
            interfaces=[ACC, COMP, VALUE],
            states=shown(at.STATE_VERTICAL),
            value=0.0,
            extents=(ox + 624, oy + 50, 16, 400),
        ),
        STATUS: FakeAccessible(
            role=at.ROLE_LABEL, name="Ready", extents=(ox + 20, oy + 456, 80, 20)
        ),
    }


def browser_app(*frames: tuple[str, str, set[int]]) -> FakeApp:
    """A browser whose root lists ``(path, title, states)`` frames, in order."""
    objects = {
        path: FakeAccessible(
            role=at.ROLE_FRAME, name=title, states=states, extents=(0, 0, 800, 600)
        )
        for path, title, states in frames
    }
    objects[at.ROOT_PATH] = FakeAccessible(
        role=at.ROLE_APPLICATION, name="Firefox", children=[path for path, _t, _s in frames]
    )
    return FakeApp(bus=BROWSER_BUS, pid=BROWSER_PID, objects=objects)


def _proc(tmp_path: Path) -> str:
    root = tmp_path / "proc"
    for pid, exe in ((EDITOR_PID, EDITOR_EXE), (BROWSER_PID, BROWSER_EXE)):
        d = root / str(pid)
        d.mkdir(parents=True)
        os.symlink(exe, d / "exe")
    return str(root)


def _system_program(exe_link: str) -> bool:
    try:
        return os.readlink(exe_link) in SYSTEM_PROGRAMS
    except OSError:
        return False


class Wayland:
    """A Wayland session with no X server, one AT-SPI bus, and a backend wired to it.

    With *env* None the backend reads ``os.environ``, as a gateway started as a service
    does, so the session is the one ``x11_discovery`` finds.
    """

    def __init__(
        self,
        tmp_path: Path,
        *,
        origin: tuple[int, int] = (0, 0),
        first: tuple[FakeApp, ...] = (),
        extra: tuple[FakeApp, ...] = (),
        open_atspi: Callable[..., Any] | None = None,
        env: Mapping[str, str] | None = ENV,
    ) -> None:
        self.clock = ManualClock(monotonic_start=START)
        self.proc_root = _proc(tmp_path)
        self.objects = editor_objects(origin)
        editor = make_app(EDITOR_BUS, EDITOR_PID, [FRAME], self.objects)
        self.bus = FakeAtspiBus([*first, editor, *extra], clock=self.clock)
        self.x_opens: list[str] = []
        self.backend = LinuxBackend(
            env=None if env is None else dict(env),
            clock=self.clock.monotonic,
            sleep=self.clock.advance,
            proc_root=self.proc_root,
            open_session=self._open_session,
            open_atspi=open_atspi or self._open_atspi,
            exe_trusted=_system_program,
        )
        self.snap: Snapshot | None = None

    def _open_session(self, *args: Any, **kwargs: Any) -> Any:
        self.x_opens.append("x11")
        raise AssertionError("route wa opened an X session")

    def _open_atspi(
        self, env: Any, *, uid: Any, deadline: float, clock: Any, proc_root: str, x_conn: Any
    ) -> at.AtspiClient:
        assert proc_root == self.proc_root
        assert x_conn is None, "route wa has no X server whose root window could name the bus"
        return at.AtspiClient(self.bus, clock=clock)

    def apps(self) -> tuple[AppRef, ...]:
        result = self.backend.list_apps()
        assert result.ok, result.text
        return result.apps

    def app(self, pid: int = EDITOR_PID) -> AppRef:
        (found,) = [app for app in self.apps() if app.pid == pid]
        return found

    def snapshot(self, req: SnapshotRequest = NO_IMAGE) -> Snapshot:
        result = self.backend.snapshot(self.app(), req)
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
            if rec.title == title:
                return rec
        raise AssertionError(f"no element titled {title!r}")

    def node(self, path: str) -> FakeAccessible:
        return self.bus.node(EDITOR_BUS, path)

    def close(self) -> None:
        self.backend.close()
        assert self.x_opens == [], "route wa reached the X server"
        assert not self.bus.violations, self.bus.violations


@pytest.fixture
def wl(tmp_path: Path) -> Any:
    world = Wayland(tmp_path)
    yield world
    world.close()


def make_wl(tmp_path: Path, request: pytest.FixtureRequest, **kwargs: Any) -> Wayland:
    world = Wayland(tmp_path, **kwargs)
    request.addfinalizer(world.close)
    return world


# ---------------------------------------------------------------------------
# Listing: a window is a frame
# ---------------------------------------------------------------------------


def test_a_frame_is_listed_by_its_name_with_an_issued_id_and_never_a_path(wl: Wayland) -> None:
    (app,) = wl.apps()
    assert (app.name, app.pid, app.bundle_id, app.window_title) == (
        "gnome-text-editor",
        EDITOR_PID,
        "gnome-text-editor",
        EDITOR_TITLE,
    )
    assert isinstance(app.window_id, int) and 0 < app.window_id <= linux_wayland.MAX_WINDOW_IDS
    for text in (repr(app), render.render_apps((app,))):
        assert "/org/a11y" not in text
        assert EDITOR_BUS not in text


def test_a_frame_listed_again_keeps_its_id(wl: Wayland) -> None:
    first = wl.app()
    assert wl.app().window_id == first.window_id


def test_only_showing_top_level_frames_are_windows(tmp_path: Path, request: Any) -> None:
    browser = browser_app(
        (TAB, "Mozilla Firefox", shown()),
        (PAGE, "Hidden window", set(SHOWN) - {at.STATE_SHOWING}),
    )
    browser.objects["/org/a11y/atspi/accessible/13"] = FakeAccessible(role=at.ROLE_PANEL)
    browser.objects[at.ROOT_PATH].children.append("/org/a11y/atspi/accessible/13")
    wl = make_wl(tmp_path, request, extra=(browser,))
    frames = [
        frame.app.window_title
        for frame in wl.backend._listed_frames(wl.clock.monotonic() + 30.0).windows
        if frame.app.pid == BROWSER_PID
    ]
    assert frames == ["Mozilla Firefox"]


def test_a_qt_top_level_widget_reported_as_a_filler_is_a_window(
    tmp_path: Path, request: Any
) -> None:
    # Qt reports a plain top-level QWidget, neither a main window nor a dialog, so.
    qt = FakeApp(
        bus=BROWSER_BUS,
        pid=BROWSER_PID,
        objects={
            at.ROOT_PATH: FakeAccessible(
                role=at.ROLE_APPLICATION, name="qt-fixture", children=[TAB]
            ),
            TAB: FakeAccessible(
                role=at.ROLE_FILLER,
                name="Qt Fixture",
                states=shown(),
                children=[PAGE],
                extents=(0, 0, 400, 300),
            ),
            PAGE: FakeAccessible(
                role=at.ROLE_PUSH_BUTTON,
                name="Press me",
                interfaces=[ACC, COMP, ACTION],
                actions=[("press", "", "")],
                extents=(10, 10, 80, 24),
            ),
        },
        toolkit=("Qt", "6.4.2"),
    )
    wl = make_wl(tmp_path, request, extra=(qt,))
    app = wl.app(BROWSER_PID)
    assert app.window_title == "Qt Fixture"
    result = wl.backend.snapshot(app, NO_IMAGE)
    assert result.ok and result.snapshot is not None, result.text
    assert "Press me" in [rec.title for rec in result.snapshot.elements]


def test_before_any_app_started_the_registry_the_desktop_has_no_windows(wl: Wayland) -> None:
    # The first accessible app starts the registry; until then the bus says its name
    # has no owner, which is an empty desktop and not a failed listing.
    wl.bus.registry_override = DBusRemoteError(NAME_HAS_NO_OWNER)
    assert wl.backend.list_apps() == DriverResult(ok=True, apps=())


def test_a_hung_app_is_left_out_and_the_rest_are_listed(tmp_path: Path, request: Any) -> None:
    wl = make_wl(tmp_path, request, extra=(browser_app((TAB, "Mozilla Firefox", shown())),))
    wl.bus.hang_buses.add(BROWSER_BUS)
    assert [app.pid for app in wl.apps()] == [EDITOR_PID]
    # Its windows may be open, so the listing says one app was not read.
    assert wl.backend.list_apps().text == ld._NOTE_WINDOWS_CUT.format(count=1)


LATE_BUS = ":1.32"
LATE_PID = 4303


def test_a_listing_past_its_deadline_lists_what_it_read_and_counts_the_rest(
    tmp_path: Path, request: Any
) -> None:
    # The browser hangs until the listing's deadline, and the app after it is not
    # read at all: each is counted, so neither reads as closed, and the editor read
    # before them is still listed.
    late = make_app(LATE_BUS, LATE_PID, [PAGE], {PAGE: FakeAccessible(role=at.ROLE_FRAME)})
    wl = make_wl(tmp_path, request, extra=(browser_app((TAB, "Mozilla Firefox", shown())), late))
    wl.bus.hang_buses.add(BROWSER_BUS)
    listing = wl.backend._listed_frames(wl.clock.monotonic() + 1.0)
    assert [listed.app.pid for listed in listing.windows] == [EDITOR_PID]
    assert listing.cut == 2 and listing.cut_pids == {BROWSER_PID, LATE_PID}
    assert not any(call[0] == LATE_BUS for call in wl.bus.calls)


def slow_app(hidden: int) -> FakeApp:
    """:func:`crowded_browser` on a bus of its own, listed before the editor."""
    app = crowded_browser(hidden)
    return FakeApp(bus=LATE_BUS, pid=LATE_PID, objects=app.objects)


@pytest.mark.parametrize(("hidden", "secs"), [(100, 2.0), (400, 0.7)])
def test_an_app_that_answers_slowly_uses_its_own_time_and_never_the_listings(
    tmp_path: Path, request: Any, hidden: int, secs: float
) -> None:
    # Each round of calls is answered inside the per-call bound, so the app never
    # reads as hung, yet its hidden children would take the whole listing's time.
    wl = make_wl(tmp_path, request, first=(slow_app(hidden),))
    wl.bus.slow_buses[LATE_BUS] = secs
    start = wl.clock.monotonic()
    listed = wl.backend.list_apps()
    assert listed.ok, listed.text
    assert [app.pid for app in listed.apps] == [EDITOR_PID]
    assert listed.text == ld._NOTE_WINDOWS_CUT.format(count=1)
    assert wl.clock.monotonic() - start <= linux_wayland.APP_LIST_SECS + at.CALL_TIMEOUT_SECS


@pytest.mark.parametrize(
    ("frames", "title"),
    [
        (
            [(TAB, "", shown()), (PAGE, "Downloads", shown())],
            "Downloads",
        ),
        (
            [
                (TAB, "", shown()),
                (PAGE, "Downloads", shown()),
                ("/org/a11y/atspi/accessible/13", "Mozilla Firefox", shown(at.STATE_ACTIVE)),
            ],
            "Mozilla Firefox",
        ),
    ],
    ids=["titled-before-unnamed", "active-first"],
)
def test_a_process_is_shown_by_its_active_frame_then_a_titled_one(
    tmp_path: Path, request: Any, frames: list[tuple[str, str, set[int]]], title: str
) -> None:
    wl = make_wl(tmp_path, request, extra=(browser_app(*frames),))
    assert wl.app(BROWSER_PID).window_title == title


def test_a_flatpak_frame_is_named_by_its_app_id(wl: Wayland) -> None:
    info = Path(wl.proc_root) / str(EDITOR_PID) / "root" / ".flatpak-info"
    info.parent.mkdir()
    info.write_text("[Application]\nname=org.gnome.TextEditor\n", encoding="utf-8")
    assert wl.app().bundle_id == "org.gnome.TextEditor"


# ---------------------------------------------------------------------------
# Listing: an app's top-level children are read in pages
# ---------------------------------------------------------------------------

HIDDEN = frozenset(SHOWN - {at.STATE_SHOWING})
RELOAD = "/org/a11y/atspi/accessible/14"


def crowded_browser(hidden: int) -> FakeApp:
    """A browser whose root lists *hidden* hidden top-level windows before its showing one.

    A toolkit keeps a top-level accessible for each menu, tooltip and dialog an app
    made, and reports the ones not on screen as not showing.
    """
    paths = [f"/org/a11y/atspi/accessible/{1000 + n}" for n in range(hidden)]
    objects = {path: FakeAccessible(role=at.ROLE_WINDOW, states=set(HIDDEN)) for path in paths}
    objects[TAB] = FakeAccessible(
        role=at.ROLE_FRAME,
        name="Mozilla Firefox",
        states=shown(),
        children=[RELOAD],
        extents=(0, 0, 800, 600),
    )
    objects[RELOAD] = FakeAccessible(
        role=at.ROLE_PUSH_BUTTON,
        name="Reload",
        interfaces=[ACC, COMP, ACTION],
        actions=[("click", "", "")],
        extents=(10, 10, 80, 24),
    )
    objects[at.ROOT_PATH] = FakeAccessible(
        role=at.ROLE_APPLICATION, name="Firefox", children=[*paths, TAB]
    )
    return FakeApp(bus=BROWSER_BUS, pid=BROWSER_PID, objects=objects)


def only_browser(tmp_path: Path, request: Any, hidden: int) -> Wayland:
    """A desktop whose one app with a window is :func:`crowded_browser`."""
    wl = make_wl(tmp_path, request, extra=(crowded_browser(hidden),))
    wl.objects[at.ROOT_PATH].children.clear()
    return wl


def test_a_window_after_more_hidden_top_levels_than_one_page_is_listed_and_found(
    tmp_path: Path, request: Any
) -> None:
    # The showing window comes after more hidden ones than an app lists windows.
    wl = only_browser(tmp_path, request, linux_wayland.MAX_FRAMES_PER_APP + 8)
    listed = wl.backend.list_apps()
    assert [app.pid for app in listed.apps] == [BROWSER_PID]
    assert listed.text == ""
    found = wl.backend.resolve_app("Firefox")
    assert found.ok and found.app is not None and found.app.window_title == "Mozilla Firefox"
    read = wl.backend.snapshot(found.app, NO_IMAGE)
    assert read.ok and read.snapshot is not None, read.text
    assert "Reload" in [rec.title for rec in read.snapshot.elements]
    outcome = desktop_check.run(wl.backend, PolicyConfig(), capture=False)
    assert outcome.passed, outcome.detail
    assert "firefox" in outcome.detail


def test_an_app_past_the_registry_bound_is_named_as_not_read(
    tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    wl = make_wl(tmp_path, request, extra=(browser_app((TAB, "Mozilla Firefox", shown())),))
    assert len(wl.apps()) == 2
    monkeypatch.setattr(at, "MAX_APPLICATIONS", 1)
    note = ld._NOTE_WINDOWS_CUT.format(count=1)
    listed = wl.backend.list_apps()
    assert [app.pid for app in listed.apps] == [EDITOR_PID] and listed.text == note
    missing = wl.backend.resolve_app("Firefox")
    assert not missing.ok and missing.text.endswith(note)


def test_a_window_id_whose_frame_is_past_the_child_bound_says_it_was_not_read(
    tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    wl = only_browser(tmp_path, request, 8)
    found = wl.backend.resolve_app("Firefox")
    assert found.ok and found.app is not None
    monkeypatch.setattr(at, "MAX_CHILDREN_PER_NODE", 4)
    read = wl.backend.snapshot(found.app, NO_IMAGE)
    # The frame may be one of the children not read, so it is not called gone.
    assert read == DriverResult(ok=False, text=at.ERR_FRAMES_CUT.format(app=ld._label(found.app)))


@pytest.fixture
def cut_desktop(tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch) -> Wayland:
    """:func:`only_browser` with its window past every top-level child one listing reads,
    served to the tools as the shared backend."""
    wl = only_browser(tmp_path, request, at.MAX_CHILDREN_PER_NODE)
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    (tmp_path / STATE_FILE_NAME).write_text(json.dumps({"enabled": True}), encoding="utf-8")
    cu_backend.register_computer_use_backend(lambda: wl.backend)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()
    yield wl
    cu_backend.register_computer_use_backend(None)
    cu_backend.reset_shared_backend()
    cu_service.reset_shared_service()
    cu_index.reset_shared_index()


def test_a_listing_that_stops_early_says_so_wherever_the_app_is_missing(
    cut_desktop: Wayland,
) -> None:
    wl = cut_desktop
    listed = wl.backend.list_apps()
    # Dropped silently, the app would read as one that was never open.
    assert listed.ok and listed.apps == () and listed.text, listed
    note = ld._NOTE_WINDOWS_CUT.format(count=1)
    assert listed.text == note
    missing = wl.backend.resolve_app("Firefox")
    assert not missing.ok and missing.text.endswith(note), missing.text
    outcome = desktop_check.run(wl.backend, PolicyConfig(), capture=False)
    assert not outcome.passed
    assert outcome.detail == f"{desktop_check.ERR_NO_TARGET}. {note}"
    session = "dashboard:main"
    assert note in cu_tools.dispatch_tool(TOOL_LIST_APPS, {}, session_key=session)
    state = cu_tools.dispatch_tool(TOOL_GET_STATE, {"app": "Firefox"}, session_key=session)
    assert state.startswith("Error:") and note in state, state


SHELL_BUS = ":1.10"
SHELL_PID = 3001
STAGE = "/org/a11y/atspi/accessible/21"


def shell_app(name: str, role: int) -> FakeApp:
    """A desktop shell on the registry, first, with one showing, active top-level child.

    GNOME Shell's is its stage, a ``ROLE_WINDOW`` that holds the top bar and the
    overview; Mutter's title bars for X clients are GTK 4 windows, and Plasma's
    panels and desktop are Qt windows, both of which their toolkit reports as frames.
    """
    objects = {
        at.ROOT_PATH: FakeAccessible(role=at.ROLE_APPLICATION, name=name, children=[STAGE]),
        STAGE: FakeAccessible(
            role=role, name="", states=shown(at.STATE_ACTIVE), extents=(0, 0, 1280, 800)
        ),
    }
    return FakeApp(bus=SHELL_BUS, pid=SHELL_PID, objects=objects)


SHELLS = [
    ("/usr/bin/gnome-shell", at.ROLE_WINDOW),
    ("/usr/libexec/mutter-x11-frames", at.ROLE_FRAME),
    ("/usr/bin/plasmashell", at.ROLE_FRAME),
    ("/usr/bin/kwin_wayland", at.ROLE_FRAME),
]


def make_shell_wl(tmp_path: Path, request: Any, program: str, role: int) -> Wayland:
    wl = make_wl(tmp_path, request, first=(shell_app(os.path.basename(program), role),))
    entry = Path(wl.proc_root) / str(SHELL_PID)
    entry.mkdir()
    os.symlink(program, entry / "exe")
    return wl


@pytest.mark.parametrize(("program", "role"), SHELLS)
def test_the_desktop_shells_own_surfaces_are_not_windows(
    tmp_path: Path, request: Any, program: str, role: int
) -> None:
    # On X11 the shell's surfaces are override-redirect, dock or desktop windows,
    # which the X lane never lists; read off the registry they would be.
    wl = make_shell_wl(tmp_path, request, program, role)
    assert [app.pid for app in wl.apps()] == [EDITOR_PID]
    assert not [call for call in wl.bus.calls if call[0] == SHELL_BUS]


def test_a_program_named_like_a_shell_by_its_accessible_name_alone_is_listed(
    tmp_path: Path, request: Any
) -> None:
    # The program file decides, never the name an app gives itself on the bus.
    wl = make_wl(tmp_path, request, first=(shell_app("gnome-shell", at.ROLE_FRAME),))
    entry = Path(wl.proc_root) / str(SHELL_PID)
    entry.mkdir()
    os.symlink("/usr/bin/gnome-calculator", entry / "exe")
    assert [app.pid for app in wl.apps()] == [SHELL_PID, EDITOR_PID]


@pytest.mark.parametrize(("program", "role"), SHELLS)
def test_the_desktop_check_reads_an_app_and_never_the_shell(
    tmp_path: Path, request: Any, program: str, role: int
) -> None:
    wl = make_shell_wl(tmp_path, request, program, role)
    outcome = desktop_check.run(wl.backend, PolicyConfig(), capture=False)
    assert outcome.passed, outcome.detail
    assert "gnome-text-editor" in outcome.detail


# ---------------------------------------------------------------------------
# Window ids: one bounded table per backend
# ---------------------------------------------------------------------------


def _key(n: int) -> linux_wayland.FrameKey:
    return linux_wayland.FrameKey(
        pid=n, root=at.Ref(EDITOR_BUS, at.ROOT_PATH), frame=at.Ref(EDITOR_BUS, f"/f/{n}")
    )


def test_the_id_table_keeps_at_most_its_cap_and_never_issues_an_id_twice() -> None:
    ids = linux_wayland.WindowIds()
    cap = linux_wayland.MAX_WINDOW_IDS
    issued = [ids.issue(_key(n)) for n in range(cap + 1)]
    assert issued == list(range(1, cap + 2))
    # The frame listed longest ago lost its id; every later one still has its own.
    assert ids.lookup(issued[0]) is None
    assert ids.lookup(issued[1]) == _key(1)
    assert ids.lookup(issued[-1]) == _key(cap)
    # Listed again, the dropped frame gets a new id, never its old one back.
    assert ids.issue(_key(0)) == cap + 2
    assert ids.lookup(issued[0]) is None


def test_a_frame_listed_again_is_the_last_to_lose_its_id() -> None:
    ids = linux_wayland.WindowIds()
    first = ids.issue(_key(0))
    second = ids.issue(_key(1))
    assert ids.issue(_key(0)) == first
    for n in range(2, linux_wayland.MAX_WINDOW_IDS + 1):
        ids.issue(_key(n))
    assert ids.lookup(second) is None
    assert ids.lookup(first) == _key(0)


def test_one_listing_hands_out_no_more_ids_than_the_table_keeps(
    tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(linux_wayland, "MAX_WINDOW_IDS", 2)
    browser = browser_app(
        (TAB, "One", shown()),
        (PAGE, "Two", shown()),
        ("/org/a11y/atspi/accessible/13", "Three", shown()),
    )
    wl = make_wl(tmp_path, request, extra=(browser,))
    listing = wl.backend._listed_frames(wl.clock.monotonic() + 30.0)
    frames = listing.windows
    assert len(frames) == 2
    table = wl.backend._ids()
    assert all(table.lookup(frame.app.window_id) is not None for frame in frames)
    # The windows the table had no room for are counted, and the listing says so.
    assert listing.cut == 1
    listed = wl.backend.list_apps()
    assert listed.ok and listed.text == ld._NOTE_WINDOWS_CUT.format(count=1)


def test_a_frame_whose_path_is_past_the_cap_gets_no_id_and_the_rest_are_listed(
    tmp_path: Path, request: Any
) -> None:
    # The table keeps each id's paths, so its count cap bounds it only with each path bounded.
    over = "/" + "o" * at.MAX_REF_PATH_CHARS
    browser = browser_app((over, "Over the cap", shown()), (TAB, "Mozilla Firefox", shown()))
    wl = make_wl(tmp_path, request, extra=(browser,))
    titles = sorted(app.window_title for app in wl.apps())
    assert titles == sorted([EDITOR_TITLE, "Mozilla Firefox"])
    table = wl.backend._ids()
    kept = [table.lookup(window_id) for window_id in range(1, 1 + linux_wayland.MAX_WINDOW_IDS)]
    paths = [
        ref.path
        for key in kept
        if isinstance(key, linux_wayland.FrameKey)
        for ref in (key.root, key.frame)
    ]
    assert paths and max(len(path) for path in paths) <= at.MAX_REF_PATH_CHARS


def test_an_id_for_another_pid_or_a_closed_frame_is_refused(wl: Wayland) -> None:
    app = wl.app()
    gone = ld._ERR_NO_WINDOW.format(app="gnome-text-editor")
    other = AppRef(name=app.name, pid=app.pid + 1, bundle_id=app.bundle_id, window_id=app.window_id)
    assert wl.backend.snapshot(other, NO_IMAGE) == DriverResult(ok=False, text=gone)
    wl.objects[at.ROOT_PATH].children.clear()
    assert wl.backend.snapshot(app, NO_IMAGE) == DriverResult(ok=False, text=gone)


# ---------------------------------------------------------------------------
# Snapshots: window-relative frames, no pixels
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("origin", [(0, 0), (100, 50)], ids=["mutter", "offset"])
def test_element_frames_are_measured_from_the_frame(
    tmp_path: Path, request: Any, origin: tuple[int, int]
) -> None:
    wl = make_wl(tmp_path, request, origin=origin)
    snap = wl.snapshot()
    assert snap.window_title == EDITOR_TITLE
    assert wl.rec("Save").frame == (20.0, 10.0, 60.0, 24.0)
    assert wl.rec("Document").frame == (20.0, 50.0, 600.0, 400.0)
    # Nothing knows where the window is on the screen, so no origin is claimed.
    assert snap.window_bounds is None
    text = render.render_tree(snap, text_limit=DEFAULT_TEXT_LIMIT)
    assert WINDOW_ORIGIN_NOTE.split("{")[0] not in text


def test_a_frame_with_no_extents_gives_no_element_a_frame(wl: Wayland) -> None:
    wl.node(FRAME).interfaces = [ACC]
    snap = wl.snapshot()
    assert snap.elements and all(rec.frame is None for rec in snap.elements)


def after_the_walk(monkeypatch: pytest.MonkeyPatch, happens: Callable[[], None]) -> None:
    """Run *happens* once the rows of a window are read, before its name is asked again."""
    walk = at.AtspiClient.walk

    def walked(*args: Any, **kwargs: Any) -> Any:
        rows = walk(*args, **kwargs)
        happens()
        return rows

    monkeypatch.setattr(at.AtspiClient, "walk", walked)


@pytest.mark.parametrize(
    ("answer", "told"),
    [
        (("v", (Variant("s", "Family Vault"),)), "Family Vault"),
        # As the list of the apps has it, for which the target policy is asked.
        (("v", (Variant("s", "Family\ufffcVault"),)), "Family Vault"),
        (("v", (Variant("s", ""),)), EDITOR_TITLE),
        (("v", (Variant("i", 7),)), EDITOR_TITLE),
        (FAILED, EDITOR_TITLE),
        (HANG, EDITOR_TITLE),
    ],
    ids=["another", "a-sign-in-it", "none", "no-text", "error", "no-answer"],
)
def test_a_snapshot_has_the_name_that_its_frame_has_at_the_end(
    wl: Wayland, monkeypatch: pytest.MonkeyPatch, answer: Any, told: str
) -> None:
    # A page can turn while its rows are read. The target policy is asked about this title, so
    # it has to be that of what the rows show. It is asked about the one from before as well. A
    # frame that does not say it keeps the one it had.
    frame = wl.node(FRAME)
    after_the_walk(monkeypatch, lambda: frame.overrides.update({"Get:Name": answer}))
    snap = wl.snapshot()
    assert (snap.window_title, snap.walked_title) == (told, EDITOR_TITLE)


def test_a_bus_that_drops_before_the_name_is_asked_fails_the_snapshot(
    wl: Wayland, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The rows are of objects on that bus, so no number of them would lead anywhere.
    after_the_walk(monkeypatch, lambda: setattr(wl.bus, "drop_after", len(wl.bus.calls)))
    result = wl.backend.snapshot(wl.app(), NO_IMAGE)
    assert (result.ok, result.text) == (
        False,
        "the accessibility bus connection was lost during snapshot; nothing was re-sent",
    )


def test_a_requested_screenshot_says_there_is_no_capture_route(wl: Wayland) -> None:
    snap = wl.snapshot(WITH_IMAGE)
    assert (snap.image_omitted, snap.image_jpeg, snap.image_path) == (
        OMITTED_NO_CAPTURE_ROUTE,
        b"",
        "",
    )
    text = render.render_tree(snap, text_limit=DEFAULT_TEXT_LIMIT)
    assert text.endswith(f"\n\n{NO_CAPTURE_ROUTE_NOTE}")
    # The code says what the session is; with no image asked for, nothing is said.
    unasked = wl.snapshot(NO_IMAGE)
    assert unasked.image_omitted == OMITTED_NO_CAPTURE_ROUTE
    text = render.render_tree(unasked, text_limit=DEFAULT_TEXT_LIMIT)
    assert "Screenshot" not in text


@pytest.mark.parametrize("req", [WITH_IMAGE, NO_IMAGE], ids=["screenshot", "no-screenshot"])
def test_a_window_with_an_unproven_text_field_names_the_route_not_a_password(
    wl: Wayland, req: SnapshotRequest
) -> None:
    # GTK 4's password entry does not report its role, so its text view counts as one.
    wl.bus.apps[EDITOR_BUS].toolkit = GTK4
    snap = wl.snapshot(req)
    assert snap.has_secure and snap.image_omitted == OMITTED_NO_CAPTURE_ROUTE
    text = render.render_tree(snap, text_limit=DEFAULT_TEXT_LIMIT)
    assert text.endswith(f"\n\n{NO_CAPTURE_ROUTE_NOTE}")
    assert SECURE_WINDOW_NOTE not in text


def test_a_cut_walk_names_the_route_and_never_a_bigger_budget(wl: Wayland) -> None:
    snap = wl.snapshot(SnapshotRequest(want_image=True, max_nodes=2))
    assert snap.truncated and snap.image_omitted == OMITTED_NO_CAPTURE_ROUTE
    text = render.render_tree(snap, text_limit=DEFAULT_TEXT_LIMIT)
    assert text.endswith(f"\n\n{NO_CAPTURE_ROUTE_CUT_NOTE}")
    assert TRUNCATED_WINDOW_NOTE not in text


# ---------------------------------------------------------------------------
# Element actions go through accessibility
# ---------------------------------------------------------------------------


def test_the_element_verbs_act_through_accessibility(wl: Wayland) -> None:
    app = wl.app()
    pressed = wl.backend.click(app, wl.rec("Save"), ClickRequest(method=CLICK_METHOD_AUTO))
    assert pressed.ok, pressed.text
    assert [c[1] for c in wl.bus.members("DoAction")] == [SAVE]

    acted = wl.backend.perform_action(app, wl.rec("Save"), "press")
    assert acted.ok, acted.text
    assert [c[1] for c in wl.bus.members("DoAction")] == [SAVE, SAVE]

    assert wl.backend.set_value(app, wl.rec("Document"), "draft").ok
    assert wl.node(DOC).text == "draft"
    assert wl.backend.set_value(app, wl.rec("Zoom"), "75").ok
    assert wl.node(ZOOM).value == pytest.approx(75.0)

    scrolled = wl.backend.scroll(app, wl.rec("History"), SCROLL_DOWN, 1)
    assert scrolled.ok, scrolled.text
    assert wl.node(HISTORY).value > 0.0

    typed = wl.backend.type_text(app, wl.rec("Document"), " more")
    assert typed.ok, typed.text
    assert wl.node(DOC).text == "draft more"
    assert len(wl.bus.members("InsertText")) == 1


_POINT = (30.0, 20.0)
_RAW: dict[str, Callable[[Wayland], DriverResult]] = {
    "posted-click": lambda w: w.backend.click(
        w.app(), None, ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT)
    ),
    "global-click": lambda w: w.backend.click(
        w.app(), None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=_POINT)
    ),
    "auto-click-at-a-point": lambda w: w.backend.click(
        w.app(), None, ClickRequest(method=CLICK_METHOD_AUTO, point=_POINT)
    ),
    "global-click-on-an-element": lambda w: w.backend.click(
        w.app(), w.rec("Save"), ClickRequest(method=CLICK_METHOD_GLOBAL)
    ),
    "posted-drag": lambda w: w.backend.drag(
        w.app(), DragRequest(start=_POINT, end=(90.0, 40.0), method=CLICK_METHOD_APP_POST)
    ),
    "global-drag": lambda w: w.backend.drag(
        w.app(), DragRequest(start=_POINT, end=(90.0, 40.0), method=CLICK_METHOD_GLOBAL)
    ),
    "middle-click-on-an-element": lambda w: w.backend.click(
        w.app(), w.rec("Save"), ClickRequest(method=CLICK_METHOD_AUTO, button=MOUSE_BUTTON_MIDDLE)
    ),
    "right-click-with-no-menu-action": lambda w: w.backend.click(
        w.app(),
        w.rec("Save"),
        ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_RIGHT),
    ),
    "key-on-an-element": lambda w: w.backend.press_key(w.app(), w.rec("Document"), "return"),
    "key-with-no-element": lambda w: w.backend.press_key(w.app(), None, "ctrl+s"),
    "typing-with-no-element": lambda w: w.backend.type_text(w.app(), None, "hello"),
    "typing-into-a-label": lambda w: w.backend.type_text(w.app(), w.rec("Ready"), "hello"),
}


@pytest.mark.parametrize("verb", sorted(_RAW))
def test_every_raw_input_verb_gets_the_one_refusal(wl: Wayland, verb: str) -> None:
    wl.snapshot()
    result = _RAW[verb](wl)
    assert (result.ok, result.text, result.took_focus) == (False, ld._ERR_NO_RAW_INPUT, False)
    assert "element_index" in result.text
    assert "computer_get_state" not in result.text
    for member in ("DoAction", "GrabFocus", "InsertText", "SetTextContents"):
        assert wl.bus.members(member) == [], member


def test_the_service_hands_a_coordinate_gesture_the_drivers_refusal(wl: Wayland) -> None:
    # The driver refuses every point itself, so the service never asks for window
    # bounds this session cannot give, whose refusal would send the model back to
    # computer_get_state.
    assert wl.backend.confines_points_natively is True
    service = ComputerUseService(backend=wl.backend)
    app = wl.app()
    with pytest.raises(ComputerUseError) as clicked:
        service.click(
            app, None, ClickRequest(method=CLICK_METHOD_APP_POST, point=_POINT), session_key="s"
        )
    with pytest.raises(ComputerUseError) as dragged:
        service.drag(app, DragRequest(start=_POINT, end=(90.0, 40.0)), session_key="s")
    assert str(clicked.value) == str(dragged.value) == ld._ERR_NO_RAW_INPUT


@pytest.mark.parametrize(
    ("env", "native"),
    [
        (ENV, True),
        ({"XDG_SESSION_TYPE": "wayland"}, True),
        # Route wx by W: raw input is off there too.
        ({"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":97"}, True),
        ({"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":97"}, True),
        # Only the X server can show Xwayland here, so the service holds the points.
        ({"DISPLAY": ":97"}, False),
        ({}, False),
    ],
)
def test_only_a_route_the_environment_shows_has_no_raw_input_holds_points_in_the_driver(
    env: dict[str, str], native: bool
) -> None:
    assert LinuxBackend(env=env).confines_points_natively is native


def test_an_element_click_is_an_accessibility_press_on_wa(wl: Wayland) -> None:
    result = wl.backend.click(
        wl.app(), wl.rec("Save"), ClickRequest(method=CLICK_METHOD_ACCESSIBILITY)
    )
    assert result.ok, result.text
    assert result.text.startswith(f"pressed element {wl.rec('Save').index}")


# ---------------------------------------------------------------------------
# Policy: the title floors read the frame's name
# ---------------------------------------------------------------------------


def test_a_frame_titled_like_a_kiro_crew_tab_is_refused(tmp_path: Path, request: Any) -> None:
    # The active window is an ordinary page; the process also shows the dashboard,
    # and input reaches the whole process, so the process is shown by that tab.
    browser = browser_app(
        (PAGE, "Search results - Mozilla Firefox", shown(at.STATE_ACTIVE)),
        (TAB, "(3) Kiro Crew - Mozilla Firefox", shown()),
    )
    wl = make_wl(tmp_path, request, extra=(browser,))
    app = wl.app(BROWSER_PID)
    assert app.window_title == "(3) Kiro Crew - Mozilla Firefox"
    assert policy.check_app(app, PolicyConfig()) is not None
    resolved = wl.backend.resolve_app("firefox")
    assert resolved.ok and resolved.app is not None
    assert policy.check_app(resolved.app, PolicyConfig()) is not None


# ---------------------------------------------------------------------------
# Launch
# ---------------------------------------------------------------------------


def test_launch_on_wayland_finds_the_new_frame_by_its_program(
    tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    wl = make_wl(tmp_path, request)
    del wl.bus.apps[EDITOR_BUS]
    spawned: list[tuple[str, dict[str, str]]] = []
    target = f"{EDITOR_EXE}\0gnome-text-editor"

    def spawn(target: str, env: dict[str, str]) -> None:
        spawned.append((target, env))
        wl.bus.apps[EDITOR_BUS] = make_app(EDITOR_BUS, EDITOR_PID, [FRAME], wl.objects)

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (target, "Text Editor"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = wl.backend.launch_app("text editor")
    assert result.ok, result.text
    assert result.app is not None
    assert (result.app.pid, result.app.window_title) == (EDITOR_PID, EDITOR_TITLE)
    ((spawned_target, env),) = spawned
    assert spawned_target == target
    assert env["PATH"] == launch_linux.SYSTEM_PATH
    assert "GATEWAY_TOKEN" not in env
    assert wl.backend.snapshot(result.app, NO_IMAGE).ok


def _launch_on_a_cut_listing(
    wl: Wayland, monkeypatch: pytest.MonkeyPatch
) -> tuple[DriverResult, list[str]]:
    """``launch_app("text editor")`` with its window never appearing, and what it spawned."""
    spawned: list[str] = []
    monkeypatch.setattr(
        launch_linux,
        "resolve_target",
        lambda query: (f"{EDITOR_EXE}\0gnome-text-editor", "Text Editor"),
    )
    monkeypatch.setattr(launch_linux, "spawn_detached", lambda target, env: spawned.append(target))
    monkeypatch.setattr(cu_backend, "await_launched_window", lambda find, **kw: (find(), 0.0))
    return wl.backend.launch_app("text editor"), spawned


def test_launch_starts_no_second_copy_of_an_app_the_listing_could_not_read(
    tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The editor is open, but its window is past every top-level child one listing
    # reads: started again, it would be a second copy, which a launch never makes.
    wl = make_wl(tmp_path, request)
    hidden = [f"/org/a11y/atspi/accessible/{2000 + n}" for n in range(at.MAX_CHILDREN_PER_NODE)]
    for path in hidden:
        wl.objects[path] = FakeAccessible(role=at.ROLE_WINDOW, states=set(HIDDEN))
    wl.objects[at.ROOT_PATH].children[:] = [*hidden, FRAME]
    result, spawned = _launch_on_a_cut_listing(wl, monkeypatch)
    assert spawned == []
    note = ld._NOTE_WINDOWS_CUT.format(count=1)
    assert result == DriverResult(
        ok=False, text=f"{ld._ERR_LAUNCH_UNREAD.format(app='Text Editor')} {note}"
    )


def test_a_launch_beside_an_app_the_listing_could_not_read_says_so_when_no_window_shows(
    tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Another program's app was cut, so the launch goes ahead; the window it waits for
    # may be among the children not read, so the outcome says the listing was cut.
    wl = only_browser(tmp_path, request, at.MAX_CHILDREN_PER_NODE)
    del wl.bus.apps[EDITOR_BUS]
    result, spawned = _launch_on_a_cut_listing(wl, monkeypatch)
    assert spawned == [f"{EDITOR_EXE}\0gnome-text-editor"]
    assert result.ok and result.app is None
    note = ld._NOTE_WINDOWS_CUT.format(count=1)
    assert result.text.startswith("launched Text Editor, but no window appeared")
    assert result.text.endswith(f". {note}"), result.text


#: The variables a gateway started as a service lacks, ``XDG_RUNTIME_DIR`` among them.
SERVICE_UNSET = ("DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE", "XDG_RUNTIME_DIR")


@pytest.fixture
def service_gateway(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``os.environ`` as a unit started outside the desktop login leaves it, with the
    user manager naming the compositor ``wayland-0``.

    The compositor check records the socket path it was asked about and lets it
    through, so the path is the one discovery resolved the name to.
    """
    for name in SERVICE_UNSET:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        platform_compat, "_user_manager_desktop_session", lambda: {"WAYLAND_DISPLAY": "wayland-0"}
    )
    probed: list[str] = []

    def wayland_refusal(path: str, **_kw: Any) -> str:
        probed.append(path)
        return ""

    monkeypatch.setattr(desktop_peer, "wayland_display_refusal", wayland_refusal)
    return probed


def _launch_env(wl: Wayland, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The environment ``launch_app`` starts the editor with, through its real path."""
    del wl.bus.apps[EDITOR_BUS]
    spawned: list[dict[str, str]] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        spawned.append(env)
        wl.bus.apps[EDITOR_BUS] = make_app(EDITOR_BUS, EDITOR_PID, [FRAME], wl.objects)

    monkeypatch.setattr(
        launch_linux, "resolve_target", lambda query: (f"{EDITOR_EXE}\0editor", "Text Editor")
    )
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = wl.backend.launch_app("text editor")
    assert result.ok, result.text
    (env,) = spawned
    return env


def test_an_app_a_service_launches_on_a_found_compositor_gets_the_runtime_dir_it_was_found_in(
    tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch, service_gateway: list[str]
) -> None:
    # The name is relative: the app resolves it under XDG_RUNTIME_DIR, so without the
    # directory the search found it in the app finds no compositor and shows no window.
    wl = make_wl(tmp_path, request, env=None)
    env = _launch_env(wl, monkeypatch)
    (path,) = set(service_gateway)
    assert env["WAYLAND_DISPLAY"] == "wayland-0"
    assert posixpath.join(env["XDG_RUNTIME_DIR"], env["WAYLAND_DISPLAY"]) == path
    assert "XDG_RUNTIME_DIR" not in os.environ


def test_the_gateways_own_runtime_dir_is_kept_for_a_found_compositor(
    tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch, service_gateway: list[str]
) -> None:
    runtime = str(tmp_path / "runtime")
    monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
    wl = make_wl(tmp_path, request, env=None)
    env = _launch_env(wl, monkeypatch)
    assert set(service_gateway) == {posixpath.join(runtime, "wayland-0")}
    assert (env["WAYLAND_DISPLAY"], env["XDG_RUNTIME_DIR"]) == ("wayland-0", runtime)


def test_an_absolute_wayland_display_of_the_gateway_gets_nothing_added(
    tmp_path: Path, request: Any, monkeypatch: pytest.MonkeyPatch, service_gateway: list[str]
) -> None:
    # The gateway names its compositor by path, so nothing is searched for and the app
    # gets that path alone; the user manager never names a path (its values are checked).
    socket_path = str(tmp_path / "wayland-socket")
    monkeypatch.setenv("WAYLAND_DISPLAY", socket_path)
    wl = make_wl(tmp_path, request, env=None)
    env = _launch_env(wl, monkeypatch)
    assert env["WAYLAND_DISPLAY"] == socket_path
    assert "XDG_RUNTIME_DIR" not in env
    assert service_gateway == []


# ---------------------------------------------------------------------------
# Status and faults
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "supported"),
    [
        (ab.BusState(ab.BUS_REACHABLE, True, "running"), True),
        (ab.BusState(ab.BUS_NOT_RUNNING, None, "not running"), False),
    ],
)
def test_the_status_on_wayland_is_supported_once_the_bus_answers(
    state: ab.BusState, supported: bool
) -> None:
    def bus_state(env: Any, **_kwargs: Any) -> ab.BusState:
        return state

    classify = functools.partial(linux_session.classify, bus_state=bus_state)
    status = LinuxBackend(env=ENV, clock=lambda: START, classify=classify).status()
    assert (status.supported, status.reason) == (
        supported,
        "" if supported else linux_session.R_ATSPI,
    )


_FAULTED: dict[str, Callable[[LinuxBackend], DriverResult]] = {
    "list_apps": lambda b: b.list_apps(),
    "resolve_app": lambda b: b.resolve_app("gnome-text-editor"),
    "snapshot": lambda b: b.snapshot(
        AppRef(name="x", pid=EDITOR_PID, bundle_id="x", window_id=1), NO_IMAGE
    ),
}


@pytest.mark.parametrize("verb", sorted(_FAULTED))
def test_a_bus_fault_on_wa_is_a_result_and_never_reaches_x(
    tmp_path: Path, request: Any, verb: str
) -> None:
    def no_bus(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("bus-fault")

    wl = make_wl(tmp_path, request, open_atspi=no_bus)
    result = _FAULTED[verb](wl.backend)
    assert result == DriverResult(ok=False, text=f"{verb} failed unexpectedly (RuntimeError)")
