"""The setup document for ``driver: native`` on Linux, fed by ``linux_session``.

``setup.build_status`` reads the session the built-in Linux driver reports
(``linux_session.setup_session_info``), and ``get_setup_status`` asks for it only
when the native driver is the effective one. The X server here is the fake one
over ``socket.socketpair()`` with a frozen clock; the AT-SPI bus is a stub answer.

The route matrix runs every kind of session the classifier tells apart against a
reachable and a missing bus, through the verdict, the session info and the
setup document. A session that must not touch X gets an opener that fails the
test when it is called.

``ready`` there also needs a passed desktop check for the desktop the session
names (``check_record``, keyed by ``SessionInfo.check_identity`` and Kiro Crew's
version). The matrix hands ``build_status`` a passed one; the cases after it run
the check itself through ``run_setup_action`` against a stub backend.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from computer_use_x11_fake import FakeDisplay, FakeXServer, connect_fake

from kiro_crew import platform_compat
from kiro_crew.computer_use import atspi_bus
from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import check_record, desktop_check, desktop_session, enable_state
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import setup
from kiro_crew.computer_use.driver_runtime import backend as upstream_backend
from kiro_crew.computer_use.driver_runtime import install as install_mod
from kiro_crew.computer_use.driver_runtime import session as session_mod
from kiro_crew.computer_use.types import (
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
    AppRef,
    DriverResult,
    ElementRec,
    PolicyConfig,
    Snapshot,
    SnapshotRequest,
)

OWN_PID = 4242
X11_ENV = {"DISPLAY": ":97"}
REACHABLE = atspi_bus.BusState(atspi_bus.BUS_REACHABLE, True, "running")
MISSING = atspi_bus.BusState(atspi_bus.BUS_NOT_RUNNING, None, "not running")
VERIFIED = {"verify": {"ok": True, "binary_sha256": ""}}
#: A passed desktop check, as ``get_setup_status`` hands ``build_status`` the one it found.
PASSED = check_record.CheckEntry(
    identity=(("route", "x"),), version="0", passed=True, at=0.0, detail="read 2 controls"
)


def _proc(tmp_path: Path, *extra: tuple[str, bytes]) -> str:
    """A /proc tree with init, plus ``(pid, cmdline)`` entries."""
    root = tmp_path / "proc"
    (root / "1").mkdir(parents=True)
    (root / "1" / "cmdline").write_bytes(b"/sbin/init\0")
    for pid, cmdline in extra:
        (root / pid).mkdir()
        (root / pid / "cmdline").write_bytes(cmdline)
    return str(root)


def _info(
    tmp_path: Path,
    env: dict[str, str],
    *,
    display: FakeDisplay | None = None,
    bus: atspi_bus.BusState = REACHABLE,
) -> desktop_session.SessionInfo:
    """``setup_session_info`` against one fake X server and a stub bus answer."""
    server = FakeXServer(display=display or FakeDisplay(own_pid=OWN_PID))
    try:

        def open_display(env: Any, *, deadline: float, clock: Any) -> Any:
            return connect_fake(server, deadline=deadline, clock=clock)

        return ls.setup_session_info(
            env,
            clock=lambda: 0.0,
            proc_root=_proc(tmp_path),
            uid=None,
            own_pid=OWN_PID,
            open_display=open_display,
            bus_state=lambda env, **kwargs: bus,
        )
    finally:
        server.close()


def _status(session: desktop_session.SessionInfo, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = dict(
        platform=PLATFORM_LINUX,
        choice="native",
        keystone_enabled=True,
        locked=False,
        install_state=install_mod.InstallState(installed=False, detail="not installed"),
        install_progress={},
        session=session,
        progress=dict(VERIFIED),
        check=PASSED,
    )
    args.update(kw)
    return setup.build_status(**args)


def test_a_plain_x11_session_is_ready(tmp_path: Path) -> None:
    info = _info(tmp_path, X11_ENV)
    assert info.supported and info.kind == desktop_session.KIND_X11
    doc = _status(info)
    assert doc["state"] == setup.READY
    assert doc["driver"]["kind"] == "native"
    assert doc["driver"]["installed"] is True
    assert [s["id"] for s in doc["steps"]] == ["verify", "ready"]
    assert doc["capabilities"]["observe_tree"] and doc["capabilities"]["foreground_input"]
    assert doc["limitations"] == [ls.LIMIT_FOREGROUND_INPUT]
    assert doc["problem"] is None


def test_an_x_server_without_xtest_is_ready_with_its_limit(tmp_path: Path) -> None:
    info = _info(tmp_path, X11_ENV, display=FakeDisplay(own_pid=OWN_PID, xtest=False))
    doc = _status(info)
    assert doc["state"] == setup.READY
    assert doc["capabilities"]["foreground_input"] is False
    assert ls.LIMIT_NO_XTEST in doc["limitations"]
    # With no XTEST no key or global click is sent, so nothing takes focus that way.
    assert ls.LIMIT_FOREGROUND_INPUT not in doc["limitations"]


# ---------------------------------------------------------------------------
# The route matrix
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    """One kind of session, and what the classifier must make of it."""

    env: dict[str, str]
    route: str
    kind: str
    #: The verdict's reason with a reachable bus; "" where the session is supported.
    reason: str
    detail: str
    #: The limitation a supported session lists first; "" where it lists none.
    limit: str = ""
    #: Whether the classifier may open the X server at all.
    connects: bool = False
    #: An ``Xwayland`` of this user naming ``:97`` in /proc.
    xwayland_proc: bool = False
    #: The server answers the XWAYLAND extension query.
    xwayland_ext: bool = False
    #: A Wayland session with no compositor socket to name it by.
    unnamed: bool = False


WAYLAND = desktop_session.KIND_WAYLAND
CASES = {
    "wayland-display-only": Case(
        env={"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": "/run/user/1000"},
        route=ls.ROUTE_WA,
        kind=WAYLAND,
        reason="",
        detail="Wayland session",
        limit=ls.R_WAYLAND,
    ),
    "session-type-wayland-only": Case(
        env={"XDG_SESSION_TYPE": "wayland"},
        route=ls.ROUTE_WA,
        kind=WAYLAND,
        reason="",
        detail="Wayland session",
        limit=ls.R_WAYLAND,
        unnamed=True,
    ),
    # W proves wx from the environment, so the classifier never opens the X server.
    "wayland-with-display": Case(
        env={"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": "/run/user/1000", "DISPLAY": ":97"},
        route=ls.ROUTE_WX,
        kind=WAYLAND,
        reason="",
        detail="Wayland session (DISPLAY :97)",
        limit=ls.R_WAYLAND_DISPLAY.format(display=":97"),
    ),
    # With no Wayland variable the connection is opened, to prove the window owner.
    "xwayland-by-proc": Case(
        env=X11_ENV,
        route=ls.ROUTE_WX,
        kind=WAYLAND,
        reason="",
        detail="Wayland session (DISPLAY :97)",
        limit=ls.R_XWAYLAND.format(display=":97"),
        connects=True,
        xwayland_proc=True,
        unnamed=True,
    ),
    "xwayland-by-extension": Case(
        env=X11_ENV,
        route=ls.ROUTE_WX,
        kind=WAYLAND,
        reason="",
        detail="Wayland session (DISPLAY :97)",
        limit=ls.R_XWAYLAND.format(display=":97"),
        connects=True,
        xwayland_ext=True,
        unnamed=True,
    ),
    "plain-x11": Case(
        env=X11_ENV,
        route=ls.ROUTE_X,
        kind=desktop_session.KIND_X11,
        reason="",
        detail="X11 display :97 (Fake X Server)",
        limit=ls.LIMIT_FOREGROUND_INPUT,
        connects=True,
    ),
    "nothing": Case(
        env={},
        route=ls.ROUTE_NONE,
        kind=desktop_session.KIND_NONE,
        reason=ls.R_NO_DISPLAY,
        detail="no X11 display",
    ),
}
BUSES = {"bus-reachable": REACHABLE, "bus-missing": MISSING}
ALL_CAPS = {
    "observe_tree": True,
    "screenshot": True,
    "background_input": True,
    "foreground_input": True,
    "window_capture": True,
}
#: Routes ``wa`` and ``wx`` read the tree and nothing else: no capture, no raw input.
OBSERVED_CAPS = {**desktop_session.NO_CAPS, "observe_tree": True}


class _Servers:
    """An ``open_display`` that gives each call its own fake server, or fails the test."""

    def __init__(self, case: Case) -> None:
        self.case = case
        self.servers: list[FakeXServer] = []

    def __call__(self, env: Any, *, deadline: float, clock: Any) -> Any:
        if not self.case.connects:
            pytest.fail("the classifier opened the X server for a session that must not touch it")
        server = FakeXServer(display=FakeDisplay(own_pid=OWN_PID, xwayland=self.case.xwayland_ext))
        self.servers.append(server)
        return connect_fake(server, deadline=deadline, clock=clock)

    def close(self) -> None:
        for server in self.servers:
            server.close()


class _CountedBus:
    def __init__(self, state: atspi_bus.BusState) -> None:
        self.state = state
        self.calls = 0

    def __call__(self, env: Any, **_kwargs: Any) -> atspi_bus.BusState:
        self.calls += 1
        return self.state


def _run(
    tmp_path: Path, case: Case, bus_state: atspi_bus.BusState
) -> tuple[ls.SessionVerdict, desktop_session.SessionInfo, _CountedBus]:
    """The verdict and the session info for *case*, each over its own fake server."""
    xwayland = ("812", b"/usr/bin/Xwayland\0:97\0-rootless\0")
    proc_root = _proc(tmp_path, *((xwayland,) if case.xwayland_proc else ()))
    servers = _Servers(case)
    bus = _CountedBus(bus_state)
    inject: dict[str, Any] = dict(
        proc_root=proc_root, uid=None, own_pid=OWN_PID, open_display=servers, bus_state=bus
    )
    try:
        verdict = ls.classify(
            case.env,
            deadline=1e9,  # flake-ok: a deadline on the frozen clock, never a real wait
            clock=lambda: 0.0,
            **inject,
        )
        info = ls.setup_session_info(case.env, clock=lambda: 0.0, **inject)
    finally:
        servers.close()
    return verdict, info, bus


@pytest.mark.parametrize("bus_name", list(BUSES))
@pytest.mark.parametrize("case_name", list(CASES))
def test_every_session_gets_a_typed_route_and_honest_capabilities(
    tmp_path: Path, compositors: dict[str, str], case_name: str, bus_name: str
) -> None:
    case = CASES[case_name]
    compositors[SOCKET] = "gnome-shell"
    verdict, info, bus = _run(tmp_path, case, BUSES[bus_name])
    observed = case.route in (ls.ROUTE_WA, ls.ROUTE_WX)
    # Plain X11, wa and wx ask the bus, and only they can be supported.
    asks = case.route == ls.ROUTE_X or observed
    supported = asks and bus_name == "bus-reachable"
    reason = ls.R_ATSPI if asks and not supported else case.reason
    code = "" if supported else ls.CODE_UNSUPPORTED_SESSION
    if case.route == ls.ROUTE_NONE:
        code = ls.CODE_NO_DESKTOP_SESSION
    caps = dict(desktop_session.NO_CAPS)
    if supported:
        caps = OBSERVED_CAPS if observed else ALL_CAPS
    if supported:
        limits: tuple[str, ...] = (case.limit,) if case.limit else ()
        limits += (ls.LIMIT_UNNAMED_DESKTOP,) if case.unnamed else ()
    else:
        limits = (reason,) if reason else ()

    assert (verdict.route, verdict.supported, verdict.code, verdict.reason) == (
        case.route,
        supported,
        code,
        reason,
    )
    assert bus.calls == (2 if asks else 0)
    assert (info.kind, info.detail, info.supported) == (case.kind, case.detail, supported)
    assert dict(info.capabilities) == caps
    assert info.limitations == limits
    if case.route in (ls.ROUTE_WX, ls.ROUTE_WA):
        assert info.capabilities["foreground_input"] is False
        assert info.capabilities["background_input"] is False
        # No capture path runs for an observed window, so none is claimed.
        assert info.capabilities["window_capture"] is False
        assert info.capabilities["screenshot"] is False

    doc = _status(info)
    state = setup.READY
    if not supported:
        state = (
            setup.TEMPORARILY_UNAVAILABLE
            if code == ls.CODE_NO_DESKTOP_SESSION
            else setup.UNSUPPORTED
        )
    problem = None
    if not supported:
        problem = {
            "code": code,
            "message": reason,
            "recoverable": code == ls.CODE_NO_DESKTOP_SESSION,
        }
    shown = list(limits) if supported else []
    action = reason
    if supported and case.unnamed:
        # No record names this desktop: never ready, even beside a passed check.
        state, action, shown = setup.ERROR, ls.LIMIT_UNNAMED_DESKTOP, shown[:-1]
        problem = {
            "code": setup.PROBLEM_UNNAMED_DESKTOP,
            "message": ls.LIMIT_UNNAMED_DESKTOP,
            "recoverable": True,
        }
    assert {
        key: doc[key]
        for key in ("state", "session", "capabilities", "limitations", "problem", "user_action")
    } == {
        "state": state,
        "session": {"kind": case.kind, "detail": case.detail},
        "capabilities": caps,
        "limitations": shown,
        "problem": problem,
        "user_action": action,
    }


@pytest.mark.parametrize("case_name", list(CASES))
def test_only_plain_x11_names_its_foreground_input_in_setup(tmp_path: Path, case_name: str) -> None:
    # Route x sends XTEST keys to the focused window and serves a named global click,
    # and setup is where the operator reads that. Routes wa and wx send neither, so
    # their limitations never say it, though a click on a text field takes focus there too.
    case = CASES[case_name]
    _verdict, info, _bus = _run(tmp_path, case, REACHABLE)
    listed = ls.LIMIT_FOREGROUND_INPUT in info.limitations
    assert listed == (case.route == ls.ROUTE_X), info.limitations
    assert (ls.LIMIT_FOREGROUND_INPUT in _status(info)["limitations"]) == listed


@pytest.mark.parametrize(
    ("choice", "native"), [("native", True), ("auto", False), ("upstream", False)]
)
def test_get_setup_status_asks_the_native_driver_only_when_it_is_chosen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, choice: str, native: bool
) -> None:
    asked: list[str] = []
    native_info = desktop_session.SessionInfo(
        kind=desktop_session.KIND_WAYLAND,
        detail="Wayland session",
        supported=False,
        capabilities=dict(desktop_session.NO_CAPS),
        limitations=(ls.R_WAYLAND,),
    )
    plain = session_mod.detect_linux(
        {"DISPLAY": ":1", "DBUS_SESSION_BUS_ADDRESS": "x"}, uinput=False
    )

    def from_native(*args: Any, **kwargs: Any) -> desktop_session.SessionInfo:
        asked.append("native")
        return native_info

    def detect(*args: Any, **kwargs: Any) -> desktop_session.SessionInfo:
        asked.append("detect")
        return plain

    monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(enable_state, "driver_choice", lambda state=None: choice)
    monkeypatch.setattr(ls, "setup_session_info", from_native)
    monkeypatch.setattr(upstream_backend, "detect_session", detect)
    doc = setup.get_setup_status(tmp_path)
    assert asked == (["native"] if native else ["detect"])
    if native:
        assert doc["state"] == setup.UNSUPPORTED
        assert doc["problem"]["code"] == setup.PROBLEM_UNSUPPORTED_SESSION


# ---------------------------------------------------------------------------
# What a recorded desktop check is keyed by
# ---------------------------------------------------------------------------


def test_a_supported_session_names_the_desktop_its_check_holds_for(tmp_path: Path) -> None:
    info = _info(tmp_path, {**X11_ENV, "XDG_CURRENT_DESKTOP": "XFCE"})
    uid = platform_compat.effective_uid()
    assert info.check_identity == (
        ("route", ls.ROUTE_X),
        ("vendor", "Fake X Server"),
        ("display", ":97"),
        ("uid", "" if uid is None else str(uid)),
        ("wayland", ""),
        ("compositor", ""),
        ("desktop", "XFCE"),
    )
    # The record keeps this many fields; one past it would be dropped unread.
    assert len(info.check_identity) <= check_record.MAX_IDENTITY_FIELDS


@pytest.mark.parametrize("case_name", ["wayland-display-only", "wayland-with-display"])
def test_an_observed_session_names_its_route(
    tmp_path: Path, compositors: dict[str, str], case_name: str
) -> None:
    compositors[SOCKET] = "gnome-shell"
    _verdict, info, _bus = _run(tmp_path, CASES[case_name], REACHABLE)
    assert dict(info.check_identity)["route"] == CASES[case_name].route


RUNTIME = "/run/user/1000"
#: The socket a Wayland session below names, under :data:`RUNTIME`.
SOCKET = f"{RUNTIME}/wayland-0"


@pytest.fixture(autouse=True)
def compositors(_floor_monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The program name the compositor at each socket path has; ``""`` is unread.

    Autouse: a session here names ``/run/user/1000``, so on Linux the real reader
    would connect to whatever desktop that user runs on the machine under test. It
    patches through the floor's own ``MonkeyPatch``, so a test's ``undo()`` keeps it.
    Each key is a Linux socket path, spelled as ``linux_session`` joins it on every
    host (``posixpath``).
    """
    names: dict[str, str] = {}

    def name(path: str, **_kw: Any) -> str:
        return names.get(path, "")

    _floor_monkeypatch.setattr(ls.desktop_peer, "wayland_compositor", name, raising=False)
    return names


