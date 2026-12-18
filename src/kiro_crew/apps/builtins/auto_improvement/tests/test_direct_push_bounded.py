"""The direct push, its retry fetch and its retry push are bounded and never prompt.

A credential helper that waits for a person held ``_push_with_rebase`` with no limit, and with
it the run and its Stop (kirodotdev/KiroCrew#50189). Each network call now runs with
``GIT_TERMINAL_PROMPT=0`` and ``GCM_INTERACTIVE=never`` and the same 120 s bound as the
sibling pushes, and a timeout comes back as a failed push rather than an exception.
"""

from __future__ import annotations

import os
import subprocess
import sys
import types

import pytest

from kiro_crew.apps.builtins.auto_improvement.spine import driver as drv
from kiro_crew.apps.builtins.auto_improvement.spine import driver_publish
from kiro_crew.apps.builtins.auto_improvement.tests.ai_spine_driver_coverage_helpers import (  # noqa: F401
    COMMITTED_HEAD,
    _isolate_env,
    _make,
    git_fixture,
)
from kiro_crew.apps.builtins.auto_improvement.tests.dogfood_learnings_helpers import (
    answering_through_files,
)

URL = "https://example.invalid/r.git"


def _no_prompt(env) -> bool:
    return (
        env is not None
        and env.get("GIT_TERMINAL_PROMPT") == "0"
        and env.get("GIT_ASKPASS") == os.environ.get("GIT_ASKPASS")
        and env.get("SSH_ASKPASS_REQUIRE") == "never"
        and env.get("GCM_INTERACTIVE") == "never"
    )


class _Recorder:
    """Wrap the ``git`` fixture so every call's keywords are kept, and let one verb hang."""

    def __init__(self, git, monkeypatch, *, hang: str = "", hang_nth: int = 1) -> None:
        self.git = git
        self.runs: list[tuple[str, dict]] = []
        self.gits: list[tuple[str, dict]] = []
        self._hang = hang
        self._hang_nth = hang_nth
        self._seen = 0
        monkeypatch.setattr(
            drv,
            "subprocess",
            types.SimpleNamespace(
                run=answering_through_files(self.run),
                TimeoutExpired=subprocess.TimeoutExpired,
                CompletedProcess=subprocess.CompletedProcess,
            ),
        )
        monkeypatch.setattr(drv, "_git", self.call_git)

    def _maybe_hang(self, verb: str, argv, kwargs) -> None:
        if self._hang and verb == self._hang:
            self._seen += 1
            if self._seen == self._hang_nth:
                raise subprocess.TimeoutExpired(list(argv), kwargs.get("timeout"))

    def run(self, argv, **kwargs):
        verb = next((t for t in argv if t in ("push", "fetch")), "")
        self.runs.append((verb, kwargs))
        self._maybe_hang(verb, argv, kwargs)
        return self.git.run(argv, **kwargs)

    def call_git(self, args, cwd, **kwargs):
        verb = str(args[0]) if args else ""
        self.gits.append((" ".join(str(a) for a in args), kwargs))
        self._maybe_hang(verb, args, kwargs)
        return self.git.git(args, cwd, **kwargs)


def _script_lost_race_then_replay(git) -> None:
    git.script("push", (1, "", "! [rejected] non-fast-forward"), (0, "", ""))
    git.script("rebase", 0)
    git.script("merge-tree --write-tree", (0, f"{'a' * 40}\n", ""))
    git.script("log -1 --format=%T", (0, f"{'a' * 40}\n", ""))


def test_every_network_call_is_bounded_and_prompts_off(tmp_path, git, monkeypatch):
    rec = _Recorder(git, monkeypatch)
    _script_lost_race_then_replay(git)
    res = _make(tmp_path)._push_with_rebase(URL, "feature", "t", COMMITTED_HEAD)
    assert res.returncode == 0
    pushes = [kw for verb, kw in rec.runs if verb == "push"]
    assert len(pushes) == 2, "the retry push never ran"
    for kw in pushes:
        assert kw.get("timeout") == driver_publish._PUSH_TIMEOUT_S
        assert _no_prompt(kw.get("env"))
    fetches = [kw for joined, kw in rec.gits if joined.startswith("fetch --porcelain")]
    assert len(fetches) == 1
    assert fetches[0].get("timeout") == driver_publish._PUSH_TIMEOUT_S
    assert _no_prompt(fetches[0].get("env"))


def test_the_bound_matches_the_sibling_pushes():
    from kiro_crew.apps.builtins.auto_improvement.profiles import pr_recipe_base

    assert driver_publish._PUSH_TIMEOUT_S == pr_recipe_base._PUSH_TIMEOUT_S


def test_a_hung_first_push_is_a_failed_push(tmp_path, git, monkeypatch):
    rec = _Recorder(git, monkeypatch, hang="push")
    res = _make(tmp_path)._push_with_rebase(URL, "feature", "t", COMMITTED_HEAD)
    assert res.returncode != 0
    assert "timed out" in res.stderr
    assert not [j for j, _ in rec.gits if j.startswith("fetch")], "a timeout is not a lost race"


def test_a_hung_retry_fetch_returns_the_rejection(tmp_path, git, monkeypatch):
    rec = _Recorder(git, monkeypatch, hang="fetch")
    _script_lost_race_then_replay(git)
    res = _make(tmp_path)._push_with_rebase(URL, "feature", "t", COMMITTED_HEAD)
    assert res.returncode == 1
    assert "non-fast-forward" in res.stderr
    assert res.stderr.startswith("retry fetch timed out")
    assert not [j for j, _ in rec.gits if j.startswith("rebase")]


def test_a_hung_retry_push_is_a_failed_push(tmp_path, git, monkeypatch):
    rec = _Recorder(git, monkeypatch, hang="push", hang_nth=2)
    _script_lost_race_then_replay(git)
    res = _make(tmp_path)._push_with_rebase(URL, "feature", "t", COMMITTED_HEAD)
    assert res.returncode != 0
    assert "timed out" in res.stderr
    assert len([v for v, _ in rec.runs if v == "push"]) == 2


def test_a_rejected_push_still_fails_untouched(tmp_path, git, monkeypatch):
    rec = _Recorder(git, monkeypatch)
    git.script("push", (1, "", "fatal: Authentication failed"))
    res = _make(tmp_path)._push_with_rebase(URL, "feature", "t", COMMITTED_HEAD)
    assert res.returncode == 1
    assert "Authentication failed" in res.stderr
    assert not [j for j, _ in rec.gits if j.startswith("fetch")]


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in git is a POSIX shell script")
@pytest.mark.timeout(60)
def test_a_real_push_that_never_ends_returns_within_the_bound(tmp_path, monkeypatch):
    """A real child that blocks, as a helper waiting for a person does. Unbounded, the
    stand-in exits 0 after 30 s and the push succeeds, so a failed push that says it
    timed out is the proof the bound fired."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "git"
    fake.write_text('#!/bin/sh\ncase " $* " in *" push "*) exec sleep 30;; esac\nexit 0\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setattr(drv, "require_pinned", lambda cwd: None)
    monkeypatch.setattr(drv, "hook_off_args", lambda cwd, **_kw: [])
    monkeypatch.setattr(driver_publish, "_PUSH_TIMEOUT_S", 1.0)  # flake-ok: stand-in sleeps 30 s
    d = _make(tmp_path)
    res = d._push_with_rebase(URL, "feature", "t", COMMITTED_HEAD)
    assert res.returncode != 0
    assert "timed out" in res.stderr
