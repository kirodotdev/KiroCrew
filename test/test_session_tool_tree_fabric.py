"""Ending a force-ended run's own command on an engine other sessions share.

Pins learn-cron-dashboard.md, "Force end on a shared engine": the ended session's command
tree goes, start ids checked, and a neighbour's command on the same engine is not touched.
"""

from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import _process_group_supervisor, platform_compat, runtime_ownership
from kiro_crew.acp import liveness
from kiro_crew.acp import session_tool_tree_fabric as tool_tree
from kiro_crew.cron_service import run_kill_fabric
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.ids import UNALLOCATABLE_PID
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

linux_only = pytest.mark.skipif(
    not sys.platform.startswith("linux") or not _process_group_supervisor.can_reap(),
    reason="the pinned terminator needs Linux and a kernel that pins processes with pidfd_open",
)

#: Every process below lives until the pipe ``hold`` ends, which the test holds open, and
#: holds the pipe ``alive`` open while it lives. So none outlives the test, however far
#: the start got, and none is ended by a pid another process may have by then.
_LIVE = "import os, sys; os.read(int(sys.argv[1]), 1)"

#: A command as ``npm test --watch`` runs one: a child in its own session, which an
#: engine that ends the command's process group leaves behind.
_COMMAND = f"""
import os, subprocess, sys
pipes = sys.argv[1:3]
child = subprocess.Popen([sys.executable, "-c", {_LIVE!r}, *pipes],
                         pass_fds=[int(p) for p in pipes], start_new_session=True)
print(child.pid, flush=True)
os.read(int(pipes[0]), 1)
"""

#: An engine: one command per session id in argv, each named in its environment.
_ENGINE = """
import ctypes, json, os, subprocess, sys, threading
# A command's child whose parent was killed is this engine's to reap, not the host's.
PR_SET_CHILD_SUBREAPER = 36
assert ctypes.CDLL(None).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) == 0
command, pipes, out = sys.argv[1], sys.argv[2:4], {}
for sid in sys.argv[4:]:
    p = subprocess.Popen([sys.executable, "-c", command, *pipes], stdout=subprocess.PIPE,
                         pass_fds=[int(p) for p in pipes],
                         env={**os.environ, "KIRO_SESSION_ID": sid})
    out[sid] = [p.pid, int(p.stdout.readline())]


def reap():
    while True:
        try:
            os.wait()
        except ChildProcessError:
            return


reaper = threading.Thread(target=reap)
reaper.start()
print(json.dumps(out), flush=True)
os.read(int(pipes[0]), 1)
reaper.join()
"""


@pytest.fixture
def engine():
    """A real process with a command tree for ``sess-a`` and one for ``sess-b``."""
    (hold, held), (gone, alive) = os.pipe(), os.pipe()
    try:
        try:
            proc = subprocess.Popen(
                [sys.executable, "-c", _ENGINE, _COMMAND, str(hold), str(alive)]
                + ["sess-a", "sess-b"],
                stdout=subprocess.PIPE,
                pass_fds=[hold, alive],
            )
        finally:
            os.close(hold)
            os.close(alive)
        try:
            assert proc.stdout is not None
            yield proc.pid, json.loads(proc.stdout.readline())
        finally:
            os.close(held)
            held = -1
            proc.wait(timeout=FALLBACK_TIMEOUT_SECS)
            proc.stdout.close()
            ended, _, _ = select.select([gone], [], [], FALLBACK_TIMEOUT_SECS)
            assert ended, "a process of the engine's tree is still running"
    finally:
        os.close(gone)
        if held >= 0:
            os.close(held)


def _calls(engine_pid: int, session: str, *, since: float = 0.0) -> tool_tree.ShellCalls:
    return tool_tree.ShellCalls(engine_pid, 0, session, since)


def _running(pid: int) -> bool:
    stat = liveness.read_pid_stat("/proc", pid)
    return stat is not None and stat[0] != "Z"


