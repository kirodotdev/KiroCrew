"""Tests for AcpRuntime.kill() liveness verification.

The kill escalation swallows signal-delivery errors by design (racing a
normal exit is common), so kill() must verify the process actually died
before untracking its PID. A survivor left untracked would be invisible to
every sweep and leak until reboot.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import signal
import sys
import threading
from collections import deque
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from kiro_crew import _process_group_supervisor
from kiro_crew import agent_scratch as sc
from kiro_crew import platform_compat
from kiro_crew.acp import runtime as rt
from kiro_crew.process_identity import ProcessHandle, process_survived
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, async_wait_until, await_until


def _bare_runtime(pid: int = 54321) -> rt.AcpRuntime:
    """Construct an AcpRuntime with just the state kill() touches."""
    r = rt.AcpRuntime.__new__(rt.AcpRuntime)
    r.recording_allowed = True
    r._dead = False
    r._pending_requests = {}
    r._pending_init_notifications = deque()
    r._routed_requests = {}
    r._session_queues = {}
    r._stderr_lines = []
    r._pid = pid
    # No identity read at spawn: these tests pin the prefix-matched fallback.
    r._spawn_start_token = None
    r._child_pids = {}
    r._reader_task = None
    r._exit_watch_task = None
    r._stderr_task = None
    r._sandbox_cleanup = None
    r._process_instance = "inst-abc"
    r._start_time = "root-start"

    proc = MagicMock()
    proc.pid = pid
    proc.returncode = None

    async def _never_exits() -> None:
        await asyncio.sleep(3600)

    proc.wait = _never_exits
    r._process = proc
    return r


class _StubbedPlatformCompat:
    """The real ``platform_compat``, with only what a kill test must pin replaced.

    ``IS_WINDOWS`` is False so the POSIX teardown runs on any host; other reads delegate
    so no attribute goes missing. Destructive entry points are ``None`` so a missing stub
    fails loudly instead of killing a fabricated pid. ``monkeypatch.setattr`` wins.
    """

    #: Anything that can signal, terminate or reap a process on this host.
    _UNREACHABLE = (
        "kill_process_tree",
        "terminate_windows_asyncio_tree",
        "create_windows_cleanup_owned_process",
        "finish_windows_cleanup_owned_spawn",
        "pid_exists",
    )

    def __init__(self) -> None:
        self.IS_WINDOWS = False
        for name in self._UNREACHABLE:
            setattr(self, name, None)

    def kill_process_tree_pinned(self, pid: int, expected_start_time: str, sig: int) -> bool:
        """The POSIX half of the real function, spelled out rather than delegated.

        The real one reads its own ``IS_WINDOWS``, which this class cannot pin, and on
        Windows would open a real process for an invented pid.
        """
        return self.kill_process_tree(pid, sig)

    def __getattr__(self, name: str):
        # Reached only for names not set on the instance, i.e. neither a pin nor
        # a test's own override.
        return getattr(platform_compat, name)


@pytest.fixture(autouse=True)
def _fast_kill_windows(monkeypatch):
    """Make the two escalation waits time out without waiting for a real clock.

    Zero makes both `wait_for`s raise on the first check, so the SIGKILL escalation is
    reached deterministically; a small timeout depends on scheduler timing.
    """
    monkeypatch.setattr(rt, "platform_compat", _StubbedPlatformCompat())
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 0)
    # The unreachable-teardown line asks the kernel whether the group still holds
    # anything. Several tests here pin `IS_POSIX` True to exercise the POSIX
    # routing on every host, and that read then takes a POSIX branch a Windows
    # host cannot run. Default it to the same answer the real function gives when
    # it cannot see: something may still be there. Tests that care override it.
    monkeypatch.setattr(rt, "_pgroup_has_member_besides", lambda pgid, root: True)
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_REAP_TIMEOUT", 0)


@pytest.mark.asyncio
async def test_kill_keeps_pid_tracked_when_process_survives(monkeypatch):
    """Signal delivery failures are swallowed upstream — a surviving PID must
    NOT be untracked, so the startup/periodic sweeps keep a handle on it."""
    r = _bare_runtime()
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: True)
    untrack = MagicMock()
    monkeypatch.setattr(rt, "_untrack_pid", untrack)
    monkeypatch.setattr(rt, "_untrack_session_pid", untrack)

    await r.kill()

    untrack.assert_not_called()
    assert r._process is None
    assert r._dead is True


@pytest.mark.asyncio
async def test_kill_untracks_only_the_descendants_that_died(monkeypatch):
    """A descendant that escaped the group kill keeps its entry.

    That entry is the only handle the periodic sweep and the next startup
    cleanup have on it; untracking a survivor is the leak the tracking exists
    to close. Pruning is by the descendant's own liveness, not the root's.
    """
    r = _bare_runtime()
    r._child_pids = {700: ("s700", b"agent-chat"), 800: ("s800", b"node")}
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
    # 700 escaped the killpg (its own setsid); 800 went down with the group.
    monkeypatch.setattr(rt, "_pid_gone_or_unmanaged", lambda pid: pid == 800)
    untracked: list[dict] = []
    monkeypatch.setattr(rt, "_untrack_child_pids", lambda d, **k: untracked.append(d))

    await r.kill()

    assert [sorted(d) for d in untracked] == [[800]]
    assert r._child_pids == {}


@pytest.mark.asyncio
async def test_kill_prunes_descendants_even_when_the_root_survives(monkeypatch):
    """The root's fate says nothing about a child that left the process group."""
    r = _bare_runtime()
    r._child_pids = {900: ("s900", b"node")}
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: True)
    monkeypatch.setattr(rt, "_pid_gone_or_unmanaged", lambda pid: True)
    untracked: list[dict] = []
    monkeypatch.setattr(rt, "_untrack_child_pids", lambda d, **k: untracked.append(d))

    await r.kill()

    assert [sorted(d) for d in untracked] == [[900]]


@pytest.mark.asyncio
async def test_kill_signals_the_group_when_the_root_is_already_gone(monkeypatch):
    """The leak that survives descendant tracking: a root that died before any
    descendant was recorded.

    getpgid raises once the root exits, but the root was a session leader, so the group
    id is known and must still be signalled once a live member vouches for it.
    """
    r = _bare_runtime()

    # The autouse fixture zeroes the grace, and wait_for(..., 0) times out before
    # even a finished wait() is read; a dead root's wait() must be SEEN to return,
    # so give this test the real ordering with a small non-zero grace.
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 1.0)
    # The group fallback is POSIX-shaped (process groups); the group function is
    # stubbed below, so the routing can be exercised on every host.
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)

    async def _already_exited() -> int:
        return -9  # a dead root's wait() returns at once

    r._process.wait = _already_exited
    r._process.returncode = -9  # reaped by asyncio's child watcher already

    def _root_gone(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", _root_gone)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
    signalled: list[tuple[int, int, str, object]] = []
    vouched = {101: "s101", 102: "s102"}

    def _group(pgid, sig, instance, *, expected=None):
        signalled.append((pgid, sig, instance, expected))
        return dict(vouched)

    monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", _group)
    slept: list[float] = []

    async def _sleep(secs):
        slept.append(secs)

    monkeypatch.setattr(rt.asyncio, "sleep", _sleep)

    await r.kill()

    # SIGTERM to the group, the same grace a live tree gets, then SIGKILL aimed
    # by the members the SIGTERM vouched -- never by the root's number alone.
    # Both passes carry the incarnation this process was spawned as -- read
    # before the kill cleared it -- so a fresh runtime on the recycled root pid
    # cannot vouch for this group.
    assert signalled == [
        (54321, rt.platform_compat.SIGTERM, "inst-abc", None),
        (54321, rt.platform_compat.SIGKILL, "inst-abc", vouched),
    ]
    assert slept == [rt.AcpRuntime._KILL_TERM_TIMEOUT]


@pytest.mark.asyncio
async def test_kill_never_resolves_the_group_from_a_reaped_root(monkeypatch):
    """asyncio reaps a dead root in the background, freeing its number.

    A fresh session leader on that number makes getpgid SUCCEED, so the tree
    kill would land on it. Once the root is reaped and its start id does not
    match, the tree kill is skipped and only the vouched path runs.
    """
    r = _bare_runtime()
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 1.0)
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)

    async def _already_exited() -> int:
        return -9

    r._process.wait = _already_exited
    r._process.returncode = -9
    # The number now reads as a different process.
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "someone-else")
    # The pinned call is the only tree kill this teardown makes.
    tree_kill = MagicMock()
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree_pinned", tree_kill)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: True)
    group: list = []
    monkeypatch.setattr(
        rt,
        "_signal_orphaned_runtime_group",
        lambda pgid, sig, inst, **k: group.append((pgid, sig, inst)) or {},
    )

    await r.kill()

    tree_kill.assert_not_called()
    assert group[0] == (54321, rt.platform_compat.SIGTERM, "inst-abc")


