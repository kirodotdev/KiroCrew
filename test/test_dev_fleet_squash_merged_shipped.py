"""A squash-merged worktree is "shipped": the Remove dialog must not call it unmerged.

The fleet row's ``shipped`` flag decides which Remove dialog the page shows. A squash
merge rewrites a branch's commits into one new commit, so ``git cherry`` still lists
every branch commit as unmatched and the row read "has unmerged work, removing deletes
permanently" for a pull request that had merged. The prune verdict already ignores the
cherry count for that reason; this covers the fleet row.
"""

from __future__ import annotations

import json
import os
import subprocess
from unittest.mock import AsyncMock

import pytest
from test_dev_fleet_app_context import _fleet_with

from kiro_crew.apps.builtins.dev_fleet import fleet_state, repository, runtime
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REAL_PR_STATUS_CACHED = fleet_state._pr_status_cached
MERGED = {"number": 7, "state": "MERGED", "url": "u", "title": "T", "_base": repository.BASE_BRANCH}
OPEN = {"number": 7, "state": "OPEN", "url": "u", "title": "T"}
WORKTREES = [
    {"path": "/repo", "branch": "main", "is_main": True},
    {"path": "/repo-wt-x", "branch": "feat/x", "is_main": False},
]
GINFO = {
    "branch": "feat/x",
    "head": "abc1234",
    "head_oid": "a" * 40,
    "dirty": False,
    "ahead": 0,
    "behind": 0,
    "last_updated_at": 111,
}


def _git(cwd, *args):
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


async def _row(**patches):
    fleet = await _fleet_with(WORKTREES, **patches)
    return {w["name"]: w for w in fleet["worktrees"]}["repo-wt-x"]


@pytest.mark.asyncio
async def test_a_two_commit_squash_merge_still_lists_every_commit_in_cherry(tmp_path, monkeypatch):
    """The premise: after a squash merge the cherry count is not zero."""
    main = tmp_path / "main"
    main.mkdir()
    _git(main, "init", "-q", "-b", "main")
    (main / "base").write_text("base\n")
    _git(main, "add", "base")
    _git(main, "commit", "-q", "-m", "base")
    feat = tmp_path / "feat"
    _git(main, "worktree", "add", "-q", "-b", "feat", str(feat))
    names = ("one", "two")
    for name in names:
        (feat / name).write_text(name + "\n")
        _git(feat, "add", name)
        _git(feat, "commit", "-q", "-m", name)
    _git(main, "merge", "--squash", "feat")
    _git(main, "commit", "-q", "-m", "squash (#7)")
    _git(main, "update-ref", "refs/remotes/origin/main", "HEAD")

    async def run_cmd(cmd, **_kwargs):
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
        return done.returncode, done.stdout, done.stderr

    monkeypatch.setattr(runtime, "_run_cmd", run_cmd)
    monkeypatch.setattr(repository, "_UPSTREAM_REMOTE", "origin")
    monkeypatch.setattr(repository, "BASE_BRANCH", "main")

    assert await repository._git_ahead(str(feat)) == len(names)


