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


class _DarwinSys:
    """The ``sys`` a module sees on macOS: ``platform`` is ``"darwin"``, all else is real."""

    platform = "darwin"

    def __getattr__(self, name: str):
        return getattr(sys, name)


def _as_macos(monkeypatch) -> None:
    """The vouch readers' platform test answers macOS. Patched through the
    ``session_pid`` facade, whose mirror reaches every family member holding ``sys``."""
    from kiro_crew import session_pid

    monkeypatch.setattr(session_pid, "sys", _DarwinSys())


def _proc_backed_darwin_readers(monkeypatch) -> None:
    """Stand macOS's readers up on a Linux host: the macOS branches read the group
    listing and exec-time environment through ``darwin_pgroup_members`` and
    ``darwin_process_environ``, answered here from ``/proc``, and the Linux listing is
    refused so only the macOS path can vouch."""

    def darwin_pgroup_members(pgid: int):
        group = real_linux_listing(pgid)
        if group is None:
            return None
        return [
            platform_compat.DarwinKinfoProc(pid=pid, zombie=False, start_id=str(start))
            for pid, start in group.items()
            if start is not None
        ]

    def darwin_process_environ(pid: int):
        try:
            raw = Path(f"/proc/{pid}/environ").read_bytes()
        except OSError:
            return None
        return [entry for entry in raw.split(b"\x00") if entry]

    real_linux_listing = platform_compat.linux_pgroup_members
    _as_macos(monkeypatch)
    monkeypatch.setattr(platform_compat, "darwin_pgroup_members", darwin_pgroup_members)
    monkeypatch.setattr(platform_compat, "darwin_process_environ", darwin_process_environ)
    monkeypatch.setattr(platform_compat, "linux_pgroup_members", lambda *a, **k: None)


@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform != "linux", reason="the macOS readers are answered from /proc")
async def test_on_macos_a_helper_left_by_a_leader_that_exits_mid_check_is_killed(
    tmp_path: Path, monkeypatch, unmarked_host: None, lifeline_fd: int
) -> None:
    """The leader forks a helper and exits while the refusal is checked, so it is
    reaped before the stop. On macOS the group's members are vouched by the spawn's
    token through the kernel's group listing and exec-time environment, so the helper
    is killed by identity with no leader left to read the group from."""
    from kiro_crew.testing.wait import async_wait_until

    _proc_backed_darwin_readers(monkeypatch)
    token = f"macos-{os.getpid()}-{tmp_path.name}"
    root_code = (
        "import pathlib, subprocess, sys; sys.stdin.readline(); "
        f"p = {sleeper(lifeline_fd)}; "
        "pathlib.Path('helper.pid').write_text(str(p.pid))"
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
        stdin=asyncio.subprocess.PIPE,
    )
    host = SimpleNamespace(
        _shared_scratch=tmp_path,
        _discard_bound_workspace=AsyncMock(),
        _discard_sandbox_cleanup=MagicMock(),
    )

    async def refused_once_the_root_is_reaped(func, *args):
        await async_wait_until(lambda: process.returncode is not None, describe=lambda: "root reap")
        return True

    try:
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