@pytest.mark.asyncio
async def test_kill_uses_the_tree_kill_while_the_root_identity_holds(monkeypatch):
    """The live start id matching the recorded one is the proof the number is
    still ours; with it the tree is signalled from that number.

    Through the PINNED call, which is the only form this teardown uses: the
    unpinned one delegates through on POSIX but takes its own branch on Windows,
    so asserting on it would pass on one host and describe nothing on the other.
    """
    r = _bare_runtime()
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "root-start")
    tree_kill = MagicMock()
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree_pinned", tree_kill)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)

    await r.kill()

    assert tree_kill.call_count >= 1
    assert tree_kill.call_args[0][1] == "root-start"  # the identity recorded at spawn


@pytest.mark.asyncio
async def test_kill_ends_a_member_that_joins_the_group_after_the_sigterm(monkeypatch):
    """A member that appears in the group after the SIGTERM is still ended.

    The root's identity holds, the SIGTERM goes to its group and the root exits
    inside the grace. As the first copy of an MCP server ends, the agent starts a
    second copy in the same group, which no signal has reached. When the grace
    ends with the group not empty, the kill sends SIGKILL to the members that
    carry this spawn's instance token, without the runtime argv gate.
    """
    r = _bare_runtime()
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 0.2)
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)
    exited: list[bool] = []

    async def _exits_on_the_sigterm() -> int:
        exited.append(True)
        r._process.returncode = -15
        return -15

    r._process.wait = _exits_on_the_sigterm
    # The root's start id reads as recorded until it is reaped, then not at all.
    monkeypatch.setattr(
        rt.platform_compat, "get_process_start_id", lambda pid: None if exited else "root-start"
    )
    tree: list[int] = []
    monkeypatch.setattr(
        rt.platform_compat,
        "kill_process_tree_pinned",
        lambda pid, start, sig: tree.append(sig) or True,
    )
    # The second copy keeps the group alive through the whole grace.
    monkeypatch.setattr(rt.platform_compat, "pgroup_exists", lambda pgid: True, raising=False)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
    # No argv gate: the second copy is the user's MCP server, not a runtime shape.
    runtime_group = MagicMock(return_value={})
    monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", runtime_group)
    spawn_group: list[tuple[int, int, str]] = []

    def _spawn_group(pgid, sig, instance, **kwargs):
        spawn_group.append((pgid, sig, instance))
        return {777: "s777"}, {777: "s777"}

    monkeypatch.setattr(rt, "signal_orphaned_spawn_group", _spawn_group, raising=False)

    await r.kill()

    assert tree == [rt.platform_compat.SIGTERM]
    assert spawn_group == [(54321, rt.platform_compat.SIGKILL, "inst-abc")]
    runtime_group.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("root", ["ends", "holds-its-pipes", "was-gone"])
@pytest.mark.parametrize("stays", [False, True], ids=["reaped", "stays"])
async def test_kill_waits_until_a_member_it_ended_is_reaped(monkeypatch, root: str, stays: bool):
    """Until then its number still reads as alive. One that stays is no confirmed end and gets
    a record, also when no scan had listed it. The root ends on the SIGTERM, or it does and the
    member keeps its pipes open until the SIGKILL, or it was gone before the kill."""
    from kiro_crew.acp import runtime_tree_kill

    r = _bare_runtime()
    held, sigkill = root == "holds-its-pipes", rt.platform_compat.SIGKILL
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 0.0 if held else 0.01)
    monkeypatch.setattr(
        rt.AcpRuntime, "_KILL_REAP_TIMEOUT", 0.01 if stays else FALLBACK_TIMEOUT_SECS
    )
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)
    identity = "someone-else" if root == "was-gone" else "root-start"
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda _pid: identity)
    reads_to_go: list[int] = []  # filled by the SIGKILL: how long the group still reads as there
    member = {777: "s777"}

    async def _exits_on_the_sigterm() -> int:
        r._process.returncode = -15
        return -15

    def _group_there(_pgid: int) -> bool:
        return stays or not reads_to_go or bool(reads_to_go.pop())

    def _signalled(sig: int) -> dict[int, str]:
        if sig == sigkill and not reads_to_go:
            reads_to_go.extend([0, 1, 1])
        return dict(member)

    def _spawn_group(_pgid: int, sig: int, _instance: str, **_kw: object):
        # One that the first SIGKILL ended is no live member any more, unless it stays.
        gone = held and not stays
        return ({}, {}) if gone else (_signalled(sig), dict(member))

    r._process.wait = _exits_on_the_sigterm
    r._child_pids = {} if stays else {777: MagicMock()}
    recorded: list[object] = []
    monkeypatch.setattr(
        runtime_tree_kill, "_track_child_pids", lambda *a: recorded.append(a), raising=False
    )
    monkeypatch.setattr(
        rt.platform_compat, "kill_process_tree_pinned", lambda _p, _s, sig: bool(_signalled(sig))
    )
    monkeypatch.setattr(
        rt, "_signal_orphaned_runtime_group", lambda _p, sig, _i, **_kw: _signalled(sig)
    )
    monkeypatch.setattr(rt.platform_compat, "pgroup_exists", _group_there)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda _pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda _pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda _pid: None)
    monkeypatch.setattr(rt, "signal_orphaned_spawn_group", _spawn_group, raising=False)
    left: list[int] = []

    def _prune(saved: dict[int, object]) -> list[int]:
        left.append(len(reads_to_go))
        return [777] if stays else []

    monkeypatch.setattr(rt, "_prune_dead_descendants", _prune)

    await r.kill()

    assert stays or left == [0]
    assert r._process_tree_confirmed_dead is not stays
    assert r._unreaped_pids == ((777,) if stays else ())
    assert recorded == ([(member, 54321)] if stays else [])


@pytest.mark.asyncio
async def test_kill_ends_a_late_member_when_the_root_wait_times_out(monkeypatch):
    """A reaped root's open pipes do not route a user's server through the argv gate."""
    r = _bare_runtime()
    proc = r._process
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(
        rt.platform_compat,
        "get_process_start_id",
        lambda pid: "root-start" if proc.returncode is None else None,
    )
    tree: list[int] = []

    def _ends_root(pid, start, sig):
        tree.append(sig)
        proc.returncode = -15
        return True

    monkeypatch.setattr(rt.platform_compat, "kill_process_tree_pinned", _ends_root)
    monkeypatch.setattr(rt.platform_compat, "pgroup_exists", lambda pgid: True, raising=False)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
    runtime_group = MagicMock(return_value={})
    monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", runtime_group)
    spawn_group = MagicMock(return_value=({}, {}))
    monkeypatch.setattr(rt, "signal_orphaned_spawn_group", spawn_group, raising=False)

    # The fixture's zero wait bounds force escalation even though the root is reaped.
    await asyncio.wait_for(r.kill(), timeout=60)

    assert tree == [rt.platform_compat.SIGTERM]
    runtime_group.assert_called_once_with(
        54321, rt.platform_compat.SIGKILL, "inst-abc", expected=None
    )
    spawn_group.assert_called_once_with(54321, rt.platform_compat.SIGKILL, "inst-abc")


