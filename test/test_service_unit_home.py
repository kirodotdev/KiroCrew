"""``service disable`` proves the data home of every scope it stops from what the
service manager will run, not from the caller's environment."""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from kiro_crew import cli_server, gateway_restart, kept_grants
from kiro_crew.service import controller, linux, macos
from kiro_crew.service.common import Platform

# The service paths are POSIX paths read on systemd and launchd hosts only.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="no service manager on Windows")

ID = ["kirocrew.service"]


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


def _systemd(monkeypatch, system: "dict | None", user: "dict | None" = None, *, load="loaded"):
    """Scopes holding our unit with the given loaded properties (None: no unit)."""
    monkeypatch.setattr(controller, "current_platform", lambda: Platform.SYSTEMD)
    props = {False: system, True: user}

    def _state(*, user: bool):
        scope = "user" if user else "system"
        if props[user] is None:
            return linux._UnitState(scope, "not-found")
        return linux._UnitState(scope, load, unit_id="kirocrew.service")

    monkeypatch.setattr(linux, "_unit_state", _state)

    def _show(user: bool):
        if props[user] is None:
            raise AssertionError("a scope with no unit is never asked")
        return props[user]

    monkeypatch.setattr(gateway_restart, "_systemd_show", _show)


def _env(*pairs: str) -> list[str]:
    return [" ".join(pairs)]


def test_systemd_matching_home_not_up_is_allowed(run, monkeypatch) -> None:
    _systemd(
        monkeypatch, {"Id": ID, "Environment": _env("HOME=/srv/x", f"KIROCREW_HOME={run.caller}")}
    )
    assert run() == 0
    run.disable.assert_called_once()


def test_systemd_default_home_matches_the_units_own_home(run, tmp_path, monkeypatch) -> None:
    home = tmp_path / "svc"
    _systemd(monkeypatch, {"Id": ID, "Environment": _env(f"HOME={home}")})
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    assert run() == 0


def test_a_tilde_data_home_expands_against_the_units_own_home(run, tmp_path, monkeypatch) -> None:
    home = tmp_path / "svc"
    _systemd(monkeypatch, {"Id": ID, "Environment": _env(f"HOME={home}", "KIROCREW_HOME=~/crew")})
    monkeypatch.setenv("KIROCREW_HOME", str(home / "crew"))
    assert run() == 0
    run.disable.assert_called_once()


def test_systemd_mismatching_home_not_up_is_refused_naming_both(run, monkeypatch, capsys) -> None:
    _systemd(monkeypatch, {"Id": ID, "Environment": _env("HOME=/srv/svc")})
    assert run() == 1
    err = capsys.readouterr().err
    assert "/srv/svc/.kiro/crew" in err and str(run.caller) in err
    run.disable.assert_not_called()


def test_systemd_overrides_file_wins_over_the_environment(run, tmp_path, monkeypatch) -> None:
    env = tmp_path / "kirocrew.env"
    env.write_text(f"KIROCREW_HOME={tmp_path / 'other'}\n")
    _systemd(
        monkeypatch,
        {
            "Id": ID,
            "Environment": _env("HOME=/h", f"KIROCREW_HOME={run.caller}"),
            "EnvironmentFiles": [f"{env} (ignore_errors=yes)"],
        },
    )
    assert run() == 1  # the file the manager applies last names another home


def test_an_empty_environment_files_property_means_no_files(run, monkeypatch) -> None:
    _systemd(
        monkeypatch,
        {"Id": ID, "Environment": _env(f"KIROCREW_HOME={run.caller}"), "EnvironmentFiles": [""]},
    )
    assert run() == 0
    run.disable.assert_called_once()


@pytest.mark.parametrize("unset", ["KIROCREW_HOME", "KIROCREW_HOME={home}"])
def test_unset_environment_removes_the_baked_home(run, monkeypatch, unset) -> None:
    # The unit's default home is not the caller's, so a baked home that the
    # manager unsets cannot vouch for the caller.
    _systemd(
        monkeypatch,
        {
            "Id": ID,
            "Environment": _env(f"KIROCREW_HOME={run.caller}", "HOME=/srv/unit"),
            "UnsetEnvironment": [unset.format(home=run.caller)],
        },
    )
    assert run() == 1
    run.disable.assert_not_called()


def test_unset_environment_with_another_value_keeps_the_home(run, monkeypatch) -> None:
    _systemd(
        monkeypatch,
        {
            "Id": ID,
            "Environment": _env(f"KIROCREW_HOME={run.caller}"),
            "UnsetEnvironment": ["KIROCREW_HOME=/elsewhere"],
        },
    )
    assert run() == 0


def test_an_absent_optional_overrides_file_is_skipped(run, tmp_path, monkeypatch) -> None:
    _systemd(
        monkeypatch,
        {
            "Id": ID,
            "Environment": _env("HOME=/h", f"KIROCREW_HOME={run.caller}"),
            "EnvironmentFiles": [f"{tmp_path / 'absent.env'} (ignore_errors=yes)"],
        },
    )
    assert run() == 0


def test_a_wildcard_overrides_file_is_refused_not_skipped(
    run, tmp_path, monkeypatch, capsys
) -> None:
    _systemd(
        monkeypatch,
        {
            "Id": ID,
            "Environment": _env("HOME=/h", f"KIROCREW_HOME={run.caller}"),
            "EnvironmentFiles": [f"{tmp_path}/*.env (ignore_errors=yes)"],
        },
    )
    assert run() == 1
    assert "not a plain absolute path" in capsys.readouterr().err


