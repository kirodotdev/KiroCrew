"""Launching an app through the built-in Linux driver's ``launch_app``.

The launched window is found by the program file it runs, never by a name or a
title another window copies; the launch waits a bounded time for the new window's
tree, and the app starts with the desktop allowlist alone. Each test drives the
real :class:`LinuxBackend` through the fakes of ``test_computer_use_linux_driver.py``
(its :class:`Desk`).
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_computer_use_linux_driver import (
    BUS,
    CALC_CLASS,
    CALC_PID,
    DISPLAY,
    FRAME,
    NO_IMAGE,
    Desk,
    add_calc,
    add_fixture,
    make_desk,
)

from kiro_crew.computer_use import atspi_tree as at
from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use import linux_driver as ld
from kiro_crew.computer_use.types import ERR_LAUNCH_ALREADY_RUNNING, AppRef, NoSuchLaunchTarget


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    world = Desk(tmp_path)
    yield world
    world.close()


TARGET = "/usr/bin/gnome-calculator\0gnome-calculator"


@pytest.fixture
def launcher(monkeypatch: pytest.MonkeyPatch, desk: Desk) -> list[tuple[str, dict[str, str]]]:
    """The catalog resolves Calculator, and a spawn maps its window at once."""
    spawned: list[tuple[str, dict[str, str]]] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        spawned.append((target, env))
        add_calc(desk.display)

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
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

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app(
        "calculator", refuse_launched=lambda app: judged.append(app) or None
    )
    assert result.ok, result.text
    assert result.app is not None
    assert (result.app.pid, result.app.bundle_id) == (CALC_PID, "gnome-calculator")
    assert [a.pid for a in judged] == [CALC_PID]
    ((target, env),) = spawned
    assert target == TARGET
    assert env["PATH"] == launch_linux.SYSTEM_PATH
    assert env["DISPLAY"] == DISPLAY
    assert "GATEWAY_TOKEN" not in env
    assert len(desk.servers) == 1
    desk.assert_x_closed()


@pytest.mark.parametrize(
    ("target", "browser"),
    [
        ("/opt/google/chrome/google-chrome\0google-chrome\0--force-renderer-accessibility", True),
        ("/usr/bin/env\0env\0-C\0/opt/chromium\0./chromium", False),
        ("/usr/lib/firefox/firefox\0firefox", True),
        ("/usr/lib/firefox-esr/firefox-esr\0/usr/lib/firefox-esr/firefox-esr", True),
        ("/usr/bin/env\0env\0BAMF_DESKTOP_FILE_HINT=/x\0/snap/bin/firefox", True),
        ("/opt/thunderbird/thunderbird\0thunderbird", True),
        ("/usr/share/code/code\0/usr/share/code/code", False),
        ("/usr/bin/flatpak\0flatpak\0run\0org.mozilla.firefox", False),
        ("/usr/bin/gedit\0gedit", False),
    ],
    ids="chrome unclear firefox esr env thunderbird electron flatpak gedit".split(),
)
def test_a_launched_app_is_told_to_publish_on_a_desktop_with_accessibility_off(
    target: str, browser: bool, desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    spawned: list[dict[str, str]] = []

    def spawn(t: str, env: dict[str, str]) -> None:
        spawned.append(env)
        raise OSError("nothing starts, so there is no window to wait for")

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (target, "App"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    desk.backend.launch_app("app")
    (env,) = spawned
    assert env.get("QT_LINUX_ACCESSIBILITY_ALWAYS_ON") == "1"
    assert env.get("GNOME_ACCESSIBILITY") == ("1" if browser else None)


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

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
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
    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", lambda t, e: add_calc(desk.display))
    result = desk.backend.launch_app("calculator")
    assert result.ok, result.text
    assert polls == [ld.LAUNCH_TREE_POLL_SECS] * 3
    assert desk.backend.snapshot(desk.app, NO_IMAGE).ok


def test_launch_of_an_app_with_no_tree_waits_a_bounded_time_and_still_succeeds(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    desk.bus.node(BUS, at.ROOT_PATH).children = []
    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", lambda t, e: add_calc(desk.display))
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

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app("calculator")
    assert result.ok, result.text
    assert [env.get("GSK_RENDERER") for env in envs] == ["cairo"]


def test_a_launched_app_starts_with_its_accessibility_bridge_on(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A gateway a host built on Chromium starts inherits NO_AT_BRIDGE=1; an app that
    # inherited it in turn would publish no tree.
    desk = make_desk(tmp_path, request, calc=False)
    desk.env["NO_AT_BRIDGE"] = "1"
    envs: list[dict[str, str]] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        envs.append(env)
        add_calc(desk.display)

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app("calculator")
    assert result.ok, result.text
    assert [("NO_AT_BRIDGE" in env, env["DISPLAY"]) for env in envs] == [(False, DISPLAY)]


def test_launch_returns_the_launched_window_refusal(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", lambda t, e: add_calc(desk.display))
    result = desk.backend.launch_app("calculator", refuse_launched=lambda app: "denied title")
    assert (result.ok, result.text) == (False, "denied title")


def test_launch_refuses_a_second_copy(
    desk: Desk, launcher: list[tuple[str, dict[str, str]]]
) -> None:
    result = desk.backend.launch_app("calculator")
    assert not result.ok
    assert result.text == (
        f"{ERR_LAUNCH_ALREADY_RUNNING.format(app='Calculator', title='Calculator')} "
        "Call computer_get_state to read it"
    )
    assert launcher == []


def test_launch_checks_the_resolved_identity_before_spawning(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    spawned: list[str] = []
    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", lambda t, e: spawned.append(t))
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

    monkeypatch.setattr(launch_linux, "resolve_target", resolve)
    result = desk.backend.launch_app("gimp")
    assert not result.ok
    assert "gimp" in result.text
