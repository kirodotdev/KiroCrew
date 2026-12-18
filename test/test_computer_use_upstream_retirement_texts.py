"""The open-source driver's texts say it is leaving, and what the built-in driver does.

Linux ``auto`` is the built-in driver, and ``driver: upstream`` keeps the open-source
one for two releases. While it is kept, its setup document says it will be removed,
and a Linux session it supports says when the built-in driver refuses it or only
observes it. Those lines are read from the environment alone, so a status read
opens no X connection.
"""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

import pytest

from kiro_crew.computer_use import backend as backend_mod
from kiro_crew.computer_use import desktop_session
from kiro_crew.computer_use import linux_session as ls
from kiro_crew.computer_use import setup
from kiro_crew.computer_use.driver_runtime import install as install_mod
from kiro_crew.computer_use.driver_runtime import session as session_mod
from kiro_crew.computer_use.types import (
    DRIVER_AUTO,
    DRIVER_NATIVE,
    DRIVER_UPSTREAM,
    PLATFORM_LINUX,
    PLATFORM_MACOS,
    PLATFORM_WINDOWS,
)
from kiro_crew.dashboard.handlers.computer_use_setup import MAX_TEXT

BUS = {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/501/bus"}
INSTALLED = install_mod.InstallState(installed=True, version="0.47.8", binary_sha256="ab" * 32)
VERIFIED = {"verify": {"ok": True, "binary_sha256": "ab" * 32}}
#: Every DISPLAY the session texts repeat, at the lengths ``_shown`` cuts.
DISPLAYS = ("localhost:10.0", "h" * 4096 + ":10", "\U0001f600" * 4096 + ":1")


def _linux(env: dict[str, str]) -> desktop_session.SessionInfo:
    return session_mod.detect_linux({**BUS, **env}, uinput=True)


def _status(platform: str, choice: str, session: desktop_session.SessionInfo) -> dict[str, Any]:
    return setup.build_status(
        platform=platform,
        choice=choice,
        keystone_enabled=True,
        locked=False,
        install_state=INSTALLED,
        install_progress={},
        session=session,
        progress=dict(VERIFIED),
    )


# ---------------------------------------------------------------------------
# The removal line
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("platform", "session"),
    [
        pytest.param(PLATFORM_LINUX, _linux({"DISPLAY": ":0"}), id="linux"),
        pytest.param(PLATFORM_WINDOWS, desktop_session.detect_windows(1), id="windows"),
    ],
)
def test_the_upstream_driver_says_it_is_leaving_and_how_to_move_off_it(
    platform: str, session: desktop_session.SessionInfo
) -> None:
    doc = _status(platform, DRIVER_UPSTREAM, session)
    assert doc["state"] == setup.READY
    assert doc["limitations"][-1] == setup.LIMIT_UPSTREAM_RETIRING
    assert "removed" in setup.LIMIT_UPSTREAM_RETIRING
    assert "auto" in setup.LIMIT_UPSTREAM_RETIRING


def test_an_upstream_session_it_cannot_use_still_says_it_is_leaving() -> None:
    no_x = _linux({"WAYLAND_DISPLAY": "wayland-0"})
    doc = _status(PLATFORM_LINUX, DRIVER_UPSTREAM, no_x)
    assert doc["state"] == setup.UNSUPPORTED
    # The session's own reason is the problem, shown once; the removal line stays.
    assert doc["problem"]["message"] == no_x.limitations[0]
    assert doc["limitations"] == [setup.LIMIT_UPSTREAM_RETIRING]


@pytest.mark.parametrize(
    ("platform", "choice"),
    [
        (PLATFORM_LINUX, DRIVER_AUTO),
        (PLATFORM_LINUX, DRIVER_NATIVE),
        (PLATFORM_WINDOWS, DRIVER_AUTO),
        (PLATFORM_MACOS, DRIVER_AUTO),
        # Not offered there: its reason says it is leaving instead.
        (PLATFORM_MACOS, DRIVER_UPSTREAM),
    ],
)
def test_no_other_driver_choice_carries_the_removal_line(platform: str, choice: str) -> None:
    sessions = {
        PLATFORM_LINUX: _linux({"DISPLAY": ":0"}),
        PLATFORM_WINDOWS: desktop_session.detect_windows(1),
        PLATFORM_MACOS: desktop_session.SessionInfo(
            kind=desktop_session.KIND_AQUA, detail="desktop", supported=True
        ),
    }
    doc = _status(platform, choice, sessions[platform])
    assert setup.LIMIT_UPSTREAM_RETIRING not in doc["limitations"]


