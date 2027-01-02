"""``kirocrew service install`` beside a gateway that already serves the data home."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest
from service_helpers import (  # noqa: F401 -- fixtures are found by name
    _NO_BUS,
    _RUNNING,
    _booted_with_systemd,
    _clear_sudo_user,
    _fake_systemctl,
    _no_host_env_file,
    _no_host_unit_files,
    _posix_installer_path,
    _restart_settle_without_waiting,
)

from kiro_crew import gateway_lock, platform_compat
from kiro_crew.gateway_cutover import service as cutover_service
from kiro_crew.instances import run_marker
from kiro_crew.service import apparmor, controller, linger_keep
from kiro_crew.service import linux as svc_linux
from kiro_crew.service import macos as svc_macos
from kiro_crew.service import running_gateway
from kiro_crew.service.common import Platform

# Read before the suite's fixture stubs it.
_REAL_CONFIRM = svc_linux.confirm_installed_unit

_PID = 1831
_LOGIN_SHELL = "0::/user.slice/user-1000.slice/session-3.scope\n"
_SYSTEM_UNIT = "0::/system.slice/kirocrew.service\n"
_USER_UNIT = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/kirocrew.service\n"
_FAILED = {"ActiveState": "failed", "SubState": "failed", "Result": "exit-code"}
_KEY = "ExecStart BindPaths BindReadOnlyPaths RootImage MountImages TemporaryFileSystem ProtectHome"
_DROP_INS = [("HOME=/b", 0), ("A=b\nExecStartPre=/x\nProtectHome=read-only", 1), ("", 0), (None, 0)]
_DROP_INS += [(f"A=b\n{key}=tmpfs", 0) for key in _KEY.split()]


@pytest.fixture
def holder(monkeypatch):
    """A live gateway, :data:`_PID`, holds the lock; returns the homes asked about."""
    homes: list[Path] = []

    def lock_holder(home):
        homes.append(home)
        return gateway_lock.LockHolder(pid=_PID, alive=True, source="flock_owner")

    monkeypatch.setattr(running_gateway, "lock_holder", lock_holder)
    return homes


@pytest.fixture
def linux_install(monkeypatch):
    """Run the CLI's install on a systemd host; returns ``(rc, systemctl calls)``."""

    def run(cgroup=_LOGIN_SHELL, **systemctl):
        fake = _fake_systemctl(**systemctl)
        monkeypatch.setenv("USER", "tester")
        monkeypatch.setattr(controller, "current_platform", lambda: Platform.SYSTEMD)
        monkeypatch.setattr(controller, "installed_headless", lambda *_a: False)
        monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
        monkeypatch.setattr(svc_linux, "confirm_installed_unit", _REAL_CONFIRM)
        monkeypatch.setattr(svc_linux, "enable_service_account_linger", lambda: None)
        monkeypatch.setattr(svc_linux.selinux, "is_enforcing", lambda: False)
        monkeypatch.setattr(apparmor, "should_install", lambda: (False, "not needed"))
        monkeypatch.setattr(cutover_service, "_read_cgroup", lambda _pid: cgroup)
        with (
            patch("kiro_crew.service.common.shutil.which", return_value="/usr/bin/kirocrew"),
            patch("kiro_crew.service.linux.subprocess.run", side_effect=fake),
        ):
            return controller.install_service(), fake.calls

    return run


@pytest.mark.parametrize("cgroup", [_LOGIN_SHELL, _USER_UNIT], ids=["shell", "user-unit"])
def test_a_gateway_outside_the_unit_refuses_before_any_write(holder, linux_install, capsys, cgroup):
    rc, calls = linux_install(cgroup)
    assert rc == 1
    assert not [c for c in calls if c[0] == "sudo"], calls
    out, err = capsys.readouterr()
    assert "installed and started" not in out
    home = Path(os.environ["KIROCREW_HOME"]).resolve()
    assert f"already running for {home} (pid {_PID})" in err
    assert "(`--seed`), let it finish" in err
    assert "run this as tester (not under sudo)" in err
    assert "\n     kirocrew stop --port <port>\n" in err
    assert "`kirocrew service install` again" in err


@pytest.mark.parametrize("cgroup", [_SYSTEM_UNIT, "0::/a.slice/kirocrew.service\n", ""])
def test_a_reinstall_over_the_services_own_gateway_goes_on(holder, linux_install, capsys, cgroup):
    rc, calls = linux_install(cgroup, system=_RUNNING)
    assert rc == 0
    assert ["sudo", "systemctl", "restart", "kirocrew.service"] in calls
    assert "kirocrew service installed and started." in capsys.readouterr().out


@pytest.mark.parametrize("encoding,rc", [("utf-8", 0), ("utf-16", 1), (None, 0)])
def test_an_overrides_file_that_names_its_own_home_is_not_judged(
    holder, linux_install, encoding, rc
):
    svc_linux.ENV_DIR.mkdir()
    env_file = svc_linux.ENV_FILE_PATH  # a folder in its place cannot be read
    env_file.write_text("KIROCREW_HOME=/srv/b\n", encoding) if encoding else env_file.mkdir()
    assert linux_install(system=_RUNNING)[0] == rc
    assert len(holder) == rc


@pytest.mark.parametrize("env,rc", _DROP_INS)
def test_a_drop_in_that_can_move_the_home_is_not_judged(holder, linux_install, env, rc):
    drop_in = Path(f"{svc_linux.UNIT_PATH}.d") / "local.conf"
    drop_in.parent.mkdir(parents=True)
    drop_in.mkdir() if env is None else drop_in.write_text(f"Environment={env}\n", "utf-8")
    assert linux_install(system=_RUNNING)[0] == rc


