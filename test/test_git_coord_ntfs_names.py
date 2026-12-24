"""Step commits on NTFS-hostile names and case-only renames.

Git for Windows fails ``git add -A`` on names NTFS cannot hold (reserved names
such as ``nul``, trailing dots) and its default ``core.ignorecase=true`` drops a
case-only rename. The step commit stages the indexable files, commits a
case-only rename, warns about the add error and keeps the step's uncommitted mark.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest

from conftest import requires_git
from kiro_crew import git_coord
from kiro_crew.task_models import Project, Task


async def _git(cwd: Path, *args: str) -> str:
    return await git_coord._git(str(cwd), *args)


async def _repo(tmp_path: Path, task_id: str, *, ignore_case: bool = False) -> Project:
    repo = tmp_path / "repo"
    repo.mkdir()
    await _git(repo, "init", "-q", "-b", "main")
    await _git(repo, "config", "user.email", "t@example.invalid")
    await _git(repo, "config", "user.name", "t")
    if ignore_case:
        await _git(repo, "config", "core.ignorecase", "true")
    (repo / "README.md").write_text("x", encoding="utf-8")
    await _git(repo, "add", "-A")
    await _git(repo, "commit", "-q", "-m", "base")
    run = Project(spec_path="", spec_content="", task_id=task_id, work_dir=str(repo))
    await git_coord.init_workspace(run)
    return run


@requires_git
class TestGitCoordNtfsNames:
    @pytest.fixture(autouse=True)
    def _passthrough_sandbox(self, _floor_monkeypatch):
        _floor_monkeypatch.setattr(
            git_coord,
            "sandboxed_spawn_argv",
            lambda argv, *a, **k: (list(argv), dict(os.environ), None),
        )

    @pytest.mark.asyncio
    async def test_commit_step_commits_a_case_only_rename(self, tmp_path: Path) -> None:
        run = await _repo(tmp_path, "case_rename", ignore_case=True)
        worktree = Path(run.work_dir)
        (worktree / "README.md").rename(worktree / "readme.md")

        sha = await git_coord.commit_step(run, Task(index=1, title="rename readme", description=""))

        assert sha
        names = (
            await _git(Path(run.repo_root), "ls-tree", "--name-only", run.branch_name)
        ).splitlines()
        assert names == ["readme.md"]
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_commit_step_commits_staged_files_when_add_cannot_index_one(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run = await _repo(tmp_path, "unindexable")
        worktree = Path(run.work_dir)
        (worktree / "good.txt").write_text("good\n", encoding="utf-8")
        (worktree / "unindexed.name").write_text("left behind\n", encoding="utf-8")
        step = Task(index=1, title="add good", description="")
        run.tasks = [step]
        real_git = git_coord._git
        add_args: list[tuple[str, ...]] = []

        async def failing_add(work_dir: str, *args: str, **kwargs: str) -> str:
            if "add" in args:
                add_args.append(args)
                await real_git(work_dir, "add", "--", "good.txt")
                raise RuntimeError("git add -A failed: error: short read while indexing nul")
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", failing_add)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.git_coord"):
            sha = await git_coord.commit_step(run, step)

        assert sha
        assert add_args == [("-c", "core.ignorecase=false", "add", "-A", "--ignore-errors")]
        assert step.uncommitted_work is True
        blob = await _git(Path(run.repo_root), "show", f"{run.branch_name}:good.txt")
        assert blob == "good\n"
        warnings = [
            record.getMessage() for record in caplog.records if record.name == "kiro_crew.git_coord"
        ]
        assert any("short read while indexing nul" in warning for warning in warnings)
        await git_coord.finalize(run)
