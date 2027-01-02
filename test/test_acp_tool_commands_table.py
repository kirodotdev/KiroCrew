"""``acp.tool_commands`` against a fake process table, on every platform.

The real-process tests in ``test_acp_runtime_tool_commands.py`` need Linux and a
pidfd. These drive the same record and end logic through a table the test owns,
so each rule is pinned wherever the suite runs.
"""

from __future__ import annotations

import asyncio
import random
import threading
import types
from typing import Collection
from unittest.mock import MagicMock

import pytest

from kiro_crew import executors
from kiro_crew.acp import tool_commands
from kiro_crew.platform_compat_proctable import ProcStat
from kiro_crew.testing.ids import unallocatable_pids
from kiro_crew.testing.wait import async_wait_until, await_until, finished

ROOT, CMD, MCP, RUNNER, SAME_SESSION, JOB, ENGINE, WRAPPER = unallocatable_pids(8)

ACP_PIPE = "pipe:[1]"


def _runtime(record: dict[int, str] | None = None) -> types.SimpleNamespace:
    return types.SimpleNamespace(
        _pid=ROOT, _root_identity_holds=lambda: True, _tool_commands=record or {}
    )


class _Table:
    """A process table: ``pid -> ProcStat``, what each stdout is, and session members."""

    def __init__(self) -> None:
        self.stats: dict[int, ProcStat] = {}
        #: What ``/proc`` names as a process's stdout; no entry is one it will not name.
        self.stdout: dict[int, str] = {}
        self.alive: set[int] = set()
        #: Every process whose children were read, in order.
        self.asked: list[int] = []

    def add(self, pid: int, *, ppid: int, pgrp: int, session: int, start: int, state="S"):
        self.stats[pid] = ProcStat(
            state=state, ppid=ppid, pgrp=pgrp, session=session, start_ticks=start
        )
        self.alive.add(pid)

    def end(self, pid: int) -> None:
        self.stats.pop(pid, None)
        self.alive.discard(pid)

    def children(self, pid: int) -> list[int]:
        self.asked.append(pid)
        return [child for child, stat in self.stats.items() if stat.ppid == pid]

    def below(self, pid: int) -> list[int]:
        """Every process below *pid*."""
        direct = [child for child, stat in self.stats.items() if stat.ppid == pid]
        return direct + [low for child in direct for low in self.below(child)]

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
    return _new_table(monkeypatch)


def _new_table(monkeypatch) -> _Table:
    """A table that holds the root alone, and is what the module under test reads."""
    t = _Table()
    t.add(ROOT, ppid=1, pgrp=ROOT, session=ROOT, start=10)
    t.stdout[ROOT] = ACP_PIPE
    monkeypatch.setattr(tool_commands, "platform_compat", t.compat())
    monkeypatch.setattr(tool_commands, "_stdout_of", t.stdout.get)
    monkeypatch.setattr(tool_commands, "_direct_children", t.children)
    monkeypatch.setattr(tool_commands, "group_vouching_available", lambda: True)
    return t


def _started_by(table: _Table, engine: int) -> None:
    """A command, an MCP server with a runner it detached, and a helper, all of *engine*."""
    table.add(CMD, ppid=engine, pgrp=CMD, session=CMD, start=11)
    table.stdout[CMD] = "socket:[11]"
    # An MCP server writes to a pipe of its own, so the runner it detaches is not ours.
    table.add(MCP, ppid=engine, pgrp=ROOT, session=ROOT, start=12)
    table.stdout[MCP] = "pipe:[2]"
    table.add(RUNNER, ppid=MCP, pgrp=RUNNER, session=RUNNER, start=13)
    table.stdout[RUNNER] = "/dev/null"
    table.add(SAME_SESSION, ppid=engine, pgrp=ROOT, session=ROOT, start=14)
    table.stdout[SAME_SESSION] = "pipe:[3]"


def test_only_a_session_leader_the_engine_started_is_recorded(table):
    _started_by(table, ROOT)
    assert tool_commands.find_tool_commands(ROOT) == {CMD: "11"}


def test_the_engine_is_found_below_its_launcher_and_a_process_that_hides_its_stdout(table):
    # The launcher is the root. A wrapper in a user namespace of its own can refuse the
    # read of its stdout; the engine below it still writes to the root's pipe.
    table.add(WRAPPER, ppid=ROOT, pgrp=ROOT, session=ROOT, start=10)
    table.add(ENGINE, ppid=WRAPPER, pgrp=ROOT, session=ROOT, start=10)
    table.stdout[ENGINE] = ACP_PIPE
    _started_by(table, ENGINE)
    # What the wrapper itself starts has a parent that is not known to be the engine.
    table.add(JOB, ppid=WRAPPER, pgrp=JOB, session=JOB, start=15)
    table.stdout[JOB] = "/dev/null"
    assert tool_commands.find_tool_commands(ROOT) == {CMD: "11"}


