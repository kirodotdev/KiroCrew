"""A refused ``pod restart`` stops nothing and records nothing.

``--memory`` / ``--cpu`` reach the env file only after every refusal has passed and the
pod is stopped, and a pinned checkout with no runnable venv entry point is refused
before the halt on every backend. The fixtures come from ``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cp,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
    requires_posix_pod_lifecycle,
)

from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import provision as prov
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import runtime_lifecycle as lc
from kiro_crew.pod.config import PodConfig

pytestmark = requires_posix_pod_lifecycle


@pytest.fixture
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setattr(rt, "require_backend", lambda: None)
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    monkeypatch.setattr(pod_cli, "_audit", lambda *a, **k: None)
    monkeypatch.setattr(pod_cli, "_wait_healthy", lambda *a, **k: 403)
    monkeypatch.setattr(lc.detached, "selected", lambda: False)
    c = PodConfig.load()
    co = _ready_worktree(tmp_path / "wts", "demo")
    rt.write_env_file(c, "demo", {"CHECKOUT": str(co), "MEMORY": "4G"})
    return c


def _restart(cfg: PodConfig) -> None:
    pod_cli._restart(
        cfg,
        argparse.Namespace(name="demo", json=True, wait_secs=None, memory="6G", cpu=None),
    )


def _live_port(cfg: PodConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rt, "derive_port", lambda c, n: c.live_port)


def _bad_recorded_limit(cfg: PodConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    rt.write_env_file(cfg, "demo", {"CPU": "lots"})


def _no_venv(cfg: PodConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    prov.venv_bin(Path(rt.read_env_file(cfg, "demo")["CHECKOUT"])).unlink()


def _no_dist(cfg: PodConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    dist = prov.dist_dir(Path(rt.read_env_file(cfg, "demo")["CHECKOUT"]))
    dist.rename(dist.with_name("dist.kept"))  # rename-ok: a test's own folder


def _halt_fails(cfg: PodConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lc, "halt_pod", lambda c, n: _cp(returncode=1, stderr="stuck"))


def _env_file_is_a_link(cfg: PodConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    env = cfg.env_file("demo")
    kept = env.with_name("kept.env")
    env.rename(kept)  # rename-ok: a test's own file, no other handle
    env.symlink_to(kept)
    monkeypatch.setattr(lc, "halt_pod", lambda c, n: pytest.fail("must not stop"))


@pytest.mark.parametrize(
    "refuse",
    [_live_port, _bad_recorded_limit, _no_venv, _no_dist, _halt_fails, _env_file_is_a_link],
)
def test_a_refused_restart_leaves_the_env_file_as_it_was(
    cfg: PodConfig, monkeypatch: pytest.MonkeyPatch, refuse
) -> None:
    halted: list[str] = []
    monkeypatch.setattr(lc, "halt_pod", lambda c, n: halted.append(n) or _cp())
    monkeypatch.setattr(lc, "start_pod", lambda c, n: pytest.fail("must not start"))
    refuse(cfg, monkeypatch)
    before = cfg.env_file("demo").read_bytes()
    with pytest.raises(SystemExit):
        _restart(cfg)
    assert cfg.env_file("demo").read_bytes() == before
    assert halted == []


def test_the_start_reads_the_new_limits(cfg: PodConfig, monkeypatch: pytest.MonkeyPatch) -> None:
    """Written after the halt and before the start, which renders them."""
    seen: list[tuple[str, str]] = []

    def record(step: str):
        def act(c: PodConfig, n: str):
            seen.append((step, rt.read_env_file(c, n)["MEMORY"]))
            return _cp()

        return act

    monkeypatch.setattr(lc, "halt_pod", record("halt"))
    monkeypatch.setattr(lc, "start_pod", record("start"))
    assert lc.restart_pod(cfg, "demo", {"MEMORY": "6G"}).returncode == 0
    assert seen == [("halt", "4G"), ("start", "6G")]


@pytest.mark.parametrize("macos", [False, True], ids=["systemd", "launchd"])
def test_a_checkout_without_its_venv_keeps_the_running_pod(
    cfg: PodConfig, monkeypatch: pytest.MonkeyPatch, macos: bool
) -> None:
    monkeypatch.setattr(rt, "IS_MACOS", macos)
    _no_venv(cfg, monkeypatch)
    monkeypatch.setattr(lc, "halt_pod", lambda c, n: pytest.fail("must not stop"))
    cp = lc.restart_pod(cfg, "demo")
    assert cp.returncode == 1
    assert "has no runnable" in cp.stderr and "Nothing was stopped" in cp.stderr


def test_a_checkout_without_its_dashboard_keeps_the_running_pod(
    cfg: PodConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_dist(cfg, monkeypatch)
    monkeypatch.setattr(lc, "halt_pod", lambda c, n: pytest.fail("must not stop"))
    cp = lc.restart_pod(cfg, "demo")
    assert cp.returncode == 1
    assert "no built dashboard" in cp.stderr and "Nothing was stopped" in cp.stderr


def test_limits_that_cannot_be_written_after_the_halt_still_start_the_pod(
    cfg: PodConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    started: list[str] = []
    monkeypatch.setattr(lc, "halt_pod", lambda c, n: _cp())
    monkeypatch.setattr(lc, "start_pod", lambda c, n: started.append(n) or _cp())

    def full(*_a: object, **_k: object) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(rt, "write_env_file", full)
    with pytest.raises(SystemExit):
        _restart(cfg)
    assert started == ["demo"]
    assert "the new limits were not recorded" in "".join(capsys.readouterr())
