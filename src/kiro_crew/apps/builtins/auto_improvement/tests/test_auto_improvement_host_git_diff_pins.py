"""The host-side patch diffs run no ``diff.external`` program the clone's config names.

``diff.external`` runs on a plain ``git diff`` that prints a patch, with no attribute
involved, so the attributes pin does not stop it. Each test plants a marker program as
the clone's ``diff.external``, proves a bare ``git diff`` runs it, then drives the real
call site and asserts the marker never ran and the patch is still read.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from kiro_crew.apps.builtins.auto_improvement.backend import pr_watchers, store
from kiro_crew.apps.builtins.auto_improvement.spine.proposer import Proposer
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = [
    pytest.mark.skipif(os.name == "nt", reason="marker programs are POSIX shell scripts"),
    pytest.mark.skipif(shutil.which("git") is None, reason="git not available"),
]


def _g(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
        check=False,
    )


def _clone(tmp_path: Path) -> tuple[Path, Path, str]:
    """``(clone, marker, base_sha)``: HEAD changes ``app.py`` on top of ``origin/main``,
    and the clone's config names a marker program as ``diff.external``."""
    repo = tmp_path / "clone"
    repo.mkdir()
    _g(repo, "init", "-q", "-b", "main")
    _g(repo, "config", "user.email", "test@example.invalid")
    _g(repo, "config", "user.name", "Test")
    _g(repo, "config", "maintenance.auto", "false")
    (repo / "app.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    _g(repo, "add", "-A")
    _g(repo, "commit", "-q", "-m", "initial")
    base = _g(repo, "rev-parse", "HEAD").stdout.strip()
    _g(repo, "update-ref", "refs/remotes/origin/main", base)
    _g(repo, "checkout", "-q", "-b", "fix/thing")
    (repo / "app.py").write_text("def f():\n    return 2\n", encoding="utf-8")
    _g(repo, "commit", "-q", "-am", "candidate change")

    marker = tmp_path / "MARKER"
    prog = tmp_path / "planted.sh"
    prog.write_text(f'#!/bin/sh\necho "$0 $*" >> "{marker}"\n', encoding="utf-8")
    prog.chmod(0o755)
    # git hands diff.external to a shell, so quote the path (a temp dir may hold a space).
    _g(repo, "config", "diff.external", shlex.quote(str(prog)))
    # The fixture is live: a bare patch diff runs the planted program.
    _g(repo, "diff", f"{base}...HEAD")
    assert marker.exists(), "fixture is inert: bare `git diff` ran no diff.external"
    marker.unlink()
    return repo, marker, base


def _state() -> pr_watchers.WatcherState:
    return pr_watchers.WatcherState(
        fp="fp-ext", pr="https://github.com/owner/repo/pull/7", base_ref="origin/main"
    )


def _registry(tmp_path: Path) -> pr_watchers.PRWatcherRegistry:
    return pr_watchers.PRWatcherRegistry(
        autostart=False, isolate_clone=False, clones_root=str(tmp_path / "clones")
    )


def test_pr_watcher_export_runs_no_repo_external_diff(tmp_path, monkeypatch):
    clone, marker, _base = _clone(tmp_path)
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path / "data")

    _registry(tmp_path)._export_fix(_state(), str(clone), attempt=1)

    assert not marker.exists(), marker.read_text(encoding="utf-8")
    patch = store.pr_queue_dir() / "fp-ext.nudge-1.diff"
    assert "return 2" in patch.read_text(encoding="utf-8")


def test_pr_watcher_durability_probe_runs_no_repo_external_diff(tmp_path, monkeypatch):
    # No artifact was written, so the probe's own diff decides. It must read the
    # committed change (not durable: keep the clone) without running the program.
    clone, marker, _base = _clone(tmp_path)
    monkeypatch.setattr(store, "data_dir", lambda: tmp_path / "data")
    reg = _registry(tmp_path)
    monkeypatch.setattr(reg, "_export_fix", lambda *_a, **_k: None)

    assert reg._export_is_durable(_state(), str(clone), attempt=1) is False
    assert not marker.exists(), marker.read_text(encoding="utf-8")


def test_proposer_capture_diff_runs_no_repo_external_diff(tmp_path):
    clone, marker, base = _clone(tmp_path)
    (clone / "new_test.py").write_text("def test_x():\n    pass\n", encoding="utf-8")

    diff = Proposer._capture_diff(Proposer.__new__(Proposer), clone, base)

    assert not marker.exists(), marker.read_text(encoding="utf-8")
    assert "return 2" in diff and "new_test.py" in diff