def test_a_read_costs_what_the_engine_started_not_what_runs_below_it(table):
    table.add(ENGINE, ppid=ROOT, pgrp=ROOT, session=ROOT, start=10)
    table.stdout[ENGINE] = ACP_PIPE
    _started_by(table, ENGINE)
    table.add(JOB, ppid=CMD, pgrp=JOB, session=JOB, start=15)
    table.stdout[JOB] = "/dev/null"
    assert tool_commands.find_tool_commands(ROOT) == {CMD: "11"}
    # Neither the command nor the server is asked what it started.
    assert table.asked == [ROOT, ENGINE]


def test_a_command_caught_before_its_exec_lends_its_parent_no_commands(table, monkeypatch):
    """Between its fork and its exec a process still shows the engine's stdout."""
    table.add(CMD, ppid=ROOT, pgrp=CMD, session=CMD, start=11)
    table.add(JOB, ppid=CMD, pgrp=JOB, session=JOB, start=15)
    table.stdout.update({CMD: ACP_PIPE, JOB: "/dev/null"})

    def children(pid: int) -> list[int]:
        if pid == CMD:
            table.stdout[CMD] = "pipe:[9]"  # its exec is done by the time it is asked
        return table.children(pid)

    monkeypatch.setattr(tool_commands, "_direct_children", children)
    assert tool_commands.find_tool_commands(ROOT) == {CMD: "11"}


def test_no_root_pipe_records_nothing(table):
    _started_by(table, ROOT)
    table.stdout[ROOT] = "/dev/null"
    assert tool_commands.find_tool_commands(ROOT) == {}
    del table.stdout[ROOT]
    assert tool_commands.find_tool_commands(ROOT) == {}
    table.stdout[ROOT] = ACP_PIPE
    table.end(ROOT)
    assert tool_commands.find_tool_commands(ROOT) == {}


def _by_the_whole_tree(table: _Table) -> dict[int, str]:
    """The rule of the module's docstring, asked of every process below the root."""
    return {
        pid: str(table.stats[pid].start_ticks)
        for pid in table.below(ROOT)
        if table.stats[pid].session == pid
        and table.stdout.get(table.stats[pid].ppid or 0) == ACP_PIPE
    }


def _grow(table: _Table, rng: random.Random) -> None:
    """A random tree below the root.

    A process has its parent's stdout or one of its own, and either can be unreadable.
    """
    real = {ROOT: ACP_PIPE}
    for start, pid in enumerate(unallocatable_pids(25)[1:], start=20):
        parent = rng.choice(list(real)[-8:])
        own = rng.choice([f"pipe:[{start}]", f"socket:[{start}]", "/dev/null"])
        real[pid] = real[parent] if rng.random() < 0.5 else own
        if rng.random() < 0.85:
            table.stdout[pid] = real[pid]
        session = pid if rng.random() < 0.5 else table.stats[parent].session or ROOT
        table.add(pid, ppid=parent, pgrp=session, session=session, start=start)


def test_the_read_finds_what_a_walk_of_the_whole_tree_finds(monkeypatch):
    commands = 0
    for seed in range(200):
        table = _new_table(monkeypatch)
        _grow(table, random.Random(seed))
        expected = _by_the_whole_tree(table)
        assert tool_commands.find_tool_commands(ROOT) == expected, f"seed {seed}"
        commands += len(expected)
    assert commands > 500  # the trees hold commands to find


# ── the kernel takes a command before the engine ──


def _marking(monkeypatch, on_mark=lambda pid: None, refuses: int = 0) -> list[int]:
    """The processes :func:`tool_commands.prefer_for_oom` marks, each raised only once."""
    marked: list[int] = []

    def mark(path: str) -> bool | None:
        pid = int(path.removeprefix("/proc/").removesuffix("/oom_score_adj"))
        if pid == refuses:
            return None
        if pid in marked:
            return False
        marked.append(pid)
        on_mark(pid)
        return True

    monkeypatch.setattr(tool_commands, "_mark_for_oom", mark)
    return marked


def _read_and_mark(record: dict[int, str] | None = None, again: Collection[int] = ()):
    """The record after a read, and the commands marked after it."""
    kept, found = tool_commands._read_commands(_runtime(), ROOT, record or {})
    return kept, tool_commands._mark_commands(found, again)


def test_a_command_is_marked_with_all_below_it_and_nothing_else(table, monkeypatch):
    _started_by(table, ROOT)
    table.add(JOB, ppid=CMD, pgrp=JOB, session=CMD, start=15)
    monkeypatch.setattr(tool_commands, "_get_child_pids", table.below)

    def fork_late(pid: int) -> None:
        # Forked while the first pass ran: the next one finds it.
        if pid == JOB:
            table.add(WRAPPER, ppid=JOB, pgrp=JOB, session=CMD, start=16)

    marked = _marking(monkeypatch, fork_late)
    # One recorded before the job started is marked too.
    assert _read_and_mark({CMD: "11"}) == ({CMD: "11"}, {CMD})
    assert marked == [CMD, JOB, WRAPPER]