@linux_only
@pytest.mark.xdist_group(name="session_tool_tree_real_children")
class TestARealCommandTree:
    def test_rf_row_44_the_ended_sessions_tree_goes_and_a_neighbours_stays(self, engine) -> None:
        engine_pid, trees = engine
        tree = tool_tree.capture(_calls(engine_pid, "sess-a"))
        assert [pid for pid, _start in tree] == list(reversed(trees["sess-a"])), "leaf first"
        # The engine ends the command itself on the close; its child in another session stays.
        os.kill(trees["sess-a"][0], signal.SIGKILL)
        assert tool_tree.end(engine_pid, tree) == []
        wait_until(lambda: not any(map(_running, trees["sess-a"])))
        assert all(map(_running, trees["sess-b"])) and _running(engine_pid)

    def test_rf_row_44_a_reused_pid_is_not_signalled(self, engine) -> None:
        engine_pid, trees = engine
        assert tool_tree.end(engine_pid, [(pid, "another start") for pid in trees["sess-a"]]) == []
        assert all(map(_running, trees["sess-a"]))

    def test_an_id_the_whole_engine_inherited_names_no_command(self, engine, monkeypatch) -> None:
        """A gateway started from the session's own shell hands the id to all it starts."""
        engine_pid, _trees = engine
        monkeypatch.setenv("KIRO_SESSION_ID", "sess-a")
        with pytest.raises(OSError, match="every process of this engine"):
            tool_tree.capture(_calls(engine_pid, "sess-a"))
        assert tool_tree.capture(_calls(engine_pid, "sess-b"))

    def test_rf_row_113_a_command_from_before_the_call_is_left_alone(self, engine) -> None:
        """A process the session's earlier call left running is no part of this call."""
        engine_pid, _trees = engine
        later = liveness.boottime_now() + 3600
        assert tool_tree.capture(_calls(engine_pid, "sess-a", since=later)) == []


def test_rf_row_44_a_session_with_no_shell_call_in_flight_has_no_tree() -> None:
    def provider(*calls: Any, pid: int = UNALLOCATABLE_PID) -> Any:
        runtime = SimpleNamespace(pid=pid, sandbox_wrapped_by_crew=True, engine_is_child=False)
        tracker = SimpleNamespace(states=lambda: [(str(i), c) for i, c in enumerate(calls)])
        handle = SimpleNamespace(_runtime=runtime, _session_id="sess-a", _tool_tracker=tracker)
        return SimpleNamespace(_client=SimpleNamespace(_handle=handle))

    shell = SimpleNamespace(is_shell=True, dispatch_boot_ts=50.0, dispatch_parked_secs=2.0)
    read = SimpleNamespace(is_shell=False, dispatch_boot_ts=40.0, dispatch_parked_secs=0.0)
    assert tool_tree.shell_calls(None) is None
    assert tool_tree.shell_calls(provider()) is None
    assert tool_tree.shell_calls(provider(read)) is None
    calls = tool_tree.shell_calls(provider(read, shell))
    assert calls is not None
    assert (calls.runtime_pid, calls.launchers, calls.session_id) == (
        UNALLOCATABLE_PID,
        1,
        "sess-a",
    )
    assert calls.since == 48.0 - liveness._DISPATCH_START_TOLERANCE_SECS


class _Table:
    def __init__(self, holders: set[str]) -> None:
        self.holders = holders
        self.closed: list[int] = []

    def lease_keys_on_pid(self, _pid: int) -> set[str]:
        return self.holders

    def close_to_joins(self, pid: int) -> int:
        self.closed.append(pid)
        return 1


@pytest.mark.asyncio
@pytest.mark.parametrize("shared", [True, False])
async def test_rf_row_113_a_force_end_closes_a_shared_engine_before_it_reads(
    monkeypatch, shared
) -> None:
    table = _Table({"cron:a", "cron:b"} if shared else {"cron:a"})
    seen: list[str] = []

    def capture(calls: tool_tree.ShellCalls) -> list[tuple[int, str]]:
        assert table.closed == [calls.runtime_pid], "a new session could still join"
        assert threading.current_thread() is not threading.main_thread()
        seen.append(calls.session_id)
        return [(UNALLOCATABLE_PID + 1, "s")]

    monkeypatch.setattr(run_kill_fabric, "table", lambda: table)
    monkeypatch.setattr(
        run_kill_fabric.tool_tree, "shell_calls", lambda _p: _calls(UNALLOCATABLE_PID, "sess-a")
    )
    monkeypatch.setattr(run_kill_fabric.tool_tree, "capture", capture)
    found = await run_kill_fabric.read_commands(
        [(SimpleNamespace(), SimpleNamespace(pid=UNALLOCATABLE_PID))], "cron:a"
    )
    # An engine the run is alone on is killed whole by main's path: nothing to read. It takes
    # no new session either, or one that joined during the reset would keep it alive.
    assert found == ({UNALLOCATABLE_PID: [(UNALLOCATABLE_PID + 1, "s")]} if shared else {})
    assert (table.closed, seen) == ([UNALLOCATABLE_PID], ["sess-a"] if shared else [])


