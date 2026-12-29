"""``acp.tool_commands`` against a fake process table, on every platform.

The real-process tests in ``test_acp_runtime_tool_commands.py`` need Linux and a
pidfd. These drive the same record and end logic through a table the test owns,
so each rule is pinned wherever the suite runs.
"""

from __future__ import annotations

import asyncio
import types
from unittest.mock import MagicMock

import pytest

from kiro_crew.acp import tool_commands
from kiro_crew.platform_compat_proctable import ProcStat
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import await_until, finished

ROOT, CMD, MCP, RUNNER, SAME_SESSION, JOB = unallocatable_pids(6)


class _Table:
    """A process table: ``pid -> ProcStat``, stdout pipes and session members."""

    def __init__(self) -> None:
        self.stats: dict[int, ProcStat] = {}
        self.pipes: dict[int, str] = {}
        self.alive: set[int] = set()

    def add(self, pid: int, *, ppid: int, pgrp: int, session: int, start: int, state="S"):
        self.stats[pid] = ProcStat(
            state=state, ppid=ppid, pgrp=pgrp, session=session, start_ticks=start
        )
        self.alive.add(pid)

    def end(self, pid: int) -> None:
        self.stats.pop(pid, None)
        self.alive.discard(pid)

    def compat(self) -> types.SimpleNamespace:
        def members(key: str, value: int) -> dict[int, int | None]:
            return {
                pid: stat.start_ticks
                for pid, stat in self.stats.items()
                if getattr(stat, key) == value and stat.state not in ("Z", "X")
            }

        return types.SimpleNamespace(
            IS_LINUX=True,
            SIGTERM=15,
            SIGKILL=9,
            read_proc_stat=self.stats.get,
            get_process_start_id=lambda pid: (
                str(self.stats[pid].start_ticks) if pid in self.stats else None
            ),
            pid_exists=lambda pid: pid in self.alive,
            linux_session_members=lambda sid: members("session", sid),
            linux_pgroup_members=lambda pgid: members("pgrp", pgid),
        )


@pytest.fixture
def table(monkeypatch) -> _Table:
    t = _Table()
    t.add(ROOT, ppid=1, pgrp=ROOT, session=ROOT, start=10)
    t.pipes[ROOT] = "pipe:[1]"
    monkeypatch.setattr(tool_commands, "platform_compat", t.compat())
    monkeypatch.setattr(tool_commands, "_stdout_pipe", t.pipes.get)
    monkeypatch.setattr(tool_commands, "group_vouching_available", lambda: True)
    return t


def test_only_a_session_leader_the_engine_started_is_recorded(table, monkeypatch):
    table.add(CMD, ppid=ROOT, pgrp=CMD, session=CMD, start=11)
    # An MCP server writes to a pipe of its own, so the runner it detaches is not ours.
    table.add(MCP, ppid=ROOT, pgrp=ROOT, session=ROOT, start=12)
    table.pipes[MCP] = "pipe:[2]"
    table.add(RUNNER, ppid=MCP, pgrp=RUNNER, session=RUNNER, start=13)
    table.add(SAME_SESSION, ppid=ROOT, pgrp=ROOT, session=ROOT, start=14)
    monkeypatch.setattr(
        tool_commands, "_get_child_pids", lambda root: [CMD, MCP, RUNNER, SAME_SESSION]
    )
    assert tool_commands.find_tool_commands(ROOT) == {CMD: "11"}


def test_no_root_pipe_records_nothing(table, monkeypatch):
    table.pipes.clear()
    monkeypatch.setattr(tool_commands, "_get_child_pids", lambda root: [CMD])
    assert tool_commands.find_tool_commands(ROOT) == {}


def test_a_leader_is_running_unless_proven_gone(table):
    table.add(CMD, ppid=1, pgrp=CMD, session=CMD, start=11)
    table.add(JOB, ppid=1, pgrp=JOB, session=JOB, start=15, state="Z")
    unread = SAME_SESSION
    table.alive.add(unread)  # answers to a signal, but its stat cannot be read
    recorded = {CMD: "11", JOB: "15", unread: "16", RUNNER: "99"}
    assert tool_commands._still_running(recorded) == {CMD: "11", unread: "16"}


def test_the_end_signals_every_group_of_the_session_once(table, monkeypatch):
    table.add(CMD, ppid=1, pgrp=CMD, session=CMD, start=11)
    table.add(JOB, ppid=CMD, pgrp=JOB, session=CMD, start=15)
    calls: list[tuple[int, int, object]] = []

    def signal(pgid, sig, instance, *, expected=None, pinned_only=False):
        calls.append((pgid, sig, expected))
        reached = {p: str(s.start_ticks) for p, s in table.stats.items() if s.pgrp == pgid}
        for pid in reached:
            table.end(pid)
        return reached, reached

    monkeypatch.setattr(tool_commands, "signal_orphaned_spawn_group", signal)
    ended, left = tool_commands.end_tool_commands_sync({CMD: "11"}, "inst")
    assert (ended, left) == ([CMD], {})
    assert [(pgid, sig) for pgid, sig, _ in calls] == [(CMD, 15), (JOB, 15)]


def test_a_group_that_ignores_sigterm_gets_sigkill(table, monkeypatch):
    table.add(CMD, ppid=1, pgrp=CMD, session=CMD, start=11)
    monkeypatch.setattr(tool_commands, "_TERM_GRACE_SECS", 0.0)  # flake-ok: no wait bound
    calls: list[tuple[int, int, object]] = []

    def signal(pgid, sig, instance, *, expected=None, pinned_only=False):
        calls.append((pgid, sig, expected))
        if sig == 9:
            table.end(CMD)
        return {CMD: "11"}, {CMD: "11"}

    monkeypatch.setattr(tool_commands, "signal_orphaned_spawn_group", signal)
    ended, left = tool_commands.end_tool_commands_sync({CMD: "11"}, "inst")
    assert (ended, left) == ([CMD], {})
    assert calls == [(CMD, 15, None), (CMD, 9, {CMD: "11"})]


