"""``service disable`` on a service that is not up proves the data home from the
installed definition, not from the caller's environment."""

from __future__ import annotations

import plistlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import cli_server, kept_grants
from kiro_crew.service import controller, linux, macos
from kiro_crew.service.common import Platform

UNIT = """[Service]
Environment="HOME=/home/svc"
Environment="KIROCREW_SERVICE_MANAGED=1"
ExecStart=/bin/true
"""


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Run ``service disable`` as a caller whose data home is ``caller``."""
    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.setenv("KIROCREW_HOME", str(caller))
    monkeypatch.setattr(cli_server.service_controller, "is_service_up", lambda: False)
    disable = MagicMock(return_value=(0, False))
    monkeypatch.setattr(cli_server.service_controller, "disable_service", disable)
    monkeypatch.setattr(cli_server, "sel", MagicMock())
    monkeypatch.setattr(kept_grants, "mark_user_stop", lambda via: True)
    monkeypatch.setattr(kept_grants, "withdraw_user_stop", lambda: None)

    def _run() -> int:
        return cli_server._service_cmd(SimpleNamespace(service_action="disable"))

    _run.caller = caller
    _run.disable = disable
    return _run


def _systemd(monkeypatch, unit: Path | None, *, loaded: bool = True, tmp: Path | None = None):
    monkeypatch.setattr(controller, "current_platform", lambda: Platform.SYSTEMD)
    system = linux._UnitState(
        "system",
        "loaded" if loaded else "not-found",
        fragment=str(unit) if unit else "",
        unit_id="kirocrew.service",
    )
    monkeypatch.setattr(
        linux,
        "_unit_state",
        lambda *, user: linux._UnitState("user", "not-found") if user else system,
    )
    monkeypatch.setattr(linux, "_loaded_property", lambda name, *, user: "")


def test_systemd_matching_home_not_up_is_allowed(run, tmp_path, monkeypatch) -> None:
    unit = tmp_path / "kirocrew.service"
    unit.write_text(
        UNIT.replace("/home/svc", "/home/x") + f'Environment="KIROCREW_HOME={run.caller}"\n'
    )
    _systemd(monkeypatch, unit)
    assert run() == 0
    run.disable.assert_called_once()


def test_systemd_default_home_matches_the_units_own_home(run, tmp_path, monkeypatch) -> None:
    home = tmp_path / "svc"
    unit = tmp_path / "kirocrew.service"
    unit.write_text(UNIT.replace("/home/svc", str(home)))
    _systemd(monkeypatch, unit)
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    assert run() == 0


def test_systemd_mismatching_home_not_up_is_refused_naming_both(
    run, tmp_path, monkeypatch, capsys
) -> None:
    unit = tmp_path / "kirocrew.service"
    unit.write_text(UNIT)  # no KIROCREW_HOME: runs on /home/svc/.kiro/crew
    _systemd(monkeypatch, unit)
    assert run() == 1
    err = capsys.readouterr().err
    assert "/home/svc/.kiro/crew" in err and str(run.caller) in err
    run.disable.assert_not_called()


def test_systemd_overrides_file_wins_over_the_unit(run, tmp_path, monkeypatch) -> None:
    env = tmp_path / "kirocrew.env"
    env.write_text(f"KIROCREW_HOME={tmp_path / 'other'}\n")
    unit = tmp_path / "kirocrew.service"
    unit.write_text(UNIT + f'Environment="KIROCREW_HOME={run.caller}"\nEnvironmentFile=-{env}\n')
    _systemd(monkeypatch, unit)
    assert run() == 1  # the file the manager applies last names another home


def test_the_callers_environment_is_not_the_proof(run, tmp_path, monkeypatch) -> None:
    unit = tmp_path / "kirocrew.service"
    unit.write_text(UNIT)
    _systemd(monkeypatch, unit)
    monkeypatch.setenv("HOME", "/home/svc")  # looks like the unit's; must not matter
    assert run() == 1


@pytest.mark.parametrize("how", ["missing", "unreadable", "no_unit_file"])
def test_systemd_unit_file_missing_or_unreadable_is_refused(
    run, tmp_path, monkeypatch, capsys, how
) -> None:
    unit = tmp_path / "kirocrew.service"
    if how == "unreadable":
        unit.write_bytes(b"\xff\xfe\x00")
    _systemd(monkeypatch, None if how == "no_unit_file" else unit)
    assert run() == 1
    assert "Could not read which data home" in capsys.readouterr().err
    run.disable.assert_not_called()


def test_an_up_scope_does_not_vouch_for_a_crash_looping_one(run, tmp_path, monkeypatch) -> None:
    # System unit up on the caller's home; user unit crash-looping on another home.
    # The live proof passes for the system unit, but disable stops both scopes.
    sys_unit = tmp_path / "system.service"
    sys_unit.write_text(UNIT + f'Environment="KIROCREW_HOME={run.caller}"\n')
    user_unit = tmp_path / "user.service"
    user_unit.write_text(UNIT + f'Environment="KIROCREW_HOME={tmp_path / "b"}"\n')
    monkeypatch.setattr(controller, "current_platform", lambda: Platform.SYSTEMD)
    states = {
        False: linux._UnitState(
            "system", "loaded", fragment=str(sys_unit), unit_id="kirocrew.service"
        ),
        True: linux._UnitState(
            "user", "loaded", fragment=str(user_unit), unit_id="kirocrew.service"
        ),
    }
    monkeypatch.setattr(linux, "_unit_state", lambda *, user: states[user])
    monkeypatch.setattr(linux, "_loaded_property", lambda name, *, user: "")
    monkeypatch.setattr(cli_server.service_controller, "is_service_up", lambda: True)
    monkeypatch.setattr(kept_grants, "port_in_this_home", lambda port: True)
    monkeypatch.setattr(kept_grants, "port_is_the_service", lambda port: True)
    monkeypatch.setattr(cli_server, "resolve_client_port", lambda port: 5476)
    assert run() == 1
    run.disable.assert_not_called()


def test_systemd_no_unit_installed_leaves_disable_to_say_so(run, monkeypatch) -> None:
    _systemd(monkeypatch, None, loaded=False)
    assert run() == 0
    run.disable.assert_called_once()


def _plist(path: Path, env: dict | None) -> None:
    payload = {"Label": "x"} if env is None else {"Label": "x", "EnvironmentVariables": env}
    path.write_bytes(plistlib.dumps(payload))


@pytest.mark.parametrize(
    ("kind", "rc"), [("match", 0), ("mismatch", 1), ("no_env", 1), ("garbage", 1)]
)
def test_launchd_plist_proof(run, tmp_path, monkeypatch, kind, rc) -> None:
    plist = tmp_path / "x.plist"
    monkeypatch.setattr(controller, "current_platform", lambda: Platform.LAUNCHD)
    monkeypatch.setattr(macos, "PLIST_PATH", plist)
    if kind == "match":
        _plist(plist, {"HOME": "/Users/u", "KIROCREW_HOME": str(run.caller)})
    elif kind == "mismatch":
        _plist(plist, {"HOME": "/Users/u"})
    elif kind == "no_env":
        _plist(plist, None)
    else:
        plist.write_text("not a plist")
    assert run() == rc


def test_launchd_missing_plist_leaves_disable_to_say_so(run, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(controller, "current_platform", lambda: Platform.LAUNCHD)
    monkeypatch.setattr(macos, "PLIST_PATH", tmp_path / "absent.plist")
    assert run() == 0