def test_the_macos_reason_names_the_removal_and_the_built_in_driver() -> None:
    reason = backend_mod.MACOS_UPSTREAM_REASON
    assert "not offered on macOS" in reason
    assert "yet" not in reason.split()
    assert "removed" in reason
    assert "auto or native" in reason


# ---------------------------------------------------------------------------
# The session classes the built-in driver refuses or only observes
# ---------------------------------------------------------------------------


def _builtin_lines(info: desktop_session.SessionInfo) -> list[str]:
    return [
        line
        for line in info.limitations
        if line.startswith(session_mod.LIMIT_BUILTIN_REFUSES)
        or line == session_mod.LIMIT_BUILTIN_OBSERVES
    ]


@pytest.mark.parametrize(
    ("env", "refused"),
    [
        pytest.param({"DISPLAY": ":0"}, "", id="local-display"),
        pytest.param({"DISPLAY": ":0", "WAYLAND_DISPLAY": "w"}, "", id="route-wx"),
        # Route wa: the built-in driver reads it, so it is no refusal here.
        pytest.param({"WAYLAND_DISPLAY": "w"}, "", id="route-wa"),
        pytest.param({}, ls.R_NO_DISPLAY, id="no-display"),
        # The cause alone: its reader is on the open-source driver already.
        pytest.param(
            {"DISPLAY": "localhost:10.0"},
            ls._TCP_CAUSE.format(display="localhost:10.0"),
            id="tcp",
        ),
    ],
)
def test_env_refusal_is_the_built_in_drivers_own_reason_from_the_environment(
    env: dict[str, str], refused: str
) -> None:
    assert ls.env_refusal(env) == refused


def test_a_plain_x11_session_gets_no_built_in_driver_line() -> None:
    info = _linux({"DISPLAY": ":0"})
    assert info.supported and _builtin_lines(info) == []


@pytest.mark.parametrize(
    ("env", "reason"),
    [
        pytest.param({"DISPLAY": "localhost:10.0"}, ls._TCP_CAUSE, id="tcp"),
        pytest.param({"DISPLAY": "/tmp/.X11-unix/X0"}, ls._PATH_CAUSE, id="socket-path"),
        pytest.param(
            {"DISPLAY": "localhost:10.0", "WAYLAND_DISPLAY": "wayland-0"},
            ls._TCP_CAUSE,
            id="tcp-under-wayland",
        ),
    ],
)
def test_a_display_the_built_in_driver_refuses_says_so_with_its_reason(
    env: dict[str, str], reason: str
) -> None:
    # An ssh -Y display is a TCP one: the open-source driver uses it, the built-in
    # one does not, so the line repeats the built-in driver's own reason.
    info = _linux(env)
    assert info.supported
    shown = reason.format(display=ls._shown(env["DISPLAY"]))
    assert _builtin_lines(info) == [session_mod.LIMIT_BUILTIN_REFUSES + shown]
    assert info.limitations[-1] == session_mod.LIMIT_BUILTIN_REFUSES + shown


@pytest.mark.parametrize(
    "display", ["localhost:10.0", "/tmp/.X11-unix/X0"], ids=["tcp", "socket-path"]
)
def test_linux_auto_refusing_a_display_the_open_source_driver_takes_names_the_way_back(
    display: str, tmp_path: Path
) -> None:
    # Linux auto moved this session from the open-source driver, which takes it, to
    # the built-in one, which refuses it from the environment alone: the refusal
    # names the way back. The open-source driver's own card repeats the built-in
    # driver's reason without it, since its reader is already on that driver.
    env = {**BUS, "DISPLAY": display}
    info = ls.setup_session_info(env, clock=lambda: 0.0, proc_root=str(tmp_path), uid=501)
    doc = _status(PLATFORM_LINUX, DRIVER_AUTO, info)
    assert doc["state"] == setup.UNSUPPORTED
    assert doc["problem"]["code"] == setup.PROBLEM_UNSUPPORTED_SESSION
    assert '"driver": "upstream" in computer_use.json' in doc["problem"]["message"]
    assert not [line for line in _linux(env).limitations if '"driver": "upstream"' in line]


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"}, id="wayland-display"),
        pytest.param({"DISPLAY": ":1", "XDG_SESSION_TYPE": "wayland"}, id="session-type"),
    ],
)
def test_a_wayland_session_with_a_display_says_the_built_in_driver_only_observes(
    env: dict[str, str],
) -> None:
    # Xwayland apps, or a nested X server started with the Wayland variables: the
    # built-in driver reads them and sends them no raw input.
    info = _linux(env)
    assert info.supported
    assert _builtin_lines(info) == [session_mod.LIMIT_BUILTIN_OBSERVES]
    assert info.limitations[-1] == session_mod.LIMIT_BUILTIN_OBSERVES


