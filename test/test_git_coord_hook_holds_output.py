"""A hook's background job that keeps git's output open does not hold the run's git.

``git_coord._git`` pipes git's stdout and stderr. A ``post-commit`` hook that starts a
job with ``&`` and no redirect hands that job those pipes, so reading them to end of
file waits for the job, which for a watcher or a dev server is forever. ``_git``
reads them until git exits plus ``git_coord_output.EXIT_DRAIN_SECS`` and returns; the
pipes go on being read and emptied until the job closes them, so the job never writes
to a closed pipe. A hook that runs in the foreground is still waited for, however
long it takes.

Every child a test starts leads its own process group, and the hook's job joins git's,
so the ``children`` fixture ends them all with one ``killpg`` each and lets each
child's transport finish on the test's loop, whether or not a hook got as far as
writing the pid file a test checks it by (``git_coord_child_helpers``).
"""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from git_coord_child_helpers import ChildGroups, child_groups
from unread_future_helpers import unread_failures

from conftest import requires_git
from kiro_crew import git_coord, git_coord_output
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until

pytestmark = [
    requires_git,
    pytest.mark.skipif(
        sys.platform == "win32",
        reason="the hooks are sh scripts that report a POSIX pid for the test to end",
    ),
]

_SUBJECT = "step 1: t"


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


def _repo(tmp_path: Path, hook: str, body: str) -> Path:
    """A repository with one staged file and an executable *hook* running *body*."""
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True, timeout=FALLBACK_TIMEOUT_SECS)
    script = repo / ".git" / "hooks" / hook
    script.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    script.chmod(0o755)
    (repo / "f.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(
        ["git", "-C", str(repo), "add", "f.txt"], check=True, timeout=FALLBACK_TIMEOUT_SECS
    )
    return repo


def _background_job(pid_file: Path, redirect: bool) -> str:
    """A hook body that leaves a job running, with or without git's output.

    Every path goes into the shell quoted, so a temp path with a quote or a space in it
    still writes the pid file the test checks the job by.
    """
    tail = " >/dev/null 2>&1" if redirect else ""
    return f"sleep 600{tail} &\necho $! > {shlex.quote(str(pid_file))}"


async def _held_reads_end() -> None:
    """Wait for every read that outlived its call to end, as each does once its job does."""
    await async_wait_until(
        lambda: not git_coord_output._HELD_READS, describe=lambda: git_coord_output._HELD_READS
    )


def _head_subject(repo: Path) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%s"],
        capture_output=True,
        check=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    ).stdout.strip()


def _job_alive(pid_file: Path) -> bool:
    try:
        os.kill(int(pid_file.read_text(encoding="utf-8")), 0)
    except ProcessLookupError:
        return False
    return True


def _held_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.git_coord" and "still held its output" in r.getMessage()
    ]


@pytest.mark.asyncio
async def test_a_commit_returns_while_a_hook_job_holds_the_output(
    tmp_path: Path, children: ChildGroups, caplog: pytest.LogCaptureFixture, _floor_monkeypatch
) -> None:
    """The step commit comes back with the hook's job still running, and says so once."""
    _floor_monkeypatch.setattr(git_coord_output, "EXIT_DRAIN_SECS", 0)
    pid_file = tmp_path / "job.pid"
    repo = _repo(tmp_path, "post-commit", _background_job(pid_file, redirect=False))
    caplog.set_level(logging.WARNING, logger="kiro_crew.git_coord")

    await asyncio.wait_for(
        git_coord._git(str(repo), "commit", "-q", "-m", _SUBJECT), FALLBACK_TIMEOUT_SECS
    )

    assert _head_subject(repo) == _SUBJECT
    # The job outlives the call, so the call did not wait for it to end.
    assert _job_alive(pid_file)
    held = _held_warnings(caplog)
    assert len(held) == 1, held
    assert f"'git commit -q -m {_SUBJECT}'" in held[0]
    assert str(repo) in held[0]
    # The read the call left behind ends once the job closes its pipes.
    assert git_coord_output._HELD_READS
    children.end()
    await _held_reads_end()


