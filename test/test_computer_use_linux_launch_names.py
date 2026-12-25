"""A Linux launch finds the window of a program its entry calls by a link.

An entry can name its program by an alternatives link (``gvim`` is
``/usr/bin/vim.gtk3``), and the process then reports the file it runs, not the
link. Each test drives the real :class:`LinuxBackend` through the fakes of
``test_computer_use_linux_driver.py`` (its :class:`Desk`).
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from test_computer_use_linux_driver import (
    FIXTURE_PID,
    SYSTEM_PROGRAMS,
    Desk,
    add_fixture,
    make_desk,
)

from kiro_crew.computer_use import backend as cu_backend
from kiro_crew.computer_use import launch_linux
from kiro_crew.computer_use.driver_runtime import backend as cua_backend
from kiro_crew.computer_use.driver_runtime.pin import OS_LINUX
from kiro_crew.computer_use.types import ERR_LAUNCH_ALREADY_RUNNING, AppRef

VIM = 0x00C00002
VIM_PID = 3404
VIM_EXE = "/usr/bin/vim.gtk3"
GVIM_TARGET = f"{VIM_EXE}\0gvim\0-f"


@pytest.fixture(autouse=True)
def _no_flatpak(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    _floor_monkeypatch.setattr(launch_linux, "flatpak_app_id", lambda pid, **_kw: "")


def gvim_desk(tmp_path: Path, request: pytest.FixtureRequest) -> Desk:
    desk = make_desk(tmp_path, request, calc=False, procs=((VIM_PID, "vim.gtk3", VIM_EXE),))
    trusted = SYSTEM_PROGRAMS | {VIM_EXE}
    desk.backend._exe_trusted = lambda link: os.readlink(link) in trusted
    return desk


def add_gvim(desk: Desk) -> None:
    desk.display.add_window(
        VIM,
        net_wm_name="[No Name] - GVIM",
        wm_class=("gvim", "Gvim"),
        x=0,
        y=0,
        width=300,
        height=200,
    )
    desk.display.set_client_pids(VIM, VIM_PID)


def test_launch_finds_the_window_of_a_program_its_entry_calls_by_a_link(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = gvim_desk(tmp_path, request)
    spawned: list[str] = []

    def spawn(target: str, env: dict[str, str]) -> None:
        spawned.append(target)
        add_gvim(desk)

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (GVIM_TARGET, "GVim"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    result = desk.backend.launch_app("gvim")
    assert result.ok, result.text
    assert result.app is not None
    assert (result.app.pid, result.app.window_id) == (VIM_PID, VIM)
    assert spawned == [GVIM_TARGET]


def test_launch_refuses_a_second_copy_of_a_program_its_entry_calls_by_a_link(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = gvim_desk(tmp_path, request)
    add_gvim(desk)
    spawned: list[str] = []
    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (GVIM_TARGET, "GVim"))
    monkeypatch.setattr(launch_linux, "spawn_detached", lambda t, e: spawned.append(t))
    result = desk.backend.launch_app("gvim")
    assert (result.ok, result.text) == (
        False,
        f"{ERR_LAUNCH_ALREADY_RUNNING.format(app='GVim', title='[No Name] - GVIM')} "
        "Call computer_get_state to read it",
    )
    assert spawned == []


@pytest.mark.parametrize(
    ("target", "name"),
    [
        (GVIM_TARGET, "vim.gtk3"),
        ("/usr/bin/gnome-calculator\0gnome-calculator", "gnome-calculator"),
        ("/usr/bin/env\0env\0GDK_BACKEND=x11\0gvim", ""),
        ("/usr/bin/snap\0snap\0run\0firefox", ""),
        ("/usr/bin/flatpak\0flatpak\0run\0org.gnome.Calculator", ""),
        ("/usr/bin/vim.gtk3", ""),
        ("", ""),
    ],
)
def test_only_a_direct_launch_adds_the_executed_file_name(target: str, name: str) -> None:
    assert launch_linux.executed_name(target) == name


# -- scripts: /proc names the interpreter, so the command line names the app ------

PYTHON = "/usr/bin/python3.12"
FOO = "/usr/share/foo/foo.py"
#: What ``Exec=python3 /usr/share/foo/foo.py %F`` resolves to.
FOO_TARGET = f"{PYTHON}\0python3\0{FOO}"


def run_as(proc_root: str, pid: int, *argv: str) -> None:
    """Give *pid* the command line *argv*."""
    (Path(proc_root) / str(pid) / "cmdline").write_bytes(
        b"".join(os.fsencode(a) + b"\0" for a in argv)
    )


def shebang_target(tmp_path: Path, line: str = "#!/usr/bin/python3.12 -Es") -> str:
    """What an entry whose program is a ``#!`` file resolves to."""
    program = tmp_path / "distro"
    program.write_text(f"{line}\nimport app\n", encoding="utf-8")
    return f"{program}\0{program}"


