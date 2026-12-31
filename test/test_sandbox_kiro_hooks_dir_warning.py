"""The warning a rejected ``agent.kiro_hooks_dir`` setting logs: once, and again only after
an accepted setting in between."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest

from kiro_crew import agent, sandbox

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")


@pytest.fixture
def hooks_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    crew = home / ".kiro" / "crew"
    crew.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    monkeypatch.setattr(sandbox, "config_dir", lambda: crew)
    monkeypatch.setattr(sandbox, "kiro_agents_dir", lambda: home / ".kiro" / "agents")
    monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", home / ".kiro" / "hooks")
    return home


@_POSIX_ONLY
def test_rejected_hooks_dir_warning_retains_one_fixed_size_fingerprint(
    hooks_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from kiro_crew.agent_materialization import kiro_hooks

    monkeypatch.setattr(kiro_hooks, "_WARNED_REJECTED_KIRO_HOOKS_DIR", None, raising=False)
    with caplog.at_level(logging.WARNING):
        for index in range(20):
            value = f"~/.ssh/hooks-{index}"
            assert (
                kiro_hooks.resolve_kiro_hooks_dir({"kiro_hooks_dir": value}, audit=False)
                == hooks_home / ".kiro" / "hooks"
            )
    fingerprint = kiro_hooks._WARNED_REJECTED_KIRO_HOOKS_DIR
    assert isinstance(fingerprint, str)
    assert len(fingerprint) == 64
    assert all(character in "0123456789abcdef" for character in fingerprint)


@_POSIX_ONLY
def test_a_muted_host_scan_leaves_the_rejection_warning_to_the_next_reader(
    hooks_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from kiro_crew.agent_materialization import kiro_hooks

    monkeypatch.setattr(kiro_hooks, "_WARNED_REJECTED_KIRO_HOOKS_DIR", None, raising=False)
    rejected = {"kiro_hooks_dir": "~/.ssh/hooks"}
    with caplog.at_level(logging.WARNING):
        previous = kiro_hooks.host_scan_muted.get()
        kiro_hooks.host_scan_muted.set(True)
        try:
            kiro_hooks.resolve_kiro_hooks_dir(rejected, audit=False)
        finally:
            kiro_hooks.host_scan_muted.set(previous)
        kiro_hooks.resolve_kiro_hooks_dir(rejected, audit=False)
    warnings = [
        record
        for record in caplog.records
        if record.name == agent.logger.name and "agent.kiro_hooks_dir" in record.getMessage()
    ]
    assert len(warnings) == 1


@_POSIX_ONLY
def test_rejected_hooks_dir_warning_repeats_only_after_an_accepted_setting(
    hooks_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from kiro_crew.agent_materialization import kiro_hooks

    monkeypatch.setattr(kiro_hooks, "_WARNED_REJECTED_KIRO_HOOKS_DIR", None, raising=False)
    rejected = {"kiro_hooks_dir": "~/.ssh/hooks"}
    accepted = hooks_home / "accepted" / "hooks"
    accepted.mkdir(parents=True)
    with caplog.at_level(logging.WARNING):
        kiro_hooks.resolve_kiro_hooks_dir(rejected, audit=False)
        kiro_hooks.resolve_kiro_hooks_dir(rejected, audit=False)
        assert (
            kiro_hooks.resolve_kiro_hooks_dir({"kiro_hooks_dir": str(accepted)}, audit=False)
            == accepted
        )
        assert kiro_hooks._WARNED_REJECTED_KIRO_HOOKS_DIR is None
        kiro_hooks.resolve_kiro_hooks_dir(rejected, audit=False)
    warnings = [
        record
        for record in caplog.records
        if record.name == agent.logger.name and "agent.kiro_hooks_dir" in record.getMessage()
    ]
    assert len(warnings) == 2
