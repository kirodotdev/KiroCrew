"""``kirocrew stop`` / ``restart`` in a shell that names its own gateway.

A Dev Mode shell exports ``KIROCREW_PORT`` and ``KIROCREW_HOME``. Without
``--port`` both commands went to the installed service, so the main gateway went
down and the dev one kept running. These cases fake the service manager's main
pids, the shell home's lock holder and the port's listener; nothing real is
stopped, restarted or asked.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from kiro_crew import gateway_lock, platform_compat, port_resolution
from kiro_crew.config import loader
from kiro_crew.gateway_lock import LockHolder, LockProbeError
from kiro_crew.platform_compat_ports import PortListener
from kiro_crew.service import gateway_identity

DEV_PORT = 6777
SERVICE = 100
DEV = 200


def _held(pid):
    return LockHolder(pid=pid, alive=pid is not None, source="flock_owner" if pid else "none")


@pytest.fixture
def world(monkeypatch, tmp_path):
    """A Dev Mode shell beside a running service; each case edits what it needs."""
    state = {
        "service": [SERVICE],
        "holder": DEV,
        "listeners": [DEV],
        "complete": True,
        "parents": {},
        "asked": [],
    }
    monkeypatch.setenv("KIROCREW_PORT", str(DEV_PORT))
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "dev-home"))

    def _service():
        state["asked"].append("service")
        return state["service"]

    def _holder(home):
        state["asked"].append("lock")
        if isinstance(state["holder"], BaseException):
            raise state["holder"]
        return _held(state["holder"])

    def _listeners(port):
        state["asked"].append(("port", port))
        return [PortListener(pid, "127.0.0.1", "4") for pid in state["listeners"]], state[
            "complete"
        ]

    # raising=False: with the fix reverted the reader does not exist, and the
    # command-line cases below then fail on their assertions, not at setup.
    monkeypatch.setattr(gateway_identity, "service_main_pids", _service, raising=False)
    monkeypatch.setattr(gateway_lock, "lock_holder", _holder)
    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path / "dev-home")
    monkeypatch.setattr(platform_compat, "probe_port_listeners", _listeners)
    monkeypatch.setattr(platform_compat, "get_ppid", lambda pid: state["parents"].get(pid, 1))
    return state


def _target(cli_port, operation="gateway_stop"):
    from kiro_crew import cli_shell_target

    return cli_shell_target.shell_targeted_port(cli_port, operation)


def _refused(capsys, operation="gateway_stop"):
    with pytest.raises(SystemExit) as exc:
        _target(None, operation)
    assert exc.value.code == 1
    return capsys.readouterr().out


def test_a_dev_mode_shell_targets_its_own_gateway(world):
    assert _target(None, "gateway_stop") == DEV_PORT


def test_a_shell_whose_gateway_is_the_service_keeps_the_service_path(world):
    world["holder"], world["listeners"] = SERVICE, [SERVICE]
    assert _target(None, "gateway_stop") is None


def test_a_gateway_the_service_launcher_spawned_is_the_service(world):
    world["holder"], world["listeners"] = 101, [101]
    world["parents"] = {101: SERVICE}
    assert _target(None, "gateway_restart") is None


def test_a_gateway_two_launchers_below_the_unit_is_the_service(world, monkeypatch):
    world["holder"], world["listeners"] = 102, [102]
    world["parents"] = {102: 101, 101: SERVICE}
    monkeypatch.setattr(port_resolution, "_is_kirocrew_process", lambda pid: pid == 101)
    assert _target(None, "gateway_stop") is None


def test_a_dev_gateway_started_from_a_shell_under_the_service_is_not_the_service(
    world, monkeypatch
):
    """The dashboard terminal: dev gateway -> shell -> service gateway. The shell ends the walk."""
    world["parents"] = {DEV: 150, 150: SERVICE}
    monkeypatch.setattr(port_resolution, "_is_kirocrew_process", lambda pid: False)
    assert _target(None, "gateway_stop") == DEV_PORT


def test_a_gateway_whose_parents_cannot_be_read_refuses(world, capsys):
    world["parents"] = {DEV: -1}
    assert "could not be read" in _refused(capsys)


def test_an_explicit_port_is_kept_and_nothing_is_asked(world):
    assert _target(5555, "gateway_stop") == 5555
    assert world["asked"] == []


def test_a_shell_that_names_no_gateway_is_unchanged_and_asks_nothing(world, monkeypatch):
    monkeypatch.delenv("KIROCREW_PORT")
    monkeypatch.delenv("KIROCREW_HOME")
    monkeypatch.setattr(port_resolution, "resolve_client_port_src", lambda _: (5476, "default"))
    assert _target(None, "gateway_stop") is None
    assert world["asked"] == []


def test_with_no_service_running_nothing_else_is_probed(world):
    world["service"] = []
    assert _target(None, "gateway_stop") is None
    assert world["asked"] == ["service"]


def test_a_shell_gateway_that_is_down_beside_a_running_service_targets_the_port(world):
    world["holder"], world["listeners"] = None, []
    assert _target(None, "gateway_restart") == DEV_PORT


def test_a_service_manager_that_did_not_answer_refuses(world, capsys):
    world["service"] = None
    out = _refused(capsys)
    assert "Nothing stopped" in out and "--port" in out
    assert "lock" not in world["asked"]


@pytest.mark.parametrize(
    ("holder", "listeners"),
    [
        (300, [DEV]),  # the home and the port name different gateways
        (None, [SERVICE]),  # the service's port, with a home it does not hold
        (None, [DEV]),  # another home's gateway on the port, an empty home
        (SERVICE, []),  # the service's home, on a port it does not listen on
    ],
)
def test_a_lock_and_listener_that_are_not_one_gateway_refuse(world, capsys, holder, listeners):
    world["holder"], world["listeners"] = holder, listeners
    assert "do not name one running gateway" in _refused(capsys, "gateway_restart")


def test_a_second_unit_running_another_gateway_refuses(world, capsys):
    """A service stop or restart reaches both scopes; one of them is not this shell's gateway."""
    world["service"] = [SERVICE, 900]
    world["holder"], world["listeners"] = SERVICE, [SERVICE]
    assert "another gateway" in _refused(capsys)