@pytest.mark.asyncio
async def test_on_macos_a_group_member_without_the_spawns_token_is_never_signalled(
    monkeypatch, posix
) -> None:
    """A member listed in the group whose exec-time environment carries another token
    (or none) does not vouch, so nothing is signalled."""
    by_identity = MagicMock(return_value=True)
    monkeypatch.setattr(session_pid_provider_kill, "_signal_pid_by_identity", by_identity)
    _as_macos(monkeypatch)
    monkeypatch.setattr(os, "getpgrp", lambda: 1, raising=False)
    monkeypatch.setattr(
        platform_compat,
        "darwin_pgroup_members",
        lambda pgid: [platform_compat.DarwinKinfoProc(pid=4242, zombie=False, start_id="300")],
    )
    marker = f"{KIROCREW_SPAWNED_ENV}={KIROCREW_SPAWNED_VALUE}".encode()
    environs = {4242: [marker, f"{KIROCREW_SPAWN_INSTANCE_ENV}=another".encode()]}
    monkeypatch.setattr(
        platform_compat, "darwin_process_environ", lambda pid: environs.get(pid, [b"HOME=/x"])
    )
    vouched, signalled = session_pid_provider_kill.signal_orphaned_spawn_group(
        UNALLOCATABLE_PID, platform_compat.SIGKILL, "tok"
    )
    assert (vouched, signalled) == ({}, {})
    by_identity.assert_not_called()
    environs[4242] = [marker]  # no token at all
    assert session_pid_provider_kill.signal_orphaned_spawn_group(
        UNALLOCATABLE_PID, platform_compat.SIGKILL, "tok"
    ) == ({}, {})
    environs[4242] = [marker, f"{KIROCREW_SPAWN_INSTANCE_ENV}=tok".encode()]
    assert session_pid_provider_kill.signal_orphaned_spawn_group(
        UNALLOCATABLE_PID, platform_compat.SIGKILL, "tok"
    ) == ({4242: "300"}, {4242: "300"})
    by_identity.assert_called_once_with(4242, platform_compat.SIGKILL, "300")


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", ["group", "environ"])
async def test_on_macos_a_refused_read_turns_the_vouch_off_and_the_stop_warns(
    monkeypatch, posix, refused: str
) -> None:
    """Where a macOS read is refused, the vouch is unavailable, nothing is signalled
    and the stop says a forked helper is left to the orphan sweep."""
    by_identity = MagicMock(return_value=True)
    monkeypatch.setattr(session_pid_provider_kill, "_signal_pid_by_identity", by_identity)
    _as_macos(monkeypatch)
    monkeypatch.setattr(os, "getpgrp", lambda: 1, raising=False)  # absent on Windows
    monkeypatch.setattr(
        platform_compat,
        "darwin_pgroup_members",
        lambda pgid: None if refused == "group" else [],
    )
    monkeypatch.setattr(
        platform_compat,
        "darwin_process_environ",
        lambda pid: None if refused == "environ" else [b"HOME=/x"],
    )
    assert not session_pid_provider_kill.group_vouching_available()
    log = MagicMock()
    process = _unreaped()
    await launch._stop_child(process, log, "tok")
    by_identity.assert_not_called()
    process.kill.assert_called_once_with()
    assert "could not be read" in log.warning.call_args_list[0].args[0]


@pytest.mark.asyncio
async def test_on_macos_an_unreadable_member_is_skipped_and_reported_by_the_vouch(
    monkeypatch, posix, caplog
) -> None:
    """Two members: one carries the spawn's token, one's environment cannot be read.
    The tokened member is signalled; the unreadable one is not, and the vouch itself
    reports how many it skipped."""
    by_identity = MagicMock(return_value=True)
    monkeypatch.setattr(session_pid_provider_kill, "_signal_pid_by_identity", by_identity)
    _as_macos(monkeypatch)
    monkeypatch.setattr(os, "getpgrp", lambda: 1, raising=False)
    monkeypatch.setattr(
        platform_compat,
        "darwin_pgroup_members",
        lambda pgid: [
            platform_compat.DarwinKinfoProc(pid=4242, zombie=False, start_id="300"),
            platform_compat.DarwinKinfoProc(pid=4343, zombie=False, start_id="301"),
        ],
    )
    marker = f"{KIROCREW_SPAWNED_ENV}={KIROCREW_SPAWNED_VALUE}".encode()
    environs = {4242: [marker, f"{KIROCREW_SPAWN_INSTANCE_ENV}=tok".encode()], 4343: None}
    monkeypatch.setattr(
        platform_compat, "darwin_process_environ", lambda pid: environs.get(pid, [b"HOME=/x"])
    )
    with caplog.at_level("WARNING", logger=session_pid_provider_kill.logger.name):
        vouched, signalled = session_pid_provider_kill.signal_orphaned_spawn_group(
            UNALLOCATABLE_PID, platform_compat.SIGKILL, "tok"
        )
    assert (vouched, signalled) == ({4242: "300"}, {4242: "300"})
    by_identity.assert_called_once_with(4242, platform_compat.SIGKILL, "300")
    assert any("1 member(s)" in r.getMessage() for r in caplog.records)
