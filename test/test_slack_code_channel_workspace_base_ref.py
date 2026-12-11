"""A code channel reads the remote's default branch by its full ref.

git reads a short ``origin/HEAD`` as a local branch or tag of that name first, and
beside a local branch named ``origin/main`` it shortens ``origin/HEAD``'s target to
``remotes/origin/main``. The recorded diff base and the base label are read past both.
"""

from __future__ import annotations

import os
import subprocess

import pytest
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew.dashboard.handlers import worktree as wt_mod
from kiro_crew.slack.code_channels.workspace import git_ops
from kiro_crew.slack.code_channels.workspace.store import _from_dict
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.mark.parametrize("recorded", ["refs/remotes/origin/HEAD", "origin/HEAD"])
def test_the_recorded_base_ref_loads_as_the_full_ref(recorded):
    """A record written before binds named the ref in full keeps its base."""
    sha = "a" * 40
    rec = _from_dict({"team_id": "T", "channel_id": "C", "base_sha": sha, "base_ref": recorded})
    assert rec is not None and rec.base_ref == "refs/remotes/origin/HEAD"
    assert rec.base_sha == sha and rec.worktree_skipped == ""


def test_the_base_label_names_the_branch_beside_a_local_origin_main(tmp_path, monkeypatch):
    env = {
        **os.environ,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    env.update(git_maintenance_off_entries(env))

    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=tmp_path,
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    # Plain git, so this runs where no OS sandbox can: it checks which name git prints.
    monkeypatch.setattr(wt_mod, "_run_git", lambda args, cwd, **_kwargs: git("-C", cwd, *args))
    upstream, clone = tmp_path / "upstream", tmp_path / "clone"
    for step in (
        ("init", "-q", "-b", "main", str(upstream)),
        ("-C", str(upstream), "commit", "-q", "--allow-empty", "-m", "one"),
        ("clone", "-q", str(upstream), str(clone)),
        ("-C", str(clone), "branch", "origin/main", "HEAD"),
    ):
        assert git(*step).returncode == 0, step

    assert git_ops.default_branch_name(str(clone)) == "main"
