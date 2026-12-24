"""The pod CLI's own steps on the detached backend: `pod up`, `pod down` and doctor.

A host not booted with systemd is the only host that runs detached pods (the boot
marker is pinned here; the floor's ``KIROCREW_POD_BACKEND=systemd`` is undone). No
pod is started: each test stops at a refusal or at the backend call it replaces.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew import cli_doctor, sandbox_launch_mark
from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import cli_down, detached
from kiro_crew.pod import provision as prov
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="detached is Linux")

NAME = "solo"


def _must_not_run(*_args: object, **_kwargs: object) -> object:
    pytest.fail("the refusal must come before this runs")


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    monkeypatch.setenv(detached.BACKEND_ENV, "auto")
    monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "not-booted")
    monkeypatch.setattr(sandbox_launch_mark, "launched_in_sandbox", lambda: False)
    monkeypatch.setattr(pod_cli, "_audit", lambda *_a, **_k: None)
    return PodConfig.load()


def _pin(cfg: PodConfig, checkout: Path) -> Path:
    env_file = cfg.env_file(NAME)
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(f"CHECKOUT={checkout}\n", encoding="utf-8")
    return env_file


def test_plain_down_keeps_the_pin_when_the_detached_stop_fails(
    cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A detached stop of a name with no run record succeeds, so a failure is never the
    never-used name's harmless no-op, even with no HOME and nothing running."""
    env_file = _pin(cfg, tmp_path / "checkout")
    monkeypatch.setattr(cli_down, "_facade", lambda: pod_cli)
    monkeypatch.setattr(
        detached,
        "stop",
        lambda _c, _n: subprocess.CompletedProcess(
            [], 1, "", "its run record could not be removed"
        ),
    )

    with pytest.raises(SystemExit) as exc:
        cli_down._down(cfg, argparse.Namespace(name=NAME, json=False))

    assert exc.value.code != 0
    assert env_file.is_file()


def test_up_refuses_an_old_checkout_before_the_pin_and_the_build(
    cfg: PodConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Nothing is pinned, claimed or built for a start the backend refuses anyway."""
    checkout = tmp_path / "old-checkout"
    checkout.mkdir()
    monkeypatch.setattr(pod_cli, "_require_up_user_bus", lambda *_a, **_k: None)
    monkeypatch.setattr(prov, "has_venv", _must_not_run)
    monkeypatch.setattr(rt, "pin_checkout", _must_not_run)
    args = {"name": NAME, "json": False, "seed": "", "ttl": "2h", "provision": False}

    with pytest.raises(SystemExit) as exc:
        pod_cli._up(cfg, argparse.Namespace(**args, checkout=str(checkout)))

    assert exc.value.code != 0
    assert "predates detached pods" in capsys.readouterr().err
    assert not cfg.env_file(NAME).exists()


def _doctor_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_doctor.sys, "platform", "linux")
    monkeypatch.setattr(cli_doctor.shutil, "which", lambda n: f"/usr/bin/{n}")
    monkeypatch.setattr(rt, "user_manager_unit", lambda uid=None: "/usr/lib/user@.service")
    monkeypatch.setattr(rt, "probe_user_bus", _must_not_run)


def test_doctor_reports_the_detached_backend_not_the_systemd_bus(
    cfg: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A container may ship systemctl and the user-manager unit without running them."""
    _doctor_linux(monkeypatch)
    monkeypatch.setattr(detached, "require_backend", lambda: None)
    issues: list[str] = []

    cli_doctor._doctor_pod_session_bus(issues)

    out = capsys.readouterr().out
    assert "✅ detached processes" in out
    assert "not enforced" in out
    assert "linger" not in out and "session bus" not in out
    assert issues == []


def test_doctor_reports_why_the_detached_backend_cannot_run(
    cfg: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _doctor_linux(monkeypatch)

    def no_pidfd() -> None:
        raise rt.PodBackendAbsent("detached pods need a Linux kernel with pidfd")

    monkeypatch.setattr(detached, "require_backend", no_pidfd)
    issues: list[str] = []

    cli_doctor._doctor_pod_session_bus(issues)

    out = capsys.readouterr().out
    assert "❌ detached processes: detached pods need a Linux kernel with pidfd" in out
    assert "linger" not in out
    assert issues == []