@pytest.mark.asyncio
async def test_a_hook_job_that_writes_after_the_drain_keeps_running(
    tmp_path: Path, children: ChildGroups, _floor_monkeypatch
) -> None:
    """The job writes to git's output after the call returned, and is not ended by it.

    A pipe whose reader is gone ends a writer with ``SIGPIPE``. The pipes stay read
    after the call, so the write goes through and the job goes on.
    """
    _floor_monkeypatch.setattr(git_coord_output, "EXIT_DRAIN_SECS", 0)
    go, wrote, pid_file = tmp_path / "go", tmp_path / "wrote", tmp_path / "job.pid"
    go_q, wrote_q, pid_q = (shlex.quote(str(path)) for path in (go, wrote, pid_file))
    body = (
        f"( while [ ! -e {go_q} ]; do sleep 0.05; done; echo tick; touch {wrote_q}; "
        f"exec sleep 600 ) &\necho $! > {pid_q}"
    )
    repo = _repo(tmp_path, "post-commit", body)

    await asyncio.wait_for(
        git_coord._git(str(repo), "commit", "-q", "-m", _SUBJECT), FALLBACK_TIMEOUT_SECS
    )
    go.touch()

    # The job touches ``wrote`` only after its write returned.
    await async_wait_until(wrote.exists, describe=lambda: f"job alive: {_job_alive(pid_file)}")
    assert _job_alive(pid_file)
    children.end()
    await _held_reads_end()


@pytest.mark.asyncio
async def test_a_hook_job_with_its_output_redirected_changes_nothing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """With the job's output redirected the pipes end with git, under the default drain."""
    pid_file = tmp_path / "job.pid"
    repo = _repo(tmp_path, "post-commit", _background_job(pid_file, redirect=True))
    caplog.set_level(logging.WARNING, logger="kiro_crew.git_coord")

    await asyncio.wait_for(
        git_coord._git(str(repo), "commit", "-q", "-m", _SUBJECT), FALLBACK_TIMEOUT_SECS
    )

    assert _head_subject(repo) == _SUBJECT
    assert _job_alive(pid_file)
    assert _held_warnings(caplog) == []


@pytest.mark.asyncio
async def test_a_hook_running_in_the_foreground_is_waited_for(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, _floor_monkeypatch
) -> None:
    """A ``pre-commit`` that runs past the drain still ends before the commit returns."""
    _floor_monkeypatch.setattr(git_coord_output, "EXIT_DRAIN_SECS", 0)
    repo = _repo(tmp_path, "pre-commit", "sleep 2")
    caplog.set_level(logging.WARNING, logger="kiro_crew.git_coord")

    await asyncio.wait_for(
        git_coord._git(str(repo), "commit", "-q", "-m", _SUBJECT), FALLBACK_TIMEOUT_SECS
    )

    # Git makes the commit only after pre-commit passed, so it exists when the call
    # returns only if the call waited for git to finish.
    assert _head_subject(repo) == _SUBJECT
    assert _held_warnings(caplog) == []


class _RecordingGather:
    """``git_coord_output``'s ``asyncio``, with each ``gather`` it makes recorded."""

    def __init__(self, gathered: list[asyncio.Future[Any]]) -> None:
        self._gathered = gathered

    def gather(self, *aws: Any, **kwargs: Any) -> asyncio.Future[Any]:
        future = asyncio.gather(*aws, **kwargs)
        self._gathered.append(future)
        return future

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)