def test_a_wayland_session_with_no_display_gets_no_built_in_driver_line() -> None:
    # The open-source driver refuses it; the built-in one reads it, so nothing is lost.
    info = _linux({"WAYLAND_DISPLAY": "wayland-0"})
    assert not info.supported and _builtin_lines(info) == []


def test_reading_the_session_classes_opens_no_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoSocket:
        def __init__(self, *args: object, **kwargs: object) -> None:
            raise AssertionError("a status read opened a socket")

    envs = (
        {"DISPLAY": ":0"},
        {"DISPLAY": "localhost:10.0"},
        {"DISPLAY": ":0", "WAYLAND_DISPLAY": "wayland-0"},
    )
    monkeypatch.setattr(socket, "socket", NoSocket)
    infos = [_linux(env) for env in envs]
    assert [len(_builtin_lines(info)) for info in infos] == [0, 1, 1]


@pytest.mark.parametrize("display", DISPLAYS, ids=["tcp", "long-host", "escaped-host"])
@pytest.mark.parametrize("wayland", [False, True], ids=["x11", "wayland"])
def test_every_retirement_text_fits_the_dashboard_cap(display: str, wayland: bool) -> None:
    env = {"DISPLAY": display, **({"WAYLAND_DISPLAY": "wayland-0"} if wayland else {})}
    lines = _builtin_lines(_linux(env))
    assert lines
    texts = [
        *lines,
        session_mod.LIMIT_BUILTIN_OBSERVES,
        setup.LIMIT_UPSTREAM_RETIRING,
        backend_mod.MACOS_UPSTREAM_REASON,
    ]
    assert all(len(text) <= MAX_TEXT for text in texts), [len(text) for text in texts]


# ---------------------------------------------------------------------------
# What the guide and the skill say about the two drivers
# ---------------------------------------------------------------------------

_PACKAGE = Path(backend_mod.__file__).resolve().parents[1]
_GUIDE = _PACKAGE / "docs" / "computer-use.md"
_SKILL = _PACKAGE / "builtin_skills" / "computer-use"


def _flat(text: str) -> str:
    return " ".join(text.replace("**", "").split())


def _bullets(text: str) -> list[str]:
    """Each top-level ``- `` bullet of *text*, its wrapped lines joined."""
    bullets: list[str] = []
    for line in text.splitlines():
        if line.startswith("- "):
            bullets.append(line[2:])
        elif bullets and line.startswith("  "):
            bullets[-1] += " " + line
    return [_flat(bullet) for bullet in bullets]


def test_the_guide_counts_the_way_back_from_no_release() -> None:
    # The guide ships unchanged in every release that keeps the way back, so a
    # window counted from "this release" would move with it.
    guide = _flat(_GUIDE.read_text(encoding="utf-8"))
    assert "this release" not in guide
    assert guide.count("until a coming release removes it") == 2


def test_the_skill_names_where_the_driver_is_chosen_and_what_linux_drives() -> None:
    # Settings has no driver picker: the keystone's `driver` key is the choice. The
    # description names the Linux reach the agent instructions name.
    from kiro_crew.mcp_instructions import COMPUTER

    core = (_SKILL / "SKILL.md").read_text(encoding="utf-8")
    reach = "Linux (X11, and a Wayland desktop by element only)"
    assert reach in COMPUTER and reach in core.split("\n---", 1)[0]
    assert "chosen in Settings" not in _flat(core)
    assert "chosen in `computer_use.json`" in _flat(core)


def test_the_linux_reference_keeps_the_open_source_drivers_limits_to_it() -> None:
    # The model reads this before acting on Linux, where the built-in driver is the
    # default: the missing input device and foreground route limit only the other.
    bullets = _bullets((_SKILL / "references" / "linux.md").read_text(encoding="utf-8"))
    assert bullets[0].startswith("Linux: with the built-in Linux driver (the default)")
    limited = [b for b in bullets if "virtual input device" in b or "foreground route" in b]
    assert limited and all(b.startswith("Open-source driver on Linux:") for b in limited)