@pytest.mark.asyncio
async def test_kill_ends_late_members_before_group_wait_cancellation_propagates(monkeypatch):
    """Cancellation inside the group grace still awaits the instance-verified signal."""
    from kiro_crew.acp import runtime_tree_kill

    r = _bare_runtime()
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(r, "_root_identity", lambda: "holds")

    async def _exits():
        r._process.returncode = -15
        return -15

    async def _signal_tree(*args, **kwargs):
        return {}

    async def _cancel_group_wait(pgid, deadline):
        assert pgid == 54321
        raise asyncio.CancelledError

    r._process.wait = _exits
    monkeypatch.setattr(r, "_signal_tree", _signal_tree)
    monkeypatch.setattr(runtime_tree_kill, "_wait_for_group_exit", _cancel_group_wait)
    spawn_group = MagicMock(return_value=({}, {}))
    monkeypatch.setattr(rt, "signal_orphaned_spawn_group", spawn_group, raising=False)

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(r.kill(), timeout=60)

    spawn_group.assert_called_once_with(54321, rt.platform_compat.SIGKILL, "inst-abc")


@pytest.mark.parametrize("during_reap", [False, True])
@pytest.mark.asyncio
async def test_root_wait_cancellation_ends_late_members(monkeypatch, during_reap):
    """An outer cancellation during either root wait still ends the spawn's members."""
    r = _bare_runtime()
    monkeypatch.setattr(
        rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 0 if during_reap else FALLBACK_TIMEOUT_SECS
    )
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_REAP_TIMEOUT", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(r, "_root_identity", lambda: "holds")
    waiting = asyncio.Event()

    async def _wait():
        r._process.returncode = -15
        waiting.set()
        await asyncio.wait_for(asyncio.Event().wait(), timeout=FALLBACK_TIMEOUT_SECS)

    async def _signal_tree(*args, **kwargs):
        return {}

    r._process.wait = _wait
    monkeypatch.setattr(r, "_signal_tree", _signal_tree)
    spawn_group = MagicMock(return_value=({}, {}))
    monkeypatch.setattr(rt, "signal_orphaned_spawn_group", spawn_group, raising=False)
    task = asyncio.create_task(r.kill())
    try:
        await asyncio.wait_for(waiting.wait(), timeout=FALLBACK_TIMEOUT_SECS)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=FALLBACK_TIMEOUT_SECS)
        spawn_group.assert_called_once_with(54321, rt.platform_compat.SIGKILL, "inst-abc")
    finally:
        if not task.done():
            task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=FALLBACK_TIMEOUT_SECS)


@pytest.mark.asyncio
async def test_kill_does_not_trust_an_unset_returncode(monkeypatch):
    """asyncio reaps in the background and propagates returncode a callback
    later, so an unset returncode does not prove the pid is still held."""
    r = _bare_runtime()  # returncode None
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "someone-else")
    tree_kill = MagicMock()
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree_pinned", tree_kill)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: True)
    group: list = []
    monkeypatch.setattr(
        rt,
        "_signal_orphaned_runtime_group",
        lambda pgid, sig, inst, **k: group.append((pgid, sig, inst)) or {},
    )

    await r.kill()

    tree_kill.assert_not_called()
    assert group[0] == (54321, rt.platform_compat.SIGTERM, "inst-abc")


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_root_identity_separates_a_failed_read_from_a_mismatch(monkeypatch, platform, caplog):
    """ "could not measure" is not "measured false", on every host.

    Both refuse authorization, and the caller must treat them alike when it
    decides. Only the measured mismatch may DESCRIBE the root, because
    ``get_process_start_id`` also returns None for a pid that is simply gone -
    so the mismatch warning on that branch would name a cause nobody checked.
    """
    monkeypatch.setattr(rt.sys, "platform", platform)
    r = _bare_runtime()  # _start_time == "root-start"

    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "root-start")
    assert r._root_identity() == "holds"

    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "someone-else")
    assert r._root_identity() == "mismatch"

    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: None)
    assert r._root_identity() == "unknown"

    # Nothing was recorded at spawn: also unmeasured, never a mismatch.
    r._start_time = None
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "anything")
    assert r._root_identity() == "unknown"

    # The boolean every caller uses refuses on both, and only the measured
    # branch warns about the root.
    r._start_time = "root-start"
    with caplog.at_level("WARNING", logger=rt.logger.name):
        monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: None)
        assert r._root_identity_holds() is False
    assert "no longer the process spawned" not in caplog.text

    caplog.clear()
    with caplog.at_level("WARNING", logger=rt.logger.name):
        monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "someone-else")
        assert r._root_identity_holds() is False
    assert "no longer the process spawned" in caplog.text


@pytest.mark.parametrize(
    "vouching,is_posix",
    [(False, True), (False, False)],
    ids=["posix-host-without-the-environ-read", "non-posix-host"],
)
@pytest.mark.asyncio
async def test_kill_says_so_when_neither_teardown_path_can_run(
    monkeypatch, caplog, vouching, is_posix
):
    """A teardown that reaches nothing must be audible, not silent.

    The trade is deliberate - a leak over a signal to a stranger - but returning
    an empty dict without a word made it read in the field as a teardown that
    worked. The tree kill needs the root's identity, which is unreadable here,
    and the vouched path needs the Linux-only environ read.
    """
    r = _bare_runtime()
    monkeypatch.setattr(rt, "group_vouching_available", lambda: vouching)
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", is_posix)
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: None)
    # Something is still in the group, so the abandonment is real.
    monkeypatch.setattr(rt, "_pgroup_has_member_besides", lambda pgid, root: True)
    monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", lambda pgid, sig, inst, **k: {})
    tree_kill = MagicMock()
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", tree_kill)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)

    with caplog.at_level("WARNING", logger=rt.logger.name):
        await r.kill()

    # The unreadable identity still bars the tree kill: this is a leak, not a
    # restored unconditional killpg on a number that may be somebody else's.
    tree_kill.assert_not_called()
    assert "could not be reached with signal" in caplog.text
    assert str(r._pid) in caplog.text
    assert "its identity could not be read" in caplog.text
    assert "no longer the process spawned" not in caplog.text


@pytest.mark.parametrize(
    "group_holds_members,expect_line",
    [(True, True), (False, False)],
    ids=["group-still-holds-members", "group-already-empty"],
)
@pytest.mark.asyncio
async def test_kill_reports_an_unreached_tree_on_a_vouching_host_too(
    monkeypatch, caplog, group_holds_members, expect_line
):
    """On Linux, reaching no member is not proof the tree is gone.

    Members may not vouch (scrubbed token, unreadable `/proc/<pid>/environ`). A
    non-empty group must be reported; an empty group stays quiet.
    """
    r = _bare_runtime()
    monkeypatch.setattr(rt, "group_vouching_available", lambda: True)
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: None)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_pgroup_has_member_besides", lambda pgid, root: group_holds_members)
    monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", lambda pgid, sig, inst, **k: {})
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)

    with caplog.at_level("WARNING", logger=rt.logger.name):
        await r.kill()

    if expect_line:
        assert "could not be reached with signal" in caplog.text
        # The reason must name the vouch, not the platform: this host CAN read the
        # token, so "cannot vouch on this host" would be the wrong cause.
        assert "no member of its group vouched" in caplog.text
    else:
        assert "could not be reached with signal" not in caplog.text


@pytest.mark.asyncio
async def test_kill_pins_the_root_identity_across_the_tree_kill(monkeypatch):
    """The tree kill goes through the pinned variant, with the recorded identity.

    Checking the identity in-process and then letting a deferred `taskkill`
    resolve the pid leaves the window a bare number always leaves. The pinned
    call holds the handle that verified it across the terminate.
    """
    r = _bare_runtime()
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "root-start")
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
    monkeypatch.setattr(
        rt.platform_compat,
        "kill_process_tree",
        lambda pid, sig: pytest.fail("unpinned tree kill used"),
    )
    calls: list[tuple[int, str, int]] = []

    def _pinned(pid, start, sig):
        calls.append((pid, start, sig))
        return True

    monkeypatch.setattr(rt.platform_compat, "kill_process_tree_pinned", _pinned)

    await r.kill()

    assert calls and calls[0][0] == r._pid
    assert calls[0][1] == "root-start"  # the identity recorded at spawn


