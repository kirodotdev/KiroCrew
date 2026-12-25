"""A Linux launch also finds its window by the session its own start created.

``spawn_detached`` starts an app in a new session, and every process the app runs
stays in it, so a wrapper that execs a program with another name, or an entry that
runs a module, is still the launched app. Only this launch's own start counts: the
lookup before the start, and a session whose leader is gone, match by name only.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from test_computer_use_linux_driver import SYSTEM_PROGRAMS, Desk, make_desk

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use.driver_runtime import backend as cua_backend
from kiro_crew.computer_use.driver_runtime.pin import OS_LINUX
from kiro_crew.computer_use.types import AppRef, LaunchScript

OFFICE = 0x00D00002
OFFICE_PID = 4100
OFFICE_EXE = "/usr/lib/libreoffice/program/soffice.bin"
OTHER = 0x00D00003
OTHER_PID = 4200
OTHER_EXE = "/usr/bin/gedit"
# A ``#!/bin/sh`` wrapper: the process it execs reports soffice.bin, so no name matches.
WRAPPER_TARGET = "/usr/bin/libreoffice\0libreoffice"
WRAPPER = LaunchScript(words=frozenset({"/usr/bin/libreoffice"}), interpreters=frozenset({"sh"}))
# A program run directly: its own name finds it, so the session is never asked.
PROGRAM_TARGET = "/usr/bin/gnome-calculator\0gnome-calculator"
STARTED = 9000
#: A clock reading past the window wait (the start reads 0).
END_OF_WAIT = 1000.0


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")
    # The wrapper is not read from the host, so a host without (or with) one is the same.
    _floor_monkeypatch.setattr(
        launch_linux,
        "launched_script",
        lambda target: WRAPPER if target == WRAPPER_TARGET else None,
    )
    # One look after the start, not the 30 s wait: the fake window is up at once. The
    # session is asked only in the wait's last poll, so that one look is the last.
    _floor_monkeypatch.setattr(
        cu_backend, "await_launched_window", lambda find, **kw: (find(), 0.0)
    )
    ticks = iter([0.0])
    _floor_monkeypatch.setattr(launch_linux, "_monotonic", lambda: next(ticks, END_OF_WAIT))


def write_stat(proc_root: str, pid: int, session: int, started: int, comm: str = "soffice.bin"):
    """``/proc/<pid>/stat``: fields 3 to 22, the session at 6 and the start time at 22."""
    after = ["S", "1", str(pid), str(session)] + ["0"] * 15 + [str(started), "0", "0"]
    path = Path(proc_root) / str(pid) / "stat"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{pid} ({comm}) " + " ".join(after) + "\n", encoding="ascii")


def office_desk(tmp_path: Path, request: pytest.FixtureRequest) -> Desk:
    desk = make_desk(
        tmp_path,
        request,
        calc=False,
        procs=((OFFICE_PID, "soffice.bin", OFFICE_EXE), (OTHER_PID, "gedit", OTHER_EXE)),
    )
    trusted = SYSTEM_PROGRAMS | {OFFICE_EXE, OTHER_EXE}
    desk.backend._exe_trusted = lambda link: os.readlink(link) in trusted
    write_stat(desk.proc_root, OFFICE_PID, OFFICE_PID, STARTED)
    write_stat(desk.proc_root, OTHER_PID, OTHER_PID, STARTED, comm="gedit")
    return desk


def add_window(desk: Desk, window: int, pid: int, title: str) -> None:
    # With no window manager the listing keeps only a root child with a WM_CLASS. A launch
    # is never matched by WM_CLASS, so every window here carries the same one.
    desk.display.add_window(
        window,
        net_wm_name=title,
        wm_class=("libreoffice", "libreoffice-writer"),
        x=0,
        y=0,
        width=300,
        height=200,
    )
    desk.display.set_client_pids(window, pid)


def test_the_window_of_an_app_a_wrapper_execs_is_found_by_its_session(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = office_desk(tmp_path, request)
    spawned: list[str] = []

    def spawn(target: str, env: dict[str, str]) -> int:
        spawned.append(target)
        add_window(desk, OFFICE, OFFICE_PID, "Untitled 1 - LibreOffice")
        return OFFICE_PID

    monkeypatch.setattr(launch_linux, "resolve_target", lambda q: (WRAPPER_TARGET, "LibreOffice"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app("libreoffice")
    assert result.ok, result.text
    assert result.app is not None and (result.app.pid, result.app.window_id) == (
        OFFICE_PID,
        OFFICE,
    )
    assert spawned == [WRAPPER_TARGET]


def test_a_window_in_another_session_is_not_taken_for_the_launch(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = office_desk(tmp_path, request)

    def spawn(target: str, env: dict[str, str]) -> int:
        add_window(desk, OTHER, OTHER_PID, "Untitled 1 - gedit")
        return OFFICE_PID

    monkeypatch.setattr(launch_linux, "resolve_target", lambda q: (WRAPPER_TARGET, "LibreOffice"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app("libreoffice")
    assert result.ok, result.text
    assert result.app is None


def test_a_program_its_name_can_find_is_never_found_by_session(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The session is asked only for a launch no name or script may find."""
    desk = office_desk(tmp_path, request)

    def spawn(target: str, env: dict[str, str]) -> int:
        add_window(desk, OFFICE, OFFICE_PID, "Untitled 1 - LibreOffice")
        return OFFICE_PID

    monkeypatch.setattr(launch_linux, "resolve_target", lambda q: (PROGRAM_TARGET, "Calculator"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app("calculator")
    assert result.ok, result.text
    assert result.app is None


def test_a_running_copy_from_an_earlier_start_is_not_found_by_session(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only this call's start counts, so the lookup before it is by name, as before."""
    desk = office_desk(tmp_path, request)
    add_window(desk, OFFICE, OFFICE_PID, "Untitled 1 - LibreOffice")
    spawned: list[str] = []

    def spawn(target: str, env: dict[str, str]) -> int:
        spawned.append(target)
        return OFFICE_PID

    monkeypatch.setattr(launch_linux, "resolve_target", lambda q: (WRAPPER_TARGET, "LibreOffice"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app("libreoffice")
    assert result.ok, result.text
    # The copy already up was not taken as running, so this call started one, and the
    # wait after that start then found the window by the session the start led.
    assert spawned == [WRAPPER_TARGET]
    assert result.app is not None and result.app.pid == OFFICE_PID


@pytest.mark.parametrize(
    ("script", "only"),
    [
        (None, False),
        (WRAPPER, True),
        (
            LaunchScript(
                words=frozenset(), interpreters=frozenset({"python3"}), interpreter_led=True
            ),
            True,
        ),
        (
            LaunchScript(
                words=frozenset({"/usr/share/foo/foo.py"}),
                interpreters=frozenset({"python3"}),
                interpreter_led=True,
            ),
            False,
        ),
        (
            LaunchScript(words=frozenset({"/usr/bin/foo"}), interpreters=frozenset({"python3"})),
            False,
        ),
    ],
)
def test_only_a_launch_no_name_or_script_may_find_asks_the_session(
    script: LaunchScript | None, only: bool
) -> None:
    assert launch_linux.identified_only_by_session(script) is only


def test_a_session_whose_leader_is_gone_or_replaced_matches_nothing(tmp_path: Path) -> None:
    root = str(tmp_path)
    write_stat(root, 100, 100, STARTED)
    write_stat(root, 200, 100, STARTED + 5, comm="child) (x")
    session = launch_linux.spawned_session(100, proc_root=root)
    assert session == (100, STARTED)
    assert launch_linux.in_spawned_session(200, [session], proc_root=root)
    assert not launch_linux.in_spawned_session(200, [], proc_root=root)
    write_stat(root, 100, 100, STARTED + 1)  # the number now names a later process
    assert not launch_linux.in_spawned_session(200, [session], proc_root=root)
    os.remove(Path(root) / "100" / "stat")  # the leader is gone
    assert not launch_linux.in_spawned_session(200, [session], proc_root=root)


def test_a_process_that_leads_no_session_of_its_own_is_not_recorded(tmp_path: Path) -> None:
    write_stat(str(tmp_path), 300, 1, STARTED)
    assert launch_linux.spawned_session(300, proc_root=str(tmp_path)) is None
    assert launch_linux.spawned_session(301, proc_root=str(tmp_path)) is None


@pytest.mark.parametrize(("in_session", "trusted"), [(True, True), (False, True), (True, False)])
def test_the_downloaded_driver_finds_its_launch_by_session_the_same_way(
    monkeypatch: pytest.MonkeyPatch, in_session: bool, trusted: bool
) -> None:
    app = AppRef(name="soffice.bin", pid=7, bundle_id="soffice.bin", window_id=1, window_title="LO")
    backend = cua_backend.CuaBackend(os_id=OS_LINUX)
    sessions = [(7, STARTED)]
    monkeypatch.setattr(backend, "_windows", lambda: [app])
    monkeypatch.setattr(backend, "_exe_name", lambda pid: "soffice.bin")
    monkeypatch.setattr(
        launch_linux, "in_spawned_session", lambda pid, got: in_session and got == sessions
    )
    monkeypatch.setattr(cua_backend, "exe_is_trusted", lambda link: trusted)
    monkeypatch.setattr(launch_linux, "runs_script", lambda script, pid: False)
    monkeypatch.setattr(launch_linux, "launched_script", lambda target: WRAPPER)
    who = launch_linux.target_identity(WRAPPER_TARGET, "LibreOffice")
    assert backend._find_launched(who) is None
    assert backend._find_launched(who, sessions) is None  # no start time: not asked
    monkeypatch.setattr(launch_linux, "_monotonic", lambda: 0.0)
    assert backend._find_launched(who, sessions, 0.0) is None  # the wait is not over
    monkeypatch.setattr(launch_linux, "_monotonic", lambda: END_OF_WAIT)
    found = backend._find_launched(who, sessions, 0.0)
    assert found == (app if in_session and trusted else None)


def test_the_downloaded_driver_records_the_session_its_launch_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = AppRef(name="soffice.bin", pid=7, bundle_id="soffice.bin", window_id=1, window_title="LO")
    shown: list[AppRef] = []
    backend = cua_backend.CuaBackend(
        os_id=OS_LINUX,
        launcher={
            "resolve": lambda q: (WRAPPER_TARGET, "LibreOffice"),
            "identity": launch_linux.target_identity,
            "spawn": lambda target: shown.append(app) or 7,
        },
    )
    monkeypatch.setattr(backend, "_windows", lambda: list(shown))
    monkeypatch.setattr(backend, "_exe_name", lambda pid: "soffice.bin")
    monkeypatch.setattr(launch_linux, "spawned_session", lambda pid: (pid, STARTED))
    monkeypatch.setattr(
        launch_linux, "in_spawned_session", lambda pid, got: list(got) == [(7, STARTED)]
    )
    monkeypatch.setattr(cua_backend, "exe_is_trusted", lambda link: True)
    monkeypatch.setattr(launch_linux, "runs_script", lambda script, pid: False)
    result = backend.launch_app("libreoffice")
    assert result.ok, result.text
    assert result.app == app


def test_a_session_window_the_policy_refuses_is_left_out_not_refused(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Main reports no window for this launch; the session must not turn that into a refusal."""
    desk = office_desk(tmp_path, request)

    def spawn(target: str, env: dict[str, str]) -> int:
        add_window(desk, OFFICE, OFFICE_PID, "Untitled 1 - LibreOffice")
        return OFFICE_PID

    monkeypatch.setattr(launch_linux, "resolve_target", lambda q: (WRAPPER_TARGET, "LibreOffice"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app("libreoffice", refuse_launched=lambda app: "denied")
    assert result.ok, result.text
    assert result.app is None


def test_a_refused_process_is_dropped_whole_not_one_window_of_it(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The policy judges a process by the window that stands for it, as run_launch does."""
    from kiro_crew.computer_use import floors

    desk = office_desk(tmp_path, request)

    def spawn(target: str, env: dict[str, str]) -> int:
        add_window(desk, OFFICE, OFFICE_PID, "Denied")
        add_window(desk, OTHER, OFFICE_PID, "Allowed")
        return OFFICE_PID

    def stands_for(refs, **_kw):
        return next((r for r in refs if r.window_title == "Denied"), refs[0])

    monkeypatch.setattr(floors, "representative_window", stands_for)
    monkeypatch.setattr(launch_linux, "resolve_target", lambda q: (WRAPPER_TARGET, "LibreOffice"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    refuse = lambda app: "denied" if app.window_title == "Denied" else None  # noqa: E731
    result = desk.backend.launch_app("libreoffice", refuse_launched=refuse)
    assert result.ok, result.text
    assert result.app is None


def _win(pid: int, window: int) -> AppRef:
    return AppRef(name="x", pid=pid, bundle_id="x", window_id=window, window_title=str(window))


def test_the_leaders_own_window_stands_for_the_launch() -> None:
    """A browser the launched app opened is not taken for it by listing order."""
    leader, child, browser = _win(100, 1), _win(101, 2), _win(102, 3)
    assert launch_linux.launched_session_windows([browser, leader], {100}) == [leader]
    assert launch_linux.launched_session_windows([child], {100}) == [child]
    assert launch_linux.launched_session_windows([browser, child], {100}) == []
    assert launch_linux.launched_session_windows([], {100}) == []