def test_a_marked_command_is_not_asked_what_it_started(table, monkeypatch):
    _started_by(table, ROOT)
    _marking(monkeypatch)
    below = MagicMock(return_value=[])
    monkeypatch.setattr(tool_commands, "_get_child_pids", below)
    for marked, again in (({CMD}, ()), (set(), ()), (set(), {JOB})):  # JOB: another one, gone
        assert _read_and_mark(again=again) == ({CMD: "11"}, marked)
    below.assert_called_once_with(CMD)


def test_what_a_command_that_refuses_the_mark_started_is_marked(table, monkeypatch):
    _started_by(table, ROOT)
    table.add(JOB, ppid=CMD, pgrp=CMD, session=CMD, start=15)
    monkeypatch.setattr(tool_commands, "_get_child_pids", table.below)
    marked = _marking(monkeypatch, refuses=CMD)  # ``sudo -u``: the child runs as us
    assert _read_and_mark() == ({CMD: "11"}, {CMD})
    assert marked == [JOB]


def test_a_fork_under_way_at_the_mark_is_marked_by_a_follow_up(table, monkeypatch):
    _started_by(table, ROOT)
    marked = _marking(monkeypatch)
    monkeypatch.setattr(tool_commands, "_get_child_pids", table.below)
    _, fresh = _read_and_mark()
    assert marked == [CMD]
    table.add(JOB, ppid=CMD, pgrp=JOB, session=CMD, start=15)  # listed only now
    _, fresh = _read_and_mark({CMD: "11"}, again=fresh)
    assert marked == [CMD, JOB]
    # It found one, so the next follow-up looks too; that one finds nothing and is the last.
    assert fresh == {CMD}
    _, fresh = _read_and_mark({CMD: "11"}, again=fresh)
    assert fresh == set()


def test_a_pid_that_changed_hands_since_the_read_is_not_marked(table, monkeypatch):
    table.add(CMD, ppid=1, pgrp=CMD, session=CMD, start=99)
    marked = _marking(monkeypatch)
    assert tool_commands._mark_commands({CMD: "11", JOB: "15"}, {CMD}) == set()
    assert marked == []


def test_a_recorded_command_the_engine_no_longer_shows_is_kept_while_it_runs(table):
    table.add(CMD, ppid=ROOT, pgrp=CMD, session=CMD, start=11)
    table.add(JOB, ppid=1, pgrp=JOB, session=JOB, start=15)
    read = tool_commands._read_commands(_runtime(), ROOT, {JOB: "15", RUNNER: "13"})
    assert read == ({JOB: "15", CMD: "11"}, {CMD: "11"})


@pytest.mark.parametrize("proofs", [[False], [True, False]])
def test_a_root_that_is_not_ours_on_both_sides_of_the_read_answers_nothing(table, proofs):
    _started_by(table, ROOT)
    answers = iter(proofs)
    runtime = types.SimpleNamespace(_root_identity_holds=lambda: next(answers))
    assert tool_commands._read_commands(runtime, ROOT, {}) is None
    assert list(answers) == []


def test_a_mark_is_written_once_and_a_gone_process_is_passed_over(tmp_path):
    score = tmp_path / "oom_score_adj"
    score.write_text("0\n")
    assert tool_commands._mark_for_oom(str(score)) is True
    assert score.read_text().startswith("1000")
    assert tool_commands._mark_for_oom(str(score)) is False
    assert tool_commands._mark_for_oom(str(tmp_path / "gone")) is None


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


def test_a_pid_with_no_fd_table_has_no_stdout():
    assert tool_commands._stdout_of(ROOT) is None


@pytest.mark.asyncio
async def test_a_capture_publishes_what_the_read_found_or_leaves_the_record(monkeypatch):
    asked: list[tuple[int, dict[int, str]]] = []
    answers = iter([({JOB: "15", CMD: "11"}, {CMD: "11"}), ({JOB: "15"}, {}), None])
    marking = MagicMock(return_value={CMD})

    def read(runtime, root, record):
        asked.append((root, record))
        return next(answers)

    monkeypatch.setattr(tool_commands, "_read_commands", read)
    monkeypatch.setattr(tool_commands, "_mark_commands", marking)
    runtime = _runtime({JOB: "15", RUNNER: "99"})
    marked = await finished(tool_commands._capture(runtime, True, again={CMD}), "the capture")
    assert marked == {CMD}
    assert runtime._tool_commands == {JOB: "15", CMD: "11"}
    for _ in range(2):  # one that finds no command, and one whose root is not ours
        assert await finished(tool_commands._capture(runtime, True), "the capture") == set()
        assert runtime._tool_commands == {JOB: "15"}
    assert asked == [
        (ROOT, {JOB: "15", RUNNER: "99"}),
        (ROOT, {JOB: "15", CMD: "11"}),
        (ROOT, {JOB: "15"}),
    ]
    marking.assert_called_once_with({CMD: "11"}, {CMD})

    unstarted = types.SimpleNamespace(_pid=None)
    assert await finished(tool_commands._capture(unstarted, False), "the capture") == set()
    assert len(asked) == 3