@pytest.mark.asyncio
async def test_kill_falls_back_to_the_vouched_path_when_the_root_cannot_be_pinned(monkeypatch):
    """An unpinnable identity is "do not reap", not "reap by number".

    `kill_process_tree_pinned` returns False WITHOUT signalling, so the teardown
    treats it exactly as an identity that does not hold and goes through the
    token-vouched path instead of the root's number.
    """
    r = _bare_runtime()
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "root-start")
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
    monkeypatch.setattr(
        rt.platform_compat,
        "kill_process_tree",
        lambda pid, sig: pytest.fail("unpinned tree kill used"),
    )
    monkeypatch.setattr(
        rt.platform_compat, "kill_process_tree_pinned", lambda pid, start, sig: False
    )
    vouched: list[int] = []

    def _group(pgid, sig, inst, **kw):
        vouched.append(sig)
        return {}

    monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", _group)

    await r.kill()

    assert vouched, "an unpinnable root never reached the vouched path"


@pytest.mark.asyncio
async def test_kill_cancelled_inside_the_grace_still_escalates(monkeypatch):
    """A shutdown that cancels the teardown mid-grace still owes the SIGKILL.

    The members were vouched and SIGTERMed; ones that ignore SIGTERM would
    otherwise outlive the gateway. The escalation runs on the way out.
    """
    r = _bare_runtime()
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 1.0)
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)

    async def _already_exited() -> int:
        return -9

    r._process.wait = _already_exited
    r._process.returncode = -9

    def _root_gone(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", _root_gone)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    signalled: list[int] = []
    vouched = {101: "s101"}

    def _group(pgid, sig, instance, *, expected=None):
        signalled.append(sig)
        return dict(vouched)

    monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", _group)

    async def _cancelled_sleep(secs):
        raise asyncio.CancelledError

    monkeypatch.setattr(rt.asyncio, "sleep", _cancelled_sleep)

    with pytest.raises(asyncio.CancelledError):
        await r.kill()

    assert signalled == [rt.platform_compat.SIGTERM, rt.platform_compat.SIGKILL]


@pytest.mark.asyncio
async def test_a_member_whose_signal_was_refused_is_no_confirmed_end(monkeypatch):
    """The signal reached nobody, so only a second read of the group names the member."""
    from kiro_crew.acp import runtime_tree_kill

    r = _bare_runtime()
    r._child_pids = {}
    r._process.wait = AsyncMock(return_value=-9)
    r._process.returncode = -9
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 0.01)
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda _pid: "someone-else")
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda _pid: False)
    monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", lambda *_a, **_kw: {})
    monkeypatch.setattr(
        runtime_tree_kill,
        "_marked_group_members",
        lambda pgid, instance: {777: "s777"} if (pgid, instance) == (54321, "inst-abc") else {},
        raising=False,
    )
    monkeypatch.setattr(rt, "_untrack_pid", lambda _pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda _pid: None)
    monkeypatch.setattr(rt, "_prune_dead_descendants", list)
    recorded: list[object] = []
    monkeypatch.setattr(runtime_tree_kill, "_track_child_pids", lambda *a: recorded.append(a))

    await r.kill()

    assert recorded == [({777: "s777"}, 54321)]
    assert not r._process_tree_confirmed_dead and r._unreaped_pids == (777,)


@pytest.mark.asyncio
async def test_kill_does_not_escalate_when_no_member_vouches(monkeypatch):
    """A reaped root whose group has nothing of ours left is simply gone.

    No vouching member means no signal was sent, so no grace is owed and the
    SIGKILL escalation must not run against a number that may now be a
    stranger's.
    """
    r = _bare_runtime()

    # The autouse fixture zeroes the grace, and wait_for(..., 0) times out before
    # even a finished wait() is read; a dead root's wait() must be SEEN to return,
    # so give this test the real ordering with a small non-zero grace.
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 1.0)
    # The group fallback is POSIX-shaped (process groups); the group function is
    # stubbed below, so the routing can be exercised on every host.
    monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)

    async def _already_exited() -> int:
        return -9

    r._process.wait = _already_exited
    r._process.returncode = -9

    def _root_gone(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", _root_gone)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
    calls: list[int] = []
    monkeypatch.setattr(
        rt, "_signal_orphaned_runtime_group", lambda pgid, sig, inst, **k: calls.append(sig) or {}
    )
    slept: list[float] = []

    async def _sleep(secs):
        slept.append(secs)

    monkeypatch.setattr(rt.asyncio, "sleep", _sleep)

    await r.kill()

    assert calls == [rt.platform_compat.SIGTERM]
    assert slept == []


@pytest.mark.asyncio
async def test_kill_treats_a_denied_signal_as_final(monkeypatch):
    """Only a reaped root reaches the group fallback.

    An OSError that is not ProcessLookupError -- EPERM through a launcher
    wrapper -- says the root is THERE and we may not signal it; guessing at its
    group from the pid would be signalling something we were just refused.
    """
    r = _bare_runtime()
    denied: list = []

    def _denied(pid, recorded, sig):
        denied.append((pid, recorded))
        raise PermissionError

    # The root is still ours -- the tree kill is what gets refused.
    monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: "root-start")
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree_pinned", _denied)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: True)
    group = MagicMock(return_value={101: "s101"})
    monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", group)

    await r.kill()

    assert denied and denied[0] == (54321, "root-start")
    group.assert_not_called()


@pytest.mark.asyncio
async def test_kill_untracks_pid_when_process_died(monkeypatch):
    """The normal path: process is gone after escalation, PID is untracked."""
    r = _bare_runtime()
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
    untracked_pids: list[int] = []
    monkeypatch.setattr(rt, "_untrack_pid", untracked_pids.append)
    monkeypatch.setattr(rt, "_untrack_session_pid", untracked_pids.append)

    await r.kill()

    assert untracked_pids == [54321, 54321]
    assert r._process is None


@pytest.mark.asyncio
async def test_kill_untracks_root_off_the_event_loop(monkeypatch):
    """The root's PID-registry untrack runs off the event loop.

    It locks and fsyncs the PID file; on the loop a slow disk would stall the gateway
    and block the warm-pool discard's ``wait_for``. Asserted on the recorded thread.
    """
    r = _bare_runtime()
    # A recorded identity so the retire goes through _untrack_root_by_identity,
    # the call that holds the pid-file lock.
    r._spawn_start_token = "root-start"
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)

    loop_thread_id = threading.get_ident()
    ran_on: list[int] = []

    def _record_thread(pid, token):
        ran_on.append(threading.get_ident())
        return True  # a line of ours was retired; no bare fallback needed

    monkeypatch.setattr(rt, "_untrack_root_by_identity", _record_thread)

    await r.kill()

    assert ran_on, "the root untrack never ran"
    assert (
        ran_on[0] != loop_thread_id
    ), "the root PID untrack ran on the event-loop thread; it must be offloaded"


#: Prints its pid, then blocks on stdin until EOF: the agent below a launcher, which
#: exits only when the gateway's end of its stdin closes.
_EOF_BOUND_CHILD = (
    "import os, sys\n"
    "sys.stdout.write(str(os.getpid()) + chr(10))\n"
    "sys.stdout.flush()\n"
    "sys.stdin.read()\n"
)
#: Starts that child on the inherited stdio and exits at once: a root that dies first.
_ROOT_THAT_DIES_FIRST = (
    "import subprocess, sys\n" f"subprocess.Popen([sys.executable, '-c', {_EOF_BOUND_CHILD!r}])\n"
)


#: One worker runs the tests that start a real interpreter tree: each kill ends its
#: own tree, so the trees cannot be one module-scoped child, and cold-starting them on
#: several workers at once stalls a shard.
_REAL_TREE_GROUP = "acp_runtime_kill_real_tree"

