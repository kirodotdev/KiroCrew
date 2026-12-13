"""Files Changed lists a run's own files after the user commits on its base branch.

A git task run works in its own worktree so the user can keep working in their
checkout. Measured against the base branch's tip, the files of every commit the user
makes on that branch show up under Files Changed in each later step prompt and replan.
The section is measured from the last commit the run shares with the base branch when
that lists strictly fewer files, and from the base branch's tip in every other case.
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


async def _commit_in(folder: Path | str, rel: str, text: str, message: str) -> None:
    """Commit one file with plain git, in the user's checkout or in the run's worktree."""
    (Path(folder) / rel).write_text(text, encoding="utf-8", newline="\n")
    await git_coord._git(str(folder), "add", "-A")
    await git_coord._git(str(folder), "commit", "-m", message)


async def _start_run(
    tmp_path: Path,
    task_id: str,
    *,
    base_commits: int = 1,
    detached: bool = False,
    committed: bool = True,
) -> tuple[TaskRun, Path]:
    """A run after one committed step (or before it), and the user's checkout it started from."""
    repo = tmp_path / "proj"
    repo.mkdir()
    await git_coord._git(str(repo), "init", "-b", "main")
    await git_coord._git(str(repo), "config", "user.email", "t@example.com")
    await git_coord._git(str(repo), "config", "user.name", "t")
    for n in range(base_commits):
        await _commit_in(repo, f"base_{n}.txt", f"{n}\n", f"base {n}")
    if detached:
        await git_coord._git(str(repo), "checkout", "--detach")
    run = TaskRun(spec_path="/s.md", spec_content="s")
    run.task_id = task_id
    run.work_dir = str(repo)
    await git_coord.init_workspace(run)
    assert run.git_enabled is True
    assert (run.base_branch == "main") is (not detached)
    if committed:
        (Path(run.work_dir) / "feature.py").write_text(
            "VALUE = 1\n", encoding="utf-8", newline="\n"
        )
        assert await git_coord.commit_step(run, Step(index=1, title="add feature", description="d"))
    return run, repo


async def _files_changed(run: TaskRun) -> list[str]:
    """The file names the summary's Files Changed section lists."""
    summary = await git_coord.get_state_summary(run)
    section = summary.split("## Files Changed", 1)[1]
    return [line.split("|")[0].strip() for line in section.splitlines() if "|" in line]


async def _summary_from_the_base_branch(run: TaskRun) -> str:
    """The summary built from the base branch itself, the text main built."""
    log = await git_coord._git(
        run.work_dir, "log", "--no-show-signature", "--oneline", f"{run.base_branch}..HEAD"
    )
    stat = await git_coord._git(run.work_dir, "diff", "--stat", run.base_branch, "--")
    return (
        f"## Git Log (changes so far)\n```\n{log.strip()}\n```"
        f"\n\n## Files Changed\n```\n{stat.strip()}\n```"
    )


async def _take_the_run_into_main_and_out_again(run: TaskRun, repo: Path) -> None:
    """Fast-forward ``main`` to the run's branch, then move it back to where it was."""
    tip = (await git_coord._git(str(repo), "rev-parse", "main")).strip()
    await git_coord._git(str(repo), "merge", "--ff-only", run.branch_name)
    await git_coord._git(str(repo), "checkout", "--detach")
    await git_coord._git(str(repo), "branch", "-f", "main", tip)
    await git_coord._git(str(repo), "checkout", "main")


