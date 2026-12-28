"""The setup document is pinned for every platform, kind of session and data home.

``get_setup_status`` runs for real over facts injected where they are read: the
OS flags, the keystone, the session (the Linux environment, the macOS console
owner, the Windows session id, and the X server and accessibility bus the
built-in Linux driver checks) and what the data home holds. Nothing is read from
this host's desktop.

Each session runs over three data homes: ``clean`` (empty), ``leftover`` (the
install record and the setup progress the downloaded driver left behind), and
``checked`` (a passed desktop check recorded for the desktop the session names).
The ``clean`` and ``leftover`` documents were carried over from the golden recorded
before the downloaded driver was retired, less the keys it alone used (``choice``,
``progress``, ``blocked``, and the driver's ``version`` and ``healthy``), so the
retirement changes no other part of a document. A deliberate change to the setup
document edits the golden in the same commit.
"""

from __future__ import annotations

import functools
import importlib
import json
import os
from pathlib import Path
from typing import Any

import pytest
from computer_use_x11_fake import FakeDisplay, FakeXServer, connect_fake

from kiro_crew import platform_compat
from kiro_crew.computer_use import (
    atspi_bus,
    check_record,
    desktop_peer,
    desktop_session,
    enable_state,
)
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import (
    setup,
    windows_desktop,
)
from kiro_crew.computer_use.types import PLATFORM_LINUX, PLATFORM_MACOS, PLATFORM_WINDOWS

GOLDEN = Path(__file__).parent / "fixtures" / "computer_use_setup_golden.json"
OWN_PID = 4242
CONSOLE_UID = 501
BUS = "unix:path=/run/user/501/bus"
RUNTIME_DIR = "/run/user/501"
#: The compositor each Wayland socket of a case is named by.
COMPOSITORS = {f"{RUNTIME_DIR}/wayland-0": "gnome-shell"}

#: Every variable a session reader looks at, cleared before each case.
SESSION_ENV = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XDG_SESSION_TYPE",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_DESKTOP",
    "XDG_RUNTIME_DIR",
    "HYPRLAND_INSTANCE_SIGNATURE",
    "SWAYSOCK",
    "NIRI_SOCKET",
    "AT_SPI_BUS_ADDRESS",
    "DBUS_SESSION_BUS_ADDRESS",
    "XAUTHORITY",
)
#: An OS with no driver, which the document names ``unknown``.
UNKNOWN_OS = "unknown"
#: A Linux session is its environment; a macOS one its console owner; a Windows one
#: its session id. Each platform's first session is its desktop.
SESSIONS: dict[str, dict[str, Any]] = {
    PLATFORM_LINUX: {
        "desktop": {"DISPLAY": ":97", "DBUS_SESSION_BUS_ADDRESS": BUS},
        "wayland": {
            "WAYLAND_DISPLAY": "wayland-0",
            "XDG_RUNTIME_DIR": RUNTIME_DIR,
            "DISPLAY": ":0",
            "XDG_CURRENT_DESKTOP": "GNOME",
            "DBUS_SESSION_BUS_ADDRESS": BUS,
        },
        "none": {},
    },
    PLATFORM_MACOS: {"desktop": CONSOLE_UID, "none": 0},
    PLATFORM_WINDOWS: {"desktop": 1, "none": 0},
    UNKNOWN_OS: {"none": None},
}
#: The OS flag each platform sets; the others are cleared.
FLAGS = {PLATFORM_LINUX: "IS_LINUX", PLATFORM_MACOS: "IS_MACOS", PLATFORM_WINDOWS: "IS_WINDOWS"}
HOMES = ("clean", "leftover", "checked")
#: What the downloaded driver left in the leaf: its install record and its setup progress,
#: which said its own check had passed.
LEFTOVER = {
    "install.json": '{"version": "1", "asset": "driver.tar.gz", "binary": "driver"}\n',
    "setup-state.json": '{"last_step": "verify", "verify": {"ok": true, "binary_sha256": "cd"}}\n',
}


def _cases() -> list[tuple[str, str, str]]:
    return [
        (platform, session, home)
        for platform, sessions in SESSIONS.items()
        for session in sessions
        for home in HOMES
    ]


def _key(platform: str, session: str, home: str) -> str:
    return f"{platform}/{session}/{home}"


def _native_linux_session(original: Any, proc_root: str) -> Any:
    """The built-in Linux driver's own check, against one fake X server and a stub bus."""
    server = FakeXServer(display=FakeDisplay(own_pid=OWN_PID))

    def open_display(env: Any, *, deadline: float, clock: Any) -> Any:
        return connect_fake(server, deadline=deadline, clock=clock)

    try:
        return original(
            clock=lambda: 0.0,
            proc_root=proc_root,
            uid=None,
            own_pid=OWN_PID,
            open_display=open_display,
            bus_state=lambda env, **_kw: atspi_bus.BusState(
                atspi_bus.BUS_REACHABLE, True, "running"
            ),
        )
    finally:
        server.close()