def test_a_port_lookup_that_did_not_complete_refuses(world, capsys):
    world["complete"] = False
    assert "could not be looked up" in _refused(capsys)


def test_an_unreadable_lock_refuses(world, capsys):
    world["holder"] = LockProbeError(Path("gateway.lock"), OSError("unreadable"))
    assert "could not be read" in _refused(capsys)


def test_a_refusal_is_audited_as_denied(world, monkeypatch, capsys):
    events = []

    class _Sel:
        def log_api_access(self, **kw):
            events.append(kw)

    from kiro_crew import cli_shell_target

    monkeypatch.setattr(cli_shell_target, "sel", lambda: _Sel())
    world["service"] = None
    _refused(capsys)
    assert [(e["operation"], e["outcome"]) for e in events] == [("gateway_stop", "denied")]
    assert events[0]["resources"] == "reason=environment_target_unclear"


class TestCommandLine:
    """``cli.main()`` hands the shell's port to stop and restart as ``--port`` would."""

    def test_restart_in_a_dev_mode_shell_restarts_the_dev_gateway(self, world, monkeypatch):
        from kiro_crew import cli, cli_server

        seen = []
        monkeypatch.setattr(cli_server, "_restart", lambda port: seen.append(port))
        monkeypatch.setattr("sys.argv", ["kirocrew", "restart"])
        cli.main()
        assert seen == [DEV_PORT]

    def test_when_idle_in_a_dev_mode_shell_asks_the_dev_gateway(self, world, monkeypatch):
        from kiro_crew import cli, cli_restart_idle

        seen = []
        monkeypatch.setattr(
            cli_restart_idle, "_restart_when_idle", lambda port, **_kw: seen.append(port)
        )
        monkeypatch.setattr("sys.argv", ["kirocrew", "restart", "--when-idle"])
        cli.main()
        assert seen == [DEV_PORT]

    def test_stop_in_a_dev_mode_shell_stops_the_dev_gateway(self, world, monkeypatch):
        from kiro_crew import cli, cli_desktop_update, cli_server, kept_grants

        seen = []
        monkeypatch.setattr(cli_server, "_stop", lambda port, **_kw: seen.append(port))
        monkeypatch.setattr(kept_grants, "port_in_this_home", lambda port: True)
        monkeypatch.setattr(cli_desktop_update, "apply_after_stop", lambda: None)
        monkeypatch.setattr("sys.argv", ["kirocrew", "stop"])
        cli.main()
        assert seen == [DEV_PORT]

    def test_an_unclear_shell_stops_nothing(self, world, monkeypatch):
        from kiro_crew import cli, cli_server

        world["service"] = None
        monkeypatch.setattr(cli_server, "_stop", lambda *a, **k: pytest.fail("must not stop"))
        monkeypatch.setattr("sys.argv", ["kirocrew", "stop"])
        with pytest.raises(SystemExit) as exc:
            cli.main()
        assert exc.value.code == 1
