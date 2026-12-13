"""The setup document for ``driver: native`` on Linux, fed by ``linux_session``.

``setup.build_status`` reads the session the built-in Linux driver reports
(``linux_session.setup_session_info``), and ``get_setup_status`` asks for it only
when the native driver is the effective one. The X server here is the fake one
over ``socket.socketpair()`` with a frozen clock; the AT-SPI bus is a stub answer.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from computer_use_x11_fake import FakeDisplay, FakeXServer, connect_fake

from kiro_crew.computer_use import atspi_tree, desktop_session, enable_state
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import setup
from kiro_crew.computer_use.driver_runtime import backend as upstream_backend
from kiro_crew.computer_use.driver_runtime import install as install_mod
from kiro_crew.computer_use.driver_runtime import session as session_mod
from kiro_crew.computer_use.types import PLATFORM_LINUX

OWN_PID = 4242
X11_ENV = {"DISPLAY": ":97"}
REACHABLE = atspi_tree.BusState(atspi_tree.BUS_REACHABLE, True, "running")
VERIFIED = {"verify": {"ok": True, "binary_sha256": ""}}


def _proc(tmp_path: Path) -> str:
    root = tmp_path / "proc"
    (root / "1").mkdir(parents=True)
    (root / "1" / "cmdline").write_bytes(b"/sbin/init\0")
    return str(root)


def _info(
    tmp_path: Path,
    env: dict[str, str],
    *,
    display: FakeDisplay | None = None,
    bus: atspi_tree.BusState = REACHABLE,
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
    assert doc["problem"] is None


def test_an_x_server_without_xtest_is_ready_with_its_limit(tmp_path: Path) -> None:
    info = _info(tmp_path, X11_ENV, display=FakeDisplay(own_pid=OWN_PID, xtest=False))
    doc = _status(info)
    assert doc["state"] == setup.READY
    assert doc["capabilities"]["foreground_input"] is False
    assert ls.LIMIT_NO_XTEST in doc["limitations"]


@pytest.mark.parametrize(
    "env", [{"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}, {"XDG_SESSION_TYPE": "wayland"}]
)
def test_a_wayland_session_is_unsupported(tmp_path: Path, env: dict[str, str]) -> None:
    doc = _status(_info(tmp_path, env))
    assert doc["state"] == setup.UNSUPPORTED
    assert (
        doc["problem"]["code"] == setup.PROBLEM_UNSUPPORTED_SESSION == ls.CODE_UNSUPPORTED_SESSION
    )
    assert doc["user_action"] == ls.R_WAYLAND
    assert not any(doc["capabilities"].values())


def test_xwayland_is_unsupported(tmp_path: Path) -> None:
    info = _info(tmp_path, X11_ENV, display=FakeDisplay(own_pid=OWN_PID, xwayland=True))
    doc = _status(info)
    assert doc["state"] == setup.UNSUPPORTED
    assert doc["problem"]["code"] == setup.PROBLEM_UNSUPPORTED_SESSION
    assert "Xwayland" in doc["user_action"]


def test_a_missing_display_is_temporarily_unavailable(tmp_path: Path) -> None:
    doc = _status(_info(tmp_path, {}))
    assert doc["state"] == setup.TEMPORARILY_UNAVAILABLE
    assert doc["problem"]["code"] == setup.PROBLEM_NO_DESKTOP_SESSION == ls.CODE_NO_DESKTOP_SESSION
    assert doc["user_action"] == ls.R_NO_DISPLAY


def test_a_session_without_the_accessibility_bus_is_unsupported(tmp_path: Path) -> None:
    missing = atspi_tree.BusState(atspi_tree.BUS_NOT_RUNNING, None, "not running")
    doc = _status(_info(tmp_path, X11_ENV, bus=missing))
    assert doc["state"] == setup.UNSUPPORTED
    assert doc["problem"]["code"] == setup.PROBLEM_UNSUPPORTED_SESSION
    assert doc["user_action"] == ls.R_ATSPI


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
