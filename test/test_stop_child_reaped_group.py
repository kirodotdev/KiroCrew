"""A reaped child's former group number is never signalled; its vouched members are.

``_stop_child`` stops a child refused during its spawn. Once the leader is reaped its
pid, and so its group number, may belong to another process. The members left in the
group are found by the spawn's ``KIROCREW_SPAWN_INSTANCE`` token and each is signalled
pinned to its start (``session_pid_provider_kill.signal_orphaned_spawn_group``).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from spawn_lifeline import lifeline_fd_fixture  # noqa: F401
from spawn_lifeline import sleeper

from kiro_crew import platform_compat, session_pid_provider_kill
from kiro_crew.acp import launch
from kiro_crew.constants import (
    KIROCREW_SPAWN_HOME_ENV,
    KIROCREW_SPAWN_INSTANCE_ENV,
    KIROCREW_SPAWNED_ENV,
    KIROCREW_SPAWNED_VALUE,
)
from kiro_crew.testing.ids import UNALLOCATABLE_PID

#: The real-process cases start an interpreter tree each; one group runs them one after
#: another on one worker, so their cold starts never overlap.
_REAL_TREE_GROUP = "stop_child_real_tree"


@pytest.fixture
def unmarked_host(monkeypatch) -> None:
    """A test process with no spawn stamps of its own, as on CI."""
    for name in (KIROCREW_SPAWNED_ENV, KIROCREW_SPAWN_INSTANCE_ENV, KIROCREW_SPAWN_HOME_ENV):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def posix(monkeypatch) -> None:
    # The POSIX path on every host, Windows CI included.
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(session_pid_provider_kill.platform_compat, "IS_WINDOWS", False)


def _spies(monkeypatch, members: dict[int, str | None]):
    group, by_identity, killpg = MagicMock(), MagicMock(return_value=True), MagicMock()
    monkeypatch.setattr(launch.platform_compat, "kill_process_group", group)
    monkeypatch.setattr(os, "killpg", killpg, raising=False)  # absent on Windows
    monkeypatch.setattr(os, "getpgrp", lambda: 1, raising=False)
    monkeypatch.setattr(
        session_pid_provider_kill, "_marked_group_members", lambda *a, **k: dict(members)
    )
    monkeypatch.setattr(session_pid_provider_kill, "_signal_pid_by_identity", by_identity)
    return group, by_identity, killpg


@pytest.mark.asyncio
async def test_a_reaped_leaders_recycled_group_is_never_signalled(monkeypatch, posix) -> None:
    """The group number now names another spawn: nothing carries this spawn's token, so
    no member vouches and neither the number nor any member is signalled."""
    group, by_identity, killpg = _spies(monkeypatch, {})
    await launch._stop_child(MagicMock(pid=UNALLOCATABLE_PID, returncode=0), MagicMock(), "tok")
    group.assert_not_called()
    killpg.assert_not_called()
    by_identity.assert_not_called()


@pytest.mark.asyncio
async def test_a_reaped_leaders_vouched_member_is_signalled_by_identity(monkeypatch, posix) -> None:
    group, by_identity, killpg = _spies(monkeypatch, {4242: "300"})
    await launch._stop_child(MagicMock(pid=UNALLOCATABLE_PID, returncode=0), MagicMock(), "tok")
    by_identity.assert_called_once_with(4242, platform_compat.SIGKILL, "300")
    group.assert_not_called()
    killpg.assert_not_called()


@pytest.mark.asyncio
async def test_a_reaped_leader_with_no_token_signals_nothing(monkeypatch, posix) -> None:
    group, by_identity, killpg = _spies(monkeypatch, {4242: "300"})
    await launch._stop_child(MagicMock(pid=UNALLOCATABLE_PID, returncode=0), MagicMock(), "")
    by_identity.assert_not_called()
    group.assert_not_called()
    killpg.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("vouchable", [True, False], ids=["linux", "no-vouch-host"])
async def test_a_host_that_cannot_vouch_the_group_says_a_helper_is_left(
    monkeypatch, posix, vouchable: bool
) -> None:
    """Off Linux no member can be vouched, so the stop names the helper it cannot reach."""
    _spies(monkeypatch, {})
    from kiro_crew import session_pid

    monkeypatch.setattr(session_pid, "group_vouching_available", lambda: vouchable)
    log = MagicMock()
    await launch._stop_child(MagicMock(pid=UNALLOCATABLE_PID, returncode=0), log, "tok")
    warned = [c for c in log.warning.call_args_list if "cannot be vouched" in c.args[0]]
    assert bool(warned) is not vouchable


@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="POSIX group reads")
@pytest.mark.parametrize("pipes", [False, True], ids=["devnull", "inherited-pipes"])
async def test_a_helper_forked_after_the_spawn_is_stopped_through_the_production_seam(
    tmp_path: Path, pipes: bool, unmarked_host: None, lifeline_fd: int
) -> None:
    """The root forks a helper after the spawn and exits while the refusal is checked;
    the helper carries the spawn's token, so the stop finds and kills it, also when it
    holds the root's inherited stdio pipes."""
    from kiro_crew.testing.wait import async_wait_until

    if not session_pid_provider_kill.group_vouching_available():
        pytest.skip("this host cannot read a process's environment to vouch")
    token = f"test-{os.getpid()}-{tmp_path.name}"
    root_code = (
        "import pathlib, subprocess, sys; sys.stdin.readline(); "
        f"p = {sleeper(lifeline_fd)}; "
        "pathlib.Path('helper.pid').write_text(str(p.pid))"
    )
    stdio = (
        dict(
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if pipes
        else dict(stdin=asyncio.subprocess.PIPE)
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        root_code,
        cwd=tmp_path,
        start_new_session=True,
        pass_fds=(lifeline_fd,),
        # A member is vouched only with both stamps launch() puts on the child: the
        # Kiro Crew marker and this spawn's instance token.
        env={
            **os.environ,
            KIROCREW_SPAWNED_ENV: KIROCREW_SPAWNED_VALUE,
            KIROCREW_SPAWN_INSTANCE_ENV: token,
        },
        **stdio,
    )
    host = SimpleNamespace(
        _shared_scratch=tmp_path,
        _discard_bound_workspace=AsyncMock(),
        _discard_sandbox_cleanup=MagicMock(),
    )

    async def refused_once_the_root_is_reaped(func, *args):
        await async_wait_until(lambda: process.returncode is not None, describe=lambda: "root reap")
        return True

    helper = None
    try:
        # The root waits on this line, so it forks only once the stop is in progress.
        assert process.stdin is not None
        process.stdin.write(b"go\n")
        await process.stdin.drain()
        with pytest.raises(launch.AcpError):
            await launch._stop_a_child_that_mounted_a_refused_tree(
                host,
                MagicMock(),
                process,
                False,
                refused_once_the_root_is_reaped,
                MagicMock(),
                token,
            )
        helper = int((tmp_path / "helper.pid").read_text())
        await async_wait_until(
            lambda: not platform_compat.pid_exists(helper)
            or platform_compat.pid_is_zombie(helper) is True,
            describe=lambda: f"helper {helper} survived the stop",
        )
    finally:
        # Nothing is signalled by number: the helper exits when the lifeline closes.
        if process.stdin is not None:
            process.stdin.close()


def _unreaped() -> MagicMock:
    process = MagicMock(pid=UNALLOCATABLE_PID, returncode=None)
    process.wait = AsyncMock(return_value=0)
    return process


@pytest.mark.asyncio
async def test_an_unreaped_leader_with_nothing_vouched_is_not_signalled_by_number(
    monkeypatch, posix
) -> None:
    """``returncode`` unset does not prove the pid is still the child's: with no
    vouching member, no group and no tree is signalled by the number."""
    group, by_identity, killpg = _spies(monkeypatch, {})
    tree = AsyncMock()
    monkeypatch.setattr(launch.platform_compat, "kill_process_tree_async", tree)
    process = _unreaped()
    await launch._stop_child(process, MagicMock(), "tok")
    group.assert_not_called()
    killpg.assert_not_called()
    tree.assert_not_called()
    by_identity.assert_not_called()
    process.kill.assert_called_once_with()  # asyncio's own handle only


@pytest.mark.asyncio
async def test_an_unreaped_leaders_vouched_helper_is_stopped_by_identity(
    monkeypatch, posix
) -> None:
    group, by_identity, killpg = _spies(monkeypatch, {4242: "300"})
    process = _unreaped()
    await launch._stop_child(process, MagicMock(), "tok")
    by_identity.assert_called_once_with(4242, platform_compat.SIGKILL, "300")
    group.assert_not_called()
    killpg.assert_not_called()


@pytest.mark.asyncio
async def test_an_unreaped_leader_with_no_token_is_killed_only_as_a_process(
    monkeypatch, posix
) -> None:
    group, by_identity, killpg = _spies(monkeypatch, {4242: "300"})
    tree = AsyncMock()
    monkeypatch.setattr(launch.platform_compat, "kill_process_tree_async", tree)
    process = _unreaped()
    await launch._stop_child(process, MagicMock(), "")
    process.kill.assert_called_once_with()
    by_identity.assert_not_called()
    group.assert_not_called()
    killpg.assert_not_called()
    tree.assert_not_called()


@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform not in ("linux", "darwin"), reason="POSIX group reads")
async def test_a_running_leaders_helper_is_stopped_by_identity_and_the_leader_reaped(
    tmp_path: Path, unmarked_host: None, lifeline_fd: int
) -> None:
    """The leader is still running when the stop comes: its helper, vouched by the
    spawn's stamps, is killed by identity, and the leader is killed and reaped (by
    identity too, or through asyncio's own handle)."""
    from kiro_crew.testing.wait import async_wait_until

    if not session_pid_provider_kill.group_vouching_available():
        pytest.skip("this host cannot read a process's environment to vouch")
    token = f"running-{os.getpid()}-{tmp_path.name}"
    root_code = (
        "import os, pathlib, subprocess, sys; "
        f"p = {sleeper(lifeline_fd)}; "
        f"pathlib.Path('helper.pid').write_text(str(p.pid)); os.read({lifeline_fd}, 1)"
    )
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        root_code,
        cwd=tmp_path,
        start_new_session=True,
        pass_fds=(lifeline_fd,),
        env={
            **os.environ,
            KIROCREW_SPAWNED_ENV: KIROCREW_SPAWNED_VALUE,
            KIROCREW_SPAWN_INSTANCE_ENV: token,
        },
    )
    helper = None
    try:
        pid_file = tmp_path / "helper.pid"
        await async_wait_until(
            lambda: pid_file.exists() and pid_file.read_text(), describe=lambda: "the helper's pid"
        )
        helper = int(pid_file.read_text())
        await launch._stop_child(process, MagicMock(), token)
        assert process.returncode is not None  # killed and reaped by the bounded wait
        await async_wait_until(
            lambda: not platform_compat.pid_exists(helper)
            or platform_compat.pid_is_zombie(helper) is True,
            describe=lambda: f"helper {helper} survived the stop",
        )
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
        # The helper is never signalled by number: it exits when the lifeline closes.