#: The liveness oracle's own reads, bound at import, before any fixture or test patch
#: runs: whatever a test stubs on the kill path, the oracle still asks the kernel.
_kernel_start_id = platform_compat.get_process_start_id
_kernel_pid_is_zombie = platform_compat.pid_is_zombie


def _still_running(pid: int, start: str | None) -> bool:
    """Whether *pid* is still the process recorded as *start*, and not a zombie."""
    if start is None or _kernel_start_id(pid) != start:
        return False
    return _kernel_pid_is_zombie(pid) is not True


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX teardown; Windows drains by handle")
@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
async def test_kill_releases_stdin_so_the_tree_a_dead_root_left_reads_eof(monkeypatch):
    """A tree no signal reaches still ends when the kill releases the root's stdin.

    The macOS shape of a leader killed first: the root has exited, its child holds
    stdout and stderr open and blocks on stdin, and neither teardown path can reach
    the leaderless group (the root identity is unreadable and no member vouches).
    asyncio's transport then never finishes on its own, so only the kill closing
    the gateway's end of stdin lets that child read EOF and exit.
    """
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _ROOT_THAT_DIES_FIRST,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdout is not None
    child = int(await asyncio.wait_for(proc.stdout.readline(), timeout=60))
    child_start = _kernel_start_id(child)
    try:
        await async_wait_until(
            lambda: proc.returncode is not None, describe=lambda: f"root rc={proc.returncode}"
        )
        assert _still_running(child, child_start), "the child must outlive its root"
        r = _bare_runtime(pid=proc.pid)
        r._process = proc
        monkeypatch.setattr(rt, "group_vouching_available", lambda: False)
        monkeypatch.setattr(rt.platform_compat, "IS_POSIX", True)
        monkeypatch.setattr(rt.platform_compat, "get_process_start_id", lambda pid: None)
        monkeypatch.setattr(rt, "_signal_orphaned_runtime_group", lambda pgid, sig, inst, **k: {})
        monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: False)
        monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
        monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)

        await r.kill()

        await async_wait_until(
            lambda: not _still_running(child, child_start),
            describe=lambda: f"child {child} still running after kill()",
        )
    finally:
        if _still_running(child, child_start):
            # The child holds the group the root led, unless init reaped it after that read.
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)


#: On SIGTERM, closes its stdio -- the pipes the root's transport waits on -- and
#: holds its exit until a byte (or EOF) arrives on the gate fd in argv[1]: the agent
#: below the sandbox launcher, whose exit closes those pipes before the init it was
#: reparented to has reaped it.
_AGENT_SLOW_TO_STOP = (
    "import os, signal, sys\n"
    "gate = int(sys.argv[1])\n"
    "def _stop(*_):\n"
    "    for fd in (0, 1, 2):\n"
    "        os.close(fd)\n"
    "    os.read(gate, 1)\n"
    "    os._exit(0)\n"
    "signal.signal(signal.SIGTERM, _stop)\n"
    "print('ready', flush=True)\n"
    "while True:\n"
    "    signal.pause()\n"
)
#: The sandbox launcher's shape: forks that agent into its own process group and
#: waits for it under the default SIGTERM disposition, so a group SIGTERM ends the
#: launcher at once while the agent is still stopping.
_LAUNCHER_ROOT = (
    "import os, sys\n"
    "pid = os.fork()\n"
    "if pid == 0:\n"
    f"    os.execv(sys.executable, [sys.executable, '-c', {_AGENT_SLOW_TO_STOP!r}, sys.argv[1]])\n"
    "print(pid, flush=True)\n"
    "os.waitpid(pid, 0)\n"
)

#: ``prctl`` option that makes a process the reaper of the orphans in its subtree.
_PR_SET_CHILD_SUBREAPER = 36


def _set_child_subreaper(on: bool) -> None:
    """Make this process the reaper of its subtree's orphans (Linux), or stop being it.

    The test that sets it reaps the one orphan its own tree leaves, so the group it
    waits on empties without help from whatever init the host runs.
    """
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_CHILD_SUBREAPER, int(on), 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_CHILD_SUBREAPER)")


def _reap_group(pgid: int) -> None:
    """Reap each child of this process left in process group *pgid*, until none is left."""
    with contextlib.suppress(ChildProcessError):
        while True:
            os.waitpid(-pgid, 0)


@pytest.mark.skipif(
    sys.platform != "linux", reason="the sandbox launcher that forks the agent is Linux's"
)
@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
async def test_kill_waits_for_the_group_a_root_that_dies_at_once_leaves(monkeypatch):
    """A root that dies on the SIGTERM at once does not end the kill for its group.

    The sandbox launcher is that root: the group's SIGTERM ends it immediately, and
    the agent it forked into the same group closes the root's pipes as it exits, so
    the root's ``wait()`` returns while that agent is still in the group -- exiting,
    or a zombie the init it was reparented to has not reaped yet. A kill that returns
    there hands every check after it -- the descendant prune, a sub-agent's survivor
    check -- a process the SIGTERM already ended, which they read as one that
    survived the teardown and force-kill. The kill waits the group out for the rest
    of the grace instead. The agent's exit is held on a gate the group probe opens,
    so the wait is observed, not timed, and this test is the subreaper that reaps
    the orphaned agent, so the group empties whatever init the host runs.
    """
    proc: asyncio.subprocess.Process | None = None
    agent: int | None = None
    agent_start: str | None = None
    reaped: list[int] = []
    subreaper = False
    gate_w = -1
    try:
        _set_child_subreaper(True)
        subreaper = True
        gate_r, gate_w = os.pipe()
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                _LAUNCHER_ROOT,
                str(gate_r),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                start_new_session=True,
                pass_fds=(gate_r,),
            )
        finally:
            os.close(gate_r)
        assert proc.stdout is not None
        lines = [await asyncio.wait_for(proc.stdout.readline(), timeout=60) for _ in range(2)]
        agent = int(next(line for line in lines if line.strip().isdigit()))
        agent_start = _kernel_start_id(agent)
        asked: list[bool] = []

        def _pgroup_exists(pgid: int) -> bool:
            if asked:
                # The root is gone, so the agent is this subreaper's: reap it once it exits.
                with contextlib.suppress(ChildProcessError):
                    if os.waitpid(agent, os.WNOHANG)[0] == agent:
                        reaped.append(agent)
            alive = platform_compat.pgroup_exists(pgid)
            if alive and not asked:
                os.write(gate_w, b"x")  # the kill is waiting on the group: let the agent stop
            asked.append(alive)
            return alive

        stub = rt.platform_compat
        monkeypatch.setattr(stub, "kill_process_tree", platform_compat.kill_process_tree)
        monkeypatch.setattr(stub, "pid_exists", platform_compat.pid_exists)
        monkeypatch.setattr(stub, "pgroup_exists", _pgroup_exists, raising=False)
        monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 60.0)
        monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
        monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
        r = _bare_runtime(pid=proc.pid)
        r._process = proc
        r._start_time = _kernel_start_id(proc.pid)
        r._child_pids = {agent: (agent_start, b"python")}
        # The handle a sub-agent reset takes of this runtime before it resets.
        handle = ProcessHandle(
            pid=proc.pid, start_id=r._start_time, pgid=proc.pid, child_pids=dict(r._child_pids)
        )

        await r.kill()

        assert proc.returncode == -signal.SIGTERM
        assert not process_survived(handle), "a reset's survivor check would force-kill it"
        assert not _still_running(agent, agent_start), "kill() returned with the agent stopping"
        assert asked and asked[-1] is False, asked
        assert reaped == [agent], "the group emptied without this subreaper reaping the agent"
        assert r._process_tree_confirmed_dead is True
    finally:
        try:
            if gate_w >= 0:
                os.close(gate_w)  # EOF releases an agent the kill never waited for
            if proc is not None:
                if proc.returncode is None or (
                    agent is not None and _still_running(agent, agent_start)
                ):
                    # A member is still in the group, so its number is still the root's.
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                await asyncio.wait_for(proc.wait(), timeout=60)
                # The root is reaped, so what is left of its group is this subreaper's.
                await asyncio.wait_for(asyncio.to_thread(_reap_group, proc.pid), timeout=60)
        finally:
            if subreaper:
                _set_child_subreaper(False)


