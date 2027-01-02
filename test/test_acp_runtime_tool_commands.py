"""A shell command the engine ran ends with the engine, not after it.

The engine runs each shell command in a session of its own, so when the engine
dies no group signal reaches the command and it keeps running. These tests run
real processes: an "engine" root that starts such a command and announces it on
its stdout as a ``tool_call`` frame, and an "MCP server" child of the engine that
detaches a runner of its own, which must be left alone (``runtime-ownership.md``,
rule 7).
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import shlex
import signal
import sys
import types
from unittest.mock import MagicMock

import pytest
from acp_runtime_helpers import _make_runtime, _start_reader, _stop_reader
from spawn_test_helpers import unblocked_signals

from kiro_crew import platform_compat
from kiro_crew.acp import runtime as rt_mod
from kiro_crew.acp import tool_commands
from kiro_crew.constants import (
    KIROCREW_SPAWN_INSTANCE_ENV,
    KIROCREW_SPAWNED_ENV,
    KIROCREW_SPAWNED_VALUE,
)
from kiro_crew.testing.wait import async_wait_until, await_until, finished

pytestmark = [
    pytest.mark.skipif(
        sys.platform != "linux", reason="the group vouch reads /proc environ, Linux only"
    ),
    # One worker runs these, so their interpreter trees never cold-start side by side.
    pytest.mark.xdist_group(name="acp_runtime_tool_commands"),
]

_TOOL_CALL = json.dumps(
    {
        "jsonrpc": "2.0",
        "method": "session/update",
        "params": {"sessionId": "s", "update": {"sessionUpdate": "tool_call"}},
    }
)
_JOB_RUNS = {
    "jsonrpc": "2.0",
    "method": "_kiro/job/update",
    "params": {"sessionId": "s", "id": "j1", "status": "running"},
}
# The server writes to a pipe of its own, as a stdio MCP server does, and detaches a
# runner; the engine starts the shell command in a session of its own, as KAS does.
_SERVER = """
import subprocess, sys, time
runner = subprocess.Popen(["sh", "-c", "while :; do sleep 0.05; done"],
    start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
print(runner.pid, flush=True)
time.sleep(600)
"""
# A job that moves itself to a process group of its own inside the command's
# session, as ``timeout`` does, written out so no host tool decides it.
_JOB = "import os, time\n" "os.setpgid(0, 0)\n" "while True:\n" "    time.sleep(0.05)\n"
_GROUP_JOB = shlex.join([sys.executable, "-c", _JOB]) + " & wait"
#: Names a test's processes for its own reaping, apart from the token the vouch reads.
_REAP_ENV = "KIROCREW_TEST_TOOL_COMMANDS_REAP"
_ENGINE = """
import subprocess, sys, time
server = subprocess.Popen([sys.executable, "-c", {server!r}],
    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)
runner = int(server.stdout.readline())
# ``timeout`` moves itself and its child to a process group of their own, inside
# the command's session, as a real command line often does.
cmd = subprocess.Popen(["sh", "-c", {command!r}],
    start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
print(cmd.pid, runner, flush=True)
print({frame!r}, flush=True)
time.sleep(600)
"""


def _group_running(pgid: int) -> bool:
    return bool(platform_compat.linux_pgroup_members(pgid))


def _session_running(sid: int) -> bool:
    return bool(platform_compat.linux_session_members(sid))


def _session_groups(sid: int) -> set[int]:
    groups = set()
    for member in platform_compat.linux_session_members(sid) or {}:
        stat = platform_compat.read_proc_stat(member)
        if stat is not None and stat.pgrp is not None:
            groups.add(stat.pgrp)
    return groups


def _reap_session(sid: int) -> None:
    for member in platform_compat.linux_session_members(sid) or {}:
        try:
            os.kill(member, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _pidfd_works() -> bool:
    """Whether this kernel lets the pinned signal path open a pidfd at all."""
    try:
        fd = os.pidfd_open(os.getpid())
    except (AttributeError, OSError):
        return False
    os.close(fd)
    return True


# The production path refuses to signal by number, so with no pidfd it ends nothing.
_needs_pidfd = pytest.mark.skipif(not _pidfd_works(), reason="pidfd_open is unavailable")


def _kill_group(pgid: int) -> None:
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _reap_instance(instance: str) -> None:
    """SIGKILL every process that carries *instance*, the token only this test minted.

    Reaches a detached shell loop whose pid the test never learned (a handshake that
    failed half way), so no process of the test outlives it.
    """
    needles = {
        f"{KIROCREW_SPAWN_INSTANCE_ENV}={instance}".encode(),
        f"{_REAP_ENV}={instance}".encode(),
    }
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/environ", "rb") as fh:
                if needles.isdisjoint(fh.read().split(b"\x00")):
                    continue
            os.kill(int(entry), signal.SIGKILL)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue


async def _start_engine(tmp_path, instance: str, command: str = _GROUP_JOB):
    env = {
        **os.environ,
        KIROCREW_SPAWNED_ENV: KIROCREW_SPAWNED_VALUE,
        KIROCREW_SPAWN_INSTANCE_ENV: instance,
    }
    with unblocked_signals():
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            _ENGINE.format(server=_SERVER, command=command, frame=_TOOL_CALL),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            env=env,
            cwd=tmp_path,
            start_new_session=True,
        )
    assert proc.stdout is not None
    try:
        line = await finished(proc.stdout.readline(), "the engine handshake")
        cmd, runner = (int(p) for p in line.split())
    except BaseException:
        # A handshake that never named the pids: the token still finds them.
        _reap_instance(instance)
        _kill_group(proc.pid)
        await finished(proc.wait(), "the engine reap")
        raise
    return proc, cmd, runner


def _bind(rt, proc, instance: str) -> None:
    rt._process = proc
    rt._pid = proc.pid
    rt._start_time = platform_compat.get_process_start_id(proc.pid)
    rt._process_instance = instance


async def _recorded(rt, proc, instance: str, cmd: int) -> asyncio.Task:
    """Bind *rt* to the engine and let its reader record *cmd* from the tool frame."""
    _bind(rt, proc, instance)
    reader = await _start_reader(rt)
    await async_wait_until(lambda: set(rt._tool_commands) == {cmd})
    # The command's own job group exists before anything ends it.
    await async_wait_until(lambda: len(_session_groups(cmd)) >= 2, off_loop=True)
    return reader


@pytest.fixture
def _quick(monkeypatch):
    monkeypatch.setattr(tool_commands, "_FOLLOW_UPS_SECS", (0.0,))  # flake-ok: no wait bound
    monkeypatch.setattr(tool_commands, "_SETTLE_SECS", 0.0)  # flake-ok: no wait bound
    # The registry writes after the exit stay off the host's pid files.
    monkeypatch.setattr(rt_mod, "_untrack_root_by_identity", MagicMock(return_value=True))


@pytest.mark.asyncio
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
async def test_a_dead_engines_shell_command_is_ended_and_a_detached_runner_kept(tmp_path):
    instance = secrets.token_hex(8)
    rt, _, _ = _make_runtime()
    proc, cmd, runner = await _start_engine(tmp_path, instance)
    reader = None
    try:
        reader = await _recorded(rt, proc, instance, cmd)

        # The engine dies from outside, as an OOM kill ends it; the reader sees it.
        os.kill(proc.pid, signal.SIGKILL)
        await async_wait_until(lambda: not _session_running(cmd), off_loop=True)
        await async_wait_until(lambda: reader.done())
        assert rt._dead
        assert _group_running(runner)
    finally:
        if reader is not None:
            await _stop_reader(reader)
        _reap_instance(instance)
        _reap_session(cmd)
        await finished(proc.wait(), "the engine reap")


def _oom_score(pid: int) -> int:
    with open(f"/proc/{pid}/oom_score_adj", encoding="ascii") as fh:
        return int(fh.read())


@pytest.mark.asyncio
@pytest.mark.usefixtures("_quick")
async def test_the_kernel_takes_a_background_job_before_the_engine(tmp_path, monkeypatch):
    """Once a job says it runs, the command and all below it are marked. They are not before,
    and the engine, its server and a runner never are."""
    own = _oom_score(os.getpid())
    if own == 1000:
        pytest.skip("this test run is marked itself, and every child inherits the mark")
    instance = secrets.token_hex(8)
    rt, _, _ = _make_runtime()
    proc, cmd, runner = await _start_engine(tmp_path, instance)
    reader = None
    try:
        reader = await _recorded(rt, proc, instance, cmd)
        await finished(rt._tool_command_scan, "the scan after the call")
        members = platform_compat.linux_session_members(cmd) or {}
        assert len(members) >= 2  # the shell and its job
        assert {_oom_score(pid) for pid in members} == {own}

        # The job's command exists when it says so: that read waits for nothing.
        monkeypatch.setattr(tool_commands, "_SETTLE_SECS", 3600.0)  # flake-ok: never elapses
        tool_commands.note_frame(rt, _JOB_RUNS)
        await finished(rt._tool_command_scan, "the scan after the job's start")
        assert {_oom_score(pid) for pid in members} == {1000}
        (server,) = (
            stat.ppid for stat in [platform_compat.read_proc_stat(runner)] if stat is not None
        )
        assert [_oom_score(pid) for pid in (proc.pid, server, runner)] == [own] * 3
    finally:
        if reader is not None:
            await _stop_reader(reader)
        _reap_instance(instance)
        _reap_session(cmd)
        await finished(proc.wait(), "the engine reap")


@pytest.mark.asyncio
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
async def test_a_kill_after_the_engine_died_ends_its_command(tmp_path):
    """The kill can cancel the reader before its death path ran: the kill ends it."""
    instance = secrets.token_hex(8)
    rt, _, _ = _make_runtime()
    proc, cmd, runner = await _start_engine(tmp_path, instance)
    reader = None
    try:
        reader = await _recorded(rt, proc, instance, cmd)
        await _stop_reader(reader)
        os.kill(proc.pid, signal.SIGKILL)
        await finished(proc.wait(), "the engine reap")
        assert _session_running(cmd)

        await finished(rt.kill(), "the kill")
        assert not _session_running(cmd)
        assert _group_running(runner)
        assert rt._tool_commands == {}
    finally:
        if reader is not None:
            await _stop_reader(reader)
        _reap_instance(instance)
        _reap_session(cmd)
        await finished(proc.wait(), "the engine reap")


@pytest.mark.asyncio
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
async def test_a_finished_command_is_not_signalled(tmp_path, monkeypatch):
    """A leader that is gone is not ended: what it left behind was meant to stay."""
    instance = secrets.token_hex(8)
    rt, _, _ = _make_runtime()
    proc, cmd, runner = await _start_engine(tmp_path, instance)
    reader = None
    try:
        reader = await _recorded(rt, proc, instance, cmd)
        recorded = dict(rt._tool_commands)
        os.kill(cmd, signal.SIGKILL)  # the leader only: its timeout job stays
        await async_wait_until(lambda: not tool_commands._still_running(recorded), off_loop=True)
        signalled = MagicMock()
        monkeypatch.setattr(tool_commands, "signal_orphaned_spawn_group", signalled)
        assert tool_commands.end_tool_commands_sync(recorded, instance) == (
            [],
            {},
        )
        signalled.assert_not_called()
    finally:
        if reader is not None:
            await _stop_reader(reader)
        _reap_instance(instance)
        _reap_session(cmd)
        await finished(proc.wait(), "the engine reap")


@pytest.mark.asyncio
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
async def test_every_death_observer_shares_one_pass(tmp_path, monkeypatch):
    """The reader, the exit watcher and a kill can all ask: the command is signalled once."""
    instance = secrets.token_hex(8)
    rt, _, _ = _make_runtime()
    proc, cmd, runner = await _start_engine(tmp_path, instance)
    reader = None
    real = tool_commands.signal_orphaned_spawn_group
    terms: list[int] = []

    def counting(pgid, sig, *args, **kwargs):
        if sig == signal.SIGTERM:
            terms.append(pgid)
        return real(pgid, sig, *args, **kwargs)

    try:
        reader = await _recorded(rt, proc, instance, cmd)
        await _stop_reader(reader)
        os.kill(proc.pid, signal.SIGKILL)
        await finished(proc.wait(), "the engine reap")
        monkeypatch.setattr(tool_commands, "signal_orphaned_spawn_group", counting)
        first, second = await await_until(
            asyncio.gather(
                tool_commands.end_tool_commands(rt, proc.pid, instance),
                tool_commands.end_tool_commands(rt, proc.pid, instance),
            ),
            what="two concurrent ends",
        )
        assert first == second == []
        assert cmd in terms and len(terms) == len(set(terms)) == 2
        assert not _session_running(cmd)
    finally:
        if reader is not None:
            await _stop_reader(reader)
        _reap_instance(instance)
        _reap_session(cmd)
        await finished(proc.wait(), "the engine reap")


@pytest.mark.asyncio
@_needs_pidfd
@pytest.mark.usefixtures("_quick")
async def test_a_member_the_vouch_cannot_reach_is_reported_left(tmp_path):
    """A job started with a clean environment carries no token: it is left, not ended."""
    instance = secrets.token_hex(8)
    rt, _, _ = _make_runtime()
    # The clean environment drops the spawn token; the reap marker stays so the
    # test can still find the job if the handshake fails.
    command = f"env -i {_REAP_ENV}={instance} {_GROUP_JOB}"
    proc, cmd, runner = await _start_engine(tmp_path, instance, command)
    reader = None
    try:
        reader = await _recorded(rt, proc, instance, cmd)
        await _stop_reader(reader)
        # The job's own group: its leader lives for the whole test.
        (job,) = (p for p in _session_groups(cmd) if p != cmd)
        os.kill(proc.pid, signal.SIGKILL)
        await finished(proc.wait(), "the engine reap")
        left = await finished(tool_commands.end_tool_commands(rt, proc.pid, instance), "the end")
        assert job in left and cmd not in left
    finally:
        if reader is not None:
            await _stop_reader(reader)
        _reap_instance(instance)
        _reap_session(cmd)
        await finished(proc.wait(), "the engine reap")


@pytest.mark.asyncio
async def test_a_frame_during_the_last_capture_restarts_the_scan(monkeypatch):
    """The command such a frame announces may start after that capture's read."""
    monkeypatch.setattr(tool_commands, "_FOLLOW_UPS_SECS", (0.0,))  # flake-ok: no wait bound
    monkeypatch.setattr(tool_commands, "_SETTLE_SECS", 0.0)  # flake-ok: no wait bound
    runtime = types.SimpleNamespace()
    captures: list[int] = []

    async def capture(rt, mark, again=frozenset()) -> set[int]:
        captures.append(len(captures))
        if len(captures) == 2:  # the last capture of the first pass
            tool_commands._wake_event(rt).set()
        return set()

    monkeypatch.setattr(tool_commands, "_capture", capture)
    await finished(tool_commands._scan(runtime), "the scan")
    assert len(captures) == 4


@pytest.mark.asyncio
async def test_the_reads_mark_from_the_first_job_that_says_it_runs(monkeypatch):
    """A later read can be the first to find the job's command, and a follow-up looks again
    at each one marked since the last follow-up."""
    monkeypatch.setattr(tool_commands, "_FOLLOW_UPS_SECS", (0.0,))  # flake-ok: no wait bound
    monkeypatch.setattr(tool_commands, "_SETTLE_SECS", 0.0)  # flake-ok: no wait bound
    runtime = types.SimpleNamespace()
    reads: list[tuple[bool, set[int]]] = []

    async def capture(rt, mark, again=frozenset()) -> set[int]:
        reads.append((mark, set(again)))
        if len(reads) == 2:  # a job starts during the last read after a call's frame
            tool_commands._job_event(rt).set()
        if len(reads) in (2, 4):  # and then another call
            tool_commands._wake_event(rt).set()
        return {len(reads)} if mark else set()  # named after the read that marked it

    monkeypatch.setattr(tool_commands, "_capture", capture)
    await finished(tool_commands._scan(runtime), "the scan")
    assert reads == [
        (False, set()),
        (False, set()),
        (True, set()),
        (True, {3}),
        (True, set()),
        (True, {4, 5}),
    ]


@pytest.mark.parametrize("status,read", [("running", True), ("completed", False)])
def test_a_job_frame_has_the_tree_read_only_when_the_job_runs(monkeypatch, status, read):
    """A job's end starts no command."""
    noted = MagicMock()
    monkeypatch.setattr(tool_commands, "note_tool_call", noted)
    runtime = types.SimpleNamespace()
    params = {"sessionId": "s", "id": "j1", "status": status}
    tool_commands.note_frame(runtime, {"method": "_kiro/job/update", "params": params})
    assert noted.called is read
    assert tool_commands._job_event(runtime).is_set() is read


def test_only_tool_call_updates_start_a_scan():
    def frame(method: str, kind: object) -> dict:
        return {"method": method, "params": {"update": {"sessionUpdate": kind}}}

    assert tool_commands.is_tool_call_frame(frame("session/update", "tool_call"))
    status = frame("_kiro.dev/session/update", "tool_call_update")
    status["params"]["update"]["status"] = "in_progress"
    assert tool_commands.is_tool_call_frame(status)
    # Streamed output alone starts nothing, so it costs no tree walk.
    assert not tool_commands.is_tool_call_frame(frame("session/update", "tool_call_update"))
    assert not tool_commands.is_tool_call_frame(frame("session/update", "agent_message_chunk"))
    assert not tool_commands.is_tool_call_frame(frame("session/prompt", "tool_call"))
    assert not tool_commands.is_tool_call_frame({"method": "session/update", "params": []})
    # A malformed frame never raises inside the reader.
    assert not tool_commands.is_tool_call_frame({"method": {"a": 1}})
    assert not tool_commands.is_tool_call_frame(frame("session/update", ["tool_call"]))