def _deny_stat(monkeypatch, denied: Path) -> None:
    """``os.stat`` of *denied* fails as under a root-only ``0700`` directory."""
    import os

    real = os.stat

    def _stat(path, *a, **kw):
        if Path(path) == denied:
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *a, **kw)

    monkeypatch.setattr(os, "stat", _stat)


def test_an_optional_overrides_file_that_cannot_be_checked_is_refused(
    run, tmp_path, monkeypatch, capsys
) -> None:
    hidden = tmp_path / "root-only" / "kirocrew.env"
    _systemd(
        monkeypatch,
        {
            "Id": ID,
            "Environment": _env("HOME=/h", f"KIROCREW_HOME={run.caller}"),
            "EnvironmentFiles": [f"{hidden} (ignore_errors=yes)"],
        },
    )
    _deny_stat(monkeypatch, hidden)
    assert run() == 1
    assert "cannot be checked (PermissionError)" in capsys.readouterr().err
    run.disable.assert_not_called()


def test_a_plist_that_cannot_be_checked_is_refused(run, tmp_path, monkeypatch, capsys) -> None:
    plist = tmp_path / "x.plist"
    monkeypatch.setattr(controller, "current_platform", lambda: Platform.LAUNCHD)
    monkeypatch.setattr(macos, "PLIST_PATH", plist)
    _deny_stat(monkeypatch, plist)
    assert run() == 1
    assert "cannot be checked" in capsys.readouterr().err


def test_the_callers_environment_is_not_the_proof(run, monkeypatch) -> None:
    _systemd(monkeypatch, {"Id": ID, "Environment": _env("HOME=/srv/svc")})
    monkeypatch.setenv("HOME", "/srv/svc")  # looks like the unit's; must not matter
    assert run() == 1


@pytest.mark.parametrize("how", ["no_home", "unreadable_file", "manager_fails", "other_id"])
def test_a_definition_that_cannot_be_read_is_refused(
    run, tmp_path, monkeypatch, capsys, how
) -> None:
    props = {"Id": ID, "Environment": _env("HOME=/h", f"KIROCREW_HOME={run.caller}")}
    if how == "no_home":
        props["Environment"] = _env("PATH=/bin")
    elif how == "unreadable_file":
        bad = tmp_path / "bad.env"
        bad.write_bytes(b"\xff\xfe\x00")
        props["EnvironmentFiles"] = [f"{bad} (ignore_errors=no)"]
    elif how == "other_id":
        props["Id"] = ["other.service"]
    _systemd(monkeypatch, props)
    if how == "manager_fails":

        def _fail(user: bool):
            raise gateway_restart._Inconclusive("systemctl is not in a trusted system directory")

        monkeypatch.setattr(gateway_restart, "_systemd_show", _fail)
    assert run() == 1
    assert "Could not read which data home" in capsys.readouterr().err
    run.disable.assert_not_called()


@pytest.mark.parametrize("load", ["masked", "not-found"])
def test_a_scope_disable_does_not_stop_is_not_read(run, monkeypatch, load) -> None:
    # A masked unit, like a missing one, is skipped by disable; it must not refuse.
    _systemd(monkeypatch, {"Id": ID, "Environment": _env("HOME=/elsewhere")}, load=load)
    if load == "masked":
        monkeypatch.setattr(gateway_restart, "_systemd_show", MagicMock(side_effect=AssertionError))
    assert run() == 0


def test_an_up_scope_does_not_vouch_for_a_crash_looping_one(run, tmp_path, monkeypatch) -> None:
    # System unit up on the caller's home; user unit crash-looping on another home.
    # The live proof passes for the system unit, but disable stops both scopes.
    _systemd(
        monkeypatch,
        {"Id": ID, "Environment": _env("HOME=/h", f"KIROCREW_HOME={run.caller}")},
        {"Id": ID, "Environment": _env("HOME=/h", f"KIROCREW_HOME={tmp_path / 'b'}")},
    )
    monkeypatch.setattr(cli_server.service_controller, "is_service_up", lambda: True)
    monkeypatch.setattr(kept_grants, "port_in_this_home", lambda port: True)
    monkeypatch.setattr(kept_grants, "port_is_the_service", lambda port: True)
    monkeypatch.setattr(cli_server, "resolve_client_port", lambda port: 5476)
    assert run() == 1
    run.disable.assert_not_called()


def test_systemd_no_unit_installed_leaves_disable_to_say_so(run, monkeypatch) -> None:
    _systemd(monkeypatch, None)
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
        _plist(plist, {"HOME": "/srv/u", "KIROCREW_HOME": str(run.caller)})
    elif kind == "mismatch":
        _plist(plist, {"HOME": "/srv/u"})
    elif kind == "no_env":
        _plist(plist, None)
    else:
        plist.write_text("not a plist")
    assert run() == rc


def test_launchd_missing_plist_leaves_disable_to_say_so(run, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(controller, "current_platform", lambda: Platform.LAUNCHD)
    monkeypatch.setattr(macos, "PLIST_PATH", tmp_path / "absent.plist")
    assert run() == 0


def test_a_service_home_symlink_loop_is_refused_not_a_traceback(run, tmp_path, monkeypatch) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    _systemd(monkeypatch, {"Id": ID, "Environment": _env(f"KIROCREW_HOME={loop}")})
    assert run() == 1
    run.disable.assert_not_called()


def test_a_backslash_escape_in_an_environment_file_is_refused(run, tmp_path, monkeypatch) -> None:
    env = tmp_path / "kirocrew.env"
    env.write_text(f"KIROCREW_HOME={tmp_path}/a\\ b\n")
    _systemd(
        monkeypatch,
        {"Id": ID, "Environment": _env("HOME=/h"), "EnvironmentFiles": [str(env)]},
    )
    assert run() == 1
    run.disable.assert_not_called()