def test_a_unit_that_does_not_stay_up_is_an_error(linux_install, monkeypatch, capsys):
    steps = []
    monkeypatch.setattr(linger_keep, "note_install_step", steps.append)
    rc, _calls = linux_install(system=_RUNNING, restart_lands_in=[_RUNNING, _FAILED])
    assert rc == 1
    assert steps == ["not_needed"], "the enabled unit still gets the linger step"
    out, err = capsys.readouterr()
    assert "installed and started" not in out
    assert "installed but is not running: kirocrew.service is failed (failed)" in err
    assert "To see why: sudo journalctl -u kirocrew.service" in err


def test_a_unit_whose_state_cannot_be_read_is_not_reported_as_started(linux_install, capsys):
    rc, _calls = linux_install(overrides={"show": subprocess.CompletedProcess([], 1, "", _NO_BUS)})
    assert rc == 0
    out = capsys.readouterr().out
    assert "installed and started" not in out
    assert "kirocrew service installed. Warning: the system manager stopped answering" in out


@pytest.mark.parametrize(
    "job_pid,rc,refused",
    [(None, 113, True), (4242, 0, True), (_PID, 0, False), (_PID - 1, 0, False), (None, 1, False)],
    ids=["no-agent", "another-process", "the-agent", "the-agent's-child", "launchd-unreadable"],
)
def test_macos_refuses_only_a_gateway_outside_the_agent(
    holder, monkeypatch, tmp_path, capsys, job_pid, rc, refused
):
    calls = []

    def launchctl(*args):
        calls.append(args[0])
        if args[0] != "print":
            return subprocess.CompletedProcess(args, 0, "", "")
        stderr = "Could not find service" if rc == 113 else ""
        return subprocess.CompletedProcess(args, rc, f"\tpid = {job_pid}\n", stderr)

    monkeypatch.setattr(controller, "current_platform", lambda: Platform.LAUNCHD)
    monkeypatch.setattr(controller, "installed_headless", lambda *_a: False)
    monkeypatch.setattr(platform_compat, "get_ppid", lambda _pid: _PID - 1)
    monkeypatch.setattr(svc_macos, "_launchctl", launchctl)
    monkeypatch.setattr(svc_macos, "_BOOTOUT_SETTLE_SECS", 0.0)
    monkeypatch.setattr(svc_macos, "PLIST_DIR", tmp_path / "agents")
    monkeypatch.setattr(svc_macos, "PLIST_PATH", tmp_path / "agents" / "gateway.plist")
    monkeypatch.setattr(svc_macos, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(svc_macos, "LIVE_PROGRAM", tmp_path / "live-gateway")

    assert controller.install_service() == (1 if refused else 0)
    assert svc_macos.PLIST_PATH.exists() is not refused
    assert ("bootstrap" in calls) is not refused
    assert ("\n     kirocrew stop --port <port>\n" in capsys.readouterr().err) is refused


@pytest.mark.parametrize(
    "crew_home,expected",
    [("", ".kiro/crew"), ("~/crew", "crew"), ("{}/x/../data", "data"), ("{}/system", ".kiro/crew")],
)
def test_the_home_checked_is_the_service_accounts(monkeypatch, tmp_path, crew_home, expected):
    tmp_path = tmp_path.resolve()
    monkeypatch.setenv("KIROCREW_HOME", crew_home.format(tmp_path))
    monkeypatch.setattr(running_gateway, "_is_unsafe_home", lambda path: path.name == "system")
    assert running_gateway.service_data_home(str(tmp_path)) == tmp_path / expected


@pytest.mark.skipif(os.name == "nt", reason="a Windows lock hides its holder's pid")
def test_a_real_lock_refuses_until_it_is_released(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    with gateway_lock.GatewayLock(tmp_path):
        text = running_gateway.refusal(str(tmp_path), lambda _pid: False)
        assert text is not None and f"(pid {os.getpid()})" in text
        assert "kirocrew stop --port <port>\n" in text
        run, start = tmp_path / "run", run_marker.pid_start_token(os.getpid())
        run.mkdir()
        # Not a port, a killed gateway that had this pid, a record with no start, this gateway.
        records = [("1 and more", start), ("5470", "earlier"), ("5471", ""), ("5477", start)]
        for port, recorded in records:
            assert "kirocrew stop --port <port>\n" in text
            (run / f"gateway-{port}.pid").write_text(f"{os.getpid()}\n")
            (run / f"gateway-{port}.start").write_text(recorded)
            text = running_gateway.refusal(str(tmp_path), lambda _pid: False)
            assert text is not None
        assert "kirocrew stop --port 5477\n" in text
        monkeypatch.setattr(running_gateway, "pid_start_token", lambda _pid: "")
        text = running_gateway.refusal(str(tmp_path), lambda _pid: False)
        assert text is not None and "kirocrew stop --port <port>\n" in text
    assert running_gateway.refusal(str(tmp_path), lambda _pid: False) is None


def test_a_holder_that_cannot_be_named_does_not_refuse(monkeypatch, tmp_path):
    def unknown(home):
        raise gateway_lock.LockProbeError(home, OSError("held by nobody we can name"))

    monkeypatch.setattr(running_gateway, "lock_holder", unknown)
    assert running_gateway.refusal(str(tmp_path), lambda _pid: False) is None
    assert running_gateway.in_system_unit(-1), "no such process, so no cgroup to read"
