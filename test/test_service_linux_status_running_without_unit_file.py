"""``kirocrew service status`` names a gateway that still runs after its unit file
was removed, instead of reading that scope as ``not installed``.

When the unit's file is deleted and the manager reloaded while the gateway runs
(``rm`` and ``daemon-reload``, or a per-user cleanup's ``mv`` and
``daemon-reload`` done before its ``stop``), systemd keeps the unit with
``LoadState=not-found`` and our own ``Id`` for as long as its process lives. The
same read makes :func:`is_up` true, so ``service status`` exits 0, and
:func:`is_active` true, so ``kirocrew stop`` and ``restart`` act on the unit, so
the status text must not say the scope has no unit. A ``not-found`` unit with no
process, or one that is not ours, still reads ``not installed``.

The fake answers ``systemctl`` the way systemd prints such a unit; nothing is
spawned.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from service_helpers import (  # noqa: F401 -- autouse fixtures, found by name
    _DEAD,
    _RUNNING,
    _clear_sudo_user,
    _fake_systemctl,
    _no_host_env_file,
    _no_host_unit_files,
    _posix_installer_path,
)

from kiro_crew.service.common import SERVICE_NAME

_CRASH_LOOP = {"ActiveState": "activating", "SubState": "auto-restart", "Result": "exit-code"}
_FAILED = {"ActiveState": "failed", "SubState": "failed", "Result": "exit-code"}
_NO_ACTIVE_STATE = {"ActiveState": "", "SubState": ""}


@pytest.fixture(autouse=True)
def _not_root(_floor_monkeypatch):
    from kiro_crew.service import linux as svc_linux

    _floor_monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
    _floor_monkeypatch.setenv("USER", "tester")


def _unit_in(scope, state, *, load="not-found", unit_id=f"{SERVICE_NAME}.service"):
    """A fake whose *scope* holds the unit in *state*; the other scope holds none."""
    if scope == "user":
        return _fake_systemctl(system=None, user=state, user_load=load, user_id=unit_id)
    return _fake_systemctl(system=state, user=None, system_load=load, system_id=unit_id)


def _read(run):
    from kiro_crew.service import linux as svc_linux

    with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
        return svc_linux.status(), svc_linux.is_up(), svc_linux.is_active()


def _headline(out, scope):
    return next(line for line in out.splitlines() if line.startswith(f"{scope} scope:"))


def _status_calls(run, scope):
    return [c for c in run.calls if "status" in c and ("--user" in c) == (scope == "user")]


@pytest.mark.parametrize("scope", ["system", "user"])
@pytest.mark.parametrize(
    ("state", "up"), [(_RUNNING, True), (_CRASH_LOOP, False)], ids=["active", "crash-loop"]
)
def test_a_running_unit_whose_file_was_removed_reads_as_running_with_its_file_gone(
    scope, state, up
):
    run = _unit_in(scope, state)
    out, is_up, is_active = _read(run)

    # The exit code follows `is_up` (up only when active); `stop` and `restart`
    # follow `is_active`, which reaches the unit either way.
    assert (is_up, is_active) == (up, True)
    assert _headline(out, scope) == (
        f"{scope} scope: {state['ActiveState']} ({state['SubState']}), "
        "its unit file is gone (load state not-found)"
    ), out
    # The manager's own block for that scope is shown, as for any unit it holds.
    assert _status_calls(run, scope) and f"({scope} scope block)" in out, out
    other = "user" if scope == "system" else "system"
    assert _headline(out, other) == f"{other} scope: not installed", out
    # Read-only: only `show` and `status`, never sudo.
    assert all("sudo" not in c and ("show" in c or "status" in c) for c in run.calls), run.calls


@pytest.mark.parametrize("scope", ["system", "user"])
@pytest.mark.parametrize(
    ("state", "unit_id"),
    [
        (_DEAD, f"{SERVICE_NAME}.service"),
        (_FAILED, f"{SERVICE_NAME}.service"),
        (_NO_ACTIVE_STATE, f"{SERVICE_NAME}.service"),
        (_RUNNING, "shared.service"),
    ],
    ids=["stopped", "failed", "no-active-state", "alias"],
)
def test_a_not_found_unit_with_no_gateway_of_ours_still_reads_not_installed(scope, state, unit_id):
    run = _unit_in(scope, state, unit_id=unit_id)
    out, _, _ = _read(run)

    assert _headline(out, scope) == f"{scope} scope: not installed", out
    assert not _status_calls(run, scope), run.calls


def test_a_running_masked_unit_is_named_by_its_state_alone():
    """A runtime mask leaves the unit's load state ``masked``, not ``not-found``:
    its headline names the state and nothing about a unit file."""
    run = _unit_in("system", _RUNNING, load="masked")
    out, _, _ = _read(run)

    assert _headline(out, "system") == "system scope: active (running)", out