async def _child_leaving_a_job(children: ChildGroups, pid_file: Path) -> asyncio.subprocess.Process:
    """A child that exits at once and leaves a job holding its output."""
    return children.started(
        await asyncio.create_subprocess_exec(
            "sh",
            "-c",
            _background_job(pid_file, redirect=False),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    )


def _no_unread(unread: Any, gathered: list[asyncio.Future[Any]]) -> list[str]:
    """Watch every gather the read made, by id while it is alive, then collect them."""
    assert gathered and all(future.done() for future in gathered)
    for future in gathered:
        unread.watch(future)
    gathered.clear()
    return unread.collect()


@pytest.mark.asyncio
async def test_a_read_that_outlived_its_call_leaves_no_unread_failure(
    tmp_path: Path, children: ChildGroups, monkeypatch: pytest.MonkeyPatch, _floor_monkeypatch
) -> None:
    """The read handed off at the deadline ends with its job, and asyncio reports nothing."""
    _floor_monkeypatch.setattr(git_coord_output, "EXIT_DRAIN_SECS", 0)
    gathered: list[asyncio.Future[Any]] = []
    monkeypatch.setattr(git_coord_output, "asyncio", _RecordingGather(gathered))
    proc = await _child_leaving_a_job(children, tmp_path / "job.pid")

    with unread_failures() as unread:
        output = await asyncio.wait_for(
            git_coord_output.read_until_exit(proc), FALLBACK_TIMEOUT_SECS
        )
        assert output.how == git_coord_output.HELD
        children.end()
        await _held_reads_end()

        assert _no_unread(unread, gathered) == []


@pytest.mark.asyncio
async def test_a_cancelled_read_leaves_no_unread_failure(
    tmp_path: Path, children: ChildGroups, monkeypatch: pytest.MonkeyPatch, _floor_monkeypatch
) -> None:
    """Cancelling the read cancels its readers, which leaves a CancelledError in the gather.

    Nobody awaits that gather then, so its outcome must be read, or asyncio reports it as
    never retrieved when it is collected: in the gateway an ERROR line and a crash-log
    record.
    """
    _floor_monkeypatch.setattr(git_coord_output, "EXIT_DRAIN_SECS", FALLBACK_TIMEOUT_SECS)
    gathered: list[asyncio.Future[Any]] = []
    monkeypatch.setattr(git_coord_output, "asyncio", _RecordingGather(gathered))
    proc = await _child_leaving_a_job(children, tmp_path / "job.pid")

    with unread_failures() as unread:
        reading = asyncio.ensure_future(git_coord_output.read_until_exit(proc))
        # The child has exited and the read is waiting out the drain on the job.
        await async_wait_until(lambda: proc.returncode is not None and bool(gathered))
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        assert not git_coord_output._HELD_READS

        assert _no_unread(unread, gathered) == []


@pytest.mark.asyncio
async def test_output_written_after_the_child_exits_is_kept_within_the_drain(
    children: ChildGroups, _floor_monkeypatch
) -> None:
    """A leftover writer that ends within the drain has all its output returned."""
    _floor_monkeypatch.setattr(git_coord_output, "EXIT_DRAIN_SECS", FALLBACK_TIMEOUT_SECS)
    # The subshell writes only once its parent has exited and been reaped.
    script = "p=$$; (while kill -0 $p 2>/dev/null; do sleep 0.05; done; echo late) & echo now"
    proc = children.started(
        await asyncio.create_subprocess_exec(
            "sh",
            "-c",
            script,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    )

    output = await asyncio.wait_for(git_coord_output.read_until_exit(proc), FALLBACK_TIMEOUT_SECS)

    assert output == (b"now\nlate\n", b"", git_coord_output.ENDED, 0, 0)
    assert proc.returncode == 0


@pytest.mark.asyncio
async def test_a_held_read_keeps_none_of_the_output() -> None:
    """What was read is handed back at the deadline; what arrives later is not kept."""
    stream = asyncio.StreamReader()
    pipe = git_coord_output._Pipe(git_coord_output.MAX_KEPT_BYTES)
    reading = asyncio.ensure_future(git_coord_output._read_to_end(stream, pipe))
    stream.feed_data(b"git's own output\n")
    await async_wait_until(lambda: bool(pipe.data), describe=lambda: pipe.data)

    assert pipe.hand_back() == b"git's own output\n"
    stream.feed_data(b"x" * (4 * 1024 * 1024))
    stream.feed_eof()
    await asyncio.wait_for(reading, FALLBACK_TIMEOUT_SECS)

    assert pipe.data == bytearray()
    assert pipe.hand_back() == b""


@pytest.mark.asyncio
async def test_past_the_cap_a_read_is_closed_and_the_held_ones_are_left(
    tmp_path: Path, children: ChildGroups, caplog: pytest.LogCaptureFixture, _floor_monkeypatch
) -> None:
    """With ``MAX_HELD_READS`` reads held, the next one's pipes are closed and it says so.

    The held read keeps being read, so its own job is not touched; only the read over
    the cap is refused.
    """
    _floor_monkeypatch.setattr(git_coord_output, "EXIT_DRAIN_SECS", 0)
    _floor_monkeypatch.setattr(git_coord_output, "MAX_HELD_READS", 1)
    held = await asyncio.wait_for(
        git_coord_output.read_until_exit(
            await _child_leaving_a_job(children, tmp_path / "first.pid")
        ),
        FALLBACK_TIMEOUT_SECS,
    )
    assert held.how == git_coord_output.HELD
    kept = set(git_coord_output._HELD_READS)

    second = tmp_path / "second.pid"
    repo = _repo(tmp_path, "post-commit", _background_job(second, redirect=False))
    caplog.set_level(logging.WARNING, logger="kiro_crew.git_coord")
    await asyncio.wait_for(
        git_coord._git(str(repo), "commit", "-q", "-m", _SUBJECT), FALLBACK_TIMEOUT_SECS
    )

    assert _head_subject(repo) == _SUBJECT
    assert git_coord_output._HELD_READS == kept
    closed = [m for m in _held_warnings(caplog) if "already being read" in m]
    assert len(closed) == 1, _held_warnings(caplog)
    assert "1 such outputs" in closed[0] and str(repo) in closed[0]
    children.end()
    await _held_reads_end()