def _fill(home: Path, platform: str, kind: str) -> None:
    """The data home of kind *kind*, for the session the facts already injected name."""
    leaf = setup._check_dir(home)
    if kind == "leftover":
        leaf.mkdir(parents=True, exist_ok=True)
        for name, text in LEFTOVER.items():
            (leaf / name).write_text(text, encoding="utf-8")
    if kind == "checked":
        identity = setup._session(platform).check_identity
        # A session that names no desktop has no check to keep.
        if identity:
            check_record.record(
                leaf,
                identity,
                setup._product_version(),
                passed=True,
                detail="read 2 controls",
                at=0.0,
            )


def capture(
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    platform: str,
    session: str,
    kind: str,
) -> dict[str, Any]:
    """``get_setup_status`` for one case, every fact injected."""
    proc = home / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "1" / "cmdline").write_bytes(b"/sbin/init\0")
    for name in FLAGS.values():
        monkeypatch.setattr(platform_compat, name, name == FLAGS.get(platform))
    for name in SESSION_ENV:
        monkeypatch.delenv(name, raising=False)
    fact = SESSIONS[platform][session]
    if platform == PLATFORM_LINUX:
        for name, value in fact.items():
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        desktop_peer, "wayland_compositor", lambda path, **_kw: COMPOSITORS.get(path, "")
    )
    # A case with no DISPLAY asks the user manager for the desktop: it names none here.
    monkeypatch.setattr(platform_compat, "_user_manager_desktop_session", lambda: {})
    monkeypatch.setattr(
        ls,
        "setup_session_info",
        functools.partial(_native_linux_session, ls.setup_session_info, str(proc)),
    )
    console = fact if platform == PLATFORM_MACOS else 0
    monkeypatch.setattr(os, "getuid", lambda: CONSOLE_UID, raising=False)
    monkeypatch.setattr(
        desktop_session,
        "detect_macos",
        functools.partial(desktop_session.detect_macos, console_uid=console),
    )
    sid = fact if platform == PLATFORM_WINDOWS else None
    monkeypatch.setattr(windows_desktop, "session_id", lambda: sid)
    monkeypatch.setattr(setup, "_keystone", lambda: {"enabled": True})
    monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
    _fill(home, platform, kind)
    return setup.get_setup_status(home)


@pytest.fixture(name="in_a_window_server")
def in_a_window_server_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    """The window server gives this process a session, whatever host runs the test.

    The module is resolved here rather than imported at the top, so a tree without it
    fails only the tests that ask for this fixture.
    """
    session_macos = importlib.import_module("kiro_crew.computer_use.session_macos")
    monkeypatch.setattr(session_macos, "window_server_session", lambda: True)


def read_golden() -> dict[str, Any]:
    loaded = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


@pytest.mark.parametrize(("platform", "session", "home"), _cases())
@pytest.mark.usefixtures("in_a_window_server")
def test_the_setup_document_matches_the_golden(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: str,
    session: str,
    home: str,
) -> None:
    doc = capture(monkeypatch, tmp_path, platform, session, home)
    assert doc == read_golden()[_key(platform, session, home)]


def test_the_golden_holds_exactly_the_cases() -> None:
    assert sorted(read_golden()) == sorted(_key(*case) for case in _cases())


@pytest.mark.parametrize(
    ("platform", "session"),
    [(platform, session) for platform, sessions in SESSIONS.items() for session in sessions],
)
def test_what_the_downloaded_driver_left_changes_no_document(platform: str, session: str) -> None:
    golden = read_golden()
    assert golden[_key(platform, session, "leftover")] == golden[_key(platform, session, "clean")]


def test_a_recorded_check_makes_only_a_desktop_with_a_check_ready() -> None:
    golden = read_golden()
    ready = {
        (platform, session)
        for platform, sessions in SESSIONS.items()
        for session in sessions
        if golden[_key(platform, session, "checked")]["state"] == setup.READY
    }
    # Windows needs no check, so its desktop is ready in every data home.
    assert ready == {
        (PLATFORM_LINUX, "desktop"),
        (PLATFORM_LINUX, "wayland"),
        (PLATFORM_MACOS, "desktop"),
        (PLATFORM_WINDOWS, "desktop"),
    }
    assert golden[_key(PLATFORM_WINDOWS, "desktop", "clean")]["state"] == setup.READY
