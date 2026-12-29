"""``build_pod_env`` scrubs secret-shaped names, not only ``*_TOKEN``.

A pod's gateway starts from the caller's environment. A name ending in ``_API_KEY``,
``_SECRET``, ``_PASSWORD`` or ``_PAT`` is a secret the pod has no use for, so it is
dropped like ``*_TOKEN``; ``AWS_*`` and the explicit pass-through list stay.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
    cfg_fixture,
)

from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

_SCRUBBED = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DB_PASSWORD",
    "KIROCREW_INTERNAL_SECRET",
    "KIROCREW_PROXY_SECRET",
    "AZURE_DEVOPS_EXT_PAT",
    "GITHUB_TOKEN",
)


def test_secret_suffixes_are_scrubbed(
    cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in _SCRUBBED:
        monkeypatch.setenv(key, f"live-{key}")
    env = rt.build_pod_env(cfg, tmp_path / "home", 7999, tmp_path / "co")
    assert [k for k in _SCRUBBED if k in env] == []


def test_pass_through_and_aws_keys_are_kept(
    cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert rt._POD_ENV_SCRUB_PASS_THROUGH == frozenset({"KIRO_API_KEY"})
    kept = {
        "KIRO_API_KEY": "ksk-model",
        "AWS_SECRET_ACCESS_KEY": "aws-secret",
        "AWS_SESSION_TOKEN": "sts-temp",
        "AWS_EXAMPLE_SECRET": "aws-shaped",
    }
    for key, value in kept.items():
        monkeypatch.setenv(key, value)
    env = rt.build_pod_env(cfg, tmp_path / "home", 7999, tmp_path / "co")
    assert {k: env.get(k) for k in kept} == kept


def test_pod_exec_keeps_every_eval_arm_key_the_gateway_drops(
    cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pod exec NAME eval` reads its arm's sign-in from the operator's shell; the
    pod's gateway still never inherits it."""
    from kiro_crew.eval.arms import ARMS

    arm_keys = {k for arm in ARMS.values() for k in arm.env_keys}
    for key in arm_keys:
        monkeypatch.setenv(key, f"eval-{key}")
    monkeypatch.setenv("OPENAI_API_KEY", "not-an-arm-key")
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    cfg = PodConfig.load()
    rt.pin_checkout(cfg, "x", _ready_worktree(tmp_path, "x"))
    _, exec_env = rt.pod_context(cfg, "x")
    assert {k for k in arm_keys if exec_env.get(k) != f"eval-{k}"} == set()
    assert "OPENAI_API_KEY" not in exec_env
    gateway_env = rt.build_pod_env(cfg, tmp_path / "home", 7999, tmp_path / "co")
    assert "ANTHROPIC_API_KEY" not in gateway_env
    assert rt._POD_EXEC_SCRUB_PASS_THROUGH == frozenset({"ANTHROPIC_API_KEY"})