class TestShippedFlag:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("ahead", [2, 5], ids=["two-commits", "five-commits"])
    async def test_a_merged_clean_squash_merged_worktree_is_shipped(self, ahead):
        row = await _row(
            _pr_status_cached=AsyncMock(return_value=MERGED),
            _git_ahead=AsyncMock(return_value=ahead),
            _git_info=AsyncMock(return_value=GINFO),
        )
        assert row["shipped"] is True

    @pytest.mark.asyncio
    async def test_a_merged_clean_worktree_with_no_cherry_answer_is_shipped(self):
        row = await _row(
            _pr_status_cached=AsyncMock(return_value=MERGED),
            _git_ahead=AsyncMock(return_value=None),
            _git_info=AsyncMock(return_value=GINFO),
        )
        assert row["shipped"] is True

    @pytest.mark.asyncio
    async def test_a_merged_worktree_with_uncommitted_changes_is_not_shipped(self):
        row = await _row(
            _pr_status_cached=AsyncMock(return_value=MERGED),
            _git_ahead=AsyncMock(return_value=2),
            _git_info=AsyncMock(return_value={**GINFO, "dirty": True}),
        )
        assert row["shipped"] is False

    @pytest.mark.asyncio
    async def test_a_merged_worktree_whose_head_could_not_be_read_is_not_shipped(self):
        """No HEAD means ``_pr_status_cached`` never checked the verdict against it."""
        row = await _row(
            _pr_status_cached=AsyncMock(return_value=MERGED),
            _git_ahead=AsyncMock(return_value=None),
            _git_info=AsyncMock(return_value={**GINFO, "head_oid": None}),
        )
        assert row["shipped"] is False

    @pytest.mark.asyncio
    async def test_an_open_pull_request_is_not_shipped(self):
        row = await _row(
            _pr_status_cached=AsyncMock(return_value=OPEN),
            _git_ahead=AsyncMock(return_value=0),
            _git_info=AsyncMock(return_value=GINFO),
        )
        assert row["shipped"] is False

    @pytest.mark.asyncio
    async def test_a_worktree_with_no_pull_request_is_not_shipped(self):
        row = await _row(
            _pr_status_cached=AsyncMock(return_value=None),
            _git_ahead=AsyncMock(return_value=0),
            _git_info=AsyncMock(return_value=GINFO),
        )
        assert row["shipped"] is False

    @pytest.mark.asyncio
    async def test_a_merged_verdict_for_another_head_is_not_shipped(self, monkeypatch):
        """``_pr_status_cached`` drops a MERGED verdict the worktree HEAD is not part of."""
        monkeypatch.setattr(fleet_state, "_PR_CACHE", {})
        monkeypatch.setattr(repository, "_repo", lambda: "/repo")
        monkeypatch.setattr(
            fleet_state,
            "_fetch_pr_status",
            AsyncMock(return_value={**MERGED, "_head_oid": "b" * 40}),
        )
        contained = AsyncMock(return_value=False)
        monkeypatch.setattr(fleet_state, "_head_contained_in_pr", contained)
        row = await _row(
            _pr_status_cached=REAL_PR_STATUS_CACHED,
            _git_ahead=AsyncMock(return_value=0),
            _git_info=AsyncMock(return_value=GINFO),
        )
        contained.assert_awaited_once_with("/repo", GINFO["head_oid"], "b" * 40)
        assert row["pr"] is None
        assert row["shipped"] is False


class TestShippedNeedsTheDefaultBase:
    """A PR merged into another branch has not put its work on the default branch."""

    @staticmethod
    def _gh_pr_list(base):
        row = {
            "number": 7,
            "state": "MERGED",
            "url": "u",
            "isDraft": False,
            "title": "T",
            "body": "",
            "headRefOid": GINFO["head_oid"],
            "baseRefName": base,
        }

        async def run_cmd(cmd, **_kwargs):
            if cmd[:3] != ["gh", "pr", "list"]:
                return 1, "", ""
            fields = cmd[cmd.index("--json") + 1].split(",")
            return 0, json.dumps([{k: row[k] for k in fields if k in row}]), ""

        return run_cmd

    async def _row_from_gh(self, monkeypatch, base):
        monkeypatch.setattr(fleet_state, "_PR_CACHE", {})
        monkeypatch.setattr(fleet_state, "_get_owner_repo", AsyncMock(return_value="o/r"))
        monkeypatch.setattr(repository, "_FALLBACK_REPOS", [])
        monkeypatch.setattr(runtime, "_run_cmd", self._gh_pr_list(base))
        return await _row(
            _pr_status_cached=REAL_PR_STATUS_CACHED,
            _git_ahead=AsyncMock(return_value=2),
            _git_info=AsyncMock(return_value=GINFO),
        )

    @pytest.mark.asyncio
    async def test_a_pr_merged_into_the_default_branch_is_shipped(self, monkeypatch):
        row = await self._row_from_gh(monkeypatch, repository.BASE_BRANCH)
        assert row["pr"]["state"] == "MERGED"
        assert row["shipped"] is True

    @pytest.mark.asyncio
    async def test_a_pr_merged_into_another_branch_is_not_shipped(self, monkeypatch):
        row = await self._row_from_gh(monkeypatch, repository.BASE_BRANCH + "-release")
        assert row["pr"]["state"] == "MERGED"
        assert row["shipped"] is False

    def test_the_prune_batch_asks_for_the_base_branch(self):
        assert "baseRefName" in fleet_state._PR_BATCH_FIELD.split()