#: An MCP server that is started again as it exits: on SIGTERM it starts its second
#: copy in the same process group, writes that copy's pid to the file in argv[1] and
#: exits. The second copy ignores SIGTERM, so only a SIGKILL ends it.
_SERVER_STARTED_AGAIN = (
    "import os, signal, subprocess, sys\n"
    "def _again(*_):\n"
    "    late = subprocess.Popen([sys.executable, '-c', 'import signal, time; "
    "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(600)'],\n"
    "                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
    "                            stderr=subprocess.DEVNULL)\n"
    "    with open(sys.argv[1] + '.tmp', 'w') as f:\n"
    "        f.write(str(late.pid))\n"
    "    os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
    "    os._exit(0)\n"
    "signal.signal(signal.SIGTERM, _again)\n"
    "print(os.getpid(), flush=True)\n"
    "while True:\n"
    "    signal.pause()\n"
)
#: The runtime root: starts that server in the root's group and waits for it under the
#: default SIGTERM disposition, so the group SIGTERM ends the root at once.
_ROOT_WITH_A_SERVER = (
    "import subprocess, sys\n"
    f"server = subprocess.Popen([sys.executable, '-c', {_SERVER_STARTED_AGAIN!r}, sys.argv[1]],\n"
    "                          stdin=subprocess.DEVNULL)\n"
    "server.wait()\n"
)


@pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="a group member is vouched by /proc environ"
)
@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
async def test_kill_ends_a_server_started_again_after_the_sigterm(monkeypatch, tmp_path):
    """On a real tree: a server's second copy, started after the SIGTERM, is ended.

    No signal reached the second copy, and it has a user server's argv, not a
    runtime's. It carries the spawn's instance token, so the kill ends it once the
    grace runs out with the group not empty.
    """
    from kiro_crew.constants import (
        KIROCREW_SPAWN_INSTANCE_ENV,
        KIROCREW_SPAWNED_ENV,
        KIROCREW_SPAWNED_VALUE,
    )

    late_file = tmp_path / "late.pid"
    env = dict(os.environ)
    env[KIROCREW_SPAWNED_ENV] = KIROCREW_SPAWNED_VALUE
    env[KIROCREW_SPAWN_INSTANCE_ENV] = "inst-abc"
    proc: asyncio.subprocess.Process | None = None
    root_start: str | None = None
    server: int | None = None
    server_start: str | None = None
    late: int | None = None
    late_start: str | None = None
    subreaper = False
    try:
        _set_child_subreaper(True)
        subreaper = True
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _ROOT_WITH_A_SERVER,
            str(late_file),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            start_new_session=True,
            env=env,
            cwd=tmp_path,
        )
        root_start = _kernel_start_id(proc.pid)
        assert proc.stdout is not None
        server = int(await asyncio.wait_for(proc.stdout.readline(), timeout=60))
        server_start = _kernel_start_id(server)
        stub = rt.platform_compat
        monkeypatch.setattr(stub, "kill_process_tree", platform_compat.kill_process_tree)
        monkeypatch.setattr(stub, "pid_exists", platform_compat.pid_exists)
        monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", 5.0)
        monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
        monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
        r = _bare_runtime(pid=proc.pid)
        r._process = proc
        r._start_time = _kernel_start_id(proc.pid)

        await asyncio.wait_for(r.kill(), timeout=60)

        # This subreaper holds even an exited copy's pid until the group is reaped.
        late = int(late_file.read_text())
        late_start = _kernel_start_id(late)
        assert late_start is not None, "the late copy must remain identifiable until reaped"
        await async_wait_until(
            lambda: not _still_running(late, late_start),
            describe=lambda: f"the second copy {late} still runs after kill()",
        )
    finally:
        try:
            if proc is not None:
                if _still_running(proc.pid, root_start) or (
                    server is not None and _still_running(server, server_start)
                ):
                    # An owned member still holds this group's number.
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                if late is None and late_file.exists():
                    late = int(late_file.read_text())
                    late_start = _kernel_start_id(late)
                if late is not None and _still_running(late, late_start):
                    with contextlib.suppress(ProcessLookupError):
                        os.kill(late, signal.SIGKILL)
                await asyncio.wait_for(proc.wait(), timeout=60)
                await asyncio.wait_for(asyncio.to_thread(_reap_group, proc.pid), timeout=60)
        finally:
            if subreaper:
                _set_child_subreaper(False)


#: A runtime root whose shell job outlived its shell: the middle process starts a
#: child in a process group of its own and exits, so init adopts the child, which
#: keeps the root's session id. The root prints the child's pid and waits on stdin.
_ROOT_THAT_LEAVES_A_SESSION_JOB = (
    "import os, subprocess, sys\n"
    "read_end, write_end = os.pipe()\n"
    "if os.fork() == 0:\n"
    "    job = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'],\n"
    "                           preexec_fn=os.setpgrp, stdin=subprocess.DEVNULL,\n"
    "                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
    "    os.write(write_end, str(job.pid).encode())\n"
    "    os._exit(0)\n"
    "os.wait()\n"
    "print(os.read(read_end, 32).decode(), flush=True)\n"
    "sys.stdin.read()\n"
)