def test_a_host_that_cannot_vouch_signals_nothing(table, monkeypatch):
    table.add(CMD, ppid=1, pgrp=CMD, session=CMD, start=11)
    monkeypatch.setattr(tool_commands, "group_vouching_available", lambda: False)
    signal = MagicMock()
    monkeypatch.setattr(tool_commands, "signal_orphaned_spawn_group", signal)
    assert tool_commands.end_tool_commands_sync({CMD: "11"}, "inst") == ([], {CMD: "11"})
    signal.assert_not_called()


@pytest.mark.asyncio
async def test_a_failed_end_keeps_every_command(monkeypatch):
    runtime = types.SimpleNamespace(_tool_commands={CMD: "11"})

    def boom(commands, instance):
        raise OSError("table unreadable")

    monkeypatch.setattr(tool_commands, "end_tool_commands_sync", boom)
    left = await finished(tool_commands.end_tool_commands(runtime, ROOT, "inst"), "the end")
    assert left == [CMD]
    assert runtime._tool_commands == {CMD: "11"}


@pytest.mark.asyncio
async def test_drop_forgets_the_record(monkeypatch):
    runtime = types.SimpleNamespace(_tool_commands={CMD: "11"})
    await finished(tool_commands.drop_tool_commands(runtime), "the drop")
    assert runtime._tool_commands == {}


def test_no_scan_starts_off_linux(monkeypatch):
    monkeypatch.setattr(tool_commands, "platform_compat", types.SimpleNamespace(IS_LINUX=False))
    runtime = types.SimpleNamespace()
    tool_commands.note_tool_call(runtime)
    assert getattr(runtime, "_tool_command_scan", None) is None
    assert tool_commands.find_tool_commands(ROOT) == {}


def test_only_tool_frames_that_can_start_a_command_count():
    def frame(method: str, update: object) -> dict:
        return {"method": method, "params": {"update": update}}

    assert tool_commands.is_tool_call_frame(frame("session/update", {"sessionUpdate": "tool_call"}))
    assert tool_commands.is_tool_call_frame(
        frame("_kiro.dev/session/update", {"sessionUpdate": "tool_call_update", "status": "x"})
    )
    assert not tool_commands.is_tool_call_frame(
        frame("session/update", {"sessionUpdate": "tool_call_update"})
    )
    assert not tool_commands.is_tool_call_frame(
        frame("session/prompt", {"sessionUpdate": "tool_call"})
    )
    assert not tool_commands.is_tool_call_frame(frame("session/update", ["tool_call"]))
    assert not tool_commands.is_tool_call_frame({"method": {"a": 1}})


def test_a_pid_with_no_fd_table_has_no_stdout_pipe():
    assert tool_commands._stdout_pipe(ROOT) is None


def _runtime(record: dict[int, str], holds: bool = True) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        _pid=ROOT, _root_identity_holds=lambda: holds, _tool_commands=record
    )


@pytest.mark.asyncio
async def test_a_capture_merges_what_runs_now_into_the_record(monkeypatch):
    monkeypatch.setattr(
        tool_commands, "_read_commands", lambda root, record: ({JOB: "15"}, {CMD: "11"})
    )
    runtime = _runtime({JOB: "15", RUNNER: "99"})
    await finished(tool_commands._capture(runtime), "the capture")
    assert runtime._tool_commands == {JOB: "15", CMD: "11"}

    stale = _runtime({}, holds=False)
    await finished(tool_commands._capture(stale), "the capture")
    assert stale._tool_commands == {}


@pytest.mark.asyncio
async def test_a_second_frame_wakes_the_running_scan(monkeypatch):
    monkeypatch.setattr(tool_commands, "platform_compat", types.SimpleNamespace(IS_LINUX=True))
    # The follow-up timer cannot supply the second capture inside the test's bound,
    # so only the wake can.
    monkeypatch.setattr(tool_commands, "_FOLLOW_UPS_SECS", (3600.0,))  # flake-ok: never elapses
    runtime = types.SimpleNamespace()
    captures: list[int] = []
    second = asyncio.Event()

    async def capture(rt) -> None:
        captures.append(len(captures))
        if len(captures) == 1:
            tool_commands.note_tool_call(rt)  # a frame while the scan waits
        else:
            second.set()

    monkeypatch.setattr(tool_commands, "_capture", capture)
    tool_commands.note_tool_call(runtime)
    scan = runtime._tool_command_scan
    try:
        await await_until(second, what="the capture the wake starts")
    finally:
        await finished(tool_commands.drop_tool_commands(runtime), "the drop")
    assert scan.done() and len(captures) == 2


@pytest.mark.asyncio
async def test_the_end_keeps_only_what_still_runs(monkeypatch):
    monkeypatch.setattr(
        tool_commands, "end_tool_commands_sync", lambda commands, instance: ([CMD], {JOB: "15"})
    )
    runtime = types.SimpleNamespace(_tool_commands={CMD: "11", JOB: "15"})
    left = await finished(tool_commands.end_tool_commands(runtime, ROOT, "inst"), "the end")
    assert left == [JOB] and runtime._tool_commands == {JOB: "15"}

    empty = types.SimpleNamespace(_tool_commands={})
    assert await finished(tool_commands.end_tool_commands(empty, ROOT, "inst"), "the end") == []
