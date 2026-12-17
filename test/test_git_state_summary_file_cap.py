"""The Files Changed section of a task summary lists at most 50 files.

A step that commits many files (a vendored tree, generated sources) puts one line per
file into the summary, and the summary is part of every later step prompt and of the
re-plan prompt. With ``--stat-count=50`` git lists the first 50 files, ends a longer
listing with a `` ...`` line and still prints the totals line for every file.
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
    """Run the real git unwrapped: the tests read what git prints."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


async def _run_with_files(tmp_path: Path, name: str, names: list[str]) -> TaskRun:
    """A run whose one committed step adds one single-line file per name."""
    repo = tmp_path / name
    repo.mkdir()
    await git_coord._git(str(repo), "init", "-b", "main")
    await git_coord._git(str(repo), "config", "user.email", "t@example.com")
    await git_coord._git(str(repo), "config", "user.name", "t")
    (repo / "base.txt").write_text("base\n", encoding="utf-8", newline="\n")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "base")
    run = TaskRun(spec_path="/s.md", spec_content="s")
    run.task_id = f"cap_{name}"
    run.work_dir = str(repo)
    await git_coord.init_workspace(run)
    assert run.git_enabled is True
    for file_name in names:
        (Path(run.work_dir) / file_name).write_text("1\n", encoding="utf-8", newline="\n")
    assert await git_coord.commit_step(run, Step(index=1, title="add files", description="d"))
    return run


def _names(count: int) -> list[str]:
    return [f"f{n:04d}.txt" for n in range(count)]


def _files_block(summary: str) -> list[str]:
    """The lines inside the fence of the Files Changed section."""
    section = summary.split("## Files Changed\n```\n", 1)[1]
    return section.split("\n```", 1)[0].split("\n")


def _git_log_block_without_shas(summary: str) -> str:
    """The Git Log section with the abbreviated commit hash of each line cut off."""
    section = summary.split("## Git Log (changes so far)\n```\n", 1)[1].split("\n```", 1)[0]
    return "\n".join(line.split(" ", 1)[1] for line in section.split("\n"))


class TestFilesChangedIsCapped:
    @pytest.mark.asyncio
    async def test_sixty_files_list_fifty_then_git_s_ellipsis_line_and_the_totals(
        self, tmp_path: Path
    ) -> None:
        run = await _run_with_files(tmp_path, "sixty", _names(60))

        lines = _files_block(await git_coord.get_state_summary(run))

        assert [line.split("|")[0].strip() for line in lines[:50]] == _names(50)
        assert lines[50] == " ..."
        assert lines[51] == " 60 files changed, 60 insertions(+)"
        assert len(lines) == 52

    @pytest.mark.asyncio
    async def test_fifty_files_are_all_listed_without_an_ellipsis_line(
        self, tmp_path: Path
    ) -> None:
        run = await _run_with_files(tmp_path, "fifty", _names(50))

        lines = _files_block(await git_coord.get_state_summary(run))

        assert [line.split("|")[0].strip() for line in lines[:50]] == _names(50)
        assert lines[50] == " 50 files changed, 50 insertions(+)"
        assert len(lines) == 51
        assert " ..." not in lines

    @pytest.mark.asyncio
    async def test_the_summary_of_three_files_is_the_text_the_uncapped_read_gave(
        self, tmp_path: Path
    ) -> None:
        run = await _run_with_files(tmp_path, "three", ["a.txt", "b.txt", "c.txt"])
        log = await git_coord._git(
            run.work_dir, "log", "--no-show-signature", "--oneline", "main..HEAD"
        )
        expected = (
            f"## Git Log (changes so far)\n```\n{log.strip()}\n```"
            "\n\n## Files Changed\n```\n"
            "a.txt | 1 +\n b.txt | 1 +\n c.txt | 1 +\n 3 files changed, 3 insertions(+)\n```"
        )

        assert await git_coord.get_state_summary(run) == expected

    @pytest.mark.asyncio
    async def test_the_summary_has_as_many_lines_for_four_hundred_files_as_for_two_hundred(
        self, tmp_path: Path
    ) -> None:
        summaries = {}
        for count in (200, 400):
            run = await _run_with_files(tmp_path, f"many{count}", _names(count))
            summaries[count] = await git_coord.get_state_summary(run)

        assert len(summaries[400].split("\n")) == len(summaries[200].split("\n"))
        assert _files_block(summaries[400])[-1] == " 400 files changed, 400 insertions(+)"
        assert _files_block(summaries[200])[-1] == " 200 files changed, 200 insertions(+)"

    @pytest.mark.asyncio
    async def test_the_git_log_section_is_the_same_text_whatever_the_file_count(
        self, tmp_path: Path
    ) -> None:
        logs = set()
        for count in (3, 50, 60, 200):
            run = await _run_with_files(tmp_path, f"log{count}", _names(count))
            logs.add(_git_log_block_without_shas(await git_coord.get_state_summary(run)))

        assert logs == {"step 1: add files"}