@pytest.mark.asyncio
async def test_a_run_with_no_command_in_flight_still_closes_its_shared_engine(monkeypatch) -> None:
    """What it detached earlier is in no tree and ends only with the engine."""
    table = _Table({"cron:a", "cron:b"})
    monkeypatch.setattr(run_kill_fabric, "table", lambda: table)
    monkeypatch.setattr(run_kill_fabric.tool_tree, "shell_calls", lambda _p: None)
    pairs = [(SimpleNamespace(), SimpleNamespace(pid=UNALLOCATABLE_PID))]
    assert await run_kill_fabric.read_commands(pairs, "cron:a") == {}  # type: ignore[arg-type]
    assert table.closed == [UNALLOCATABLE_PID]


@pytest.mark.parametrize("engine_lives", [True, False])
def test_children_nobody_could_read_are_not_no_children(monkeypatch, engine_lives) -> None:
    monkeypatch.setattr(tool_tree.os.path, "isdir", lambda _p: True)
    # ``capture``'s own view of the module: its owners read these names themselves.
    stat = ("S", 1.0) if engine_lives else None
    host = SimpleNamespace(
        strict_direct_children=lambda _proc, _pid: None, read_pid_stat=lambda _proc, _pid: stat
    )
    monkeypatch.setattr(tool_tree, "liveness", host)
    if engine_lives:
        with pytest.raises(OSError, match="could not be read"):
            tool_tree.capture(_calls(UNALLOCATABLE_PID, "sess-a"))
    else:
        assert tool_tree.capture(_calls(UNALLOCATABLE_PID, "sess-a")) == []
    # One spoiled listing is asked again.
    listings = iter([None, []])
    host.strict_direct_children = lambda _proc, _pid: next(listings)
    assert tool_tree.capture(_calls(UNALLOCATABLE_PID, "sess-a")) == []


@pytest.mark.asyncio
async def test_a_host_with_no_proc_reports_the_command_it_could_not_read(monkeypatch) -> None:
    """macOS: a child of the command in a process group of its own may outlive the run."""
    monkeypatch.setattr(tool_tree, "_PROC", "/no/such/proc")
    monkeypatch.setattr(run_kill_fabric, "table", lambda: _Table({"cron:a", "cron:b"}))
    calls = _calls(UNALLOCATABLE_PID, "sess-a")
    monkeypatch.setattr(run_kill_fabric.tool_tree, "shell_calls", lambda _p: calls)
    pairs = [(SimpleNamespace(), SimpleNamespace(pid=UNALLOCATABLE_PID))]
    found = await run_kill_fabric.read_commands(pairs, "cron:a")  # type: ignore[arg-type]
    failure = await run_kill_fabric.end_commands(found)
    assert failure == "the run's command could not be read, so it may still be running"


@pytest.mark.asyncio
async def test_a_command_tree_that_could_not_be_read_is_a_kill_failure(monkeypatch) -> None:
    """Nobody saw what the command left, so the run is not recorded as cleanly ended."""

    def capture(calls: tool_tree.ShellCalls) -> list[tuple[int, str]]:
        if calls.session_id == "sess-b":
            raise TimeoutError
        return [(UNALLOCATABLE_PID + 1, "s")]

    ended: list[int] = []
    monkeypatch.setattr(run_kill_fabric, "table", lambda: _Table({"cron:a", "cron:b"}))
    monkeypatch.setattr(run_kill_fabric.tool_tree, "shell_calls", lambda provider: provider)
    monkeypatch.setattr(run_kill_fabric.tool_tree, "capture", capture)
    monkeypatch.setattr(
        run_kill_fabric.tool_tree, "end", lambda engine, _tree: ended.append(engine) or []
    )
    pairs = [
        (
            SimpleNamespace(provider=_calls(UNALLOCATABLE_PID + n, sid)),
            SimpleNamespace(pid=UNALLOCATABLE_PID + n),
        )
        for n, sid in ((2, "sess-b"), (3, "sess-a"))
    ]
    found = await run_kill_fabric.read_commands(pairs, "cron:a")  # type: ignore[arg-type]
    failure = await run_kill_fabric.end_commands(found)
    assert failure == "the run's command could not be read, so it may still be running"
    assert ended == [UNALLOCATABLE_PID + 3], "the tree that was read is still ended"