def _desktop(tmp_path: Path, env: dict[str, str], **case: Any) -> desktop_session.SessionInfo:
    """``setup_session_info`` for *env*, with *case*'s ``connects`` and Xwayland facts."""
    shape = Case(env=env, route="", kind="", reason="", detail="", **case)
    directory = tmp_path / str(len(list(tmp_path.iterdir())))
    directory.mkdir()
    _verdict, info, _bus = _run(directory, shape, REACHABLE)
    assert info.supported
    return info


def _state_after_a_pass_on(
    tmp_path: Path, passed: check_record.Identity, now: desktop_session.SessionInfo
) -> str:
    """The setup state on *now* once a check passed on the desktop *passed* names."""
    record = tmp_path / "record"
    check_record.record(record, passed, "0.16.0", passed=True, detail="read 2 controls", at=0.0)
    found = check_record.lookup(record, now.check_identity, "0.16.0")
    return str(_status(now, check=found)["state"])


@pytest.mark.parametrize("display", [{}, {"DISPLAY": ":97"}], ids=["wa", "wx"])
@pytest.mark.parametrize(
    ("second_env", "second_name"),
    [({}, "kwin_wayland"), ({"WAYLAND_DISPLAY": "wayland-1"}, "gnome-shell")],
    ids=["another-compositor", "another-socket"],
)
def test_a_check_passed_on_one_wayland_desktop_does_not_make_another_ready(
    tmp_path: Path,
    compositors: dict[str, str],
    display: dict[str, str],
    second_env: dict[str, str],
    second_name: str,
) -> None:
    # Same user and version, the same DISPLAY on wx: only the compositor or its
    # socket tells the second desktop from the first.
    env = {"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": RUNTIME, **display}
    compositors[SOCKET] = "gnome-shell"
    first = _desktop(tmp_path, env)
    compositors.clear()
    second_env = {**env, **second_env}
    compositors[posixpath.join(RUNTIME, second_env["WAYLAND_DISPLAY"])] = second_name
    second = _desktop(tmp_path, second_env)
    assert _state_after_a_pass_on(tmp_path, first.check_identity, second) == setup.NOT_CONFIGURED
    assert dict(first.check_identity)["compositor"] == "gnome-shell"


