"""A git child's output is kept up to ``git_coord_output.MAX_KEPT_BYTES`` per pipe.

Past the cap the pipe is still read to its end, so git never stops on a full pipe, and
what arrives is dropped and counted. ``_git`` raises rather than hand a caller part of
a value; a read that only feeds a prompt (``partial``) gets the head of the output. A
failed git's message is decoded with replacement and says how much of it was dropped,
so a character cut at the cap does not hide what git said. A call that runs git for
its effect alone (a step commit) is decided by git's exit, however much git printed.

Every child leads its own process group, ended at teardown (``git_coord_child_helpers``),
so a child left writing to a pipe a failed read stopped reading does not outlive its test.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from git_coord_child_helpers import ChildGroups, child_groups

from conftest import requires_git
from kiro_crew import git_coord, git_coord_output
from kiro_crew.taskrunner import Step, TaskRun
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture(autouse=True)
def _passthrough_sandbox(_floor_monkeypatch):
    """Run the real git unwrapped: the tests exercise how its output is read."""
    _floor_monkeypatch.setattr(
        git_coord,
        "sandboxed_spawn_argv",
        lambda argv, *a, **k: (list(argv), dict(os.environ), None),
    )


@pytest.fixture(autouse=True)
def children(_floor_monkeypatch, event_loop) -> Iterator[ChildGroups]:
    """Start the run's git in a group of its own, and end every group at teardown."""
    yield from child_groups(_floor_monkeypatch, event_loop)


async def _run_with_a_commit(tmp_path: Path, task_id: str) -> TaskRun:
    """A run in its own worktree of a repository with one commit."""
    repo = tmp_path / "proj"
    repo.mkdir()
    await git_coord._git(str(repo), "init", "-b", "main")
    await git_coord._git(str(repo), "config", "user.email", "t@example.com")
    await git_coord._git(str(repo), "config", "user.name", "t")
    (repo / "notes.txt").write_text("first\n", encoding="utf-8")
    await git_coord._git(str(repo), "add", "-A")
    await git_coord._git(str(repo), "commit", "-m", "initial")
    run = TaskRun(spec_path="/s.md", spec_content="s")
    run.task_id = task_id
    run.work_dir = str(repo)
    await git_coord.init_workspace(run)
    return run


def _dropped_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.git_coord" and "and dropped" in r.getMessage()
    ]


@pytest.mark.asyncio
async def test_past_the_cap_a_pipe_is_read_to_its_end_and_the_rest_counted() -> None:
    stream = asyncio.StreamReader()
    pipe = git_coord_output._Pipe(4)
    stream.feed_data(b"abc")
    stream.feed_data(b"defgh")
    stream.feed_eof()

    await asyncio.wait_for(git_coord_output._read_to_end(stream, pipe), FALLBACK_TIMEOUT_SECS)

    assert stream.at_eof()
    assert pipe.hand_back() == b"abcd"
    assert pipe.dropped == 4


@pytest.mark.asyncio
async def test_a_child_writing_past_the_cap_runs_to_its_end(
    children: ChildGroups, _floor_monkeypatch
) -> None:
    """Both pipes are read past the cap, so a child writing far more than a pipe holds ends."""
    _floor_monkeypatch.setattr(git_coord_output, "MAX_KEPT_BYTES", 1000)
    out_bytes, err_bytes = 1024 * 1024, 300 * 1000
    script = (
        "import sys; "
        f"sys.stdout.buffer.write(b'o' * {out_bytes}); "
        f"sys.stderr.buffer.write(b'e' * {err_bytes})"
    )
    proc = children.started(
        await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            script,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    )

    output = await asyncio.wait_for(git_coord_output.read_until_exit(proc), FALLBACK_TIMEOUT_SECS)

    assert output == (
        b"o" * 1000,
        b"e" * 1000,
        git_coord_output.ENDED,
        out_bytes - 1000,
        err_bytes - 1000,
    )
    assert proc.returncode == 0