class TestFilesChangedAfterTheUserCommitsOnTheBaseBranch:
    @pytest.mark.asyncio
    async def test_a_commit_by_the_user_is_not_listed_as_the_run_s_change(
        self, tmp_path: Path
    ) -> None:
        run, repo = await _start_run(tmp_path, "fp_moved")
        await _commit_in(repo, "user_new_work.txt", "the user's own work\n", "user: other work")

        summary = await git_coord.get_state_summary(run)

        assert await _files_changed(run) == ["feature.py"]
        assert "user_new_work.txt" not in summary
        assert "step 1: add feature" in summary
        assert "user: other work" not in summary

    @pytest.mark.asyncio
    async def test_a_file_both_changed_is_counted_with_the_run_s_lines_only(
        self, tmp_path: Path
    ) -> None:
        run, repo = await _start_run(tmp_path, "fp_same_file")
        await _commit_in(repo, "feature.py", "USER = 1\nUSER = 2\n", "user: same name")
        await _commit_in(repo, "user_new_work.txt", "the user's own work\n", "user: other work")

        summary = await git_coord.get_state_summary(run)
        stat_lines = [" ".join(line.split()) for line in summary.splitlines() if "|" in line]

        # The run added one line; measured against main's tip the user's two count as well.
        assert stat_lines == ["feature.py | 1 +"]

    @pytest.mark.asyncio
    async def test_a_commit_made_in_the_worktree_without_a_step_stays_listed(
        self, tmp_path: Path
    ) -> None:
        # The base branch held the run's work for a while, and the user then commits on it.
        run, repo = await _start_run(tmp_path, "fp_unrecorded")
        await _commit_in(run.work_dir, "later.py", "VALUE = 2\n", "a commit no step recorded")
        await _take_the_run_into_main_and_out_again(run, repo)
        await _commit_in(repo, "user_new_work.txt", "the user's own work\n", "user: other work")

        assert await _files_changed(run) == ["feature.py", "later.py"]

    @pytest.mark.asyncio
    async def test_a_run_that_merged_the_base_branch_in_lists_its_own_file_only(
        self, tmp_path: Path
    ) -> None:
        run, repo = await _start_run(tmp_path, "fp_merged_in")
        await _commit_in(repo, "user_one.txt", "one\n", "user: one")
        await git_coord._git(run.work_dir, "merge", "--no-edit", "main")
        await _commit_in(repo, "user_two.txt", "two\n", "user: two")

        assert await _files_changed(run) == ["feature.py"]

    @pytest.mark.asyncio
    async def test_a_user_commit_before_the_first_step_commits_is_not_listed(
        self, tmp_path: Path
    ) -> None:
        run, repo = await _start_run(tmp_path, "fp_no_step", committed=False)
        (Path(run.work_dir) / "base_0.txt").write_text("edited\n", encoding="utf-8", newline="\n")
        await _commit_in(repo, "user_new_work.txt", "the user's own work\n", "user: other work")

        assert await _files_changed(run) == ["base_0.txt"]