async def _start_root_with_session_job() -> tuple[asyncio.subprocess.Process, int, str | None]:
    """A session leader running ``_ROOT_THAT_LEAVES_A_SESSION_JOB``, and its job's identity."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _ROOT_THAT_LEAVES_A_SESSION_JOB,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True,
    )
    assert proc.stdout is not None
    try:
        job = int(await asyncio.wait_for(proc.stdout.readline(), timeout=60))
    except BaseException:
        # Not handed to the caller's cleanup yet: its group is ended here.
        os.killpg(proc.pid, signal.SIGKILL)
        raise
    return proc, job, _kernel_start_id(job)


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or not _process_group_supervisor.can_reap(),
    reason="the pinned terminator needs Linux and a kernel that pins processes with pidfd_open",
)
@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
async def test_kill_ends_a_job_the_root_left_in_its_session_outside_its_group(monkeypatch):
    """The reported leak: a closed chat's shell job outlived its runtime.

    The job is in the root's session, reparented to init and in a process group
    of its own, so neither the walk from the root nor the group signal reaches it.
    The kill reads it while the root lives and ends it once the root is gone. A
    second runtime's job of the same shape is in another session and is untouched.
    """
    started: list[tuple[asyncio.subprocess.Process, int, str | None]] = []
    try:
        started.append(await _start_root_with_session_job())
        started.append(await _start_root_with_session_job())
        (proc, job, job_start), (other, other_job, other_job_start) = started
        other_start = _kernel_start_id(other.pid)
        assert _still_running(job, job_start) and os.getsid(job) == proc.pid
        assert os.getpgid(job) == job, "the job must have left the root's process group"
        r = _bare_runtime(pid=proc.pid)
        r._process = proc
        r._start_time = platform_compat.get_process_start_id(proc.pid)
        # Real processes this test started: the real terminate, pinned to the root.
        for name in ("kill_process_tree", "kill_process_tree_pinned", "pid_exists"):
            monkeypatch.setattr(rt.platform_compat, name, getattr(platform_compat, name))
        # The kill waits for the root's reap, as in production; the zero waits this
        # file's fixture sets could leave it an unreaped zombie, which still reads
        # as the root, so nothing would be ended. Lost-run bounds only: it exits at once.
        monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(rt.AcpRuntime, "_KILL_REAP_TIMEOUT", FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
        monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)

        await r.kill()

        await async_wait_until(
            lambda: not _still_running(job, job_start),
            off_loop=True,
            describe=lambda: f"session job {job} still running after kill()",
        )
        assert r._process_tree_confirmed_dead is True and r._unreaped_pids == ()
        assert _still_running(other.pid, other_start), "another runtime was signalled"
        assert _still_running(other_job, other_job_start), "another session's job was ended"
    finally:
        for root, leftover, leftover_start in started:
            if _still_running(leftover, leftover_start):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(leftover, signal.SIGKILL)
            if root.returncode is None:
                # The root leads its own group, so its number is still ours to signal.
                os.killpg(root.pid, signal.SIGKILL)
            await await_until(asyncio.ensure_future(root.wait()), what=f"root {root.pid}'s exit")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the leftover read is Linux-only")
@pytest.mark.parametrize("attempt", ["signals-nothing", "raises"])
@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
async def test_a_session_job_that_could_not_be_ended_leaves_the_stop_unconfirmed(
    monkeypatch, attempt: str
):
    """The kill of a job it found failed: the stop names the job until the job is gone."""
    from kiro_crew.acp import runtime_tree_kill
    from kiro_crew.acp.runtime_session_registry import _tree_confirmed_dead_now

    asked: list[int] = []

    def _end(pid: int, _leftovers: object, *, only_if_root_gone: bool) -> int:
        asked.append(pid)
        if attempt == "raises":
            raise OSError("no pidfd")
        return 0

    monkeypatch.setattr(runtime_tree_kill, "end_session_leftovers", _end)
    proc, job, job_start = await _start_root_with_session_job()
    try:
        r = _bare_runtime(pid=proc.pid)
        r._process = proc
        r._start_time = platform_compat.get_process_start_id(proc.pid)
        for name in ("kill_process_tree", "kill_process_tree_pinned", "pid_exists"):
            monkeypatch.setattr(rt.platform_compat, name, getattr(platform_compat, name))
        monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(rt.AcpRuntime, "_KILL_REAP_TIMEOUT", FALLBACK_TIMEOUT_SECS)
        monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
        monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)

        await r.kill()

        assert asked == [proc.pid] and _still_running(job, job_start)
        assert r._process_tree_confirmed_dead is False, "a known process of it still runs"
        assert r._unreaped_pids == (job,)
        assert await _tree_confirmed_dead_now(r) is False

        os.kill(job, signal.SIGKILL)
        await async_wait_until(
            lambda: not _still_running(job, job_start),
            off_loop=True,
            describe=lambda: f"session job {job} still runs",
        )
        # A job reaped between the two questions of one check reads as not gone yet.
        await async_wait_until(
            lambda: _tree_confirmed_dead_now(r),
            describe=lambda: "the job is gone, so the tree is",
        )
    finally:
        if _still_running(job, job_start):
            with contextlib.suppress(ProcessLookupError):
                os.kill(job, signal.SIGKILL)
        if proc.returncode is None:
            os.killpg(proc.pid, signal.SIGKILL)
        await await_until(asyncio.ensure_future(proc.wait()), what=f"root {proc.pid}'s exit")


@pytest.mark.asyncio
async def test_a_cancel_during_the_leftover_read_still_runs_the_kill(monkeypatch):
    """A cancel that lands while the session is being read cannot skip the kill.

    The read is the teardown's first await, before anything is signalled: a cancel
    that ended the teardown there would leave the runtime alive and unmarked. The
    kill runs, the cancel then propagates, and nothing read is ended.
    """
    from kiro_crew.acp import runtime_tree_kill

    killed: list[bool] = []

    async def _cancelled_read(pid: int, start_id: str) -> None:
        raise asyncio.CancelledError

    async def _kill() -> None:
        killed.append(True)

    async def _end(pid: int, leftovers: object) -> None:
        raise AssertionError("nothing read may be ended after a cancel")

    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _cancelled_read)
    monkeypatch.setattr(runtime_tree_kill, "_end_root_leftovers", _end)

    with pytest.raises(asyncio.CancelledError):
        await runtime_tree_kill.kill_ending_session_leftovers(
            4242, "root-start", _kill, lambda pids: None
        )
    assert killed == [True]


@pytest.mark.asyncio
async def test_a_cancel_during_the_leftover_read_still_names_the_job_it_finds(monkeypatch):
    """The read is finished while the root lives, so no confirmed stop hides a running job."""
    from kiro_crew.acp import runtime_tree_kill
    from kiro_crew.session_pid_rss import Leftover, SessionLeftovers

    steps: list[object] = []
    reading, release = asyncio.Event(), asyncio.Event()

    async def _read(pid: int, start_id: str) -> SessionLeftovers:
        reading.set()
        await release.wait()
        steps.append("read")
        return SessionLeftovers(start_id, [Leftover(777, "s777", 1, "job")])

    async def _kill() -> None:
        steps.append("kill")

    async def _end(pid: int, leftovers: object) -> tuple[int, ...]:
        raise AssertionError("nothing read may be ended after a cancel")

    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _read)
    monkeypatch.setattr(runtime_tree_kill, "_end_root_leftovers", _end)

    stop = asyncio.ensure_future(
        runtime_tree_kill.kill_ending_session_leftovers(4242, "root-start", _kill, steps.append)
    )
    await await_until(reading, what="the leftover read")
    stop.cancel()
    asyncio.get_running_loop().call_soon(release.set)
    with pytest.raises(asyncio.CancelledError):
        await stop
    assert steps == ["read", "kill", (777,)]


@pytest.mark.asyncio
async def test_a_cancelled_read_that_never_ends_does_not_hold_up_the_kill(monkeypatch):
    from kiro_crew.acp import runtime_tree_kill

    reading = asyncio.Event()
    killed: list[bool] = []

    async def _read(pid: int, start_id: str) -> None:
        reading.set()
        await asyncio.Event().wait()

    async def _kill() -> None:
        killed.append(True)

    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _read)
    monkeypatch.setattr(runtime_tree_kill, "_CANCELLED_READ_WAIT_SECS", 0)

    stop = asyncio.ensure_future(
        runtime_tree_kill.kill_ending_session_leftovers(4242, "root-start", _kill, print)
    )
    await await_until(reading, what="the leftover read")
    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(stop, what="the stop")
    assert killed == [True]


@pytest.mark.asyncio
async def test_a_cancel_during_the_kill_still_ends_what_was_read(monkeypatch):
    """A cancel that lands in the kill does not leave the leftovers it read running.

    The kill finishes its signals on a cancel and then re-raises, so the root is gone
    by then; what was read is still ended, and the cancel then propagates. What was
    read is named before the attempt, in case a second cancel lands in that.
    """
    from kiro_crew.acp import runtime_tree_kill
    from kiro_crew.session_pid_rss import Leftover, SessionLeftovers

    read = SessionLeftovers("root-start", [Leftover(777, "s777", 1, "job")])
    noted: list[tuple[int, ...]] = []
    ended: list[tuple[int, object]] = []

    async def _read(pid: int, start_id: str) -> object:
        return read

    async def _cancelled_kill() -> None:
        raise asyncio.CancelledError

    async def _end(pid: int, leftovers: object) -> tuple[int, ...]:
        assert noted == [(777,)]
        ended.append((pid, leftovers))
        return ()

    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _read)
    monkeypatch.setattr(runtime_tree_kill, "_end_root_leftovers", _end)

    with pytest.raises(asyncio.CancelledError):
        await runtime_tree_kill.kill_ending_session_leftovers(
            4242, "root-start", _cancelled_kill, noted.append
        )
    assert ended == [(4242, read)]
    assert noted == [(777,), ()]


@pytest.mark.parametrize("judged", [True, False])
@pytest.mark.asyncio
async def test_only_a_judged_tree_is_confirmed_by_its_leftovers_ending(monkeypatch, judged: bool):
    """A kill cut short before it checked the descendants leaves nothing a retry can confirm."""
    from kiro_crew.acp import runtime_tree_kill
    from kiro_crew.acp.runtime_session_registry import _tree_confirmed_dead_now
    from kiro_crew.session_pid_rss import Leftover, SessionLeftovers

    async def _read(pid: int, start_id: str) -> SessionLeftovers:
        return SessionLeftovers(start_id, [Leftover(777, "s777", 1, "job")])

    async def _end(pid: int, leftovers: object) -> tuple[int, ...]:
        return (777,)

    r = _bare_runtime()

    async def _kill_inner(**_kw: object) -> None:
        if not judged:
            raise asyncio.CancelledError
        r._process_tree_confirmed_dead = True

    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _read)
    monkeypatch.setattr(runtime_tree_kill, "_end_root_leftovers", _end)
    monkeypatch.setattr("kiro_crew.session_pid._pid_has_exited", lambda pid: True)
    r._kill_inner = _kill_inner
    with contextlib.nullcontext() if judged else pytest.raises(asyncio.CancelledError):
        await r.kill()

    assert r._unreaped_pids == ((777,) if judged else ())
    assert r._process_tree_confirmed_dead is False
    assert await _tree_confirmed_dead_now(r) is judged, "777 has exited by now"


@pytest.mark.asyncio
async def test_an_admitted_kill_marks_the_runtime_dead_before_the_leftover_read(monkeypatch):
    """A turn cannot claim the runtime while its session is being read.

    The read is an await between the ownership gate's yes and the signal. The runtime
    is already dead then, so a turn that claims it in that gap is refused before its
    prompt is sent instead of being killed mid-turn.
    """
    from kiro_crew.acp import runtime_tree_kill

    r = _bare_runtime()
    dead_at_read: list[bool] = []

    async def _read(pid: int, start_id: str) -> None:
        dead_at_read.append(r._dead)

    monkeypatch.setattr(runtime_tree_kill.platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(runtime_tree_kill, "_read_root_leftovers", _read)
    monkeypatch.setattr(rt.platform_compat, "kill_process_tree", lambda *a, **k: None)
    monkeypatch.setattr(rt.platform_compat, "pid_exists", lambda pid: True)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)

    await r.kill()

    assert dead_at_read == [True]


@pytest.fixture
def scratch_root(monkeypatch, tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(sc, "config_dir", lambda: home)
    return home / "scratch"


async def _start_eof_bound_root() -> asyncio.subprocess.Process:
    """A runtime root leading its own session, blocked on stdin until the kill ends it."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _EOF_BOUND_CHILD,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    assert proc.stdout is not None
    await asyncio.wait_for(proc.stdout.readline(), timeout=60)
    return proc