@requires_git
@pytest.mark.asyncio
async def test_a_git_value_past_the_cap_is_refused_and_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, _floor_monkeypatch
) -> None:
    """A read that must be whole raises instead of returning the head of the value."""
    await git_coord._git(str(tmp_path), "init", "-q")
    _floor_monkeypatch.setattr(git_coord_output, "MAX_KEPT_BYTES", 8)
    caplog.set_level(logging.WARNING, logger="kiro_crew.git_coord")

    with pytest.raises(RuntimeError, match="wrote more than 8 bytes to stdout"):
        await git_coord._git(str(tmp_path), "rev-parse", "--absolute-git-dir")

    dropped = _dropped_warnings(caplog)
    assert len(dropped) == 1, dropped
    assert "'git rev-parse --absolute-git-dir'" in dropped[0] and str(tmp_path) in dropped[0]


@requires_git
@pytest.mark.asyncio
async def test_a_step_diff_past_the_cap_keeps_its_head_for_the_review(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    """The review reads the diff's start, so a diff over the cap still reaches it."""
    run = await _run_with_a_commit(tmp_path, "cap_diff")
    (Path(run.work_dir) / "notes.txt").write_text("second line\n" * 200, encoding="utf-8")
    assert await git_coord.commit_step(run, Step(index=1, title="edit notes", description="d"))
    whole = await git_coord.get_step_diff(run)
    assert len(whole) > 64
    _floor_monkeypatch.setattr(git_coord_output, "MAX_KEPT_BYTES", 64)

    diff = await git_coord.get_step_diff(run)

    assert diff == whole[:64]


@requires_git
@pytest.mark.asyncio
async def test_a_step_commit_that_prints_past_the_cap_is_recorded(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, _floor_monkeypatch
) -> None:
    """The commit is made when git exits, so its long summary does not unrecord it.

    A revert of a rejected step reads the run's commit list: a commit missing from it
    would stay on the branch under the retry.
    """
    run = await _run_with_a_commit(tmp_path, "cap_commit")
    for n in range(40):
        (Path(run.work_dir) / f"new_{n}.txt").write_text(f"{n}\n", encoding="utf-8")
    # 41 bytes keeps a whole ``rev-parse`` line; the commit's file list is far longer.
    _floor_monkeypatch.setattr(git_coord_output, "MAX_KEPT_BYTES", 41)
    caplog.set_level(logging.WARNING, logger="kiro_crew.git_coord")
    step = Step(index=1, title="add files", description="d")

    sha = await git_coord.commit_step(run, step)

    head = subprocess.run(
        ["git", "-C", run.work_dir, "rev-parse", "HEAD"],
        capture_output=True,
        check=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()
    assert sha == head
    assert run.commit_hashes == [head]
    assert step.commit_sha == head
    dropped = _dropped_warnings(caplog)
    assert len(dropped) == 1 and "'git commit -m step 1: add files'" in dropped[0], dropped


@requires_git
@pytest.mark.skipif(sys.platform == "win32", reason="the hook is an executable sh script")
@pytest.mark.asyncio
async def test_a_failed_git_cut_at_the_cap_still_says_what_it_said(
    tmp_path: Path, _floor_monkeypatch
) -> None:
    """The kept message ends mid-character and is still decoded, with the rest counted."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=FALLBACK_TIMEOUT_SECS)
    hook = repo / ".git" / "hooks" / "pre-commit"
    # "café refused": the cap below falls between the two bytes of the "é".
    hook.write_text("#!/bin/sh\nprintf 'caf\\303\\251 refused\\n' >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    (repo / "f.txt").write_text("x\n", encoding="utf-8")
    await git_coord._git(str(repo), "add", "f.txt")
    _floor_monkeypatch.setattr(git_coord_output, "MAX_KEPT_BYTES", 4)

    with pytest.raises(RuntimeError) as raised:
        await git_coord._git(str(repo), "commit", "-q", "-m", "x")

    assert str(raised.value).startswith("git commit -q -m x failed: caf\ufffd\n[")
    assert str(raised.value).endswith(" more bytes of stderr dropped]")
