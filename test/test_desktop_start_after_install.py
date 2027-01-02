"""A gateway start made while a headless Windows desktop update installs.

The installer ends every program of the install, so that start leaves its place to a
script which starts the gateway once the install is over.
"""

import argparse
import json
import os
import sys

import pytest

from kiro_crew import (
    beacon,
    gateway_entry,
    platform_compat,
    session_pid,
    update_boot_apply,
    update_next_start,
)
from kiro_crew.platform import desktop_installer_update as desktop

_HELPER, _INSTALLER, _STARTER = 4242, 4343, 4444


@pytest.fixture
def after():
    from kiro_crew.platform import desktop_start_after_install

    return desktop_start_after_install


@pytest.fixture
def install(monkeypatch):
    """An install under way: its record, and which of its processes run."""
    alive = {_HELPER: 60.0}
    monkeypatch.setattr(platform_compat, "pid_exists", lambda pid: pid in alive)
    monkeypatch.setattr(session_pid, "_pid_age_seconds", alive.get)  # flake-ok: a fake process age
    monkeypatch.setattr(desktop, "headless_desktop_install", lambda: True)
    monkeypatch.setattr(desktop, "restart_argv", lambda: ("C:\\app\\python.exe", "-m", "kiro_crew"))
    monkeypatch.setattr(desktop, "encoded_script_argv", lambda script: [script])

    def record(**fields):
        path = desktop._result_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": "0.13.1", **fields}), encoding="utf-8-sig")

    record(phase="started", pid=_HELPER)
    return alive, record


def test_a_start_during_an_install_is_left_to_one_script(after, install):
    alive, _record = install
    scripts = []

    def spawn(argv, *, env):
        scripts.append(argv[0])
        alive[_STARTER] = 0.0
        return _STARTER

    assert after.leave_start_to_install(spawn=spawn) == _STARTER
    (script,) = scripts
    assert f"$WaitPids = @({_HELPER})" in script
    assert "'C:\\app\\python.exe','-m','kiro_crew'" in script
    assert update_next_start.handed_off(os.getpid()) is True
    # A supervisor that starts the gateway again: the script it left is still there.
    assert after.leave_start_to_install(spawn=spawn) == _STARTER
    assert len(scripts) == 1


def test_the_installer_alone_still_counts(after, install):
    alive, record = install
    record(phase="started", pid=_HELPER, installer=_INSTALLER)
    alive.pop(_HELPER)
    alive[_INSTALLER] = 30.0
    assert after.installing_pids() == (_INSTALLER,)


def test_an_installer_its_helper_gave_up_on_still_counts(after, install):
    """The helper's final record names the installer it left running."""
    alive, record = install
    record(ok=False, error="did not finish", installer=_INSTALLER)
    alive[_INSTALLER] = 900.0
    assert after.installing_pids() == (_INSTALLER,)


def test_the_script_starts_no_gateway_while_an_installer_runs(after, install):
    script = after._script((_HELPER,))
    assert f"$ResultPath = '{desktop._result_path()}'" in script
    tail = script[script.index("function Wait-Install") :]
    assert tail.index("$r.installer") < tail.rindex("Wait-Install")
    assert tail.rindex("Wait-Install") < tail.index("if (Get-Process -Id $WaitPids")
    assert tail.rstrip().endswith("else { Restart-Gateway }")
    # The first final record names it too: a start may come before the second one.
    finish = desktop._HELPER_BODY[desktop._HELPER_BODY.index("function Finish") :]
    finish = finish[: finish.index("\n}\n")]
    assert "if ($proc -and -not $proc.HasExited) { $r['installer'] = $proc.Id }" in finish


@pytest.mark.parametrize("state", ["finished", "ended", "reused_pid", "unreadable_pid", "none"])
def test_no_install_under_way_leaves_the_start_alone(after, install, state):
    alive, record = install
    if state == "finished":
        record(ok=True, error=None)
    elif state == "ended":
        alive.clear()
    elif state == "reused_pid":
        # The computer restarted in the middle: another process got the number since.
        written = desktop._result_path().stat().st_mtime - 3600
        os.utime(desktop._result_path(), (written, written))
    elif state == "unreadable_pid":
        # Another account's process has the number, and its age cannot be read.
        alive[_HELPER] = None
    else:
        desktop._result_path().unlink()

    def spawn(argv, *, env):
        raise AssertionError("nothing to wait for")

    assert after.leave_start_to_install(spawn=spawn) is None


