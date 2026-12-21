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
from pathlib import Path

import pytest

from kiro_crew.apps.builtins.auto_improvement.spine import driver as drv
from kiro_crew.apps.builtins.auto_improvement.spine import driver_git, driver_publish
from kiro_crew.apps.builtins.auto_improvement.tests.ai_spine_driver_coverage_helpers import (  # noqa: F401
    COMMITTED_HEAD,
    _isolate_env,
    _make,
    git_fixture,
)
from kiro_crew.testing.wait import wait_until

URL = "https://example.invalid/r.git"


def _no_prompt(env) -> bool:
    return (
        env is not None
        and env.get("GIT_TERMINAL_PROMPT") == "0"
        and all(
            env.get(name) == os.environ.get(name)
            for name in ("GIT_ASKPASS", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE")
        )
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
                run=self.run,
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
        assert kw.get("start_new_session") is True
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
    sleep = f'exec "{sys.executable}" -c "import time; time.sleep(30)"'
    _stand_in_git(tmp_path, monkeypatch, sleep)
    monkeypatch.setattr(drv, "require_pinned", lambda cwd: None)
    monkeypatch.setattr(drv, "hook_off_args", lambda cwd, **_kw: [])
    monkeypatch.setattr(driver_publish, "_PUSH_TIMEOUT_S", 1.0)  # flake-ok: stand-in sleeps 30 s
    d = _make(tmp_path)
    res = d._push_with_rebase(URL, "feature", "t", COMMITTED_HEAD)
    assert res.returncode != 0
    assert "timed out" in res.stderr


def test_the_real_spawn_ends_the_whole_tree_on_a_timeout(monkeypatch):
    """Off the stand-in, the push runs through the host's tree-killing ``subprocess.run``."""
    from kiro_crew import platform_compat

    calls: list[dict] = []

    def _tree_run(argv, **kwargs):
        calls.append(kwargs)
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(platform_compat, "run_killing_tree_on_timeout", _tree_run)
    with pytest.raises(subprocess.TimeoutExpired):
        driver_git._run_bounded(["git", "push"], timeout=0, env={})
    assert calls and calls[0]["start_new_session"] is True and calls[0]["capture_output"]


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in git is a POSIX shell script")
@pytest.mark.timeout(120)
def test_a_timed_out_push_leaves_no_process_of_its_tree(tmp_path, monkeypatch):
    """What git started (a transport, a credential helper) is ended with it.

    The stand-in git starts a child that sleeps far past the wait below, so only the tree
    kill ends it in time; the test never signals it, and a child that outlives a failed kill
    exits on its own. The deadline fires once that child is up and its identity is read,
    not on a clock, so a slow runner cannot fire it first.
    """
    from kiro_crew.platform_compat import get_process_start_id

    pid_file = tmp_path / "helper.pid"
    payload = tmp_path / "stand_in_git.py"
    payload.write_text(
        "import os, subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
        f"tmp = {str(pid_file) + '.tmp'!r}\n"
        "with open(tmp, 'w') as f:\n"
        "    f.write(str(child.pid))\n"
        f"os.replace(tmp, {str(pid_file)!r})\n"
        "child.wait()\n"
    )
    _stand_in_git(tmp_path, monkeypatch, f'exec "{sys.executable}" "{payload}"')
    helper: dict = {}
    real_communicate = subprocess.Popen.communicate

    def _deadline_once_the_child_is_up(self, input=None, timeout=None):
        if helper:
            return real_communicate(self, input, timeout)
        # Written whole by `os.replace`, so the first read that finds it reads it all.
        pid = int(wait_until(pid_file.read_text, ignoring=(FileNotFoundError,)))
        helper.update(pid=pid, start=get_process_start_id(pid))
        raise subprocess.TimeoutExpired(self.args, timeout)

    monkeypatch.setattr(subprocess.Popen, "communicate", _deadline_once_the_child_is_up)
    with pytest.raises(subprocess.TimeoutExpired):
        driver_git._run_bounded(["git", "push"], timeout=0, env=None)
    assert helper["start"], "the child's identity could not be read while it ran"
    wait_until(lambda: not _alive(helper["pid"], helper["start"]))


def _stand_in_git(tmp_path, monkeypatch, push_line: str) -> None:
    """Put a ``git`` first on PATH whose ``push`` runs *push_line* and anything else exits 0.

    *push_line* names its programs by absolute path, so a PATH that holds only this
    directory still finds them.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "git"
    fake.write_text(f'#!/bin/sh\ncase " $* " in *" push "*) {push_line};; esac\nexit 0\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")


def _alive(pid: int, start: str) -> bool:
    """Whether the process that had *start* as its start identity still runs.

    A different start identity means the pid is gone or now names another process. On
    Linux a killed orphan keeps its start identity as a zombie until init reaps it, and a
    container's init may never do so, so the state field counts a zombie as gone.
    """
    from kiro_crew.platform_compat import get_process_start_id

    if get_process_start_id(pid) != start:
        return False
    if sys.platform != "linux":
        return True
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False
