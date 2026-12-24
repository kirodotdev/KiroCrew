"""``host_login`` on the detached backend: the boot hands over the host socket, and the
host's lend accepts only the pod's recorded gateway process.

The lend's host-side check (``dashboard/handlers/pod_host_sign_in._not_pod_gateway``)
asks ``runtime.main_pid`` for the pod, which on a Linux host with no systemd user
manager is the verified leader of the pod's run record (``pod/detached.py``). These
tests run that check against a real process whose environment carries the run id, so a
record, a process that is not the leader, and a leader that has exited are all
judged the way the lend judges them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
)

from kiro_crew import _process_group_supervisor, platform_compat
from kiro_crew import pod_host_sign_in as phs
from kiro_crew.dashboard.handlers import pod_host_sign_in as handler
from kiro_crew.pod import detached
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import sign_in as pod_sign_in
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="detached is Linux"),
    pytest.mark.skipif(not _process_group_supervisor.can_reap(), reason="needs pidfd"),
]

_RUN_ID = "wt:" + "e" * 32
_SOCKET = "/h/dashboard-1.sock"


@pytest.fixture
def cfg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> PodConfig:
    monkeypatch.setenv(detached.BACKEND_ENV, "auto")
    # A host not booted with systemd, the one host that runs detached pods.
    monkeypatch.setattr(detached, "SYSTEMD_BOOTED_MARKER", tmp_path / "not-booted")
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    return PodConfig.load()


def _host(tmp_path: Path) -> Path:
    home = tmp_path / "host-crew"
    home.mkdir(exist_ok=True)
    doc = {"pods": {"sign_in": "host_login", "host_login_allowed": True}}
    (home / "config.json").write_text(json.dumps(doc), encoding="utf-8")
    return home


def test_a_detached_host_login_boot_hands_the_gateway_the_host_socket(
    cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(phs, "lend_grant_held", lambda: True)
    monkeypatch.setattr(phs, "host_can_lend", lambda: True)
    monkeypatch.setattr(phs, "host_socket_for_pod", lambda port, c, host_login=False: _SOCKET)
    monkeypatch.setenv(detached.RUN_ID_ENV, _RUN_ID)
    attached: list[dict[str, str]] = []
    monkeypatch.setattr(detached, "attach_gateway_output", lambda h, e: attached.append(e))
    rt.pin_checkout(cfg, "x", _ready_worktree(tmp_path, "x"))
    rt.write_env_file(cfg, "x", {"HOST_HOME": str(_host(tmp_path)), "SIGN_IN": "host_login"})
    monkeypatch.setattr(rt, "derive_port", lambda c, n: 7811)
    execs: list[dict[str, str]] = []
    monkeypatch.setattr(os, "execve", lambda path, argv, env: execs.append(env))
    rt.boot(cfg, "x")
    assert len(execs) == 1 and attached and attached[0] is execs[0]
    env = execs[0]
    assert env[phs.SOCKET_ENV] == _SOCKET
    assert "KIRO_API_KEY" not in env
    assert pod_sign_in.applied_mode(rt.pod_home(cfg, "x")) == "host_login"
    assert pod_sign_in.applied_problem(rt.pod_home(cfg, "x")) is None


@pytest.fixture
def leader(cfg: PodConfig) -> Iterator[subprocess.Popen[bytes]]:
    """A live process carrying the run id, recorded as pod ``wt``'s leader."""
    env = dict(os.environ)
    env[detached.RUN_ID_ENV] = _RUN_ID
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time\nwhile True: time.sleep(1)"],
        env=env,
        start_new_session=True,
    )
    try:
        wait_until(lambda: platform_compat.get_process_start_id(proc.pid))
        record = {
            "pid": proc.pid,
            "start_id": platform_compat.get_process_start_id(proc.pid),
            "incarnation": platform_compat.process_incarnation_id(proc.pid),
            "run_id": _RUN_ID,
            "name": "wt",
        }
        cfg.make_owner_only_pods_dir()
        detached.record_path(cfg, "wt").write_text(json.dumps(record))
        yield proc
    finally:
        platform_compat.kill_popen_tree(proc)
        proc.wait(timeout=default_timeout())


def test_the_lend_accepts_the_recorded_leader_and_refuses_any_other_process(
    cfg: PodConfig, leader: subprocess.Popen[bytes]
) -> None:
    assert rt.main_pid(cfg, "wt") == leader.pid
    # The leader shares this test's namespaces, as a pod started outside every sandbox does.
    assert handler._not_pod_gateway("wt", leader.pid) == ""
    assert handler._not_pod_gateway("wt", os.getpid()) == "not_pod_gateway"
    assert handler._not_pod_gateway("other", leader.pid) == "pod_not_running"


def test_the_lend_refuses_a_leader_that_is_gone(
    cfg: PodConfig, leader: subprocess.Popen[bytes]
) -> None:
    platform_compat.kill_popen_tree(leader)
    leader.wait(timeout=default_timeout())
    assert handler._not_pod_gateway("wt", leader.pid) in ("peer_gone", "pod_not_running")
