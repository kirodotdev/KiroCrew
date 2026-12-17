"""On systemd v237 to v241 a unit this build rendered reads as current in
``kirocrew service status`` and ``kirocrew doctor``.

Those releases have the ``RestartPreventExitStatus`` property (its type is the
``(aiai)`` exit-status struct, added in v237), but their ``systemctl`` has no
printer for that type until v242, so ``systemctl show --all -p
RestartPreventExitStatus`` prints the placeholder
``RestartPreventExitStatus=[unprintable]`` instead of the loaded list. The
placeholder says nothing about the unit: read as a value that lacks 78, it told
the owner in every ``service status``, and as a ``doctor`` issue, that a current
unit lags this build, and the re-install it named could not clear it.

The fake answers each lag query the way systemd v239 prints it for a unit
``render_unit`` wrote: ``StartLimitIntervalUSec=5min``, ``Restart=always`` and
the placeholder. Nothing is spawned.
"""

from __future__ import annotations

import subprocess
from unittest.mock import patch

import pytest
from service_helpers import (  # noqa: F401 -- autouse fixtures, found by name
    _RUNNING,
    _UNIT,
    _clear_sudo_user,
    _fake_systemctl,
    _no_host_env_file,
    _no_host_unit_files,
    _posix_installer_path,
)

from kiro_crew.service.common import Platform

_FAILED = {"ActiveState": "failed", "SubState": "failed", "Result": "exit-code"}

#: What v239's ``systemctl show --all -p <name>`` prints for a current unit, keyed
#: by the first property each lag query names.
_SHOW_239 = {
    "RestartPreventExitStatus": "RestartPreventExitStatus=[unprintable]",
    "StartLimitBurst": "StartLimitIntervalUSec=5min\nStartLimitBurst=3",
    "Restart": "Restart=always",
    "DropInPaths": "DropInPaths=",
    "ExecStart": (
        "ExecStart={ path=/usr/local/bin/kirocrew ; argv[]=/usr/local/bin/kirocrew gateway"
        " ; ignore_errors=no ; start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null)"
        " ; status=0/0 }"
    ),
}


@pytest.fixture(autouse=True)
def _not_root(_floor_monkeypatch, tmp_path):
    from kiro_crew.service import linux as svc_linux

    _floor_monkeypatch.setattr(svc_linux.os, "geteuid", lambda: 1000, raising=False)
    _floor_monkeypatch.setenv("USER", "tester")
    _floor_monkeypatch.setattr(svc_linux, "UNIT_PATH", tmp_path / "system" / _UNIT)


def _on_v239(scope, state, shown=_SHOW_239):
    """A ``_fake_systemctl`` with the unit loaded in *scope* (none in the other),
    whose ``show --all`` lag queries answer from *shown*."""
    if scope == "user":
        run = _fake_systemctl(system=None, user=state)
    else:
        run = _fake_systemctl(system=state, user=None)

    def wrapped(argv, *a, **k):
        tokens = list(argv)
        wrapped.calls.append(tokens)
        if "show" in tokens and "--all" in tokens:
            asked = tokens[tokens.index("-p") + 1]
            return subprocess.CompletedProcess(tokens, 0, shown.get(asked, "") + "\n", "")
        return run(argv, *a, **k)

    wrapped.calls = []
    return wrapped


@pytest.mark.parametrize("scope", ["system", "user"])
@pytest.mark.parametrize("state", [_RUNNING, _FAILED], ids=["active", "failed"])
def test_a_current_unit_on_systemd_239_reads_clean(scope, state):
    from kiro_crew.service import linux as svc_linux

    run = _on_v239(scope, state)
    with patch("kiro_crew.service.linux.subprocess.run", side_effect=run):
        notes = svc_linux.stale_unit_notes()
        out = svc_linux.status()

    # The exemption check ran in that scope, against the v239 answer.
    asked = [c for c in run.calls if "RestartPreventExitStatus" in c]
    assert asked and all(("--user" in c) == (scope == "user") for c in asked), run.calls
    assert notes == [], notes
    assert "Warning:" not in out, out
    assert f"{scope} scope: {state['ActiveState']} ({state['SubState']})" in out, out


def test_doctor_counts_no_issue_for_a_current_unit_on_systemd_239(capsys):
    from kiro_crew import cli_doctor
    from kiro_crew.service import controller

    issues: list[str] = []
    with (
        patch("kiro_crew.service.linux.subprocess.run", side_effect=_on_v239("system", _RUNNING)),
        patch.object(controller, "current_platform", return_value=Platform.SYSTEMD),
        patch.object(controller, "installed_service_has_managed_marker", return_value=True),
    ):
        cli_doctor._doctor_managed_service_policy(issues)

    out = capsys.readouterr().out
    assert issues == [], (issues, out)
    assert "unit:" not in out and "restart:" not in out, out


def test_a_lag_systemd_239_prints_is_still_named():
    """Only the placeholder makes no claim: an older unit's start-rate cap and
    ``Restart=``, which v239 prints, are each named."""
    from kiro_crew.service import linux as svc_linux

    shown = {
        **_SHOW_239,
        "StartLimitBurst": "StartLimitIntervalUSec=10s\nStartLimitBurst=5",
        "Restart": "Restart=on-failure",
    }
    with patch(
        "kiro_crew.service.linux.subprocess.run", side_effect=_on_v239("system", _RUNNING, shown)
    ):
        notes = svc_linux.stale_unit_notes()
        restart = svc_linux.restart_policy_notes()

    assert len(notes) == 1 and "caps restarts at 5 starts in 10s" in notes[0], notes
    assert len(restart) == 1 and "`Restart=on-failure`" in restart[0], restart
