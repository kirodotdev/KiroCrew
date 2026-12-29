"""The Copilot git-root check does not wait on the sensitive-path resolver pool.

``copilot_repo_config_issue`` runs off the event loop (``CopilotLaunch.resolve_spawn``
hands it to ``asyncio.to_thread``), and ``_is_git_root`` resolves a ``.git`` pointer
file itself before it asks whether that path is sensitive. It asks
``security.is_sensitive_canonical_path``, which answers inline off the loop, so a
resolver child that misses its deadline, or a pool with no child free, cannot make a
worktree's pointer read as "not a git root" and walk the repo-config search further
up. A pointer under a sensitive directory is still refused.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

import kiro_crew.security.paths as security_paths
from kiro_crew.acp.harness import copilot as copilot_mod
from kiro_crew.subprocess_pool import SubprocessPoolExecutor, SubprocessPoolTimeout

#: The two ways a resolution misses its budget: a child took the request and did not
#: answer in time, or no child was free to take it for the whole budget.
_MISSES = {
    "child-missed-deadline": lambda: SubprocessPoolTimeout(
        "child did not answer within the budget", child_syscall=None
    ),
    "no-child-free": TimeoutError,
}


@pytest.fixture(params=sorted(_MISSES))
def every_resolution_misses(request, monkeypatch) -> list[int]:
    """Make every resolver request miss its budget; return the ops this thread sent."""
    caller = threading.get_ident()
    sent: list[int] = []
    miss = _MISSES[request.param]

    def missed(self, op, payload, timeout=None):
        if threading.get_ident() == caller:
            sent.append(op)
        raise miss()

    monkeypatch.setattr(SubprocessPoolExecutor, "call_op", missed)
    monkeypatch.setattr(security_paths, "_home_targets_cache", {})
    return sent


def _worktree(parent: Path) -> Path:
    """A linked worktree under *parent*: its ``.git`` is a ``gitdir:`` pointer file."""
    gitdir = parent / "main.git" / "worktrees" / "work"
    gitdir.mkdir(parents=True)
    work = parent / "work"
    (work / "src").mkdir(parents=True)
    (work / ".git").write_text(f"gitdir: {gitdir}\n", encoding="utf-8")
    return work


def test_the_search_stops_at_a_worktree_while_every_resolution_misses(
    tmp_path, every_resolution_misses
):
    # Hooks above the worktree are outside its repository, so they refuse nothing.
    (tmp_path / ".github" / "hooks").mkdir(parents=True)
    (tmp_path / ".github" / "hooks" / "outer.json").write_text("{}", encoding="utf-8")
    work = _worktree(tmp_path)
    assert copilot_mod._is_git_root(str(work)) is True
    assert copilot_mod.copilot_repo_config_issue(work / "src") == ""
    assert every_resolution_misses == []


def test_a_pointer_under_a_sensitive_directory_is_still_refused(
    tmp_path, monkeypatch, every_resolution_misses
):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    work = _worktree(home / ".aws")
    assert copilot_mod._is_git_root(str(work)) is False
    assert every_resolution_misses == []


def test_a_pointer_no_strict_realpath_resolves_is_asked_of_the_bounded_gate(tmp_path, monkeypatch):
    # A volume whose final-path query fails resolves the pointer only non-strictly.
    work = _worktree(tmp_path)
    marker = str(work / ".git")
    real = os.path.realpath

    def no_strict(path, *, strict=False):
        if strict and os.fspath(path) == marker:
            raise OSError("no final path for this volume")
        return real(path, strict=strict)

    asked: list[str] = []
    monkeypatch.setattr(copilot_mod.os.path, "realpath", no_strict)
    monkeypatch.setattr(copilot_mod, "is_sensitive_path", lambda p: asked.append(p) or False)
    assert copilot_mod._is_git_root(str(work)) is True
    assert asked == [real(marker)]
