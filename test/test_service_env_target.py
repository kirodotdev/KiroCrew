"""``kirocrew stop`` / ``restart`` in a shell whose environment names another gateway.

A Dev Mode shell exports ``KIROCREW_HOME`` and ``KIROCREW_PORT``. The commands go to the
installed service only when its process holds that home and port; the fakes here are the
service manager's answer, the port's listeners and the home's lock.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import (
    cli_restart_idle,
    cli_server,
    cli_server_stop,
    gateway_restart,
    platform_compat,
)
from kiro_crew.service import env_target, gateway_identity, linux, macos
from kiro_crew.service.common import Platform, RestartReport
from kiro_crew.testing.ids import UNALLOCATABLE_PID as SERVICE_PID

DEV_PORT = 6777
OTHER_PID = SERVICE_PID - 1


@pytest.fixture
def unit(monkeypatch, tmp_path):
    """An installed, running system unit on the shell's home and the default port."""
    state = SimpleNamespace(
        home=tmp_path / "crew",
        dev_home=tmp_path / "dev",
        active="active",
        main_pid=SERVICE_PID,
        user_active=None,
        user_id="kirocrew.service",
        listeners={5476: [SERVICE_PID]},
        probed=True,
        parents={},
        locks={tmp_path / "crew": SERVICE_PID},
    )

    def _show(user):
        if user and state.user_active is None:
            raise subprocess.TimeoutExpired("systemctl", 3)
        return {
            "Id": [state.user_id if user else "kirocrew.service"],
            "ActiveState": [state.user_active if user else state.active],
            "MainPID": ["0" if user else str(state.main_pid)],
        }

    def _probe(port):
        return [SimpleNamespace(pid=pid) for pid in state.listeners.get(port, [])], state.probed

    monkeypatch.setattr(env_target, "current_platform", lambda: Platform.SYSTEMD)
    monkeypatch.setattr(gateway_restart, "_systemd_show", _show)
    monkeypatch.setattr(platform_compat, "get_ppid", lambda pid: state.parents.get(pid, -1))
    monkeypatch.setattr(platform_compat, "probe_port_listeners", _probe)
    monkeypatch.setattr(linux, "_user_scope_unreachable_reason", lambda: None)
    monkeypatch.setattr(linux, "user_unit_file_path", lambda: tmp_path / "absent.service")
    monkeypatch.setattr(
        env_target, "lock_holder", lambda home: SimpleNamespace(pid=state.locks.get(home))
    )
    monkeypatch.delenv("KIROCREW_PORT", raising=False)
    monkeypatch.setenv("KIROCREW_HOME", str(state.home))
    return state


@pytest.fixture
def dev_shell(unit, monkeypatch):
    """A Dev Mode shell whose gateway runs beside the service."""
    monkeypatch.setenv("KIROCREW_HOME", str(unit.dev_home))
    monkeypatch.setenv("KIROCREW_PORT", str(DEV_PORT))
    unit.listeners[DEV_PORT] = [OTHER_PID]
    unit.locks[unit.dev_home] = OTHER_PID
    return unit


@pytest.mark.parametrize("main_pid", [SERVICE_PID, 0])
def test_a_dev_mode_shell_names_another_gateway(dev_shell, main_pid):
    dev_shell.main_pid = main_pid
    assert env_target.env_target(DEV_PORT) == "other"
    dev_shell.probed = False  # another listener may have been missed
    assert env_target.env_target(DEV_PORT) == "unclear"


@pytest.mark.parametrize(
    "listeners, holder",
    [
        ([], None),
        ([], OTHER_PID),
        ([OTHER_PID], None),
        ([OTHER_PID, OTHER_PID - 1], OTHER_PID),
        ([SERVICE_PID], OTHER_PID),
    ],
)
def test_only_the_named_homes_own_gateway_alone_on_the_port_is_another(
    dev_shell, listeners, holder
):
    dev_shell.listeners[DEV_PORT], dev_shell.locks[dev_shell.dev_home] = listeners, holder
    assert env_target.env_target(DEV_PORT) == "unclear"


def test_a_gateway_the_services_process_spawned_is_unclear(dev_shell):
    """The main pid is its launcher, or a gateway that started another one."""
    dev_shell.parents = {OTHER_PID: SERVICE_PID}
    assert env_target.env_target(DEV_PORT) == "unclear"


def test_a_lock_that_cannot_be_read_is_unclear(dev_shell, monkeypatch):
    def _unknown(home):
        raise env_target.LockProbeError(home, OSError("unreadable"))

    monkeypatch.setattr(env_target, "lock_holder", _unknown)
    assert env_target.env_target(DEV_PORT) == "unclear"


