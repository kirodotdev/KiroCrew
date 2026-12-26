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
from kiro_crew import git_coord, git_coord_output
from kiro_crew.atomic_write import rename_with_retry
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


def _emulate_ntfs_case_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the on-disk identity check resolve *old* to *new* case-insensitively.

    The Linux test filesystem is case-sensitive: after a real rename the old
    spelling is absent, while NTFS resolves both spellings to the single entry
    the rename left behind even though only the new spelling is listed. The
    directory walk and symlink checks still run unchanged.
    """

    def same_disk_entry(old_path: str, new_path: str) -> bool:
        if Path(old_path).name.casefold() != Path(new_path).name.casefold():
            return False
        try:
            os.lstat(new_path)
        except OSError:
            return False
        # On NTFS both spellings resolve to the same entry, link or not: a
        # case-only rename of a tracked symlink pairs the same way.
        return True

    monkeypatch.setattr(git_coord, "_same_disk_entry", same_disk_entry)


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
        rename_with_retry(worktree / "README.md", worktree / "readme.md")
        _emulate_ntfs_case_lookup(monkeypatch)
        real_git = git_coord._git
        calls: list[tuple[tuple[str, ...], dict[str, object]]] = []

        async def recording_git(work_dir: str, *args: str, **kwargs: object) -> str:
            calls.append((args, kwargs))
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", recording_git)
        sha = await git_coord.commit_step(run, Task(index=1, title="rename readme", description=""))

        assert sha
        bulk_adds = [args for args, _kw in calls if "add" in args and "-A" in args]
        assert bulk_adds == [("add", "-A", "--ignore-errors")]
        assert not any("core.ignorecase=false" in args for args, _kw in calls)
        update_calls = [(args, kw) for args, kw in calls if "update-index" in args]
        assert [args for args, _kw in update_calls] == [
            ("--literal-pathspecs", "update-index", "-z", "--index-info")
        ]
        payload = update_calls[0][1]["stdin_data"]
        assert isinstance(payload, bytes)
        assert payload.startswith(b"0 " + b"0" * 40 + b"\tREADME.md\0")
        assert payload.endswith(b"\treadme.md\0")
        assert b"\x00100644 " in payload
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
        # Index both spellings directly: NTFS cannot hold both files at once, so
        # writing two names would overwrite one entry instead of making a pair.
        (worktree / "README.md").write_bytes(b"upper\n")
        upper = (await _git(worktree, "hash-object", "-w", "README.md")).strip()
        (worktree / "readme.md").write_bytes(b"lower\n")
        lower = (await _git(worktree, "hash-object", "-w", "readme.md")).strip()
        await _git(worktree, "update-index", "--add", "--cacheinfo", f"100644,{upper},README.md")
        await _git(worktree, "update-index", "--add", "--cacheinfo", f"100644,{lower},readme.md")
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
    async def test_case_rename_streams_large_ls_files_listing_across_chunk_boundaries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = await _repo(tmp_path, "streamed_ls_files", ignore_case=True)
        worktree = Path(run.work_dir)
        (worktree / "OldName.txt").write_bytes(b"tracked\n")
        await _git(worktree, "add", "OldName.txt")
        (worktree / "alpha.txt").write_bytes(b"collision\n")
        alpha_blob = (await _git(worktree, "hash-object", "-w", "alpha.txt")).strip()
        await _git(
            worktree, "update-index", "--add", "--cacheinfo", f"100644,{alpha_blob},Alpha.txt"
        )
        await _git(
            worktree, "update-index", "--add", "--cacheinfo", f"100644,{alpha_blob},ALPHA.txt"
        )
        await _git(worktree, "commit", "-q", "-m", "tracked names")
        rename_with_retry(worktree / "OldName.txt", worktree / "oldname.txt")
        _emulate_ntfs_case_lookup(monkeypatch)

        chunk = 16
        monkeypatch.setattr(git_coord, "_LS_FILES_STREAM_CHUNK_BYTES", chunk)
        monkeypatch.setattr(git_coord_output, "MAX_KEPT_BYTES", 512)
        long_name = "split-" + "s" * 80 + ".txt"
        records = [
            "README.md",
            long_name,
            "Alpha.txt",
            "gap-" + "g" * 80 + ".txt",
            "ALPHA.txt",
            "OldName.txt",
            *[f"unused/path-{n:04d}.txt" for n in range(80)],
        ]
        listing = b"".join(f"{name}\0".encode() for name in records)
        assert len(listing) > git_coord_output.MAX_KEPT_BYTES
        alpha_at = listing.index(b"Alpha.txt")
        upper_at = listing.index(b"ALPHA.txt")
        assert alpha_at // chunk != upper_at // chunk
        assert (listing.index(long_name.encode()) // chunk) < (
            (listing.index(long_name.encode()) + len(long_name)) // chunk
        )

        class _FakeProc:
            def __init__(self) -> None:
                self.stdout = asyncio.StreamReader()
                self.stdout.feed_data(listing)
                self.stdout.feed_eof()
                self.stderr = asyncio.StreamReader()
                self.stderr.feed_eof()
                self.returncode = 0

            async def wait(self) -> int:
                return self.returncode

        real_spawn = git_coord.create_subprocess_limited

        async def spawn(*argv: str, **kwargs: object) -> object:
            if (
                "--literal-pathspecs" in argv
                and "ls-files" in argv
                and "-z" in argv
                and "--stage" not in argv
            ):
                return _FakeProc()
            return await real_spawn(*argv, **kwargs)

        real_git = git_coord._git
        git_calls: list[tuple[str, ...]] = []

        async def recording_git(work_dir: str, *args: str, **kwargs: object) -> str:
            git_calls.append(args)
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", recording_git)
        monkeypatch.setattr(git_coord, "create_subprocess_limited", spawn)
        await git_coord._replace_case_only_renames(run)

        assert not any(args == ("--literal-pathspecs", "ls-files", "-z") for args in git_calls)
        index = sorted((await _git(worktree, "ls-files")).splitlines())
        assert "oldname.txt" in index
        assert "OldName.txt" not in index
        # The collided pair spans read chunks, and both spellings stay tracked.
        assert "Alpha.txt" in index
        assert "ALPHA.txt" in index
        assert "alpha.txt" not in index
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_case_only_rename_preserves_a_tracked_ignored_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = await _repo(tmp_path, "ignored_tracked_rename", ignore_case=True)
        worktree = Path(run.work_dir)
        (worktree / ".gitignore").write_bytes(b"*.log\n.env\n")
        (worktree / "Report.log").write_bytes(b"tracked log\n")
        await _git(worktree, "add", ".gitignore")
        await _git(worktree, "add", "-f", "Report.log")
        await _git(worktree, "commit", "-q", "-m", "track ignored log")
        rename_with_retry(worktree / "Report.log", worktree / "report.log")
        (worktree / "report.log").write_bytes(b"updated tracked log\n")
        (worktree / ".ENV").write_bytes(b"SECRET=1\n")
        _emulate_ntfs_case_lookup(monkeypatch)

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
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = await _repo(tmp_path, "dir_case_rename", ignore_case=True)
        worktree = Path(run.work_dir)
        docs = worktree / "Docs"
        docs.mkdir()
        (docs / "a.md").write_bytes(b"a\n")
        (docs / "b.md").write_bytes(b"b\n")
        await _git(worktree, "add", "-A")
        await _git(worktree, "commit", "-q", "-m", "docs")
        rename_with_retry(docs, worktree / "docs")
        _emulate_ntfs_case_lookup(monkeypatch)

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
    async def test_failed_case_rename_staging_leaves_the_old_index_entry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = await _repo(tmp_path, "rename_rollback", ignore_case=True)
        worktree = Path(run.work_dir)
        rename_with_retry(worktree / "README.md", worktree / "readme.md")
        _emulate_ntfs_case_lookup(monkeypatch)
        real_effect = git_coord._git_effect
        failed = False

        async def fail_update_index(
            work_dir: str, *args: str, stdin_data: bytes | None = None
        ) -> None:
            nonlocal failed
            if not failed and "update-index" in args:
                failed = True
                raise RuntimeError("simulated index update failure")
            await real_effect(work_dir, *args, stdin_data=stdin_data)

        monkeypatch.setattr(git_coord, "_git_effect", fail_update_index)
        with pytest.raises(RuntimeError, match="simulated index update failure"):
            await git_coord.commit_step(run, Task(index=1, title="rename readme", description=""))

        assert failed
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

        # Scope the global os.scandir patch to the walk itself: pytest's
        # tmp_path teardown removes a passing test's directory via shutil.rmtree,
        # which on Windows (no fd-based rmtree) scans tmp_path/outside by name
        # while this test's monkeypatch is still active.
        with monkeypatch.context() as scoped:
            scoped.setattr(os, "scandir", guarded_scandir)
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
        assert all(env.get("LC_ALL") == "C" and env.get("LANGUAGE") == "C" for env in seen_envs)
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
        if os.name != "nt":
            # A colon is not a legal Windows file name character; the bracket
            # path still checks literal pathspec handling there.
            (worktree / ":draft").write_bytes(b"draft\n")
        (worktree / "[a].txt").write_bytes(b"a\n")
        await _git(worktree, "--literal-pathspecs", "add", "-A")
        await _git(worktree, "commit", "-q", "-m", "special names")
        if os.name != "nt":
            rename_with_retry(worktree / ":draft", worktree / ":Draft")
        rename_with_retry(worktree / "[a].txt", worktree / "[A].txt")
        _emulate_ntfs_case_lookup(monkeypatch)
        real_git = git_coord._git
        calls: list[tuple[str, ...]] = []

        async def recording_git(work_dir: str, *args: str, **kwargs: object) -> str:
            calls.append(args)
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", recording_git)
        sha = await git_coord.commit_step(run, Task(index=1, title="literal paths", description=""))

        assert sha
        update_calls = [args for args in calls if "update-index" in args]
        assert update_calls == [("--literal-pathspecs", "update-index", "-z", "--index-info")]
        assert any(args[:3] == ("--literal-pathspecs", "ls-files", "--stage") for args in calls)
        names = (
            await _git(Path(run.repo_root), "ls-tree", "-r", "--name-only", run.branch_name)
        ).splitlines()
        assert "[A].txt" in names
        assert "[a].txt" not in names
        if os.name != "nt":
            assert ":Draft" in names
            assert ":draft" not in names
        await git_coord.finalize(run)

    def test_recoverable_add_error_signs_never_accept_a_fatal_index_write(self) -> None:
        for text in (
            "error: invalid path 'aux'",
            "error: unable to add 'nul' to index",
            "error: unable to index file 'nul'",
            "error: short read while indexing nul",
        ):
            assert git_coord._is_recoverable_add_error(RuntimeError(text))
        for text in (
            "fatal: Unable to write new index file",
            "error: invalid path 'x'\nfatal: unable to write new index file",
            "fatal: Unable to create 'repo/.git/index.lock': File exists",
            "error: unable to add x\nindex.lock: File exists",
        ):
            assert not git_coord._is_recoverable_add_error(RuntimeError(text))

    @pytest.mark.asyncio
    async def test_case_rename_fixup_runs_only_when_core_ignorecase_is_true(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run = await _repo(tmp_path, "ignorecase_gate")
        worktree = Path(run.work_dir)
        # git init turns core.ignorecase on for case-insensitive hosts (Windows);
        # pin false so the gate's "disabled" half is deterministic everywhere.
        await _git(worktree, "config", "core.ignorecase", "false")
        rename_with_retry(worktree / "README.md", worktree / "readme.md")
        real_git = git_coord._git
        calls: list[tuple[str, ...]] = []

        async def recording_git(work_dir: str, *args: str, **kwargs: object) -> str:
            calls.append(args)
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", recording_git)
        # The same-file check is covered elsewhere; this pins the ignorecase gate.
        monkeypatch.setattr(git_coord, "_same_disk_entry", lambda old, new: True)
        await git_coord._replace_case_only_renames(run)
        assert not [args for args in calls if "update-index" in args]
        assert (await _git(worktree, "ls-files")).splitlines() == ["README.md"]

        await _git(worktree, "config", "core.ignorecase", "true")
        await git_coord._replace_case_only_renames(run)
        update_calls = [args for args in calls if "update-index" in args]
        assert update_calls == [("--literal-pathspecs", "update-index", "-z", "--index-info")]
        assert (await _git(worktree, "ls-files")).splitlines() == ["readme.md"]
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_case_only_rename_in_a_sha256_repository_stages_both_writes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # A SHA-256 repository spells object IDs with 64 hex digits, so the
        # zero object ID of the removal record must be 64 wide too: a
        # 40-digit ID is a fatal index error that aborts the whole step commit.
        repo = tmp_path / "repo"
        repo.mkdir()
        await _git(repo, "init", "-q", "-b", "main", "--object-format=sha256")
        await _git(repo, "config", "user.email", "t@example.invalid")
        await _git(repo, "config", "user.name", "t")
        await _git(repo, "config", "core.ignorecase", "true")
        (repo / "README.md").write_text("x", encoding="utf-8")
        await _git(repo, "add", "-A")
        await _git(repo, "commit", "-q", "-m", "base")
        head = (await _git(repo, "rev-parse", "HEAD")).strip()
        assert len(head) == 64
        run = Project(spec_path="", spec_content="", task_id="sha256_rename", work_dir=str(repo))
        await git_coord.init_workspace(run)
        worktree = Path(run.work_dir)
        rename_with_retry(worktree / "README.md", worktree / "readme.md")
        _emulate_ntfs_case_lookup(monkeypatch)
        real_git = git_coord._git
        calls: list[tuple[tuple[str, ...], dict[str, object]]] = []

        async def recording_git(work_dir: str, *args: str, **kwargs: object) -> str:
            calls.append((args, kwargs))
            return await real_git(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", recording_git)
        sha = await git_coord.commit_step(run, Task(index=1, title="rename readme", description=""))

        assert sha
        update_calls = [(args, kw) for args, kw in calls if "update-index" in args]
        assert [args for args, _kw in update_calls] == [
            ("--literal-pathspecs", "update-index", "-z", "--index-info")
        ]
        payload = update_calls[0][1]["stdin_data"]
        assert isinstance(payload, bytes)
        zero_id = b"0" * 64
        assert payload.startswith(b"0 " + zero_id + b"\tREADME.md\0")
        assert b"\x00100644 " in payload
        assert b"0 " + zero_id in payload
        names = (
            await _git(Path(run.repo_root), "ls-tree", "-r", "--name-only", run.branch_name)
        ).splitlines()
        assert names == ["readme.md"]
        assert await _git(Path(run.repo_root), "show", f"{run.branch_name}:readme.md") in (
            "x",
            "x\n",
        )
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_case_only_rename_of_a_tracked_symlink_moves_the_link_entry(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Renaming a tracked symlink by case must move its index entry too,
        # keeping mode 120000 and the target blob: a rejected leaf would leave
        # the old spelling staged and finalize would drop the worktree.
        run = await _repo(tmp_path, "symlink_case_rename", ignore_case=True)
        worktree = Path(run.work_dir)
        target = worktree / "data.txt"
        target.write_bytes(b"target\n")
        link = worktree / "Latest"
        try:
            link.symlink_to(target)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        await _git(worktree, "add", "-A")
        await _git(worktree, "commit", "-q", "-m", "track symlink")
        staged = (await _git(worktree, "ls-files", "-s", "--", "Latest")).split()
        assert staged[0] == "120000"
        old_blob = staged[1]
        rename_with_retry(link, worktree / "latest")
        _emulate_ntfs_case_lookup(monkeypatch)

        sha = await git_coord.commit_step(run, Task(index=1, title="rename latest", description=""))

        assert sha
        names = (
            await _git(Path(run.repo_root), "ls-tree", "-r", "--name-only", run.branch_name)
        ).splitlines()
        assert "latest" in names
        assert "Latest" not in names
        entries = [
            line
            for line in (
                await _git(Path(run.repo_root), "ls-tree", "-r", run.branch_name)
            ).splitlines()
            if line.endswith("latest")
        ]
        assert len(entries) == 1
        mode, _type, blob = entries[0].split("\t", 1)[0].rsplit(" ", 2)
        assert mode == "120000"
        assert blob == old_blob
        target_blob = await _git(Path(run.repo_root), "show", f"{run.branch_name}:data.txt")
        assert target_blob == "target\n"
        await git_coord.finalize(run)

    @pytest.mark.asyncio
    async def test_deleted_tracked_path_is_not_paired_with_a_case_variant(
        self, tmp_path: Path
    ) -> None:
        # Probe the filesystem instead of guessing from the OS: on a
        # case-insensitive volume (NTFS, default APFS) both spellings resolve
        # to the same entry, so the deleted path pairs with the variant.
        probe = tmp_path / "CaseProbe.txt"
        probe.write_bytes(b"probe\n")
        try:
            if (tmp_path / "caseprobe.txt").exists():
                pytest.skip("case-insensitive filesystem resolves both spellings")
        finally:
            probe.unlink(missing_ok=True)
        run = await _repo(tmp_path, "deleted_not_renamed", ignore_case=True)
        worktree = Path(run.work_dir)
        (worktree / "Config.json").write_bytes(b"tracked\n")
        await _git(worktree, "add", "Config.json")
        await _git(worktree, "commit", "-q", "-m", "track config")
        (worktree / ".gitignore").write_bytes(b"config.json\n")
        await _git(worktree, "add", ".gitignore")
        await _git(worktree, "commit", "-q", "-m", "ignore lower")
        (worktree / "Config.json").unlink()
        (worktree / "config.json").write_bytes(b"ignored\n")

        assert git_coord._disk_case_only_renames(str(worktree), ["Config.json"]) == []
        await git_coord._replace_case_only_renames(run)
        index = (await _git(worktree, "ls-files")).splitlines()
        assert "Config.json" in index
        assert "config.json" not in index
        await git_coord.finalize(run)

    def test_same_disk_entry_rejects_a_symlink_leaf(self, tmp_path: Path) -> None:
        target = tmp_path / "target.txt"
        target.write_bytes(b"x")
        link = tmp_path / "link.txt"
        try:
            link.symlink_to(target)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        assert not git_coord._same_disk_entry(str(target), str(link))
        alias = tmp_path / "alias.txt"
        try:
            os.link(target, alias)
        except OSError:
            pytest.skip("hard links unavailable on this platform")
        assert git_coord._same_disk_entry(str(target), str(alias))

    def test_same_disk_entry_accepts_a_case_only_symlink_rename(self, tmp_path: Path) -> None:
        # Both spellings of one link resolve to the same no-follow stat
        # identity, so a case-only rename of a tracked symlink pairs.
        target = tmp_path / "target.txt"
        target.write_bytes(b"x")
        link = tmp_path / "Latest"
        try:
            link.symlink_to(target)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        assert git_coord._same_disk_entry(str(link), str(link))
        # A second, distinct link is a different entry, not a case variant.
        other = tmp_path / "latest"
        try:
            other.symlink_to(target)
        except OSError:
            pytest.skip("symlinks unavailable on this platform")
        assert not git_coord._same_disk_entry(str(link), str(other))
        # A regular file and a link are never the same entry.
        assert not git_coord._same_disk_entry(str(target), str(link))