def _runtime_killing_for_real(monkeypatch, proc: asyncio.subprocess.Process) -> rt.AcpRuntime:
    """A bare runtime around *proc* whose kill signals and reaps it for real."""
    r = _bare_runtime(pid=proc.pid)
    r._process = proc
    r._start_time = platform_compat.get_process_start_id(proc.pid)
    for name in ("kill_process_tree", "kill_process_tree_pinned", "pid_exists"):
        monkeypatch.setattr(rt.platform_compat, name, getattr(platform_compat, name))
    # Lost-run bounds only: the root exits on the SIGTERM at once.
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_TERM_TIMEOUT", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(rt.AcpRuntime, "_KILL_REAP_TIMEOUT", FALLBACK_TIMEOUT_SECS)
    monkeypatch.setattr(rt, "_untrack_pid", lambda pid: None)
    monkeypatch.setattr(rt, "_untrack_session_pid", lambda pid: None)
    return r


async def _end(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        # It leads its own group, so the number is still ours to signal.
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    await await_until(asyncio.ensure_future(proc.wait()), what=f"pid {proc.pid}'s exit")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the leftover read is Linux-only")
@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
async def test_a_kill_reads_the_process_table_once_before_its_sigterm(monkeypatch):
    """A median 21 s from a kill's decision to its reap, on roots that exit on the SIGTERM.

    The kill reads the root's session before it signals, and on a gateway whose other
    threads keep the GIL busy every file of a pass over ``/proc`` waits to retake it,
    so each pass took seconds and the SIGTERM waited for four of them. A root whose
    session holds nothing outside its tree is signalled after one.

    Only the leftover read's own listings are counted, on the executor thread that
    runs it and through the compatibility layer's ``os`` name, never the stdlib
    module: another thread of the worker may list ``/proc`` at the same time.
    """
    from kiro_crew.acp import runtime_tree_kill

    proc = await _start_eof_bound_root()
    try:
        r = _runtime_killing_for_real(monkeypatch, proc)
        listings: list[str] = []
        reading = threading.local()
        real_os = os
        real_find = runtime_tree_kill.find_session_leftovers

        class _CountingOs:
            def listdir(self, path: str | os.PathLike[str] = ".") -> list[str]:
                if getattr(reading, "on", False) and os.fspath(path) == "/proc":
                    listings.append("/proc")
                return real_os.listdir(path)

            def __getattr__(self, name: str) -> object:
                return getattr(real_os, name)

        def _find(root: int) -> object:
            reading.on = True
            try:
                return real_find(root)
            finally:
                reading.on = False

        passes_at_signal: list[int] = []
        real_pinned = platform_compat.kill_process_tree_pinned

        def _pinned(pid: int, expected_start_time: str, sig: int) -> bool:
            passes_at_signal.append(len(listings))
            return real_pinned(pid, expected_start_time, sig)

        monkeypatch.setattr(platform_compat, "os", _CountingOs())
        monkeypatch.setattr(runtime_tree_kill, "find_session_leftovers", _find)
        monkeypatch.setattr(rt.platform_compat, "kill_process_tree_pinned", _pinned)

        await r.kill(expected=True, reason="provider shutdown")

        assert proc.returncode == -signal.SIGTERM
        assert passes_at_signal == [1], "passes over /proc in the leftover read before the SIGTERM"
    finally:
        await _end(proc)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
async def test_a_kill_that_confirms_the_tree_dead_removes_its_private_state_dir(
    scratch_root, monkeypatch
):
    """A Codex runtime's private SQLite home goes with the kill, not an hour later."""
    private = sc.allocate_scratch("private-state")
    proc = await _start_eof_bound_root()
    try:
        assert sc.record_owner(private, proc.pid) == "recorded"
        r = _runtime_killing_for_real(monkeypatch, proc)
        r._private_state_dir = private

        await r.kill(expected=True, reason="provider shutdown")

        assert r._process_tree_confirmed_dead is True
        assert not private.exists(), "the kill left the private-state dir to the hourly sweep"
        assert r._private_state_dir is None
    finally:
        await _end(proc)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
async def test_the_kill_keeps_a_private_state_dir_whose_owner_group_lives(
    scratch_root, monkeypatch
):
    """The reclaim's own owner-group check decides, whatever the kill confirmed."""
    private = sc.allocate_scratch("private-state")
    proc = await _start_eof_bound_root()
    owner = await _start_eof_bound_root()
    try:
        assert sc.record_owner(private, owner.pid) == "recorded"
        r = _runtime_killing_for_real(monkeypatch, proc)
        r._private_state_dir = private

        await r.kill(expected=True, reason="provider shutdown")

        assert r._process_tree_confirmed_dead is True
        assert private.is_dir(), "a dir whose recorded owner group is alive was deleted"
        assert (private / sc.OWNER_FILENAME).read_text().strip() == str(owner.pid)
    finally:
        await _end(proc)
        await _end(owner)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
@pytest.mark.xdist_group(name=_REAL_TREE_GROUP)
@pytest.mark.asyncio
async def test_a_kill_with_a_tracked_survivor_leaves_the_private_state_dir(
    scratch_root, monkeypatch
):
    """An unconfirmed death is the hourly sweep's, even with the owner's group gone."""
    private = sc.allocate_scratch("private-state")
    proc = await _start_eof_bound_root()
    try:
        assert sc.record_owner(private, proc.pid) == "recorded"
        r = _runtime_killing_for_real(monkeypatch, proc)
        r._private_state_dir = private
        # 700 escaped the group kill (its own setsid), so the kill cannot confirm the tree.
        r._child_pids = {700: ("s700", b"node")}
        monkeypatch.setattr(rt, "_pid_gone_or_unmanaged", lambda pid: pid != 700)
        monkeypatch.setattr(rt, "_untrack_child_pids", lambda d, **k: None)

        await r.kill(expected=True, reason="provider shutdown")

        assert proc.returncode is not None
        assert r._process_tree_confirmed_dead is False
        assert private.is_dir(), "the kill reclaimed a dir its tree may still be using"
        assert r._private_state_dir == private
    finally:
        await _end(proc)
