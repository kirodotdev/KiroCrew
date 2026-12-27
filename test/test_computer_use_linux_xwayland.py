"""Route ``wx`` of the built-in Linux driver: X clients on Xwayland, observed only.

Every test drives the real :class:`LinuxBackend` through the real
``linux_session.connect`` and ``classify``, against the fake X server and the
in-memory AT-SPI bus on one manual clock. The desktop holds an X client with an
AT-SPI tree (a calculator), an X client with none (``xeyes``, as Tk, Java and Wine
are) and a native Wayland window that is only an AT-SPI frame (a text editor).
Route ``wx`` is reached three ways: a Wayland variable with a local ``DISPLAY``,
the server's ``XWAYLAND`` extension, and an ``Xwayland`` process of this user in
/proc. What the fake X server was sent is read from its request log, and one
control test on plain X11 shows that log does record a click and a capture, so the
absence of either on ``wx`` is a finding and not a blind spot.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from computer_use_atspi_fake import GTK4, NAME_HAS_NO_OWNER, FakeApp, FakeAtspiBus, make_app
from computer_use_x11_fake import (
    DEFAULT_XTEST_OPCODE,
    FakeDisplay,
    FakeXServer,
    connect_fake,
)
from test_computer_use_linux_driver import (
    BUS,
    BUTTON,
    CALC,
    CALC_BOUNDS,
    CALC_PID,
    FRAME,
    OWN_PID,
    START,
    _proc,
    add_calc,
    calc_objects,
    keyboard,
)
from test_computer_use_linux_wayland import (
    EDITOR_BUS,
    EDITOR_EXE,
    EDITOR_PID,
    EDITOR_TITLE,
    SHELL_BUS,
    SHELL_PID,
    SHELLS,
    editor_objects,
    shell_app,
)

from kiro_crew.computer_use import atspi_bus as ab
from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import desktop_check, desktop_session, launch_linux
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import linux_wayland, render
from kiro_crew.computer_use import x11_wire as xw
from kiro_crew.computer_use.linux_driver import LinuxBackend
from kiro_crew.computer_use.policy import PolicyConfig
from kiro_crew.computer_use.service import ComputerUseService
from kiro_crew.computer_use.types import (
    CLICK_METHOD_ACCESSIBILITY,
    CLICK_METHOD_APP_POST,
    CLICK_METHOD_GLOBAL,
    DEFAULT_TEXT_LIMIT,
    MOUSE_BUTTON_MIDDLE,
    MOUSE_BUTTON_RIGHT,
    NO_CAPTURE_ROUTE_NOTE,
    OMITTED_NO_CAPTURE_ROUTE,
    SECURE_WINDOW_NOTE,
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
from kiro_crew.testing.clock import ManualClock

DISPLAY = ":97"
BASE_ENV = {"PATH": "/opt/agent/bin", "GATEWAY_TOKEN": "not-for-apps"}
#: Route wx by W: the environment alone proves it.
WAYLAND_ENV = {**BASE_ENV, "WAYLAND_DISPLAY": "wayland-0", "DISPLAY": DISPLAY}
#: No Wayland variable: only the X server or /proc shows Xwayland.
X_ONLY_ENV = {**BASE_ENV, "DISPLAY": DISPLAY}
REACHABLE = ab.BusState(ab.BUS_REACHABLE, True, "running")

XEYES = 0x00C00002
XEYES_PID = 3303
XEYES_EXE = "/usr/bin/xeyes"
XEYES_BOUNDS = (600, 400, 150, 100)
CALC_EXE = "/usr/bin/gnome-calculator"
CONSOLE = "/org/a11y/atspi/accessible/6"
TRUSTED = frozenset({CALC_EXE, XEYES_EXE, EDITOR_EXE})

NO_IMAGE = SnapshotRequest(want_image=False)
WITH_IMAGE = SnapshotRequest(want_image=True)
#: Inside the calculator's X window.
POINT = (150.0, 100.0)
END = (200.0, 120.0)


def _trusted(exe_link: str) -> bool:
    try:
        return os.readlink(exe_link) in TRUSTED
    except OSError:
        return False


def _add_xeyes(display: FakeDisplay) -> None:
    x, y, w, h = XEYES_BOUNDS
    display.add_window(
        XEYES, net_wm_name="xeyes", wm_class=("xeyes", "XEyes"), x=x, y=y, width=w, height=h
    )
    display.set_client_pids(XEYES, XEYES_PID)


class Observed:
    """One Xwayland desktop, one AT-SPI bus, and a backend on the real session code."""

    def __init__(
        self,
        tmp_path: Path,
        *,
        env: dict[str, str],
        xwayland_ext: bool = False,
        xwayland_proc: bool = False,
        first: tuple[FakeApp, ...] = (),
        more_procs: tuple[tuple[int, str, str], ...] = (),
    ) -> None:
        self.clock = ManualClock(monotonic_start=START)
        self.display = FakeDisplay(own_pid=OWN_PID, xwayland=xwayland_ext)
        keyboard(self.display)
        add_calc(self.display)
        _add_xeyes(self.display)
        self.proc_root = _proc(
            tmp_path,
            (CALC_PID, "gnome-calculato", CALC_EXE),
            (XEYES_PID, "xeyes", XEYES_EXE),
            (EDITOR_PID, "gnome-text-edit", EDITOR_EXE),
            *more_procs,
        )
        if xwayland_proc:
            entry = Path(self.proc_root) / "812"
            entry.mkdir()
            (entry / "cmdline").write_bytes(b"/usr/bin/Xwayland\0" + DISPLAY.encode() + b"\0")
        self.bus = FakeAtspiBus(
            [
                *first,
                make_app(BUS, CALC_PID, [FRAME], calc_objects()),
                make_app(EDITOR_BUS, EDITOR_PID, [FRAME], editor_objects((0, 0))),
            ],
            clock=self.clock,
        )
        self.servers: list[FakeXServer] = []
        self.atspi_x_conns: list[xw.X11Connection | None] = []
        session = dict(uid=None, own_pid=OWN_PID, open_display=self._open_display)
        self.backend = LinuxBackend(
            env=dict(env),
            clock=self.clock.monotonic,
            sleep=self.clock.advance,
            proc_root=self.proc_root,
            open_session=functools.partial(ls.connect, **session),
            open_atspi=self._open_atspi,
            classify=functools.partial(
                ls.classify, bus_state=lambda env, **_kw: REACHABLE, **session
            ),
            exe_trusted=_trusted,
        )
        self.snap: Snapshot | None = None

    def _open_display(self, env: Any, *, deadline: float, clock: Any) -> xw.X11Connection:
        server = FakeXServer(display=self.display)
        self.servers.append(server)
        return connect_fake(server, deadline=deadline, clock=clock)

    def _open_atspi(
        self, env: Any, *, uid: Any, deadline: float, clock: Any, proc_root: str, x_conn: Any
    ) -> at.AtspiClient:
        assert proc_root == self.proc_root
        self.atspi_x_conns.append(x_conn)
        return at.AtspiClient(self.bus, clock=clock)

    def apps(self) -> tuple[AppRef, ...]:
        result = self.backend.list_apps()
        assert result.ok, result.text
        return result.apps

    def app(self, pid: int) -> AppRef:
        (found,) = [app for app in self.apps() if app.pid == pid]
        return found

    def snapshot(self, app: AppRef, req: SnapshotRequest = NO_IMAGE) -> Snapshot:
        result = self.backend.snapshot(app, req)
        assert result.ok, result.text
        assert result.snapshot is not None
        self.snap = result.snapshot
        return result.snapshot

    def rec(self, path: str) -> ElementRec:
        assert self.snap is not None
        name = calc_objects()[path].name
        for rec in self.snap.elements:
            if rec.title == name:
                return rec
        raise AssertionError(f"no element named {name!r}")

    def requests(self, opcode: int) -> int:
        return sum(1 for s in self.servers for r in s.requests if r.opcode == opcode)

    def sent_raw_input(self) -> list[str]:
        """Every raw input or capture the X server was asked for, by kind."""
        sent = ["SendEvent"] * self.requests(xw.OP_SEND_EVENT)
        sent += ["XTest"] * self.requests(DEFAULT_XTEST_OPCODE)
        sent += ["GetImage"] * self.requests(xw.OP_GET_IMAGE)
        sent += ["sent event"] * len(self.display.sent_events)
        sent += ["fake input"] * len(self.display.fake_inputs)
        return sent

    def close(self) -> None:
        self.backend.close()
        for server in self.servers:
            server.close()
        assert not self.bus.violations, self.bus.violations


#: Each way to reach route wx: the environment, the server's extension, /proc.
ROUTES: dict[str, dict[str, Any]] = {
    "wayland-variable": dict(env=WAYLAND_ENV),
    "xwayland-extension": dict(env=X_ONLY_ENV, xwayland_ext=True),
    "xwayland-process": dict(env=X_ONLY_ENV, xwayland_proc=True),
}


@pytest.fixture(params=sorted(ROUTES))
def wx(request: pytest.FixtureRequest, tmp_path: Path) -> Any:
    world = Observed(tmp_path, **ROUTES[request.param])
    yield world
    world.close()


@pytest.fixture
def wx_env(tmp_path: Path) -> Any:
    """Route wx proven by the environment alone."""
    world = Observed(tmp_path, env=WAYLAND_ENV)
    yield world
    world.close()


# ---------------------------------------------------------------------------
# Listing: X clients and frames under the one id owner
# ---------------------------------------------------------------------------


def test_x_clients_and_frame_only_windows_are_listed_together_one_id_each(wx: Observed) -> None:
    apps = wx.apps()
    assert sorted(app.pid for app in apps) == sorted({CALC_PID, XEYES_PID, EDITOR_PID})
    # The listing opens the client with its own X connection, whose root window
    # can name the bus.
    (x_conn,) = wx.atspi_x_conns
    assert isinstance(x_conn, xw.X11Connection)
    table = wx.backend._ids()
    keys = {app.pid: table.lookup(app.window_id) for app in apps}
    # An X client is its X window, never also its own AT-SPI frame.
    assert keys[CALC_PID] == linux_wayland.XWindowKey(pid=CALC_PID, xid=CALC)
    assert keys[XEYES_PID] == linux_wayland.XWindowKey(pid=XEYES_PID, xid=XEYES)
    assert keys[EDITOR_PID] == linux_wayland.FrameKey(
        pid=EDITOR_PID, root=at.Ref(EDITOR_BUS, at.ROOT_PATH), frame=at.Ref(EDITOR_BUS, FRAME)
    )
    assert len({app.window_id for app in apps}) == 3
    # Only those three windows hold an id; listing again issues none.
    assert table.lookup(4) is None
    assert {app.window_id for app in wx.apps()} == {app.window_id for app in apps}
    assert table.lookup(4) is None
    # The model sees the table's ids, never an xid.
    assert CALC not in {app.window_id for app in apps}
    by_pid = {app.pid: app for app in apps}
    assert (by_pid[EDITOR_PID].window_title, by_pid[CALC_PID].window_title) == (
        EDITOR_TITLE,
        "Calculator",
    )
    assert wx.sent_raw_input() == []


@pytest.mark.parametrize(("program", "role"), SHELLS)
def test_the_desktop_shells_own_surfaces_are_not_windows_on_wx(
    tmp_path: Path, request: pytest.FixtureRequest, program: str, role: int
) -> None:
    # The shell owns no X client window, so its surfaces would come in as frames.
    name = os.path.basename(program)
    wx = Observed(
        tmp_path,
        env=WAYLAND_ENV,
        first=(shell_app(name, role),),
        more_procs=((SHELL_PID, name[:15], program),),
    )
    request.addfinalizer(wx.close)
    assert sorted(app.pid for app in wx.apps()) == sorted({CALC_PID, XEYES_PID, EDITOR_PID})
    assert not [call for call in wx.bus.calls if call[0] == SHELL_BUS]


def test_before_any_app_started_the_registry_the_x_clients_are_still_listed(
    wx: Observed,
) -> None:
    wx.bus.registry_override = DBusRemoteError(NAME_HAS_NO_OWNER)
    apps = wx.apps()
    assert sorted(app.pid for app in apps) == sorted({CALC_PID, XEYES_PID})
    calc = wx.app(CALC_PID)
    result = wx.backend.snapshot(calc, NO_IMAGE)
    assert result == DriverResult(
        ok=False, text=ld._ERR_NO_TREE_OBSERVED.format(app=ld._label(calc))
    )
    assert wx.sent_raw_input() == []


def test_on_route_wx_the_listing_is_refused_and_no_frame_is_read(
    wx: Observed, request: pytest.FixtureRequest
) -> None:
    """Under Xwayland, by the environment or by the server's answer, nothing tells the
    driver which frames are on the user's screen, so the listing is refused and no
    AT-SPI call is made. Where the environment shows the route, no X connection is
    opened and no X request sent either."""
    wx.bus.calls.clear()
    before = (len(wx.servers), sum(len(s.requests) for s in wx.servers))
    result = wx.backend.list_windows(AppRef(name="Gnome-calculator", pid=CALC_PID))
    assert (result.ok, result.text, result.windows) == (False, ld._ERR_LIST_WINDOWS_WAYLAND, ())
    assert wx.bus.calls == []
    assert wx.sent_raw_input() == []
    if request.node.callspec.params["wx"] == "wayland-variable":
        assert (len(wx.servers), sum(len(s.requests) for s in wx.servers)) == before


def test_an_xid_is_not_a_window_id_on_route_wx(wx: Observed) -> None:
    wx.apps()
    # The calculator named by its xid, as route x names it, names nothing here.
    by_xid = AppRef(name="Gnome-calculator", pid=CALC_PID, window_id=CALC)
    result = wx.backend.snapshot(by_xid, NO_IMAGE)
    assert result == DriverResult(ok=False, text=ld._ERR_NO_WINDOW.format(app=ld._label(by_xid)))


# ---------------------------------------------------------------------------
# Observation: a tree, or the typed no-tree reason, and never pixels
# ---------------------------------------------------------------------------


def test_an_x_clients_tree_is_read_and_no_pixels_are_captured(wx: Observed) -> None:
    snap = wx.snapshot(wx.app(CALC_PID), WITH_IMAGE)
    assert "7" in [rec.title for rec in snap.elements]
    assert (snap.image_omitted, snap.image_jpeg) == (OMITTED_NO_CAPTURE_ROUTE, b"")
    text = render.render_tree(snap, text_limit=DEFAULT_TEXT_LIMIT)
    assert text.endswith(f"\n\n{NO_CAPTURE_ROUTE_NOTE}")
    assert wx.sent_raw_input() == []


@pytest.mark.parametrize("req", [WITH_IMAGE, NO_IMAGE], ids=["screenshot", "no-screenshot"])
@pytest.mark.parametrize("pid", [CALC_PID, EDITOR_PID], ids=["x-client", "frame-only"])
def test_a_window_with_an_unproven_text_field_names_the_route_not_a_password(
    wx: Observed, pid: int, req: SnapshotRequest
) -> None:
    for app in wx.bus.apps.values():
        app.toolkit = GTK4
    snap = wx.snapshot(wx.app(pid), req)
    assert snap.has_secure and snap.image_omitted == OMITTED_NO_CAPTURE_ROUTE
    text = render.render_tree(snap, text_limit=DEFAULT_TEXT_LIMIT)
    assert text.endswith(f"\n\n{NO_CAPTURE_ROUTE_NOTE}")
    assert SECURE_WINDOW_NOTE not in text
    assert wx.sent_raw_input() == []


def test_a_frame_only_window_is_read_and_no_pixels_are_captured(wx: Observed) -> None:
    snap = wx.snapshot(wx.app(EDITOR_PID), WITH_IMAGE)
    assert snap.window_title == EDITOR_TITLE
    assert snap.image_omitted == OMITTED_NO_CAPTURE_ROUTE
    assert wx.sent_raw_input() == []


def test_an_x_client_with_no_accessibility_tree_gets_the_typed_reason(wx: Observed) -> None:
    app = wx.app(XEYES_PID)
    result = wx.backend.snapshot(app, WITH_IMAGE)
    assert result == DriverResult(
        ok=False, text=ld._ERR_NO_TREE_OBSERVED.format(app=ld._label(app))
    )
    # It names neither a coordinate click nor a capture as a way round.
    assert "coordinate" not in result.text and "screenshot" not in result.text
    assert wx.sent_raw_input() == []


def test_an_x_client_past_the_child_bound_says_its_window_was_not_read(
    wx: Observed, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = wx.app(CALC_PID)
    monkeypatch.setattr(at, "MAX_CHILDREN_PER_NODE", 0)
    result = wx.backend.snapshot(app, WITH_IMAGE)
    # Not "publishes no tree": its frame may be one of the children not read.
    assert result == DriverResult(ok=False, text=at.ERR_FRAMES_CUT.format(app=ld._label(app)))
    assert wx.sent_raw_input() == []


def test_x_windows_past_the_id_table_are_counted_as_not_read(
    wx: Observed, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(linux_wayland, "MAX_WINDOW_IDS", 1)
    listed = wx.backend.list_apps()
    # One X client fits; the other X client and the frame-only app do not.
    assert listed.ok and len(listed.apps) == 1
    assert listed.text == ld._NOTE_WINDOWS_CUT.format(count=2)


def test_a_flatpak_x_client_with_no_frame_says_the_proxy_hides_it(wx_env: Observed) -> None:
    root = Path(wx_env.proc_root) / str(CALC_PID) / "root"
    root.mkdir()
    (root / ".flatpak-info").write_text(
        "[Application]\nname=org.gnome.Calculator\n", encoding="utf-8"
    )
    # Through the proxy the bus knows no application with the window's pid.
    del wx_env.bus.apps[BUS]
    app = wx_env.app(CALC_PID)
    result = wx_env.backend.snapshot(app, NO_IMAGE)
    assert result == DriverResult(
        ok=False, text=ld._ERR_FLATPAK_OBSERVED.format(app=ld._label(app))
    )


# ---------------------------------------------------------------------------
# Input: element actions only
# ---------------------------------------------------------------------------


def test_an_element_click_on_an_x_client_is_an_accessibility_press(wx: Observed) -> None:
    app = wx.app(CALC_PID)
    wx.snapshot(app)
    rec = wx.rec(BUTTON)
    result = wx.backend.click(app, rec, ClickRequest(method=CLICK_METHOD_ACCESSIBILITY))
    assert result.ok, result.text
    assert result.text.startswith(f"pressed element {rec.index}")
    assert [c[1] for c in wx.bus.members("DoAction")] == [BUTTON]
    assert wx.sent_raw_input() == []


_RAW: dict[str, Callable[[Observed, AppRef], DriverResult]] = {
    "posted-click": lambda w, a: w.backend.click(
        a, None, ClickRequest(method=CLICK_METHOD_APP_POST, point=POINT)
    ),
    "global-click": lambda w, a: w.backend.click(
        a, None, ClickRequest(method=CLICK_METHOD_GLOBAL, point=POINT)
    ),
    "posted-drag": lambda w, a: w.backend.drag(a, DragRequest(start=POINT, end=END)),
    "global-drag": lambda w, a: w.backend.drag(
        a, DragRequest(start=POINT, end=END, method=CLICK_METHOD_GLOBAL)
    ),
    "type-outside-a-text-field": lambda w, a: w.backend.type_text(a, w.rec(CONSOLE), "ls"),
    "press-key": lambda w, a: w.backend.press_key(a, w.rec(CONSOLE), "Return"),
}
#: The verbs refused before any X connection where the environment shows the route.
_RAW_BY_ENV: dict[str, Callable[[Observed, AppRef], DriverResult]] = {
    "middle-click": lambda w, a: w.backend.click(
        a,
        w.rec(BUTTON),
        ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_MIDDLE),
    ),
    "right-click-with-no-menu": lambda w, a: w.backend.click(
        a, w.rec(BUTTON), ClickRequest(method=CLICK_METHOD_ACCESSIBILITY, button=MOUSE_BUTTON_RIGHT)
    ),
    "type-with-no-element": lambda w, a: w.backend.type_text(a, None, "ls"),
}


@pytest.mark.parametrize("verb", sorted(_RAW))
def test_every_raw_verb_is_refused_and_nothing_reaches_the_x_server(
    wx: Observed, verb: str
) -> None:
    app = wx.app(CALC_PID)
    wx.snapshot(app)
    result = _RAW[verb](wx, app)
    assert (result.ok, result.text, result.took_focus) == (False, ld._ERR_NO_RAW_INPUT, False)
    assert wx.sent_raw_input() == []
    for member in ("GrabFocus", "InsertText", "SetTextContents"):
        assert wx.bus.members(member) == [], member


@pytest.mark.parametrize("verb", sorted(_RAW_BY_ENV))
def test_a_verb_only_the_pointer_could_deliver_is_refused_on_wx(
    wx_env: Observed, verb: str
) -> None:
    app = wx_env.app(CALC_PID)
    wx_env.snapshot(app)
    result = _RAW_BY_ENV[verb](wx_env, app)
    assert (result.ok, result.text) == (False, ld._ERR_NO_RAW_INPUT)
    assert wx_env.sent_raw_input() == []


def test_the_service_hands_a_coordinate_click_the_drivers_refusal(wx_env: Observed) -> None:
    assert wx_env.backend.confines_points_natively is True
    service = ComputerUseService(backend=wx_env.backend)
    app = wx_env.app(CALC_PID)
    with pytest.raises(ComputerUseError) as clicked:
        service.click(
            app, None, ClickRequest(method=CLICK_METHOD_APP_POST, point=POINT), session_key="s"
        )
    assert str(clicked.value) == ld._ERR_NO_RAW_INPUT
    assert wx_env.sent_raw_input() == []


def test_plain_x11_still_posts_a_click_and_captures_on_the_same_desktop(tmp_path: Path) -> None:
    # The control: the request log the tests above read does record each of them.
    world = Observed(tmp_path, env=X_ONLY_ENV)
    try:
        apps = world.apps()
        assert EDITOR_PID not in {app.pid for app in apps}
        app = world.app(CALC_PID)
        assert app.window_id == CALC
        snap = world.snapshot(app, WITH_IMAGE)
        assert snap.image_omitted != OMITTED_NO_CAPTURE_ROUTE
        clicked = _RAW["posted-click"](world, app)
        assert clicked.ok, clicked.text
        assert {"GetImage", "SendEvent"} <= set(world.sent_raw_input())
    finally:
        world.close()


@pytest.mark.parametrize("req", [WITH_IMAGE, NO_IMAGE], ids=["screenshot", "no-screenshot"])
def test_plain_x11_names_the_unproven_field_since_a_capture_route_is_there(
    tmp_path: Path, req: SnapshotRequest
) -> None:
    # Route x captures, so the field is the very reason no picture comes.
    world = Observed(tmp_path, env=X_ONLY_ENV)
    try:
        for app in world.bus.apps.values():
            app.toolkit = GTK4
        snap = world.snapshot(world.app(CALC_PID), req)
        assert snap.has_secure and snap.image_omitted == ""
        text = render.render_tree(snap, text_limit=DEFAULT_TEXT_LIMIT)
        assert text.endswith(f"\n\n{SECURE_WINDOW_NOTE}")
        assert NO_CAPTURE_ROUTE_NOTE not in text
        assert "GetImage" not in world.sent_raw_input()
    finally:
        world.close()


# ---------------------------------------------------------------------------
# Launch
# ---------------------------------------------------------------------------


def test_a_launch_finds_the_new_x_client_by_its_program(
    wx_env: Observed, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Not running yet: neither its X window nor its application is there.
    wx_env.display.remove_window(CALC)
    calc = wx_env.bus.apps.pop(BUS)
    spawned: list[str] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        spawned.append(target)
        add_calc(wx_env.display)
        wx_env.bus.apps[BUS] = calc

    target = f"{CALC_EXE}\0gnome-calculator"
    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (target, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = wx_env.backend.launch_app("calculator")
    assert result.ok, result.text
    assert result.app is not None and result.app.pid == CALC_PID
    assert spawned == [target]
    assert linux_wayland.x_window_of(wx_env.backend._ids(), result.app) == CALC
    assert wx_env.backend.snapshot(result.app, NO_IMAGE).ok
    assert wx_env.sent_raw_input() == []


def test_a_launch_finds_a_new_frame_only_window_by_its_program(
    wx_env: Observed, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor = wx_env.bus.apps.pop(EDITOR_BUS)

    def spawn(target: str, env: dict[str, str]) -> None:
        wx_env.bus.apps[EDITOR_BUS] = editor

    target = f"{EDITOR_EXE}\0gnome-text-editor"
    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (target, "Text Editor"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = wx_env.backend.launch_app("text editor")
    assert result.ok, result.text
    assert result.app is not None
    assert (result.app.pid, result.app.window_title) == (EDITOR_PID, EDITOR_TITLE)
    assert linux_wayland.x_window_of(wx_env.backend._ids(), result.app) == 0
    assert wx_env.backend.snapshot(result.app, NO_IMAGE).ok


def test_a_launch_starts_no_second_copy_of_an_app_the_listing_had_no_room_for(
    wx_env: Observed, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The editor runs, but the window-id table had no room for its window: started
    # again, it would be a second copy.
    monkeypatch.setattr(linux_wayland, "MAX_WINDOW_IDS", 1)
    spawned: list[str] = []
    target = f"{EDITOR_EXE}\0gnome-text-editor"
    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (target, "Text Editor"))
    monkeypatch.setattr(launch_linux, "spawn_detached", lambda t, env: spawned.append(t))
    # One look for the window, so a launch that went ahead ends at once.
    monkeypatch.setattr(cu_backend, "await_launched_window", lambda find, **kw: (find(), 0.0))
    result = wx_env.backend.launch_app("text editor")
    assert spawned == []
    note = ld._NOTE_WINDOWS_CUT.format(count=2)
    unread = ld._ERR_LAUNCH_UNREAD.format(app="Text Editor")
    assert result == DriverResult(ok=False, text=f"{unread} {note}")


# ---------------------------------------------------------------------------
# Status and setup
# ---------------------------------------------------------------------------


def test_status_on_wx_is_supported_and_never_opens_x_under_a_wayland_variable(
    wx: Observed,
) -> None:
    status = wx.backend.status()
    assert (status.supported, status.reason) == (True, "")
    under_w = desktop_session.env_facts(wx.backend._environ()).wayland
    assert (len(wx.servers) == 0) is under_w


def test_setup_claims_the_tree_alone_on_wx(wx: Observed) -> None:
    info = ls.setup_session_info(
        wx.backend._environ(),
        clock=lambda: START,
        proc_root=wx.proc_root,
        uid=None,
        own_pid=OWN_PID,
        open_display=wx._open_display,
        bus_state=lambda env, **_kw: REACHABLE,
    )
    assert (info.supported, info.kind) == (True, desktop_session.KIND_WAYLAND)
    assert dict(info.capabilities) == {**desktop_session.NO_CAPS, "observe_tree": True}
    for name in ("screenshot", "window_capture", "background_input", "foreground_input"):
        assert info.capabilities[name] is False, name
    # No runtime directory names the compositor's socket, so no check is kept for it.
    assert len(info.limitations) == 2
    assert info.limitations[0].startswith(ls.LIMIT_WAYLAND)
    assert info.limitations[1] == ls.LIMIT_UNNAMED_DESKTOP


def test_the_desktop_check_passes_on_a_readable_window_past_one_with_no_tree(
    wx: Observed,
) -> None:
    # xeyes is the topmost X client and publishes no tree, as Tk, Java and Wine do.
    assert wx.apps()[0].pid == XEYES_PID
    outcome = desktop_check.run(wx.backend, PolicyConfig(), capture=False)
    assert outcome.passed, outcome.detail
    assert "gnome-calculator" in outcome.detail
    assert wx.sent_raw_input() == []


def test_the_xwayland_window_bounds_are_the_x_windows(wx: Observed) -> None:
    app = wx.app(CALC_PID)
    assert wx.backend.window_bounds(app) == tuple(float(v) for v in CALC_BOUNDS)
    assert wx.backend.window_bounds(wx.app(EDITOR_PID)) is None
