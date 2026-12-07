"""A child refused during its spawn has its group stopped by identity, never by number.

Split out of ``test_subagent_shared_scratch.py`` for size: the post-spawn stop's group
probes, driven through ``launch._stop_child`` with real processes.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import session_pid_provider_kill
from kiro_crew.testing.wait import async_wait_until, await_until

_UNALLOCATABLE_PID = 99_999_999_999


def _pid_is_gone(pid: int) -> bool:

    from kiro_crew import platform_compat

    if platform_compat.pid_is_zombie(pid) is True:  # killed, not yet reaped
        return True
    return not platform_compat.pid_exists(pid)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.parametrize("reaped", [True, False])
async def test_a_stopped_child_is_never_signalled_by_its_bare_number(
    monkeypatch, reaped: bool
) -> None:
    """``returncode`` unset does not prove the pid is still the child's, so neither its
    group nor its tree is signalled by the number; an unreaped child is stopped only
    through asyncio's own handle."""
    from kiro_crew import platform_compat
    from kiro_crew.acp import launch

    group_kill = MagicMock()
    tree_kill = AsyncMock()

    class _CompatWithSpies:
        # Only launch's own name is swapped: platform_compat stays real for the rest
        # of the worker.
        def __init__(self) -> None:
            self.kill_process_group = group_kill
            self.kill_process_tree_async = tree_kill

        def __getattr__(self, name: str):
            return getattr(platform_compat, name)

    monkeypatch.setattr(launch, "platform_compat", _CompatWithSpies())
    process = MagicMock(pid=_UNALLOCATABLE_PID, returncode=0 if reaped else None)
    process.wait = AsyncMock(return_value=0)
    await launch._stop_child(process, MagicMock())  # no token: nothing is vouched
    group_kill.assert_not_called()
    tree_kill.assert_not_called()
    assert process.kill.called is not reaped


async def _helper_group_probe(tmp_path: Path, *, hold_the_pid: bool = False) -> None:
    """Start a root that leaves a Python sleeper in its process group, then stop it.

    The sleeper's pid also goes to ``helper.pid`` under *tmp_path*, so a caller that
    cancels the probe before the pid line is read can still find it. The sleeper
    lives on the probe's lifeline, so however the probe ends it signals no pid by
    number and leaves no sleeper behind.
    """
    from spawn_lifeline import lifeline

    with lifeline() as fd:
        await _helper_group_probe_on(tmp_path, fd, hold_the_pid)


async def _helper_group_probe_on(tmp_path: Path, fd: int, hold_the_pid: bool) -> None:
    """:func:`_helper_group_probe` with its sleeper on lifeline *fd*."""
    from spawn_lifeline import sleeper

    from kiro_crew.acp import launch
    from kiro_crew.constants import (
        KIROCREW_SPAWN_HOME_ENV,
        KIROCREW_SPAWN_INSTANCE_ENV,
        KIROCREW_SPAWNED_ENV,
        KIROCREW_SPAWNED_VALUE,
    )

    token = f"probe-{os.getpid()}-{tmp_path.name}"
    # A test process with no spawn stamps of its own, as on CI.
    base = {
        k: v
        for k, v in os.environ.items()
        if k not in (KIROCREW_SPAWNED_ENV, KIROCREW_SPAWN_INSTANCE_ENV, KIROCREW_SPAWN_HOME_ENV)
    }
    # A Python root starts a Python sleeper in its own group and prints the
    # sleeper's pid: no host shell or `sleep` binary is involved.
    root_code = (
        "import os, pathlib, subprocess, sys; sys.stdin.readline(); "
        "p = "
        + sleeper(
            fd,
            ", stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL",
        )
        + "; pathlib.Path('helper.pid').write_text(str(p.pid)); "
        + (f"os.read({fd}, 1); " if hold_the_pid else "")
        + "print(p.pid, flush=True)"
    )
    helper = None
    process = None
    owed = False  # the group may still hold a process this probe started
    reaped = False
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            root_code,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            cwd=tmp_path,
            start_new_session=True,
            pass_fds=(fd,),
            # A member is vouched only with both stamps launch() puts on the child:
            # the Kiro Crew marker and this spawn's instance token.
            env={
                **base,
                KIROCREW_SPAWNED_ENV: KIROCREW_SPAWNED_VALUE,
                KIROCREW_SPAWN_INSTANCE_ENV: token,
            },
        )
        owed = True
        # The root waits on this line before it forks the helper and exits.
        assert process.stdin is not None
        process.stdin.write(b"go\n")
        await process.stdin.drain()
        assert process.stdout is not None
        line = await await_until(
            asyncio.ensure_future(process.stdout.readline()), what="the helper's pid"
        )
        helper = int(line.decode().strip())
        await await_until(asyncio.ensure_future(process.wait()), what="the root to exit")
        reaped = True
        await launch._stop_child(process, MagicMock(), token)  # the spawn's own token
        await async_wait_until(
            lambda: _pid_is_gone(helper), describe=lambda: f"helper {helper} survived the stop"
        )
        owed = False  # root reaped and helper gone: these ids are not ours to signal
    finally:
        if process is not None and owed:
            # No group or pid is signalled by number: the sleeper exits when the
            # lifeline closes, and the root is killed through its own handle.
            if not reaped:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await await_until(
                    asyncio.ensure_future(process.wait()), what="the root to be reaped"
                )


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.skipif(
    not session_pid_provider_kill.group_vouching_available(),
    reason="the stop vouches the helper by its environment, which this host cannot read",
)
@pytest.mark.xdist_group(name="scratch_group_probe")
async def test_a_refused_child_whose_root_exited_has_its_helper_group_stopped(
    tmp_path: Path,
) -> None:
    """The root exits before the post-spawn stop and leaves a helper in its group;
    the stop still ends the helper."""
    await _helper_group_probe(tmp_path)


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.xdist_group(name="scratch_group_probe")
async def test_the_group_probe_leaves_no_process_when_cancelled_before_the_pid(
    tmp_path: Path,
) -> None:
    """Cancelled before the sleeper's pid is read, the probe's cleanup still ends it."""

    probe = asyncio.ensure_future(_helper_group_probe(tmp_path, hold_the_pid=True))
    pid_file = tmp_path / "helper.pid"
    await async_wait_until(
        lambda: pid_file.exists() and pid_file.read_text(), describe=lambda: "the helper's pid file"
    )
    helper = int(pid_file.read_text())
    probe.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await probe
    # The probe's lifeline closed with it, so the sleeper exits on its own.
    await async_wait_until(
        lambda: _pid_is_gone(helper),
        describe=lambda: f"helper {helper} outlived the cancelled probe",
    )