def test_a_shell_that_sets_neither_asks_nothing(unit, monkeypatch):
    monkeypatch.delenv("KIROCREW_HOME")
    monkeypatch.setattr(env_target, "_installed_services", lambda: pytest.fail("asked"))
    assert env_target.env_target(5476) == "service"


def test_the_services_own_home_and_port_are_the_service(unit, monkeypatch):
    monkeypatch.setenv("KIROCREW_PORT", "5476")
    assert env_target.env_target(5476) == "service"
    unit.listeners = {7000: [SERVICE_PID]}
    assert env_target.env_target(5476) == "unclear", "it listens elsewhere"


def test_the_services_port_alone_is_the_service(unit, monkeypatch):
    monkeypatch.setattr(env_target.loader, "config_dir", lambda: unit.dev_home)
    monkeypatch.delenv("KIROCREW_HOME")
    monkeypatch.setenv("KIROCREW_PORT", "5476")
    assert env_target.env_target(5476) == "service"
    for shared in ([OTHER_PID], [SERVICE_PID, OTHER_PID]):
        unit.listeners = {5476: shared}
        assert env_target.env_target(5476) == "unclear"


@pytest.mark.parametrize(
    "listeners, probed, holder, expected",
    [
        ([], True, SERVICE_PID, "service"),
        ([], False, SERVICE_PID, "unclear"),  # the lookup failed: another may listen there
        ([SERVICE_PID], False, SERVICE_PID, "unclear"),
        ([], True, None, "unclear"),  # the service still runs on another home
        ([OTHER_PID], True, SERVICE_PID, "unclear"),
        ([SERVICE_PID], True, SERVICE_PID, "service"),
        ([SERVICE_PID], True, None, "unclear"),
    ],
)
def test_a_home_alone_names_the_service_that_holds_it(unit, listeners, probed, holder, expected):
    unit.listeners, unit.probed, unit.locks = {5476: listeners}, probed, {unit.home: holder}
    assert env_target.env_target(5476) == expected


@pytest.mark.parametrize("active, expected", [("active", "unclear"), ("inactive", "service")])
def test_a_service_verb_never_reaches_the_other_scopes_gateway(unit, active, expected):
    """The shell names the system unit; a service verb acts on every running scope."""
    unit.user_active = active
    assert env_target.env_target(5476) == expected
    unit.user_id = "other.service"  # an alias, which no service verb acts on
    assert env_target.env_target(5476) == "service"


def test_a_stopped_service_that_starts_later_is_never_the_dev_shells_target(dev_shell):
    dev_shell.active = "inactive"
    assert env_target.env_target(DEV_PORT) == "other"
    dev_shell.probed = False  # nothing proven, and no service to protect
    assert env_target.env_target(DEV_PORT) == "service"


def test_a_root_shell_does_not_ask_the_user_scope(dev_shell, monkeypatch):
    dev_shell.user_active = "active"
    monkeypatch.setattr(linux, "_user_scope_unreachable_reason", lambda: "a root shell")
    assert env_target._installed_services() == {SERVICE_PID: True}


def test_the_launchd_agent_is_compared_by_its_process(dev_shell, monkeypatch, tmp_path):
    plist = tmp_path / "agent.plist"
    monkeypatch.setattr(env_target, "current_platform", lambda: Platform.LAUNCHD)
    monkeypatch.setattr(macos, "PLIST_PATH", plist)
    monkeypatch.setattr(macos, "_legacy_domains", lambda: ("gui/501",))
    monkeypatch.setattr(platform_compat, "trusted_system_bin", lambda name: f"/bin/{name}")
    answer = SimpleNamespace(returncode=0, stdout=f"\tpid = {SERVICE_PID}\n", stderr="")
    monkeypatch.setattr(gateway_identity.subprocess, "run", lambda argv, **kwargs: answer)
    assert env_target._installed_services() == {}, "nothing installed"
    plist.write_text("<plist/>", encoding="utf-8")
    assert env_target.env_target(DEV_PORT) == "other"
    answer.stdout = "state = waiting\n"
    assert env_target.env_target(DEV_PORT) == "unclear"

    def _timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 3)

    monkeypatch.setattr(gateway_identity.subprocess, "run", _timeout)
    assert env_target.env_target(DEV_PORT) == "unclear"


def test_a_platform_without_a_service_manager_has_no_service(dev_shell, monkeypatch):
    monkeypatch.setattr(env_target, "current_platform", lambda: Platform.UNSUPPORTED)
    assert env_target._installed_services() == {}