def test_a_pid_used_again_during_the_walk_is_never_a_target(monkeypatch) -> None:
    """The captured process ends between its check and the walk of what it started."""
    root, child, stranger = (UNALLOCATABLE_PID + n for n in (1, 2, 3))
    starts = {root: iter(["s", "new", "new"]), child: iter(["c"] * 9), stranger: iter(["x"] * 9)}
    signalled: list[Any] = []
    monkeypatch.setattr(liveness, "iter_descendants", lambda _proc, _pid: [root, stranger])
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda pid: next(starts[pid]))
    monkeypatch.setattr(
        platform_compat, "terminate_pids_pinned", lambda pids, **_k: signalled.extend(pids) or 0
    )
    assert tool_tree.end(UNALLOCATABLE_PID, [(root, "s")]) == []
    assert signalled == []
    # A pid under the root in one listing and not in the next is no descendant of it.
    listings = iter([[root, child, stranger], [root, child]])
    starts[root] = iter(["s"] * 9)
    monkeypatch.setattr(liveness, "iter_descendants", lambda _proc, _pid: next(listings))
    monkeypatch.setattr(tool_tree, "_runs", lambda *_a: False)
    assert tool_tree.end(UNALLOCATABLE_PID, [(root, "s")]) == []
    assert signalled == [(child, "c"), (root, "s")]


@pytest.mark.parametrize("leaves", [True, False])
def test_a_process_is_given_time_to_leave_after_its_sigkill(monkeypatch, leaves) -> None:
    """Asked at once, one the signal has ended still reads as running."""
    root = UNALLOCATABLE_PID + 1
    clock = ManualClock()
    seen = iter([True, True, False])
    monkeypatch.setattr(tool_tree, "time", clock)
    monkeypatch.setattr(tool_tree, "_tree", lambda _pid: {})
    monkeypatch.setattr(platform_compat, "get_process_start_id", lambda _pid: "s")
    monkeypatch.setattr(platform_compat, "terminate_pids_pinned", lambda *_a, **_k: 1)
    monkeypatch.setattr(tool_tree, "_runs", lambda *_a: next(seen) if leaves else True)
    assert tool_tree.end(UNALLOCATABLE_PID, [(root, "s")]) == ([] if leaves else [root])


@pytest.mark.asyncio
async def test_rf_row_44_a_command_that_stays_is_the_kill_failure(monkeypatch) -> None:
    monkeypatch.setattr(run_kill_fabric.tool_tree, "end", lambda _engine, tree: [tree[0][0]])
    failure = await run_kill_fabric.end_commands({1: [(77, "s"), (78, "s")]})
    assert failure == "the run's command is still running (pid 77)"
    assert await run_kill_fabric.end_commands({}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("on", [True, False])
async def test_rf_row_44_the_run_kill_reads_the_tree_before_the_reset(
    monkeypatch, tmp_path: Path, on
) -> None:
    """With the switch off the reaper asks nothing, as on main."""
    from kiro_crew.cron import CronService

    if on:
        monkeypatch.setenv("KIROCREW_RUNTIME_FABRIC", "1")
    else:
        monkeypatch.delenv("KIROCREW_RUNTIME_FABRIC", raising=False)
    order: list[str] = []

    async def read_commands(_pairs, key):
        order.append(f"read {key}")
        return {}

    async def end_commands(_commands):
        order.append("end")
        return "left"

    async def reset(key, **_kwargs):
        order.append(f"reset {key}")
        return True

    monkeypatch.setattr(run_kill_fabric, "read_commands", read_commands)
    monkeypatch.setattr(run_kill_fabric, "end_commands", end_commands)
    service = CronService(tmp_path / "crons.json")
    service._sessions = SimpleNamespace(reset=reset, set_teardown_observer=None)
    failure, _popped = await service._reset_and_kill_once("cron:a", [], job_id="a", who="Reaper")
    assert order == (["read cron:a", "reset cron:a", "end"] if on else ["reset cron:a"])
    assert failure == ("left" if on else None)


def test_the_real_table_answers_the_two_questions() -> None:
    table = runtime_ownership.table()
    assert not table.lease_keys_on_pid(UNALLOCATABLE_PID)
    assert not table.close_to_joins(UNALLOCATABLE_PID)
    assert platform_compat.get_process_start_id(UNALLOCATABLE_PID) in (None, "")
