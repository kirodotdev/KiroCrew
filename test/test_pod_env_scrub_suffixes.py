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


def _exec_env(
    cfg: PodConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> dict:
    """Run ``exec_in_pod`` with ``execve`` stubbed; return the env it would exec with."""
    seen: list[dict] = []
    monkeypatch.setattr(rt, "IS_WINDOWS", False)
    monkeypatch.setattr(rt.os, "chdir", lambda _p: None)
    monkeypatch.setattr(rt.os, "execve", lambda _path, _argv, env: seen.append(env))
    rt.exec_in_pod(cfg, "x", argv)
    assert len(seen) == 1
    return seen[0]


def test_pod_exec_eval_keeps_every_eval_arm_key_and_nothing_else_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pod exec NAME eval` reads its arm's sign-in from the operator's shell; any
    other verb, the shared `pod_context` env and the pod's gateway never get it."""
    from kiro_crew.eval.arms import ARMS

    arm_keys = {k for arm in ARMS.values() for k in arm.env_keys}
    for key in arm_keys:
        monkeypatch.setenv(key, f"eval-{key}")
    monkeypatch.setenv("OPENAI_API_KEY", "not-an-arm-key")
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    cfg = PodConfig.load()
    rt.pin_checkout(cfg, "x", _ready_worktree(tmp_path, "x"))
    eval_env = _exec_env(cfg, tmp_path, monkeypatch, ["eval", "tasks"])
    assert {k for k in arm_keys if eval_env.get(k) != f"eval-{k}"} == set()
    assert "OPENAI_API_KEY" not in eval_env
    assert "ANTHROPIC_API_KEY" not in _exec_env(cfg, tmp_path, monkeypatch, ["status"])
    assert "ANTHROPIC_API_KEY" not in rt.pod_context(cfg, "x")[1]
    assert "ANTHROPIC_API_KEY" not in rt.build_pod_env(
        cfg, tmp_path / "home", 7999, tmp_path / "co"
    )
