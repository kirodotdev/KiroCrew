"""Step commits on NTFS-hostile names and case-only renames.

Git for Windows fails ``git add -A`` on names NTFS cannot hold (reserved names
such as ``nul``, trailing dots) and its default ``core.ignorecase=true`` drops a
case-only rename. The step commit replaces a case-only rename's index entry
explicitly, stages the indexable files, warns after a partial commit succeeds,
and keeps the uncommitted mark of every step whose work is still uncommitted.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import pytest

from conftest import requires_git
from kiro_crew import git_coord
from kiro_crew.task_models import Project, Task, TaskStatus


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
    async def test_commit_step_commits_a_case_only_rename(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = await _repo(tmp_path, "case_rename", ignore_case=True)
        worktree = Path(run.work_dir)
        (worktree / "README.md").rename(worktree / "readme.md")
        real_git = git_coord._git
        calls: list[tuple[str, ...]] = []

        async def recording_git(work_dir: str, *args: str, **kwargs: object) -> str:
            calls.append(args)
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", recording_git)
        sha = await git_coord.commit_step(run, Task(index=1, title="rename readme", description=""))

        assert sha
        bulk_adds = [args for args in calls if "add" in args and "-A" in args]
        assert bulk_adds == [("add", "-A", "--ignore-errors")]
        assert not any("core.ignorecase=false" in args for args in calls)
        assert ("--literal-pathspecs", "update-index", "--force-remove", "--", "README.md") in calls
        assert any(
            args[:5] == ("--literal-pathspecs", "update-index", "--add", "--cacheinfo", "100644")
            and args[-1] == "readme.md"
            for args in calls
        )
        names = (
            await _git(Path(run.repo_root), "ls-tree", "-r", "--name-only", run.branch_name)
        ).splitlines()
        assert names == ["readme.md"]
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_commit_step_does_not_stage_an_ignored_case_variant(self, tmp_path: Path) -> None:
        run = await _repo(tmp_path, "ignored_case", ignore_case=True)
        worktree = Path(run.work_dir)
        (worktree / ".gitignore").write_bytes(b".env\n")
        await _git(worktree, "add", ".gitignore")
        await _git(worktree, "commit", "-q", "-m", "ignore env")
        (worktree / ".ENV").write_bytes(b"SECRET=1\n")
        (worktree / "good.txt").write_bytes(b"good\n")

        sha = await git_coord.commit_step(run, Task(index=1, title="add good", description=""))

        assert sha
        names = (
            await _git(Path(run.repo_root), "ls-tree", "-r", "--name-only", run.branch_name)
        ).splitlines()
        assert ".ENV" not in names
        assert "good.txt" in names
        assert (worktree / ".ENV").exists()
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
        (worktree / "good.txt").write_bytes(b"good\n")
        (worktree / "unindexed.name").write_bytes(b"left behind\n")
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
        assert add_args == [("add", "-A", "--ignore-errors")]
        assert step.uncommitted_work is True
        blob = await _git(Path(run.repo_root), "show", f"{run.branch_name}:good.txt")
        assert blob == "good\n"
        warnings = [
            record.getMessage() for record in caplog.records if record.name == "kiro_crew.git_coord"
        ]
        assert any("short read while indexing nul" in warning for warning in warnings)
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_partial_commit_keeps_an_earlier_steps_uncommitted_mark(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        run = await _repo(tmp_path, "keep_marks")
        worktree = Path(run.work_dir)
        earlier = Task(index=1, title="earlier", description="")
        earlier.status = TaskStatus.PASSED
        earlier.uncommitted_work = True
        current = Task(index=2, title="partial", description="")
        run.tasks = [earlier, current]
        (worktree / "good.txt").write_bytes(b"good\n")
        (worktree / "unindexed.name").write_bytes(b"left behind\n")
        real_git = git_coord._git

        async def failing_add(work_dir: str, *args: str, **kwargs: object) -> str:
            if "add" in args:
                await real_git(work_dir, "add", "--", "good.txt")
                raise RuntimeError("git add -A failed: error: short read while indexing nul")
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", failing_add)
        sha = await git_coord.commit_step(run, current)

        assert sha
        assert earlier.uncommitted_work is True
        assert current.uncommitted_work is True
        assert git_coord.keeps_worktree(run) is True

    @pytest.mark.asyncio
    async def test_fatal_add_error_does_not_commit_a_stale_index(self, tmp_path: Path) -> None:
        run = await _repo(tmp_path, "fatal_add")
        worktree = Path(run.work_dir)
        step = Task(index=1, title="stale", description="")
        run.tasks = [step]
        (worktree / "stale.txt").write_bytes(b"first\n")
        await _git(worktree, "add", "--", "stale.txt")
        (worktree / "stale.txt").write_bytes(b"second\n")
        head_before = (await _git(worktree, "rev-parse", "HEAD")).strip()
        git_dir = Path((await _git(worktree, "rev-parse", "--absolute-git-dir")).strip())
        lock = git_dir / "index.lock"
        lock.write_bytes(b"")
        try:
            with pytest.raises(RuntimeError, match="index.lock"):
                await git_coord.commit_step(run, step)
        finally:
            lock.unlink(missing_ok=True)

        assert (await _git(worktree, "rev-parse", "HEAD")).strip() == head_before
        names = (
            await _git(Path(run.repo_root), "ls-tree", "-r", "--name-only", run.branch_name)
        ).splitlines()
        assert "stale.txt" not in names
        assert step.uncommitted_work is True

    @pytest.mark.asyncio
    async def test_partial_add_warning_waits_for_the_commit(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run = await _repo(tmp_path, "hook_refuses")
        worktree = Path(run.work_dir)
        hook = Path(run.repo_root) / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(
            "#!/bin/sh\necho 'hook refused' >&2\nexit 1\n", encoding="utf-8", newline="\n"
        )
        hook.chmod(0o755)
        step = Task(index=1, title="blocked", description="")
        run.tasks = [step]
        (worktree / "good.txt").write_bytes(b"good\n")
        real_git = git_coord._git

        async def failing_add(work_dir: str, *args: str, **kwargs: object) -> str:
            if "add" in args:
                await real_git(work_dir, "add", "--", "good.txt")
                raise RuntimeError("git add -A failed: error: short read while indexing nul")
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", failing_add)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.git_coord"):
            with pytest.raises(RuntimeError):
                await git_coord.commit_step(run, step)

        warnings = [
            record.getMessage() for record in caplog.records if record.name == "kiro_crew.git_coord"
        ]
        assert not any("staged changes were committed" in warning for warning in warnings)
        assert step.uncommitted_work is True

    @pytest.mark.asyncio
    async def test_commit_step_does_not_drop_a_collided_case_variant_pair(
        self, tmp_path: Path
    ) -> None:
        run = await _repo(tmp_path, "collided_pair")
        worktree = Path(run.work_dir)
        (worktree / "README.md").write_bytes(b"upper\n")
        (worktree / "readme.md").write_bytes(b"lower\n")
        await _git(worktree, "add", "-A")
        await _git(worktree, "commit", "-q", "-m", "both spellings")
        (worktree / "README.md").unlink()

        renames = git_coord._disk_case_only_renames(str(worktree), ["README.md", "readme.md"])
        assert renames == []
        await git_coord._replace_case_only_renames(run)
        index = (await _git(worktree, "ls-files")).splitlines()
        assert "README.md" in index
        assert "readme.md" in index
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_case_only_rename_preserves_a_tracked_ignored_file(self, tmp_path: Path) -> None:
        run = await _repo(tmp_path, "ignored_tracked_rename", ignore_case=True)
        worktree = Path(run.work_dir)
        (worktree / ".gitignore").write_bytes(b"*.log\n.env\n")
        (worktree / "Report.log").write_bytes(b"tracked log\n")
        await _git(worktree, "add", ".gitignore")
        await _git(worktree, "add", "-f", "Report.log")
        await _git(worktree, "commit", "-q", "-m", "track ignored log")
        (worktree / "Report.log").rename(worktree / "report.log")
        (worktree / "report.log").write_bytes(b"updated tracked log\n")
        (worktree / ".ENV").write_bytes(b"SECRET=1\n")

        sha = await git_coord.commit_step(
            run, Task(index=1, title="rename ignored log", description="")
        )

        assert sha
        names = (
            await _git(Path(run.repo_root), "ls-tree", "-r", "--name-only", run.branch_name)
        ).splitlines()
        assert "report.log" in names
        assert "Report.log" not in names
        assert ".ENV" not in names
        blob = await _git(Path(run.repo_root), "show", f"{run.branch_name}:report.log")
        assert blob == "updated tracked log\n"
        assert (worktree / ".ENV").exists()
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_commit_step_updates_a_multi_file_directory_case_rename(
        self, tmp_path: Path
    ) -> None:
        run = await _repo(tmp_path, "dir_case_rename", ignore_case=True)
        worktree = Path(run.work_dir)
        docs = worktree / "Docs"
        docs.mkdir()
        (docs / "a.md").write_bytes(b"a\n")
        (docs / "b.md").write_bytes(b"b\n")
        await _git(worktree, "add", "-A")
        await _git(worktree, "commit", "-q", "-m", "docs")
        docs.rename(worktree / "docs")

        sha = await git_coord.commit_step(
            run, Task(index=1, title="rename docs dir", description="")
        )

        assert sha
        names = (
            await _git(Path(run.repo_root), "ls-tree", "-r", "--name-only", run.branch_name)
        ).splitlines()
        assert "docs/a.md" in names
        assert "docs/b.md" in names
        assert not any(name.startswith("Docs/") for name in names)
        index = (await _git(worktree, "ls-files")).splitlines()
        assert "docs/a.md" in index
        assert "docs/b.md" in index
        assert not any(name.startswith("Docs/") for name in index)
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_failed_case_rename_staging_restores_the_old_index_entry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = await _repo(tmp_path, "rename_rollback", ignore_case=True)
        worktree = Path(run.work_dir)
        (worktree / "README.md").rename(worktree / "readme.md")
        real_effect = git_coord._git_effect
        failed = False

        async def fail_first_add(work_dir: str, *args: str) -> None:
            nonlocal failed
            if not failed and "update-index" in args and "--add" in args:
                failed = True
                raise RuntimeError("simulated index update failure")
            await real_effect(work_dir, *args)

        monkeypatch.setattr(git_coord, "_git_effect", fail_first_add)
        with pytest.raises(RuntimeError, match="simulated index update failure"):
            await git_coord.commit_step(run, Task(index=1, title="rename readme", description=""))

        index = (await _git(worktree, "ls-files")).splitlines()
        assert "README.md" in index
        assert "readme.md" not in index
        deleted = await _git(worktree, "diff", "--cached", "--diff-filter=D", "--name-only")
        assert deleted == ""
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_case_rename_walk_does_not_follow_symlinked_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = await _repo(tmp_path, "symlink_docs", ignore_case=True)
        worktree = Path(run.work_dir)
        docs = worktree / "Docs"
        docs.mkdir()
        (docs / "A.md").write_bytes(b"tracked\n")
        await _git(worktree, "add", "-A")
        await _git(worktree, "commit", "-q", "-m", "docs")
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "a.md").write_bytes(b"outside\n")
        (docs / "A.md").unlink()
        docs.rmdir()
        try:
            docs.symlink_to(outside, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        real_scandir = os.scandir

        def guarded_scandir(path: object = ".") -> os.ScandirIterator:  # type: ignore[name-defined]
            if not isinstance(path, int) and Path(str(path)).resolve() == outside.resolve():
                raise AssertionError("case-rename walk descended into a symlinked directory")
            return real_scandir(path)  # type: ignore[arg-type]

        monkeypatch.setattr(os, "scandir", guarded_scandir)
        renames = git_coord._disk_case_only_renames(str(worktree), ["Docs/A.md"])
        assert renames == []
        await git_coord._replace_case_only_renames(run)
        index = (await _git(worktree, "ls-files")).splitlines()
        assert "Docs/A.md" in index
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_partial_commit_survives_a_non_english_locale(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        run = await _repo(tmp_path, "german_locale")
        worktree = Path(run.work_dir)
        step = Task(index=1, title="partial locale", description="")
        run.tasks = [step]
        (worktree / "good.txt").write_bytes(b"good\n")
        await _git(worktree, "add", "--", "good.txt")
        (worktree / "unindexed.name").write_bytes(b"left behind\n")
        monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
        monkeypatch.setenv("LANG", "de_DE.UTF-8")
        monkeypatch.setenv("LANGUAGE", "de")
        real_spawn = git_coord.create_subprocess_limited
        seen_envs: list[dict[str, str]] = []

        class _FakeProc:
            def __init__(self, stderr: bytes) -> None:
                self.stdout = asyncio.StreamReader()
                self.stdout.feed_eof()
                self.stderr = asyncio.StreamReader()
                self.stderr.feed_data(stderr)
                self.stderr.feed_eof()
                self.returncode = 1

            async def wait(self) -> int:
                return self.returncode

        async def spawn(*argv: str, **kwargs: object) -> object:
            env = kwargs.get("env")
            if "add" in argv and "-A" in argv:
                assert isinstance(env, dict)
                seen_envs.append(env)
                if env.get("LC_ALL") == "C":
                    return _FakeProc(b"error: short read while indexing nul\n")
                return _FakeProc("error: 'nul' konnte nicht indiziert werden\n".encode())
            return await real_spawn(*argv, **kwargs)

        monkeypatch.setattr(git_coord, "create_subprocess_limited", spawn)
        with caplog.at_level(logging.WARNING, logger="kiro_crew.git_coord"):
            sha = await git_coord.commit_step(run, step)

        assert sha
        assert seen_envs
        assert all(
            env.get("LC_ALL") == "C" and env.get("LANG") == "C" and env.get("LANGUAGE") == "C"
            for env in seen_envs
        )
        assert step.uncommitted_work is True
        blob = await _git(Path(run.repo_root), "show", f"{run.branch_name}:good.txt")
        assert blob == "good\n"
        warnings = [
            record.getMessage() for record in caplog.records if record.name == "kiro_crew.git_coord"
        ]
        assert any("short read while indexing" in warning for warning in warnings)
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_case_only_rename_handles_pathspec_characters_literally(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = await _repo(tmp_path, "literal_pathspecs", ignore_case=True)
        worktree = Path(run.work_dir)
        (worktree / ":draft").write_bytes(b"draft\n")
        (worktree / "[a].txt").write_bytes(b"a\n")
        await _git(worktree, "--literal-pathspecs", "add", "-A")
        await _git(worktree, "commit", "-q", "-m", "special names")
        (worktree / ":draft").rename(worktree / ":Draft")
        (worktree / "[a].txt").rename(worktree / "[A].txt")
        real_git = git_coord._git
        calls: list[tuple[str, ...]] = []

        async def recording_git(work_dir: str, *args: str, **kwargs: object) -> str:
            calls.append(args)
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", recording_git)
        sha = await git_coord.commit_step(run, Task(index=1, title="literal paths", description=""))

        assert sha
        update_calls = [args for args in calls if "update-index" in args]
        assert update_calls
        assert all(args[:2] == ("--literal-pathspecs", "update-index") for args in update_calls)
        assert any(args[:3] == ("--literal-pathspecs", "ls-files", "--stage") for args in calls)
        names = (
            await _git(Path(run.repo_root), "ls-tree", "-r", "--name-only", run.branch_name)
        ).splitlines()
        assert ":Draft" in names
        assert "[A].txt" in names
        assert ":draft" not in names
        assert "[a].txt" not in names
        await git_coord.finalize(run)