@pytest.mark.asyncio
async def test_an_engine_that_dies_during_the_marks_has_its_new_command_ended(monkeypatch):
    marking, release = threading.Event(), threading.Event()

    def mark(found, again) -> set[int]:
        marking.set()
        assert release.wait(30)
        return set(found)

    ends = MagicMock(return_value=([CMD], {}))
    monkeypatch.setattr(tool_commands, "_read_commands", lambda *args: ({CMD: "11"}, {CMD: "11"}))
    monkeypatch.setattr(tool_commands, "_mark_commands", mark)
    monkeypatch.setattr(tool_commands, "end_tool_commands_sync", ends)
    runtime = _runtime()
    runtime._tool_command_scan = asyncio.ensure_future(tool_commands._capture(runtime, True))
    try:
        await async_wait_until(marking.is_set)
        await finished(tool_commands.end_tool_commands(runtime, ROOT, "i"), "the end")
    finally:
        release.set()
    ends.assert_called_once_with({CMD: "11"}, "i")


@pytest.mark.asyncio
async def test_a_read_does_not_wait_for_a_clean_up(monkeypatch):
    """Neither for the end of what dead engines left, nor for a sweep."""
    monkeypatch.setattr(tool_commands, "_read_commands", lambda *args: ({CMD: "11"}, {CMD: "11"}))
    await finished(tool_commands.read_pool(), "the pool")
    cleaned_up = threading.Event()
    held = [
        pool.submit(cleaned_up.wait, 30)
        for pool in (executors.subprocess_executor(), executors.maintenance_executor())
        for _ in range(pool._max_workers)
    ]
    try:
        runtime = _runtime()
        await finished(tool_commands._capture(runtime, False), "the capture")
        assert not any(worker.done() for worker in held), "the capture waited for a clean-up"
        assert runtime._tool_commands == {CMD: "11"}
    finally:
        cleaned_up.set()
        for worker in held:
            worker.result(30)


@pytest.mark.asyncio
async def test_a_job_that_says_it_runs_ends_the_wait_before_a_read(monkeypatch):
    monkeypatch.setattr(tool_commands, "_SETTLE_SECS", 3600.0)  # flake-ok: never elapses
    monkeypatch.setattr(tool_commands, "note_tool_call", lambda rt: None)
    runtime = types.SimpleNamespace()
    waiting = asyncio.ensure_future(tool_commands._settled(runtime))
    runs = {"method": "_kiro/job/update", "params": {"id": "j1", "status": "running"}}
    tool_commands.note_frame(runtime, runs)
    await finished(waiting, "the wait before the read")


@pytest.mark.asyncio
async def test_the_frames_of_a_step_share_a_read_and_a_later_one_is_read_too(monkeypatch):
    """Every read comes after a wait of its own, and no frame goes unread."""
    waits = 0
    captures: list[int] = []  # how many waits came before each read
    last = asyncio.Event()
    runtime = types.SimpleNamespace()

    async def capture(rt, mark) -> set[int]:
        captures.append(waits)
        if len(captures) < 3:
            tool_commands.note_tool_call(rt)  # its command may start behind this read
        else:
            last.set()
        return set()

    async def settled(rt) -> None:
        nonlocal waits
        waits += 1
        for _ in range(5):  # the other frames of the step: one read covers them
            tool_commands.note_tool_call(runtime)

    monkeypatch.setattr(tool_commands, "platform_compat", types.SimpleNamespace(IS_LINUX=True))
    # The follow-up timer cannot supply a read inside the test's bound: only a frame can.
    monkeypatch.setattr(tool_commands, "_FOLLOW_UPS_SECS", (3600.0,))  # flake-ok: never elapses
    monkeypatch.setattr(tool_commands, "_capture", capture)
    monkeypatch.setattr(tool_commands, "_settled", settled)
    tool_commands.note_tool_call(runtime)
    scan = runtime._tool_command_scan
    try:
        await await_until(last, what="the read after the last frame")
    finally:
        await finished(tool_commands.drop_tool_commands(runtime), "the drop")
    assert scan.done()
    assert captures == [1, 2, 3]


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
