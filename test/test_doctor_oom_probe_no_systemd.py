"""`kirocrew doctor`'s OOM-killer probe reads "no systemd to ask" as unknown.

In a container, on WSL without systemd, or on any host where systemd is not
PID 1 but the ``systemctl`` binary is installed, every ``systemctl is-active
<unit>`` fails the same way: a non-zero exit, nothing on stdout, and "System
has not been booted with systemd as init system (PID 1). Can't operate." on
stderr (the repo's own model of that host: ``test_service_linux_uninstall.py``).
In a chroot it exits 0 with empty stdout. No unit state is read, so the probe
answers ``None`` ("could not determine"), and the Memory Pressure section does
not warn: "a container or non-systemd host may run a killer doctor cannot see".

Kinds left as they are: every answer that prints a unit state (``active``,
``inactive``, ``failed``, an unknown unit's ``inactive`` or older systemd's
``unknown``).
"""

from __future__ import annotations

import subprocess

import pytest

from kiro_crew import cli_doctor

_NO_PID1 = "System has not been booted with systemd as init system (PID 1). Can't operate.\n"


def _pin_systemctl(monkeypatch, answer) -> list[list[str]]:
    monkeypatch.setattr(
        cli_doctor.platform_compat, "trusted_system_bin", lambda _n: "/usr/bin/systemctl"
    )
    calls: list[list[str]] = []

    def fake_run(cmd, **_k):
        calls.append(list(cmd))
        returncode, stdout, stderr = answer(cmd[-1])
        return subprocess.CompletedProcess(cmd, returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(cli_doctor.subprocess, "run", fake_run)
    return calls


_NO_STATE = pytest.mark.parametrize(
    "answer",
    [
        lambda _unit: (1, "", _NO_PID1 + "Failed to connect to bus: Host is down\n"),
        lambda _unit: (0, "", "Running in chroot, ignoring command 'is-active'\n"),
    ],
    ids=["systemd-not-pid1", "chroot"],
)


@_NO_STATE
def test_a_systemctl_that_reads_no_unit_state_is_unknown(monkeypatch, answer) -> None:
    calls = _pin_systemctl(monkeypatch, answer)
    assert cli_doctor._detect_userspace_oom_killer() is None
    assert [c[-1] for c in calls] == list(cli_doctor._OOM_KILLER_UNITS)


@_NO_STATE
def test_a_swapless_container_gets_no_freeze_warning(monkeypatch, capsys, answer) -> None:
    _pin_systemctl(monkeypatch, answer)
    monkeypatch.setattr(cli_doctor.sys, "platform", "linux")
    monkeypatch.setattr(cli_doctor, "_swap_total_kib", lambda: 0)
    issues = ["pre-existing"]

    cli_doctor._doctor_memory_pressure(issues)

    out = capsys.readouterr().out
    assert "none active" not in out, out
    assert "freeze risk: ⚠️" not in out, out
    assert "oom killer:  ⏹ could not determine" in out
    assert "freeze risk: ⏹ unknown" in out
    assert issues == ["pre-existing"]


@pytest.mark.parametrize(
    "answer",
    [(3, "inactive\n"), (4, "inactive\n"), (3, "unknown\n"), (3, "failed\n")],
    ids=["inactive", "unknown-unit-inactive", "old-systemd-unknown", "failed"],
)
def test_an_answered_inactive_state_is_none_active(monkeypatch, answer) -> None:
    _pin_systemctl(monkeypatch, lambda _unit: (*answer, ""))
    assert cli_doctor._detect_userspace_oom_killer() is False


@pytest.mark.parametrize("active", cli_doctor._OOM_KILLER_UNITS)
def test_an_active_unit_is_named(monkeypatch, active) -> None:
    _pin_systemctl(
        monkeypatch, lambda unit: (0, "active\n", "") if unit == active else (3, "inactive\n", "")
    )
    assert cli_doctor._detect_userspace_oom_killer() == active