class TestSummaryThatStaysTheOneMainBuilt:
    @pytest.mark.asyncio
    async def test_control_unmoved_base(self, tmp_path: Path) -> None:
        run, _repo = await _start_run(tmp_path, "fp_unmoved")

        assert await git_coord.get_state_summary(run) == await _summary_from_the_base_branch(run)

    @pytest.mark.asyncio
    async def test_an_unmoved_base_is_read_by_name_with_one_more_git_call(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        run, _repo = await _start_run(tmp_path, "fp_calls")
        real, calls = git_coord._git, []

        async def _recording(work_dir: str, *args: str, **kwargs: str) -> str:
            calls.append(args)
            return await real(work_dir, *args, **kwargs)

        monkeypatch.setattr(git_coord, "_git", _recording)
        await git_coord.get_state_summary(run)

        assert [args[:2] for args in calls] == [
            ("log", "--no-show-signature"),
            ("merge-base", "--is-ancestor"),
            ("diff", "--stat"),
        ]
        assert calls[2][2] == "main"

    @pytest.mark.asyncio
    async def test_control_detached_start(self, tmp_path: Path) -> None:
        run, repo = await _start_run(tmp_path, "fp_detached", detached=True)
        await git_coord._git(str(repo), "checkout", "main")
        await _commit_in(repo, "user_new_work.txt", "the user's own work\n", "user: other work")

        assert await git_coord.get_state_summary(run) == await _summary_from_the_base_branch(run)
        assert await _files_changed(run) == ["feature.py"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("new_text", [None, "changed\n"], ids=["message-only", "content"])
    async def test_control_amended_base_tip(self, tmp_path: Path, new_text: str | None) -> None:
        # The last shared commit lies below the replaced tip and would add its file.
        run, repo = await _start_run(tmp_path, "fp_amend", base_commits=2)
        if new_text is not None:
            (repo / "base_1.txt").write_text(new_text, encoding="utf-8", newline="\n")
            await git_coord._git(str(repo), "add", "-A")
        await git_coord._git(str(repo), "commit", "--amend", "-m", "base 1, rewritten")

        assert await git_coord.get_state_summary(run) == await _summary_from_the_base_branch(run)

    @pytest.mark.asyncio
    async def test_control_a_run_that_deleted_what_the_amended_tip_added(
        self, tmp_path: Path
    ) -> None:
        # Measured from the commit below the replaced tip, the run's deletion of the
        # tip's own file cancels out and the file would leave the list.
        run, repo = await _start_run(tmp_path, "fp_amend_del", base_commits=2)
        (Path(run.work_dir) / "base_1.txt").unlink()
        assert await git_coord.commit_step(run, Step(index=2, title="drop it", description="d"))
        await git_coord._git(str(repo), "commit", "--amend", "-m", "base 1, rewritten")

        assert await git_coord.get_state_summary(run) == await _summary_from_the_base_branch(run)
        assert await _files_changed(run) == ["base_1.txt", "feature.py"]

    @pytest.mark.asyncio
    async def test_control_user_commits_that_touch_only_the_run_s_file(
        self, tmp_path: Path
    ) -> None:
        # Both diffs list the one file, so nothing would leave the section: the tip stays.
        run, repo = await _start_run(tmp_path, "fp_same_list")
        await _commit_in(repo, "feature.py", "USER = 1\nUSER = 2\n", "user: same name")

        assert await git_coord.get_state_summary(run) == await _summary_from_the_base_branch(run)

    @pytest.mark.asyncio
    async def test_control_a_commit_no_step_recorded_before_the_first_step(
        self, tmp_path: Path
    ) -> None:
        # The first step commit's parent is then a commit the base branch never held.
        run, repo = await _start_run(tmp_path, "fp_ledger", committed=False)
        work = Path(run.work_dir)
        await _commit_in(work, "early.py", "VALUE = 0\n", "a commit no step recorded")
        (work / "feature.py").write_text("VALUE = 1\n", encoding="utf-8", newline="\n")
        assert await git_coord.commit_step(run, Step(index=1, title="add feature", description="d"))
        await _commit_in(repo, "user_new_work.txt", "the user's own work\n", "user: other work")

        assert await git_coord.get_state_summary(run) == await _summary_from_the_base_branch(run)

    @pytest.mark.skipif(os.name != "posix", reason="needs a file name that is not valid UTF-8")
    @pytest.mark.asyncio
    async def test_control_names_that_differ_only_in_undecodable_bytes(
        self, tmp_path: Path
    ) -> None:
        # The run adds one such file; the user commits the same file and a second one whose
        # name differs in one undecodable byte. Decoded lossily the two names are one, and
        # the run's list would pass for a subset of the base branch's.
        run, repo = await _start_run(tmp_path, "fp_bytes")
        mine, theirs = b"weird-\xff.txt", b"weird-\xfe.txt"
        try:
            for folder in (run.work_dir, str(repo)):
                with open(os.fsencode(folder) + b"/" + mine, "wb") as fh:
                    fh.write(b"same\n")
            with open(os.fsencode(str(repo)) + b"/" + theirs, "wb") as fh:
                fh.write(b"theirs\n")
        except OSError:
            pytest.skip("this filesystem refuses a name that is not valid UTF-8")
        await git_coord._git(run.work_dir, "add", "-A")
        await git_coord._git(run.work_dir, "commit", "-m", "a commit no step recorded")
        await _commit_in(repo, "user_new_work.txt", "the user's own work\n", "user: three files")

        assert await git_coord.get_state_summary(run) == await _summary_from_the_base_branch(run)

    @pytest.mark.asyncio
    async def test_control_histories_that_share_nothing(self, tmp_path: Path) -> None:
        run, repo = await _start_run(tmp_path, "fp_root")
        await git_coord._git(str(repo), "commit", "--amend", "-m", "base, rewritten")

        assert await git_coord.get_state_summary(run) == await _summary_from_the_base_branch(run)
        assert await _files_changed(run) == ["feature.py"]

    @pytest.mark.asyncio
    async def test_control_a_run_taken_into_the_base_and_out_again(self, tmp_path: Path) -> None:
        run, repo = await _start_run(tmp_path, "fp_merged")
        await _commit_in(run.work_dir, "later.py", "VALUE = 2\n", "a commit no step recorded")
        await _take_the_run_into_main_and_out_again(run, repo)

        assert await git_coord.get_state_summary(run) == await _summary_from_the_base_branch(run)
        assert await _files_changed(run) == ["feature.py", "later.py"]