@pytest.fixture
def commands(monkeypatch):
    """Record what the commands reach; no signal, spawn or service verb runs."""
    seen: list[str] = []

    def _service(verb, answer):
        return lambda: seen.append(verb) or answer

    controller = cli_server.service_controller
    monkeypatch.setattr(controller, "stop_service", _service("service-stop", True))
    monkeypatch.setattr(controller, "restart_service", _service("service-restart", RestartReport()))
    monkeypatch.setattr(controller, "is_service_active", lambda: False)
    monkeypatch.setattr(controller, "service_alias_holder", lambda: None)
    monkeypatch.setattr(controller, "installed_unit_path", lambda: Path("/unit"))
    monkeypatch.setattr(platform_compat, "find_listening_pids", lambda port: [])

    def _port_path(operation, port, *, explicit_port):
        assert explicit_port, "the app's gateway on another port is not the one named"
        seen.append(f"{operation}:{port}")
        return True

    # The first step both commands take once the service branch is behind them.
    monkeypatch.setattr(cli_server, "_refuse_desktop_supervised", _port_path)
    return seen


def test_stop_and_restart_go_to_the_gateway_the_dev_shell_names(dev_shell, commands):
    for command in (cli_server._stop, cli_server._restart):
        with pytest.raises(SystemExit):
            command(None)
    assert commands == [f"gateway_stop:{DEV_PORT}", f"gateway_restart:{DEV_PORT}"]


def test_a_restart_already_decided_is_not_decided_again(dev_shell, commands, monkeypatch):
    """``--when-idle`` checked the service; what the shell names now changes nothing."""
    monkeypatch.setattr(cli_server, "lock_holder", lambda home: SimpleNamespace(pid=None))
    with pytest.raises(SystemExit):
        cli_server._restart(None, decided=True)
    assert commands == ["service-restart"]


def test_an_installed_unit_whose_manager_does_not_answer_is_never_acted_on(
    dev_shell, commands, monkeypatch, tmp_path
):
    """The service verb would succeed here, on a gateway that was never compared."""
    dev_shell.active = ""
    monkeypatch.setattr(linux, "UNIT_PATH", tmp_path / "kirocrew.service")
    assert env_target._installed_services() == {}, "nothing installed"
    linux.UNIT_PATH.write_text("[Service]\n")
    for command in (cli_server._stop, cli_server._restart):
        with pytest.raises(SystemExit):
            command(None)
    assert commands == []


def test_stop_still_goes_to_the_service_in_its_own_shell(unit, commands, monkeypatch):
    monkeypatch.setattr(cli_server, "_refuse_if_gateway_outlived_service_stop", lambda: None)
    monkeypatch.setattr(cli_server, "_stop_mcp_gateway_daemon", lambda: None)
    cli_server._stop(None)
    assert commands == ["service-stop"]


def test_a_dev_home_with_no_port_never_reaches_the_services_listener(
    unit, commands, monkeypatch, capsys
):
    """``KIROCREW_HOME`` alone falls back to the default port, which the service holds."""
    monkeypatch.setenv("KIROCREW_HOME", str(unit.dev_home))
    monkeypatch.setattr(cli_restart_idle, "_service_scopes_running", lambda: 1)
    commands_run = (cli_server._stop, cli_server._restart, cli_restart_idle._restart_when_idle)
    for command in commands_run:
        with pytest.raises(SystemExit) as exc:
            command(None)
        assert exc.value.code == 1
        out = capsys.readouterr().out
        assert str(unit.dev_home) in out and "port 5476) do not single out one gateway" in out
    assert commands == []


def test_when_idle_asks_the_dev_gateway_and_restarts_it(dev_shell, monkeypatch):
    asked: list[tuple[int, bool]] = []
    restarted: list[tuple[int | None, bool]] = []

    def _ask(port, *, service_only=False, commit=False, release=False):
        asked.append((port, service_only))
        return cli_restart_idle._Verdict("idle")

    monkeypatch.setattr(cli_restart_idle, "_ask_gate", _ask)
    monkeypatch.setattr(cli_restart_idle, "_service_active", lambda: True)
    monkeypatch.setattr(cli_restart_idle, "_service_scopes_running", lambda: 2)
    monkeypatch.setattr(cli_server_stop, "desktop_app_supervisor", lambda *a, **k: None)
    monkeypatch.setattr(
        cli_server, "_restart", lambda port, decided: restarted.append((port, decided))
    )
    cli_restart_idle._restart_when_idle(None)
    assert asked == [(DEV_PORT, False), (DEV_PORT, False)]
    assert restarted == [(DEV_PORT, True)]
