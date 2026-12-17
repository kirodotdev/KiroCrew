"""The setup document is pinned for every platform, driver choice and kind of session.

``get_setup_status`` runs for real over facts injected where they are read: the
OS flags, the keystone, the session (the Linux environment, the macOS console
owner, the Windows session id, and the X server and accessibility bus the
built-in Linux driver checks), the install record and the saved desktop check.
Nothing is read from this host's desktop.

The golden was recorded from the integration base with the same facts, so moving
the session facts out of ``driver_runtime`` changes no document. A deliberate
change to the setup document edits the golden in the same commit. The golden
names the downloaded driver's pin by :data:`PIN_TOKEN`, and the comparison reads
the pin from ``pin.DRIVER_VERSION``, so a routine pin bump needs no re-record.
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
from kiro_crew.computer_use import atspi_bus, desktop_peer, desktop_session, enable_state
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import setup, windows_desktop
from kiro_crew.computer_use.driver_runtime import install as install_mod
from kiro_crew.computer_use.driver_runtime import pin
from kiro_crew.computer_use.driver_runtime import session as upstream_session
from kiro_crew.computer_use.driver_runtime import supervisor
from kiro_crew.computer_use.types import (
    DRIVER_AUTO,
    DRIVER_NATIVE,
    DRIVER_UPSTREAM,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
)

GOLDEN = Path(__file__).parent / "fixtures" / "computer_use_setup_golden.json"
#: Where the golden holds ``pin.DRIVER_VERSION``: :func:`read_golden` puts the pin back.
PIN_TOKEN = "<pin.DRIVER_VERSION>"
SHA = "cd" * 32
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
CHOICES = (DRIVER_AUTO, DRIVER_NATIVE, DRIVER_UPSTREAM)


def _cases() -> list[tuple[str, str, str, str]]:
    cases = []
    for platform, sessions in SESSIONS.items():
        for choice in CHOICES:
            cases.append((platform, choice, next(iter(sessions)), "clean"))
            cases += [(platform, choice, name, "installed") for name in sessions]
    return cases


def _key(platform: str, choice: str, session: str, install: str) -> str:
    return f"{platform}/{choice}/{session}/{install}"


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


def capture(
    monkeypatch: pytest.MonkeyPatch,
    home: Path,
    platform: str,
    choice: str,
    session: str,
    install: str,
) -> dict[str, Any]:
    """``get_setup_status`` for one case, every fact injected."""
    proc = home / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "1" / "cmdline").write_bytes(b"/sbin/init\0")
    if install == "installed":
        setup.save_progress(
            home, {"last_step": "verify", "verify": {"ok": True, "binary_sha256": SHA}}
        )
        installed = install_mod.InstallState(
            installed=True, version=pin.DRIVER_VERSION, binary_sha256=SHA
        )
        monkeypatch.setattr(install_mod, "install_state", lambda root, **_kw: installed)
    for name in FLAGS.values():
        monkeypatch.setattr(platform_compat, name, name == FLAGS.get(platform))
    for name in SESSION_ENV:
        monkeypatch.delenv(name, raising=False)
    fact = SESSIONS[platform][session]
    if platform == PLATFORM_LINUX:
        for name, value in fact.items():
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(upstream_session, "_uinput_writable", lambda: False)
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
    monkeypatch.setattr(setup, "_keystone", lambda: {"enabled": True, "driver": choice})
    monkeypatch.setattr(enable_state, "locked_by_policy", lambda **_kw: False)
    monkeypatch.setattr(supervisor, "_shared", None)
    monkeypatch.setattr(install_mod, "PROGRESS", install_mod.InstallProgress())
    monkeypatch.setattr(
        setup, "asset_for", lambda os_id: object() if os_id in ("linux", "windows") else None
    )
    return setup.get_setup_status(home)


@pytest.fixture(name="in_a_window_server")
def in_a_window_server_fixture(monkeypatch: pytest.MonkeyPatch) -> None:
    """The window server gives this process a session, whatever host runs the test.

    The module is resolved here rather than imported at the top, so a tree without it
    fails only the tests that ask for this fixture.
    """
    session_macos = importlib.import_module("kiro_crew.computer_use.session_macos")
    monkeypatch.setattr(session_macos, "window_server_session", lambda: True)


def _with_pin(value: Any) -> Any:
    """*value* with every :data:`PIN_TOKEN` string replaced by the module's pin."""
    if value == PIN_TOKEN:
        return pin.DRIVER_VERSION
    if isinstance(value, dict):
        return {key: _with_pin(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_with_pin(item) for item in value]
    return value


def read_golden() -> dict[str, Any]:
    loaded = _with_pin(json.loads(GOLDEN.read_text(encoding="utf-8")))
    assert isinstance(loaded, dict)
    return loaded


@pytest.mark.parametrize(("platform", "choice", "session", "install"), _cases())
@pytest.mark.usefixtures("in_a_window_server")
def test_the_setup_document_matches_the_golden(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    platform: str,
    choice: str,
    session: str,
    install: str,
) -> None:
    doc = capture(monkeypatch, tmp_path, platform, choice, session, install)
    assert doc == read_golden()[_key(platform, choice, session, install)]


def test_the_golden_holds_exactly_the_cases() -> None:
    assert sorted(read_golden()) == sorted(_key(*case) for case in _cases())


def test_the_golden_names_the_driver_pin_only_by_its_token() -> None:
    text = GOLDEN.read_text(encoding="utf-8")
    assert PIN_TOKEN in text
    assert f'"{pin.DRIVER_VERSION}"' not in text


def test_a_driver_pin_bump_needs_no_re_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The pin as a release bumps it: the module constant and setup's import of it.
    bumped = pin.DRIVER_VERSION + ".1"
    monkeypatch.setattr(pin, "DRIVER_VERSION", bumped)
    monkeypatch.setattr(setup, "DRIVER_VERSION", bumped)
    case = (PLATFORM_LINUX, DRIVER_UPSTREAM, "desktop", "installed")
    doc = capture(monkeypatch, tmp_path, *case)
    assert doc["driver"]["version"] == bumped
    assert doc == read_golden()[_key(*case)]
