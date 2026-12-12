"""The state summary and the step diff survive a tracked path named like a revision.

``git diff <revision>`` with no ``--`` exits 128 when the revision is also the name of
a file or folder in the worktree ("both revision and filename"). ``get_state_summary``
and ``get_step_diff`` answer ``""`` on any git error, so a run whose base branch shares
its name with a tracked top-level path would give every step prompt and replan no Git
Log and no Files Changed section, and the review no diff.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from conftest import requires_git
from kiro_crew import git_coord
from kiro_crew.taskrunner import Step, TaskRun

pytestmark = requires_git


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run the real git unwrapped: the tests exercise the revision arguments."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


async def _run_with_tracked(tmp_path: Path, task_id: str, tracked: dict[str, str]) -> TaskRun:
    """A run on ``main`` whose repository tracks *tracked*, after one committed step."""
    repo = tmp_path / "proj"
    repo.mkdir()
    await git_coord._git(str(repo), "init", "-b", "main")
    await git_coord._git(str(repo), "config", "user.email", "t@example.com")
    await git_coord._git(str(repo), "config", "user.name", "t")
    for rel, text in tracked.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "initial")
    run = TaskRun(spec_path="/s.md", spec_content="s")
    run.task_id = task_id
    run.work_dir = str(repo)
    await git_coord.init_workspace(run)
    assert run.git_enabled is True
    assert run.base_branch == "main"
    (Path(run.work_dir) / "feature.py").write_text("VALUE = 1\n", encoding="utf-8")
    sha = await git_coord.commit_step(run, Step(index=1, title="add feature", description="d"))
    assert sha
    return run


async def _expected_summary(run: TaskRun) -> str:
    """The summary built from git reads that name no ambiguous revision."""
    log = await git_coord._git(
        run.work_dir, "log", "--no-show-signature", "--oneline", f"{run.base_branch}..HEAD"
    )
    stat = await git_coord._git(run.work_dir, "diff", "--stat", run.base_branch, "--")
    return (
        f"## Git Log (changes so far)\n```\n{log.strip()}\n```"
        f"\n\n## Files Changed\n```\n{stat.strip()}\n```"
    )


class TestSummaryWithATrackedPathNamedLikeTheBase:
    @pytest.mark.asyncio
    async def test_folder_named_like_the_base_branch(self, tmp_path: Path) -> None:
        run = await _run_with_tracked(tmp_path, "dash_dir", {"main/app.c": "int x;\n"})

        summary = await git_coord.get_state_summary(run)

        assert "## Git Log (changes so far)" in summary
        assert "step 1: add feature" in summary
        assert "## Files Changed" in summary
        assert "feature.py" in summary
        assert summary == await _expected_summary(run)

    @pytest.mark.asyncio
    async def test_file_named_like_the_base_branch(self, tmp_path: Path) -> None:
        run = await _run_with_tracked(tmp_path, "dash_file", {"main": "not a folder\n"})

        summary = await git_coord.get_state_summary(run)

        assert "## Git Log (changes so far)" in summary
        assert "## Files Changed" in summary
        assert "feature.py" in summary
        assert summary == await _expected_summary(run)

    @pytest.mark.asyncio
    async def test_control_other_folder_gives_the_same_summary(self, tmp_path: Path) -> None:
        run = await _run_with_tracked(tmp_path, "dash_ctl", {"src/app.c": "int x;\n"})

        summary = await git_coord.get_state_summary(run)

        assert "## Git Log (changes so far)" in summary
        assert "## Files Changed" in summary
        assert summary == await _expected_summary(run)


class TestStepDiffWithATrackedPathNamedLikeTheRevision:
    @pytest.mark.asyncio
    async def test_file_named_like_the_previous_commit(self, tmp_path: Path) -> None:
        run = await _run_with_tracked(tmp_path, "dash_step", {"HEAD~1": "a file\n"})

        diff = await git_coord.get_step_diff(run)

        assert "feature.py" in diff
        assert "+VALUE = 1" in diff

    @pytest.mark.asyncio
    async def test_control_ordinary_repository_gives_the_same_diff(self, tmp_path: Path) -> None:
        run = await _run_with_tracked(tmp_path, "dash_step_ctl", {"src/app.c": "int x;\n"})

        diff = await git_coord.get_step_diff(run)
        expected = await git_coord._git(run.work_dir, "diff", "HEAD~1", "--")

        assert diff == expected
        assert "+VALUE = 1" in diff


class TestRevertWithATrackedPathNamedLikeTheRevision:
    @pytest.mark.asyncio
    async def test_revert_with_a_file_named_like_the_previous_commit(self, tmp_path: Path) -> None:
        run = await _run_with_tracked(tmp_path, "dash_revert", {"HEAD~1": "a file\n"})
        assert len(run.commit_hashes) == 1

        await git_coord.revert_step(run)

        assert run.commit_hashes == []
        assert not (Path(run.work_dir) / "feature.py").exists()

    @pytest.mark.asyncio
    async def test_control_ordinary_repository_reverts_the_step(self, tmp_path: Path) -> None:
        run = await _run_with_tracked(tmp_path, "dash_revert_ctl", {"src/app.c": "int x;\n"})
        assert len(run.commit_hashes) == 1

        await git_coord.revert_step(run)

        assert run.commit_hashes == []
        assert not (Path(run.work_dir) / "feature.py").exists()