@pytest.mark.parametrize("display", [{}, {"DISPLAY": ":97"}], ids=["wa", "wx"])
def test_the_same_wayland_desktop_after_a_restart_keeps_its_check(
    tmp_path: Path, compositors: dict[str, str], display: dict[str, str]
) -> None:
    env = {"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": RUNTIME, **display}
    compositors[SOCKET] = "gnome-shell"
    first = _desktop(tmp_path, env)
    # A new login: a new compositor process at a new socket, with the same name.
    again = _desktop(tmp_path, dict(env))
    assert again.check_identity == first.check_identity
    assert _state_after_a_pass_on(tmp_path, first.check_identity, again) == setup.READY


class _WindowsPathsOs:
    """This host's ``os`` as a module reads it on Windows, where ``os.path`` is ``ntpath``."""

    path = ntpath

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)


@pytest.mark.parametrize("display", [{}, {"DISPLAY": ":97"}], ids=["wa", "wx"])
def test_a_host_that_joins_paths_with_a_backslash_names_the_same_compositor(
    tmp_path: Path,
    compositors: dict[str, str],
    display: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The session names a Linux socket. A host whose own path rules are Windows' still
    # reads the compositor at that socket, so it computes the same desktop and document.
    monkeypatch.setattr(ls, "os", _WindowsPathsOs())
    compositors[SOCKET] = "gnome-shell"
    env = {"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": RUNTIME, **display}
    info = _desktop(tmp_path, env)
    assert dict(info.check_identity)["compositor"] == "gnome-shell"
    assert _state_after_a_pass_on(tmp_path, info.check_identity, info) == setup.READY


@pytest.mark.parametrize("second", ["KDE", ""], ids=["another-desktop", "no-desktop-named"])
def test_a_check_passed_on_one_x11_desktop_does_not_make_another_ready(
    tmp_path: Path, second: str
) -> None:
    # The same X server vendor, display and user under two desktop environments.
    first = _desktop(tmp_path, {**X11_ENV, "XDG_CURRENT_DESKTOP": "GNOME"}, connects=True)
    env = {**X11_ENV, "XDG_CURRENT_DESKTOP": second} if second else dict(X11_ENV)
    now = _desktop(tmp_path, env, connects=True)
    assert dict(now.check_identity)["vendor"] == dict(first.check_identity)["vendor"]
    assert _state_after_a_pass_on(tmp_path, first.check_identity, now) == setup.NOT_CONFIGURED


@pytest.mark.parametrize(
    ("env", "case"),
    [
        ({"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": RUNTIME}, {}),
        ({"WAYLAND_DISPLAY": "wayland-0"}, {}),
        ({"XDG_SESSION_TYPE": "wayland"}, {}),
        ({"WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": RUNTIME, "DISPLAY": ":97"}, {}),
        (dict(X11_ENV), {"connects": True, "xwayland_proc": True}),
        (dict(X11_ENV), {"connects": True, "xwayland_ext": True}),
    ],
    ids=["unread", "no-runtime-dir", "no-socket", "wx-unread", "xwayland-proc", "xwayland-ext"],
)
def test_a_wayland_desktop_whose_compositor_is_not_read_never_matches_a_record(
    tmp_path: Path, compositors: dict[str, str], env: dict[str, str], case: dict[str, Any]
) -> None:
    # An Xwayland server reports one vendor under every compositor, so on :97 it
    # says nothing about which Wayland desktop runs; no socket says it either.
    info = _desktop(tmp_path, env, **case)
    # Neither a record of the earlier route, vendor, display and uid shape counts,
    # nor one written for a named desktop on the same display.
    route = ls.ROUTE_WX if "DISPLAY" in env else ls.ROUTE_WA
    vendor = "Fake X Server" if case else ""
    uid = platform_compat.effective_uid()
    earlier = (
        ("route", route),
        ("vendor", vendor),
        ("display", env.get("DISPLAY", "")),
        ("uid", "" if uid is None else str(uid)),
    )
    assert _state_after_a_pass_on(tmp_path, earlier, info) == setup.ERROR
    compositors[SOCKET] = "gnome-shell"
    named = _desktop(tmp_path, {**env, "WAYLAND_DISPLAY": "wayland-0", "XDG_RUNTIME_DIR": RUNTIME})
    assert _state_after_a_pass_on(tmp_path, named.check_identity, info) == setup.ERROR
    assert info.check_identity == ()
    assert info.limitations[-1] == ls.LIMIT_UNNAMED_DESKTOP


def test_a_record_of_the_earlier_identity_shape_asks_for_the_check_again(tmp_path: Path) -> None:
    info = _info(tmp_path, X11_ENV)
    earlier = tuple(info.check_identity[:4])
    assert [name for name, _value in earlier] == ["route", "vendor", "display", "uid"]
    assert _state_after_a_pass_on(tmp_path, earlier, info) == setup.NOT_CONFIGURED


@pytest.mark.parametrize(
    ("case_name", "bus_name"), [("nothing", "bus-reachable"), ("plain-x11", "bus-missing")]
)
def test_an_unsupported_session_names_no_desktop_to_check(
    tmp_path: Path, case_name: str, bus_name: str
) -> None:
    _verdict, info, _bus = _run(tmp_path, CASES[case_name], BUSES[bus_name])
    assert not info.supported and info.check_identity == ()


# ---------------------------------------------------------------------------
# ready waits for a passed desktop check
# ---------------------------------------------------------------------------


def _failed(detail: str = "no window was found") -> check_record.CheckEntry:
    return check_record.CheckEntry(
        identity=PASSED.identity, version="0", passed=False, at=0.0, detail=detail
    )


def _steps(doc: dict[str, Any]) -> dict[str, str]:
    return {s["id"]: s["status"] for s in doc["steps"]}


def test_ready_waits_for_the_check_then_follows_it(tmp_path: Path) -> None:
    info = _info(tmp_path, X11_ENV)

    pending = _status(info, check=None)
    assert pending["state"] == setup.NOT_CONFIGURED
    assert pending["user_action"] == "Run the desktop check."
    assert _steps(pending) == {"verify": setup.STEP_CURRENT, "ready": setup.STEP_PENDING}
    assert pending["problem"] is None

    running = _status(info, check=None, verifying=True)
    assert running["state"] == setup.VALIDATING
    assert _steps(running) == {"verify": setup.STEP_CURRENT, "ready": setup.STEP_PENDING}

    failed = _status(info, check=_failed())
    assert failed["state"] == setup.ERROR
    assert _steps(failed) == {"verify": setup.STEP_FAILED, "ready": setup.STEP_PENDING}
    assert failed["problem"] == {
        "code": setup.PROBLEM_VERIFY_FAILED,
        "message": "no window was found",
        "recoverable": True,
    }

    passed = _status(info)
    assert passed["state"] == setup.READY
    assert _steps(passed) == {"verify": setup.STEP_DONE, "ready": setup.STEP_DONE}

    # The check runs before the keystone, as on the downloaded driver.
    off = _status(info, keystone_enabled=False)
    assert off["state"] == setup.DISABLED
    assert _steps(off) == {"verify": setup.STEP_DONE, "ready": setup.STEP_CURRENT}
    off_unchecked = _status(info, keystone_enabled=False, check=None)
    assert off_unchecked["state"] == setup.NOT_CONFIGURED


def test_the_organizations_policy_comes_before_the_check(tmp_path: Path) -> None:
    doc = _status(_info(tmp_path, X11_ENV), locked=True, check=None)
    assert doc["state"] == setup.DISABLED
    assert _steps(doc) == {"verify": setup.STEP_PENDING, "ready": setup.STEP_PENDING}


def test_a_session_failure_comes_before_the_check(tmp_path: Path) -> None:
    info = _info(tmp_path, {})
    doc = _status(info, check=None)
    assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
    assert _steps(doc) == {"verify": setup.STEP_PENDING, "ready": setup.STEP_FAILED}


@pytest.mark.parametrize("keystone", [True, False], ids=["on", "off"])
@pytest.mark.parametrize("verifying", [False, True], ids=["idle", "verifying"])
def test_a_desktop_no_record_can_name_offers_no_check_and_is_never_ready(
    tmp_path: Path, keystone: bool, verifying: bool
) -> None:
    # The compositor was not read, so a check here could never be found again: setup
    # asks for none, and a record handed in for it does not make it ready either.
    info = _desktop(tmp_path, {"XDG_SESSION_TYPE": "wayland"})
    assert info.check_identity == () and info.limitations[-1] == ls.LIMIT_UNNAMED_DESKTOP
    for check in (None, PASSED, _failed()):
        doc = _status(info, check=check, keystone_enabled=keystone, verifying=verifying)
        assert doc["state"] == setup.ERROR
        assert doc["user_action"] == ls.LIMIT_UNNAMED_DESKTOP
        assert _steps(doc) == {"verify": setup.STEP_FAILED, "ready": setup.STEP_PENDING}
        assert doc["problem"] == {
            "code": setup.PROBLEM_UNNAMED_DESKTOP,
            "message": ls.LIMIT_UNNAMED_DESKTOP,
            "recoverable": True,
        }
        # Shown once, as the problem.
        assert doc["limitations"] == [ls.R_WAYLAND]


@pytest.mark.parametrize("platform", [PLATFORM_MACOS, PLATFORM_WINDOWS])
def test_a_check_never_applies_on_the_other_built_in_drivers(platform: str) -> None:
    session = (
        desktop_session.detect_windows(1)
        if platform == PLATFORM_WINDOWS
        else desktop_session.SessionInfo(kind=desktop_session.KIND_AQUA, detail="", supported=True)
    )
    for check in (None, PASSED, _failed()):
        doc = _status(session, platform=platform, check=check)
        assert doc["state"] == setup.READY
        assert _steps(doc) == {"verify": setup.STEP_NA, "ready": setup.STEP_DONE}


# ---------------------------------------------------------------------------
# The check itself, through run_setup_action
# ---------------------------------------------------------------------------

DESKTOP_IDENTITY = (
    ("route", "x"),
    ("vendor", "Fake X Server"),
    ("display", ":97"),
    ("uid", "1000"),
)
GEDIT = AppRef(name="gedit", pid=40, bundle_id="org.gnome.gedit", window_id=7)


class StubBackend:
    """The shared backend as the check sees it; any call but the two reads fails."""

    def __init__(self, apps: tuple[AppRef, ...] = (GEDIT,)) -> None:
        self.apps = apps
        self.calls: list[str] = []
        self.requests: list[SnapshotRequest] = []

    def list_apps(self) -> DriverResult:
        self.calls.append("list_apps")
        return DriverResult(ok=True, apps=self.apps)

    def snapshot(self, app: AppRef, req: SnapshotRequest) -> DriverResult:
        self.calls.append(f"snapshot:{app.name}")
        self.requests.append(req)
        snap = Snapshot(
            app=app,
            elements=(ElementRec(index=0, role="frame"), ElementRec(index=1, role="push button")),
            image_jpeg=b"jpeg",
            image_width=320,
            image_height=200,
        )
        return DriverResult(ok=True, snapshot=snap)

    def __getattr__(self, name: str) -> Any:
        pytest.fail(f"the desktop check called {name}")


@dataclass
class Host:
    home: Path
    backend: StubBackend
    session: desktop_session.SessionInfo
    policy: PolicyConfig

    def listing(self) -> list[str]:
        return sorted(p.relative_to(self.home).as_posix() for p in self.home.rglob("*"))


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Host:
    """A Linux host on the built-in driver, with a desktop session and a stub backend."""
    home = tmp_path / "home"
    home.mkdir()
    session = desktop_session.SessionInfo(
        kind=desktop_session.KIND_X11,
        detail="X11 display :97 (Fake X Server)",
        supported=True,
        # What ``linux_session.capabilities`` claims for route ``x``.
        capabilities=dict(
            desktop_session.NO_CAPS, observe_tree=True, screenshot=True, window_capture=True
        ),
        check_identity=DESKTOP_IDENTITY,
    )
    made = Host(home=home, backend=StubBackend(), session=session, policy=PolicyConfig())
    monkeypatch.setattr(setup, "_platform", lambda: PLATFORM_LINUX)
    monkeypatch.setattr(setup, "_keystone", lambda: {"enabled": True, "driver": "native"})
    monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
    monkeypatch.setattr(enable_state, "load_policy_config", lambda state=None: made.policy)
    monkeypatch.setattr(ls, "setup_session_info", lambda *a, **kw: made.session)
    monkeypatch.setattr(backend_mod, "get_shared_backend", lambda: made.backend)
    monkeypatch.setattr(setup, "_product_version", lambda: "0.16.0")
    return made


def test_a_passed_check_is_recorded_and_makes_setup_ready(host: Host) -> None:
    before = host.listing()
    assert setup.get_setup_status(host.home)["state"] == setup.NOT_CONFIGURED
    doc = setup.run_setup_action("verify", host.home)
    assert doc["state"] == setup.READY
    assert _steps(doc) == {"verify": setup.STEP_DONE, "ready": setup.STEP_DONE}
    assert host.backend.calls == ["list_apps", "snapshot:gedit"]
    # The record is the only file the check writes: no capture, no setup progress.
    leaf = install_mod.runtime_root(host.home).relative_to(host.home).as_posix()
    assert sorted(set(host.listing()) - set(before)) == [
        leaf,
        f"{leaf}/{check_record.RECORD_FILE}",
    ]
    found = check_record.lookup(install_mod.runtime_root(host.home), DESKTOP_IDENTITY, "0.16.0")
    assert found is not None and found.passed
    assert found.detail == "read 2 controls of 'org.gnome.gedit' and measured a 320x200 capture"
    # A later read finds it again, with nothing running.
    assert setup.get_setup_status(host.home)["state"] == setup.READY


def test_a_wayland_session_is_checked_on_its_tree_alone(host: Host) -> None:
    # Route ``wa`` claims the tree and no capture, so none is asked for.
    host.session = replace(
        host.session,
        kind=desktop_session.KIND_WAYLAND,
        capabilities=dict(desktop_session.NO_CAPS, observe_tree=True),
        check_identity=(("route", ls.ROUTE_WA), *DESKTOP_IDENTITY[1:]),
    )
    assert setup.run_setup_action("verify", host.home)["state"] == setup.READY
    assert [req.want_image for req in host.backend.requests] == [False]
    found = check_record.lookup(
        install_mod.runtime_root(host.home), host.session.check_identity, "0.16.0"
    )
    assert found is not None and found.passed and "no capture was taken" in found.detail


def test_a_failed_check_fails_verify_naming_the_problem(host: Host) -> None:
    host.backend.apps = (AppRef(name="Kiro Crew", pid=1, window_id=1),)
    doc = setup.run_setup_action("verify", host.home)
    assert doc["state"] == setup.ERROR
    assert _steps(doc) == {"verify": setup.STEP_FAILED, "ready": setup.STEP_PENDING}
    assert doc["problem"]["code"] == setup.PROBLEM_VERIFY_FAILED
    assert doc["problem"]["message"] == desktop_check.ERR_NO_TARGET
    # Kiro Crew's own window was never read.
    assert host.backend.calls == ["list_apps"]


def test_the_operators_denials_choose_the_target(host: Host) -> None:
    calc = AppRef(name="gnome-calculator", pid=41, window_id=8)
    host.backend.apps = (GEDIT, calc)
    host.policy = PolicyConfig(extra_denied_apps=("gedit",))
    assert setup.run_setup_action("verify", host.home)["state"] == setup.READY
    assert host.backend.calls == ["list_apps", "snapshot:gnome-calculator"]


def test_another_desktops_record_does_not_count(host: Host) -> None:
    assert setup.run_setup_action("verify", host.home)["state"] == setup.READY
    host.session = replace(
        host.session, check_identity=(*DESKTOP_IDENTITY[:2], ("display", ":1"), DESKTOP_IDENTITY[3])
    )
    assert setup.get_setup_status(host.home)["state"] == setup.NOT_CONFIGURED
    host.session = replace(host.session, check_identity=(*DESKTOP_IDENTITY[:3], ("uid", "1001")))
    assert setup.get_setup_status(host.home)["state"] == setup.NOT_CONFIGURED


def test_a_new_version_of_kiro_crew_asks_for_the_check_again(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert setup.run_setup_action("verify", host.home)["state"] == setup.READY
    monkeypatch.setattr(setup, "_product_version", lambda: "0.16.1")
    assert setup.get_setup_status(host.home)["state"] == setup.NOT_CONFIGURED


def test_a_session_with_no_desktop_runs_no_check(host: Host) -> None:
    host.session = desktop_session.SessionInfo(
        kind=desktop_session.KIND_NONE, detail="no X11 display", supported=False
    )
    before = host.listing()
    doc = setup.run_setup_action("verify", host.home)
    assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
    assert host.backend.calls == [] and host.listing() == before


def test_a_desktop_that_names_no_identity_keeps_no_check(host: Host) -> None:
    # A Wayland desktop whose compositor was not read: nothing could be matched later.
    host.session = replace(
        host.session,
        check_identity=(),
        limitations=(*host.session.limitations, ls.LIMIT_UNNAMED_DESKTOP),
    )
    before = host.listing()
    for doc in (setup.get_setup_status(host.home), setup.run_setup_action("verify", host.home)):
        # No Run the desktop check: the document names why none is kept, and stops there.
        assert doc["state"] == setup.ERROR
        assert _steps(doc) == {"verify": setup.STEP_FAILED, "ready": setup.STEP_PENDING}
        assert doc["problem"]["code"] == setup.PROBLEM_UNNAMED_DESKTOP
        assert doc["problem"]["message"] == doc["user_action"] == ls.LIMIT_UNNAMED_DESKTOP
    assert host.backend.calls == [] and host.listing() == before


def test_restart_driver_runs_no_check(host: Host) -> None:
    before = host.listing()
    doc = setup.run_setup_action("restart_driver", host.home)
    assert doc["state"] == setup.NOT_CONFIGURED
    assert host.backend.calls == [] and host.listing() == before


@pytest.mark.parametrize("platform", [PLATFORM_MACOS, PLATFORM_WINDOWS])
def test_the_other_built_in_drivers_run_no_check(
    host: Host, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    monkeypatch.setattr(setup, "_platform", lambda: platform)
    monkeypatch.setattr(desktop_session, "detect_macos", lambda: host.session)
    monkeypatch.setattr(desktop_session, "detect_windows", lambda: host.session)
    before = host.listing()
    doc = setup.run_setup_action("verify", host.home)
    assert _steps(doc)["verify"] == setup.STEP_NA
    assert host.backend.calls == [] and host.listing() == before


def test_a_check_that_cannot_be_recorded_is_an_action_failure(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_a: Any, **_kw: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(check_record, "atomic_write", full)
    doc = setup.run_setup_action("verify", host.home)
    assert doc["state"] == setup.NOT_CONFIGURED
    assert doc["problem"]["code"] == setup.PROBLEM_ACTION_FAILED
