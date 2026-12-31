"""A pod whose boot applied no saved sign-in, on a host that saved one, is not silent.

The saved sign-in (``pods.sign_in`` and the pods' key in the host's data home) is applied by
the pod's BOOT (``pod/runtime_boot.py``), and the boot is the pod checkout's own
``kirocrew`` (``pod/unit.py`` pins ``ExecStart`` to the checkout's venv). A checkout whose
code predates the saved sign-in boots signed out and writes no record, while the host holds
the key and says so. Today ``pod status --json`` then reports ``sign_in`` and
``sign_in_problem`` as ``null``, the same as for a pod that never booted, so nothing tells
the owner why the pod's chat answers "Not signed in". The fixtures come from
``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
)

from kiro_crew import pod_host_sign_in
from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.synthetic_credentials import synth

_KEY = "ksk_" + synth(40, seed=11)


def _host_home(root: Path) -> Path:
    """A host data home that saved ``api_key`` for pods, and the pods' key."""
    home = root / "host-crew"
    home.mkdir(parents=True)
    (home / "config.json").write_text(json.dumps({"pods": {"sign_in": "api_key"}}))
    (home / ".env").write_text(f"{CRED_POD_KIRO_API_KEY}={_KEY}\n")
    return home


@pytest.fixture
def plane(tmp_path, monkeypatch) -> PodConfig:
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setattr(rt, "_git_worktrees", lambda ref: {})
    monkeypatch.setattr(rt, "require_backend", lambda: None)
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    monkeypatch.setattr(rt, "is_active", lambda cfg, n: True)
    monkeypatch.setattr(rt, "health", lambda cfg, n, p, timeout=3: 200)
    monkeypatch.setattr(rt, "active_names", lambda cfg: {"old"})
    cfg = PodConfig.load()
    cfg.pods_dir.mkdir(parents=True)
    return cfg


@pytest.mark.xfail(
    strict=True,
    reason=(
        "pod sign-in finding: a boot from a checkout that predates the saved sign-in "
        "applies nothing and records nothing, and status cannot tell that from a pod "
        "that never booted"
    ),
)
def test_a_running_pod_whose_boot_applied_no_saved_sign_in_names_why(
    plane, tmp_path, capsys
) -> None:
    from kiro_crew.pod import cli as pod_cli

    host_home = _host_home(tmp_path)
    # What the host's own ``pod up`` records (pod/cli.py), for a boot that never reads it.
    (plane.pods_dir / "old.env").write_text(
        f"PORT=7811\n{pod_host_sign_in.HOST_HOME_KEY}={host_home}\n"
    )
    # The boot of an older checkout ran: its home exists, it wrote no sign-in record.
    rt.pod_home(plane, "old").mkdir(parents=True)

    pod_cli._status(plane, argparse.Namespace(name="old", json=True))
    status = json.loads(capsys.readouterr().out)

    assert status["status"] == "up"
    assert status["sign_in_problem"], status