def test_a_script_that_cannot_start_leaves_the_start_as_it_was(after, install):
    def spawn(argv, *, env):
        raise OSError("no PowerShell")

    assert after.leave_start_to_install(spawn=spawn) is None
    assert update_next_start.handed_off(os.getpid()) is False


def test_another_kiro_crew_on_this_data_home_does_not_wait(after, install, monkeypatch):
    monkeypatch.setattr(desktop, "headless_desktop_install", lambda: False)

    def spawn(argv, *, env):
        raise AssertionError("not the install that is replaced")

    assert after.leave_start_to_install(spawn=spawn) is None


@pytest.fixture
def start(after, install, monkeypatch):
    """``gateway_entry.start`` up to the first heavy import, with an install's record there."""
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "limit_malloc_arenas", lambda: None)
    for step in (
        "size_path_resolver_for_gateway",
        "_drop_backend_identity",
        "_refuse_unpersistable_data_home",
    ):
        monkeypatch.setattr(gateway_entry, step, lambda: None)
    monkeypatch.setattr(gateway_entry, "maybe_reexec", lambda argv: False)
    monkeypatch.setattr(after, "leave_start_to_install", lambda: _STARTER)
    monkeypatch.delenv(gateway_entry._DESKTOP_HOSTED, raising=False)
    monkeypatch.setattr(beacon, "distribution", lambda: desktop.NSIS_DISTRIBUTION)

    def load():
        raise _WentOn

    monkeypatch.setattr("kiro_crew.numpy_blas_pool.load_numpy_single_threaded", load)
    return lambda **args: gateway_entry.start(argparse.Namespace(**args))


class _WentOn(Exception):
    """The start got past the check."""


def test_the_start_says_so_and_ends_before_it_loads_anything(start, capsys):
    """The installer ends it within seconds, so a check later in the start came too late."""
    with pytest.raises(SystemExit) as stop:
        start()
    assert stop.value.code == 0
    assert "The gateway starts by itself" in capsys.readouterr().out


@pytest.mark.parametrize("flag", ["json_ready", "test_mode"])
def test_a_start_whose_launcher_reads_the_ready_line_fails(start, after, monkeypatch, capsys, flag):
    """The ready line holds a sign-in token, and the script writes the output to a file."""
    monkeypatch.setattr(after, "leave_start_to_install", lambda: pytest.fail("left to a script"))
    with pytest.raises(SystemExit) as stop:
        start(**{flag: True})
    assert stop.value.code == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert "Start the gateway again in a minute" in err


@pytest.mark.parametrize("other", ["no_record", "desktop_app", "not_windows", "pip_install"])
def test_no_other_start_loads_the_updater(start, monkeypatch, other):
    if other == "no_record":
        desktop._result_path().unlink()
    elif other == "desktop_app":
        monkeypatch.setenv(gateway_entry._DESKTOP_HOSTED, "1")
    elif other == "pip_install":
        monkeypatch.setattr(beacon, "distribution", lambda: "pip")
    else:
        monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setitem(sys.modules, "kiro_crew.platform.desktop_start_after_install", None)
    with pytest.raises(_WentOn):
        start()


def test_the_early_spellings_are_the_updaters():
    assert gateway_entry._INSTALL_RECORD == desktop.RESULT_FILE
    assert gateway_entry._WINDOWS_INSTALLER_DIST == desktop.NSIS_DISTRIBUTION
    assert gateway_entry._DESKTOP_HOSTED == update_boot_apply.DESKTOP_HOSTED_ENV


def test_the_hand_off_records_the_install_before_its_helper_can(monkeypatch, tmp_path):
    """The helper needs a second or two for its own record; a start in it must wait too."""
    monkeypatch.setattr(desktop, "helper_argv", lambda plan: ["helper"])
    release = desktop.FeedRelease(
        version="0.13.1", url="https://example.invalid/a.exe", sha512="A", size=1, channel="stable"
    )
    prepared = desktop.Prepared(
        release=release,
        installer=tmp_path / "a.exe",
        publishers=("Example Publisher",),
        scope=desktop.SCOPE_CURRENT_USER,
        root=tmp_path,
    )
    desktop._result_path().parent.mkdir(parents=True, exist_ok=True)
    desktop.hand_off(prepared, wait_pids=(), restart=False, spawn=lambda argv, *, env: _HELPER)
    assert desktop.read_result() == {"version": "0.13.1", "phase": "started", "pid": _HELPER}
