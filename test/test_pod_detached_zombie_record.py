"""A gateway that exited but was never reaped is not a live gateway.

On a host whose PID 1 never reaps (a container started on a plain command, where
pods run as detached processes), a pod gateway killed from outside stays a zombie
with its start time still readable. Its pid record then matched its start identity,
so the next gateway on that port declined to write its own record, and the pod's
ownership could not be proven: `pod up` withheld the pod's credential with a remedy
that cannot work while the zombie remains. The zombie here is a real one: a child
this test starts and does not reap.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

from kiro_crew import platform_compat
from kiro_crew.instances import run_marker
from kiro_crew.pod import runtime_attestation
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")


@pytest.fixture
def zombie() -> Iterator[int]:
    child = subprocess.Popen([sys.executable, "-c", ""])
    try:
        wait_until(
            lambda: platform_compat.pid_is_zombie(child.pid) is True,
            timeout=default_timeout(),
            describe=lambda: f"child {child.pid} is not a zombie yet",
        )
        yield child.pid
    finally:
        child.wait(timeout=default_timeout())


def _record(path: Path, pid: int) -> None:
    token = run_marker.pid_start_token(pid)
    assert token, "the zombie's start time must still read back for this test to mean anything"
    path.parent.mkdir(parents=True, exist_ok=True)
    run_marker._start_path_for(path).write_text(token + "\n", encoding="utf-8")
    path.write_text(f"{pid}\n", encoding="utf-8")


def test_a_zombie_named_by_the_pid_record_is_no_rival_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zombie: int
) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _record(run_marker.pid_path(5477), zombie)
    assert (
        run_marker.pid_start_token(zombie)
        == run_marker.read_pid_record_path(run_marker.pid_path(5477))[1]
    )
    assert run_marker._record_names_another_live_gateway(5477, os.getpid()) is False


def test_a_zombie_named_by_a_pods_pid_record_proves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, zombie: int
) -> None:
    cfg = PodConfig.load()
    monkeypatch.setattr(PodConfig, "home_dir", lambda self, name: tmp_path / name)
    _record(runtime_attestation._pod_pid_record_path(cfg, "wt", 7933), zombie)
    assert runtime_attestation._pod_recorded_pid(cfg, "wt", 7933) is None


def test_a_live_process_named_by_a_pods_pid_record_still_proves_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = PodConfig.load()
    monkeypatch.setattr(PodConfig, "home_dir", lambda self, name: tmp_path / name)
    _record(runtime_attestation._pod_pid_record_path(cfg, "wt", 7933), os.getpid())
    assert runtime_attestation._pod_recorded_pid(cfg, "wt", 7933) == os.getpid()