def launch(desk: Desk, target: str, monkeypatch: pytest.MonkeyPatch, *argv: str):  # type: ignore[no-untyped-def]
    """Launch *target*; the start opens the fixture window as *argv*, when given."""
    spawned: list[str] = []

    def spawn(started: str, env: dict[str, str]) -> None:
        spawned.append(started)
        if argv:
            run_as(desk.proc_root, FIXTURE_PID, *argv)
            add_fixture(desk.display)

    monkeypatch.setattr(launch_linux, "resolve_target", lambda query: (target, "Foo Viewer"))
    monkeypatch.setattr(launch_linux, "spawn_detached", spawn)
    # One look after the start, not the 30 s wait: the fake window is up at once.
    monkeypatch.setattr(cu_backend, "await_launched_window", lambda find, **kw: (find(), 0.0))
    return desk.backend.launch_app("foo viewer"), spawned


def test_a_shebang_program_is_found_when_launched_and_when_running(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    target = shebang_target(tmp_path)
    script = target.split("\0")[0]
    first, spawned = launch(desk, target, monkeypatch, PYTHON, "-Es", script)
    assert first.ok and first.app is not None, first.text
    assert (first.app.pid, spawned) == (FIXTURE_PID, [target])
    second, spawned = launch(desk, target, monkeypatch)
    assert not second.ok and "already has a window" in second.text
    assert spawned == []


@pytest.mark.parametrize(
    "apps", [[FOO, f"/usr/bin/meld\0{FOO}"], ["app.py", "app.py"], ["-m\0foo", "foo"]]
)
def test_an_interpreter_entry_never_takes_another_apps_window(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, apps: list[str]
) -> None:
    entry, other = apps  # The same relative name can be another folder's app.
    desk = make_desk(tmp_path, request, calc=False)
    add_fixture(desk.display, title="Meld - unrelated app")
    run_as(desk.proc_root, FIXTURE_PID, "python3", *other.split("\0"))
    target = f"{PYTHON}\0python3\0{entry}"
    result, spawned = launch(desk, target, monkeypatch)
    assert result.ok and result.app is None, result.text
    assert spawned == [target]


def test_an_interpreter_entry_finds_its_own_running_script(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    add_fixture(desk.display)
    run_as(desk.proc_root, FIXTURE_PID, "python3", "-u", FOO, "/tmp/doc")
    result, spawned = launch(desk, FOO_TARGET, monkeypatch)
    assert not result.ok and "already has a window" in result.text
    assert spawned == []


def test_a_script_run_by_a_program_the_user_wrote_is_not_the_launched_app(
    tmp_path: Path, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk = make_desk(tmp_path, request, calc=False)
    desk.backend._exe_trusted = lambda link: False
    add_fixture(desk.display)
    run_as(desk.proc_root, FIXTURE_PID, "python3", FOO)
    result, spawned = launch(desk, FOO_TARGET, monkeypatch)
    assert result.ok and result.app is None
    assert spawned == [FOO_TARGET]


@pytest.mark.parametrize(
    ("target", "word"),
    [
        (FOO_TARGET, FOO),
        (f"{PYTHON}\0python3\0--check-hash-based-pycs\0default\0{FOO}", FOO),
        ("/usr/lib/jvm/bin/java\0java\0-Xmx1g\0-jar\0/usr/share/a/a.jar", "/usr/share/a/a.jar"),
        (f"/usr/bin/env\0env\0GDK_BACKEND=x11\0python3.13t\0{FOO}", FOO),
        ("/usr/bin/node\0nodejs\0-r\0/lib/gui.js\0/opt/a.js", "/opt/a.js"),
    ],
)
def test_an_interpreter_entry_is_known_by_what_it_runs(target: str, word: str) -> None:
    who = launch_linux.target_identity(target, "App")
    assert who.script is not None and who.script.interpreter_led
    assert word in who.script.words
    # The policy still judges the name it judged before.
    assert who.as_app_ref().bundle_id == who.key == launch_linux.launch_key(target.split("\0")[1:])


@pytest.mark.parametrize(
    "argv",
    "node|node --unlisted v /a|node -pe 1 /a|node --eval=1 /a|java -cp /a.jar Main|gjs -c 1 /a"
    "|java --module=m/M /a|perl -ne 1 /a|ruby -e 1 /a|python3 -Ima /a|python3-dbg - /a".split("|"),
)
def test_an_interpreter_entry_whose_script_is_unclear_matches_nothing(argv: str) -> None:
    script = launch_linux.launched_script("\0".join(["/usr/bin/program", *argv.split()]))
    assert script is not None and script.interpreter_led and not script.words


@pytest.mark.parametrize(
    "target",
    # The last: a "#!" file that env runs and resolve_program refuses is not read.
    ["env\0env", "{d}/absent\0prog", "{d}/flatpak\0flatpak\0run\0a.B", "", "env\0env\0{d}/distro"],
)
def test_a_launch_with_no_script_names_none(tmp_path: Path, target: str) -> None:
    shebang_target(tmp_path)
    (tmp_path / "flatpak").write_text("a binary", encoding="utf-8")
    assert launch_linux.launched_script(target.format(d=tmp_path)) is None


@pytest.mark.parametrize(
    ("line", "interpreter"),
    [
        ("#!/opt/kc/python3 -Es", "python3"),
        ("#! /usr/bin/env kc-interpreter", "kc-interpreter"),
        ("#!/usr/bin/env -S kc-interpreter -u", "kc-interpreter"),
        ("#!/usr/bin/env", None),
        ("#!", None),
        ("\x7fELF", None),
    ],
)
def test_the_interpreter_is_read_from_the_shebang_line(
    tmp_path: Path, line: str, interpreter: str | None
) -> None:
    script = launch_linux.launched_script(shebang_target(tmp_path, line))
    if interpreter is None:
        assert script is None
    else:
        assert script is not None and not script.interpreter_led
        assert interpreter in script.interpreters


@pytest.mark.parametrize(
    ("exe", "argv", "runs"),
    [
        (PYTHON, ("python3", "--", FOO), True),
        (PYTHON, ("python3", "--", "-u", FOO), False),  # It runs a script named -u.
        (PYTHON, ("python3", "-midlelib", FOO), False),  # IDLE with the script open.
        (PYTHON, ("python3", "--check-hash-based-pycs", "default", FOO), True),
        (PYTHON, ("python3", "--check-hash-based-pycs", "default", "/usr/bin/meld"), False),
        (PYTHON, None, False),
        ("/usr/bin/vim.gtk3", ("gvim", FOO), False),  # An editor with the script open.
    ],
)
def test_a_process_runs_the_script_only_through_its_interpreter(
    tmp_path: Path, exe: str, argv: tuple[str, ...] | None, runs: bool
) -> None:
    (tmp_path / "7").mkdir()
    os.symlink(exe, tmp_path / "7" / "exe")
    if argv is not None:
        run_as(str(tmp_path), 7, *argv)
    script = launch_linux.launched_script(FOO_TARGET)
    assert launch_linux.runs_script(script, 7, proc_root=str(tmp_path)) is runs


@pytest.mark.parametrize(("running", "trusted"), [(True, True), (False, True), (True, False)])
def test_the_downloaded_driver_knows_a_script_the_same_way(
    monkeypatch: pytest.MonkeyPatch, running: bool, trusted: bool
) -> None:
    app = AppRef(name="python3", pid=7, bundle_id="python3", window_id=1, window_title="Foo")
    backend = cua_backend.CuaBackend(os_id=OS_LINUX)
    monkeypatch.setattr(backend, "_windows", lambda: [app])
    monkeypatch.setattr(launch_linux, "runs_script", lambda script, pid: running)
    monkeypatch.setattr(cua_backend, "exe_is_trusted", lambda link: trusted)
    found = backend._find_launched(launch_linux.target_identity(FOO_TARGET, "Foo Viewer"))
    assert found == (app if running and trusted else None)
