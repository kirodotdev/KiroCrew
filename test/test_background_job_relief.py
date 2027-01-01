"""Which KAS background job goes when memory runs out: the pick, the mark, the stop."""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import os
import struct
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import (
    platform_compat,
    platform_compat_winproc,
    session_memory_guard_hold,
)
from kiro_crew.agent_sdk import background_job_moves, background_settle
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_job_relief as relief
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.platform_compat_proctable import DarwinProcessFacts, ProcStat
from kiro_crew.session_memory_guard import TREE_FLOOR_MB

LOW = "Host memory was critically low (~1.4 GB free)"
#: A job's ``startedAt`` in these tests, and the same moment in epoch seconds.
START = "2026-12-16T10:00:00.000Z"
AT = relief._epoch(START) or 0.0


def _iso(offset: float) -> str:
    """*offset* seconds (under an hour) after :data:`START`."""
    return f"2026-12-16T10:{int(offset // 60):02d}:{offset % 60:06.3f}Z"


def _job(job_id: str, offset: float = 0.0) -> bt.BackgroundTask:
    return bt.BackgroundTask(
        id=job_id, backend=bt.BACKEND_KAS, started_at=_iso(offset), tool_call_id=f"call-{job_id}"
    )


# ── which job a process group belongs to ──


def test_a_moved_job_is_matched_to_the_process_that_started_a_minute_before_it():
    # KAS moved ``moved`` at 60 s, so its process is a minute older than its start.
    moved, started = _job("moved", 60.0), _job("started", 600.0)
    groups = [(AT + 0.2, 1024, 1024), (AT + 600.3, 10, 10)]
    assert relief.job_sizes([moved, started], groups) == [1024, 10]
    assert relief.heaviest_job([started, moved], groups, 0) is moved


def test_a_command_that_started_at_another_moment_is_no_jobs():
    # 30 s before the job, and 20 s after it: some foreground command, not this job.
    job = _job("job", 60.0)
    assert relief.job_sizes([job], [(AT + 30.0, 4096), (AT + 80.0, 4096)]) == [None]
    assert relief.heaviest_job([job], [(AT + 30.0, 4096, 4096)], 0) is None
    assert relief.job_sizes([bt.BackgroundTask(id="x", backend=bt.BACKEND_KAS)], [(AT, 1)]) == [
        None
    ]


def test_a_command_no_job_matched_one_to_one_is_no_jobs():
    # Each job's own command, and a foreground one between them.
    first, second = _job("first", 0.0), _job("second", 3.0)
    groups = [(AT + 0.1, 5), (AT + 1.0, 300), (AT + 3.1, 40)]
    assert relief.job_sizes([first, second], groups) == [5, 40]


def test_jobs_started_together_each_keep_one_group():
    # Two calls of one turn, one of them moved a minute later: both processes are as near
    # to either job, and neither job may take both.
    started, moved = _job("started", 0.0), _job("moved", 60.0)
    sizes = relief.job_sizes([started, moved], [(AT + 0.01, 300), (AT + 0.02, 300)])
    assert sizes == [300, 300]


def test_a_job_a_person_moved_to_the_background_matches_its_own_command():
    # Moved by hand at 30 s: its command began at 0 s, and a foreground one at 32 s.
    moved = bt.BackgroundTask(
        id="moved", backend=bt.BACKEND_KAS, started_at=_iso(30.0), tool_call_id="call-1"
    )
    groups = [(AT + 0.1, 2048), (AT + 32.0, 3072)]
    assert relief.job_sizes([moved], groups) == [3072]  # the foreground command's memory
    background_job_moves.note(bt.STORE, "call-1", background_job_moves.Move(AT, AT + 30.0))
    assert relief.job_start(moved) == AT
    assert relief.job_sizes([moved], groups) == [2048]
    assert relief.job_sizes([moved], groups[1:]) == [None]  # its command is gone
    # Its start was not seen.
    background_job_moves.note(bt.STORE, "call-1", background_job_moves.Move(None, AT + 30.0))
    assert relief.job_start(moved) is None
    assert relief.job_sizes([moved], groups) == [None]


def _asked(
    starts: list[float | None], groups: list[float], asked: list[float | None]
) -> dict[int, int]:
    return relief.match_groups(starts, groups, asked=asked)


def test_a_job_moved_by_hand_never_matches_the_command_that_followed_the_move():
    # Moved 3 s in: KAS then starts the step's next command in the foreground.
    assert _asked([AT], [AT + 0.1, AT + 3.1], [AT + 3.0]) == {0: 0}
    # The job's own command is gone, and its end has not reached Kiro Crew yet.
    assert _asked([AT], [AT + 3.1], [AT + 3.0]) == {}
    # Nor when a job started a minute later is nearer to the moved job's command.
    groups = [AT + 0.1, AT + 3.1, AT + 60.2]
    assert _asked([AT, AT + 60.0], groups, [AT + 3.0, None]) == {0: 0, 2: 1}


def test_a_job_moved_by_hand_never_takes_the_command_of_a_job_started_nearer_to_it():
    # The moved job's own command is gone, and its end has not reached Kiro Crew yet.
    assert _asked([AT, AT + 2.0], [AT + 2.1], [AT + 30.0, None]) == {0: 1}
    # Nor does it push that job onto the foreground command that followed the move.
    assert _asked([AT, AT + 1.0], [AT + 1.1, AT + 3.1], [AT + 3.0, None]) == {0: 1}
    # The other way round: the job that is gone does not take the moved job's command.
    assert _asked([AT, AT + 2.0], [AT + 0.1], [AT + 30.0, None]) == {0: 0}


def test_a_job_moved_by_hand_matches_no_command_when_two_fit():
    # A command of another chat on the same engine began beside it, before the move.
    assert _asked([AT], [AT + 0.1, AT + 1.1], [AT + 12.0]) == {}
    # Even when that one is a job's.
    assert _asked([AT, AT + 1.0], [AT + 0.1, AT + 1.1], [AT + 12.0, None]) == {1: 1}
    # Both moved: which is which is not known.
    assert _asked([AT, AT], [AT + 0.1, AT + 0.2], [AT + 9.0, AT + 9.0]) == {}
    assert _asked([AT, AT], [AT + 0.1], [AT + 9.0, AT + 9.0]) == {}


def test_a_job_moved_by_hand_never_matches_a_command_from_a_minute_before():
    # Only KAS's own move comes a minute after its command began.
    assert _asked([AT + 60.0], [AT], [None]) == {0: 0}
    assert _asked([AT + 60.0], [AT], [AT + 70.0]) == {}


def test_a_job_moved_by_hand_soon_after_its_command_keeps_its_size():
    # A steer moved a 2 GiB command 2 s after it began; a 100 MiB job runs beside it.
    moved = bt.BackgroundTask(
        id="moved", backend=bt.BACKEND_KAS, started_at=_iso(2.0), tool_call_id="call-1"
    )
    small = _job("small", 600.0)
    background_job_moves.note(bt.STORE, "call-1", background_job_moves.Move(AT, AT + 2.0))
    groups = [(AT + 0.1, 2048, 2048), (AT + 600.1, 100, 100)]
    assert relief.job_sizes([small, moved], groups) == [100, 2048]
    assert relief.heaviest_job([small, moved], groups, 0) is moved


def test_a_job_whose_call_is_not_named_yet_matches_no_command():
    # ``_kiro/job/update`` names the job; its call's card comes right after.
    job = bt.BackgroundTask(id="job", backend=bt.BACKEND_KAS, started_at=_iso(0.0))
    groups = [(AT + 0.1, 2048)]
    assert relief.job_start(job) is None
    assert relief.job_sizes([job], groups) == [None]
    job.tool_call_id = "call-job"
    assert relief.job_sizes([job], groups) == [2048]


def test_a_foreground_command_beside_a_small_job_is_counted_for_no_job():
    # A 100 MiB job, a 3 GiB foreground command two seconds later, and a 2 GiB job.
    small, big = _job("small", 0.0), _job("big", 60.0 * 5)
    groups = [(AT + 0.1, 100, 100), (AT + 2.0, 3072, 3072), (AT + 300.1, 2048, 2048)]
    assert relief.job_sizes([small, big], groups) == [100, 2048]
    assert relief.heaviest_job([small, big], groups, 0) is big


@pytest.mark.parametrize("by_hand", [False, True], ids=["by-kas", "by-hand"])
def test_the_engines_own_limit_stops_the_heavy_moved_job_not_the_oldest(monkeypatch, by_hand):
    # The heavy command began at 240 s. KAS moved it a minute later, or a person did
    # after 20 s; either way the move is the start KAS names.
    if by_hand:
        move = background_job_moves.Move(AT + 240.2, AT + 260.0)
        background_job_moves.note(bt.STORE, "call-moved", move)
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, _sid, task, _r, _n: stopped.append(task.id) or True
    )
    groups = [(AT + 0.4, 10, 10), (AT + 240.3, 1024, 1024)]
    monkeypatch.setattr(relief, "job_groups", lambda _pid: groups)
    for job_id, offset in (("small", 0.0), ("moved", 260.0 if by_hand else 300.0)):
        bt.STORE.upsert(
            "sid-1",
            bt.BACKEND_KAS,
            job_id,
            status=bt.STATUS_RUNNING,
            started_at=_iso(offset),
            tool_call_id=f"call-{job_id}",
        )
    bt.STORE.bind("sid-1", "dashboard:chat-1", None)
    state = SimpleNamespace(_background_tasks=set())

    async def scenario() -> None:
        assert dash_bt._rss_relief(state)("dashboard:chat-1", 4200, 4096, 4242) is True
        await asyncio.gather(*list(state._background_tasks))

    asyncio.run(scenario())
    assert stopped == ["moved"]


# ── which job the engine's own limit stops, over its ticks ──


def _largest_resident(jobs: list[tuple[int, int]], _over_mb: int) -> int:
    """The pick that goes by the resident total's own measure alone."""
    return max(range(len(jobs)), key=lambda i: jobs[i][0])


def _heaviest(jobs: list[tuple[int, int]], over_mb: int) -> int:
    """:func:`relief.heaviest_job` for ``(resident, held)`` *jobs*, five minutes apart."""
    running = [_job(str(i), 300.0 * i) for i in range(len(jobs))]
    groups = [(AT + 300.0 * i, resident, held) for i, (resident, held) in enumerate(jobs)]
    picked = relief.heaviest_job(running, groups, over_mb)
    assert picked is not None
    return int(picked.id)


def _ticks(pick: Any, jobs: list[tuple[int, int]], engine_mb: int, limit: int) -> list[Any]:
    """The jobs stopped, in order, one a tick while the resident total is over *limit*."""
    left, stopped = list(jobs), []
    while left and (over := engine_mb + sum(mb for mb, _held in left) - limit) > 0:
        stopped.append(left.pop(pick(left, over)))
    return stopped


#: Two jobs as measured, ``(resident, held)``, on an engine of 15 MiB; and one of the size
#: four of which ran beside the forked one.
FORKED, PRIVATE, SMALL = (1194, 197), (612, 604), (262, 254)


@pytest.mark.parametrize(
    "jobs, limit, stopped",
    [
        ([FORKED, PRIVATE], 1000, [FORKED]),  # only the forked job's stop is enough
        ([FORKED, PRIVATE], 1208, [FORKED]),  # the private one is 1 MiB short
        ([FORKED, PRIVATE], 1209, [PRIVATE]),  # and here covers the overshoot exactly
        ([FORKED, PRIVATE], 1300, [PRIVATE]),
        ([FORKED, *[SMALL] * 4], 1200, [FORKED]),  # by held memory alone, all five stop
        ([PRIVATE, FORKED], 500, [FORKED, PRIVATE]),  # no stop is enough alone
        ([(700, 604), (900, 604)], 1500, [(900, 604)]),  # the same MiB held: the larger reading
    ],
)
def test_the_job_holding_the_most_is_stopped_when_that_alone_is_enough(jobs, limit, stopped):
    assert _ticks(_heaviest, jobs, 15, limit) == stopped
    assert len(stopped) == len(_ticks(_largest_resident, jobs, 15, limit))


def test_steady_jobs_are_never_stopped_in_greater_number_nor_for_less_held_memory(seeded_rng):
    rng, held_more, took_several = seeded_rng, 0, 0
    for _ in range(400):
        jobs, unread = [], False
        for _job_no in range(rng.randint(2, 8)):
            held = rng.randint(20, 1500)
            resident = int(held * rng.choice([1, 1, 1, 1.3, 2, 4, 6]))
            if rng.random() < 0.05:  # its PSS cannot be read
                held, unread = resident, True
            jobs.append((resident, held))
        engine_mb = rng.randint(200, 1500)
        limit = rng.randint(engine_mb, engine_mb + sum(mb for mb, _held in jobs))
        ours = _ticks(_heaviest, jobs, engine_mb, limit)
        largest = _ticks(_largest_resident, jobs, engine_mb, limit)
        assert len(ours) <= len(largest), (jobs, engine_mb, limit)
        gain = sum(held for _mb, held in ours) - sum(held for _mb, held in largest)
        # Held memory is compared as PSS; a resident size standing in for one is not comparable.
        assert unread or gain >= 0, (jobs, engine_mb, limit)
        held_more += not unread and gain > 0
        took_several += len(ours) > 1
    assert held_more and took_several  # the sets reach both branches of the rule


# ── one job stopped at critical host memory ──


class _Host:
    """Chats with jobs on engines, a clock, and what each engine's groups measure."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.now = 1000.0
        self.asked: list[str] = []
        self.rows: list[str] = []
        self.metas: list[Any] = []
        self.answer: Any = {"jobs": []}
        self.groups: dict[int, list[tuple[float, int]]] = {}
        self.pids: dict[str, int] = {}
        #: What the guard reads for the live sessions: (ACP session id, runtime, pid).
        self.engines: list[tuple[str, Any, int]] = []
        self.count = 0
        self.stopping = False
        self.state = SimpleNamespace(
            _slots={},
            _background_tasks=set(),
            broadcast_ws=lambda *_a: None,
            sessions=SimpleNamespace(get_provider=self._provider),
        )
        self.relieve = relief.job_relief(self.state, clock=lambda: self.now)

        async def cancel(_provider: Any, task_id: str) -> Any:
            self.asked.append(task_id)
            return self.answer

        # This stop runs off macOS: on a Mac the swap watch is the one that stops a job.
        monkeypatch.setattr(platform_compat, "IS_MACOS", False)
        monkeypatch.setattr(dash_bt, "cancel_job", cancel)
        sizes = lambda pid: [(at, mb, mb) for at, mb in self.groups.get(pid, ())]  # noqa: E731
        monkeypatch.setattr(relief, "job_groups", sizes)
        monkeypatch.setattr(dash_bt, "_notice", self._notice)
        monkeypatch.setattr(
            session_memory_guard_hold, "session_engines", lambda _manager: list(self.engines)
        )

    def _notice(self, _state: Any, _slot: str, text: str, meta: Any = None) -> None:
        self.rows.append(text)
        self.metas.append(meta)

    def _provider(self, session_key: str) -> Any:
        return SimpleNamespace(_client=SimpleNamespace()) if session_key in self.pids else None

    def chat(self, sid: str, pid: int) -> None:
        slot = SimpleNamespace(key=sid, agent="kirocrew", linked_session_key="")
        self.state._slots[sid] = slot
        reg = dash_bt._registry(self.state)
        reg["slot_by_sid"][sid] = sid
        reg["sid_by_slot"][sid] = sid
        from kiro_crew.dashboard.chat_utils_slots import effective_session_key

        self.pids[effective_session_key(slot)] = pid
        self.engines.append((sid, None, pid))

    def job(self, sid: str, pid: int, job_id: str, mb: int | None) -> None:
        """A running job; each starts 10 s after the one before. *mb* None: not measured."""
        offset = 10.0 * self.count
        self.count += 1
        bt.STORE.upsert(
            sid,
            bt.BACKEND_KAS,
            job_id,
            status=bt.STATUS_RUNNING,
            started_at=_iso(offset),
            tool_call_id=f"call-{job_id}",
        )
        if mb is not None:
            self.groups.setdefault(pid, []).append((AT + offset + 0.1, mb))

    def relieved(self) -> list[str]:
        """One relief; the jobs KAS was asked to stop."""
        before = len(self.asked)

        async def scenario() -> None:
            self.stopping = await self.relieve(LOW)
            await asyncio.gather(*list(self.state._background_tasks))

        asyncio.run(scenario())
        return self.asked[before:]


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> _Host:
    return _Host(monkeypatch)


def test_twenty_small_jobs_stop_one_at_a_time_heaviest_first(host: _Host):
    # Each is under the guard's floor for a tree; together they hold 8 GB on two engines.
    host.chat("a", 100)
    host.chat("b", 200)
    for n in range(20):
        sid, pid = ("a", 100) if n % 2 else ("b", 200)
        host.job(sid, pid, f"j{n}", 400 + n)
    assert all(mb < TREE_FLOOR_MB for found in host.groups.values() for _at, mb in found)

    assert host.relieved() == ["j19"]
    assert host.rows == [
        f'⚠ {LOW}, so Kiro Crew is stopping the background job "j19" in this chat. '
        "It was one of the background jobs using the most memory (419 MB)."
    ]
    # The dashboard draws the row from its token, in the reader's language.
    assert host.metas == [
        {
            "kind": "background_job_stop",
            "notice": "background_job_memory_stopped",
            "notice_args": {"description": "j19", "mb": 419},
        }
    ]
    task = bt.STORE.get("a", "j19")
    assert task is not None and task.stop_reason == bt.STOP_MEMORY_WATCHDOG
    host.now += relief.RELIEF_GAP_SECS - 0.1
    assert host.relieved() == []  # the first one is still giving its memory back
    assert host.stopping is True  # so the guard does not log that nothing was stopped
    host.now += 0.1
    assert host.relieved() == ["j18"]  # never the one already stopping


def test_jobs_that_together_hold_less_than_the_floor_are_left_alone(host: _Host):
    host.chat("a", 100)
    for n in range(5):
        host.job("a", 100, f"j{n}", 100)
    assert host.relieved() == []
    assert host.stopping is False
    host.job("a", 100, "last", 12)  # 512 MB together: the floor itself counts
    assert host.relieved() == ["j0"]


def test_a_job_that_could_not_be_measured_is_never_stopped(host: _Host):
    host.chat("a", 100)
    host.job("a", 100, "unmeasured", None)
    host.groups[100] = [(AT + 3000.0, 9000)]  # some other command of this engine
    assert host.relieved() == []
    host.job("a", 100, "measured", 600)
    assert host.relieved() == ["measured"]


def test_a_job_that_ended_while_it_was_measured_is_not_asked_to_stop(host: _Host, monkeypatch):
    host.chat("a", 100)
    host.job("a", 100, "ended", 900)
    host.job("a", 100, "left", 600)
    measure = relief.job_groups

    def and_one_ends(pid: int) -> list[tuple[float, int]]:
        bt.STORE.upsert("a", bt.BACKEND_KAS, "ended", status=bt.STATUS_COMPLETED)
        return measure(pid)

    monkeypatch.setattr(relief, "job_groups", and_one_ends)
    assert host.relieved() == ["left"]


def test_a_refused_stop_is_told_and_the_next_pass_asks_another_job(host: _Host):
    host.chat("a", 100)
    host.job("a", 100, "refused", 900)
    host.job("a", 100, "next", 600)
    host.answer = None
    assert host.relieved() == ["refused"]
    assert len(host.rows) == 2 and "could not stop" in host.rows[1]
    host.now += relief.RELIEF_GAP_SECS
    host.answer = {"jobs": []}
    assert host.relieved() == ["next"]


def test_the_memory_of_a_job_that_cannot_be_stopped_is_no_reason_to_stop_a_small_one(host: _Host):
    host.chat("a", 100)
    host.job("a", 100, "stuck", 9000)
    host.job("a", 100, "small", 50)
    stuck = bt.STORE.get("a", "stuck")
    assert stuck is not None
    stuck.stop_failed = True
    assert host.relieved() == []


def test_a_runs_job_on_the_engine_of_a_live_session_is_reached(host: _Host, monkeypatch):
    # A ``spawn_run`` run has no chat slot and no session of its own; the run holds its
    # provider, which runs on the engine of the chat that started it.
    engine = object()
    host.engines.append(("parent", engine, 300))
    provider = SimpleNamespace(_client=SimpleNamespace(_runtime=engine))
    monkeypatch.setattr(
        background_settle, "provider_for_session", lambda sid: provider if sid == "run" else None
    )
    host.job("run", 300, "server", 700)
    host.job("gone", 400, "no-provider", 800)
    assert host.relieved() == ["server"]


def test_a_subagents_job_on_its_parents_companion_runtime_is_reached(host: _Host, monkeypatch):
    # A companion runtime is held by no session entry, so the guard lists it with no id.
    companion = object()
    host.engines.append(("", companion, 600))
    provider = SimpleNamespace(_client=SimpleNamespace(_runtime=companion))
    monkeypatch.setattr(
        background_settle, "provider_for_session", lambda sid: provider if sid == "sub" else None
    )
    host.job("sub", 600, "worker", 900)
    assert host.relieved() == ["worker"]


def test_a_claude_task_is_never_stopped(host: _Host):
    host.chat("a", 100)
    bt.STORE.upsert("a", bt.BACKEND_CLAUDE, "claude", status=bt.STATUS_RUNNING, started_at=START)
    host.groups[100] = [(AT, 4000)]
    assert host.relieved() == []


def test_a_session_with_no_chat_slot_is_found_by_the_guards_own_reading(host: _Host):
    # A native Slack thread's session has no dashboard slot; the guard reads its engine.
    host.engines.append(("slack-thread", None, 500))
    engine_of = relief._engines(host.state)
    assert engine_of("slack-thread") == 500
    assert engine_of("unknown") == 0


def test_a_job_the_stop_cannot_reach_is_not_chosen(host: _Host):
    # The engine of a session bound to no key is found, but the stop has no provider to ask.
    host.chat("a", 100)
    host.engines.append(("slack-thread", None, 500))
    host.job("slack-thread", 500, "big", 4000)
    host.job("a", 100, "small", 900)
    assert host.relieved() == ["small"]


def test_a_native_slack_threads_job_is_the_one_stopped_when_it_holds_the_most(
    host: _Host, monkeypatch
):
    key, provider = "slack:1795569220.916459", SimpleNamespace(_client=None)
    host.chat("a", 100)
    host.job("a", 100, "small", 100)
    host.engines.append(("slack-thread", None, 500))
    host.job("slack-thread", 500, "big", 4000)
    bt.STORE.bind("slack-thread", key, None)  # what ``slack.wake_turns.watch`` binds
    monkeypatch.setattr(
        host.state.sessions, "get_provider", lambda k: provider if k == key else host._provider(k)
    )
    monkeypatch.setattr(
        bt,
        "provider_session",
        lambda p: ("slack-thread", bt.BACKEND_KAS) if p is provider else ("", ""),
    )
    assert host.relieved() == ["big"]


def test_a_job_the_stop_cannot_reach_still_counts_toward_the_floor(host: _Host):
    # 400 + 300 MB fill the host together, though only the 300 MB job can be stopped.
    host.chat("a", 100)
    host.engines.append(("slack-thread", None, 500))
    host.job("slack-thread", 500, "thread", 400)
    host.job("a", 100, "dashboard", 300)
    assert host.relieved() == ["dashboard"]


def test_no_job_is_stopped_when_none_the_stop_can_reach_is_measured(host: _Host):
    host.engines.append(("slack-thread", None, 500))
    host.job("slack-thread", 500, "thread", 4000)
    assert host.relieved() == []


def test_the_guards_reading_names_each_sessions_engine():
    shared = object()
    sessions = [
        (
            "dashboard:a",
            100,
            SimpleNamespace(
                provider=SimpleNamespace(
                    client=SimpleNamespace(session_id="acp-a", _runtime=shared)
                )
            ),
        ),
        ("dashboard:b", 200, SimpleNamespace(provider=SimpleNamespace(client=SimpleNamespace()))),
    ]
    companion = object()
    boundary = SimpleNamespace(session_runtime_pids=lambda: sessions)
    manager = SimpleNamespace(
        _cleanup_boundary=lambda: boundary, _companion_runtimes=lambda: [(companion, 300)]
    )
    assert session_memory_guard_hold.session_engines(manager) == [
        ("acp-a", shared, 100),
        ("", None, 200),
        ("", companion, 300),
    ]


def test_an_engine_only_a_subagents_claim_holds_is_one_the_guard_reads():
    """With the principal's session gone, the claim alone names the process."""
    from kiro_crew import runtime_ownership as ro

    class _Engine:
        pid = 4242

        def is_alive(self) -> bool:
            return True

    held = _Engine()
    boundary = SimpleNamespace(session_runtime_pids=lambda: [])
    manager = SimpleNamespace(_cleanup_boundary=lambda: boundary, _companion_runtimes=lambda: [])
    ro._reset_for_tests()
    try:
        handle = ro.claim_runtime_tenancy(held, holder="subagent:x", session_key="sub-1")
        assert session_memory_guard_hold.session_engines(manager) == [("", held, 4242)]
        ro.release_runtime_tenancy(handle)
        assert session_memory_guard_hold.session_engines(manager) == []
    finally:
        ro._reset_for_tests()


def test_engines_that_cannot_be_read_are_none(monkeypatch):
    def broken(_manager: Any) -> Any:
        raise RuntimeError("no sessions")

    monkeypatch.setattr(session_memory_guard_hold, "session_engines", broken)
    assert relief._engines(SimpleNamespace(sessions=object()))("sid") == 0
    assert relief._engines(SimpleNamespace())("sid") == 0


def test_a_stop_row_carries_its_notice_token_beside_its_kind(monkeypatch):
    from kiro_crew.dashboard import state as dash_state

    rows: list[tuple[str, dict]] = []

    def append(_state: Any, _slot: Any, role: str, text: str, _css: str, meta: dict) -> None:
        rows.append((text, meta))

    monkeypatch.setattr(dash_state, "append_and_surface", append)
    state = SimpleNamespace(_slots={"s": SimpleNamespace()})
    dash_bt._notice(state, "s", "stopped", {"notice": "background_job_memory_stopped"})
    dash_bt._notice(state, "s", "plain")
    kind = dash_bt.NOTICE_KIND
    assert rows == [
        ("stopped", {"kind": kind, "notice": "background_job_memory_stopped"}),
        ("plain", {"kind": kind}),
    ]


def test_install_gives_the_guard_the_relief_and_uninstall_takes_it_back():
    sessions = SimpleNamespace(memory_guard_job_relief=None)
    dash_bt.install(SimpleNamespace(sessions=sessions))
    try:
        assert callable(sessions.memory_guard_job_relief)
    finally:
        dash_bt.uninstall()
    assert sessions.memory_guard_job_relief is None


# ── what a job holds, read from the host ──


def _linux_tree(monkeypatch: pytest.MonkeyPatch, stats: dict[int, Any], tree: dict) -> None:
    from kiro_crew import session_pid

    monkeypatch.setattr(platform_compat, "IS_LINUX", True)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    monkeypatch.setattr(platform_compat, "read_proc_stat", stats.get)
    monkeypatch.setattr(session_pid, "_build_child_map", lambda: tree)


def _linux_sizes(
    monkeypatch: pytest.MonkeyPatch, resident: dict[int, int], pss: dict[int, float]
) -> None:
    """Each process's MiB by both readers. One *pss* leaves out has no ``smaps_rollup`` to
    read, and one *resident* leaves out as well is gone."""
    from kiro_crew import session_pid

    mib = (1024 * 1024) // session_pid._PAGE_SIZE
    monkeypatch.setattr(session_pid, "_read_rss_pages", lambda pid: resident.get(pid, 0) * mib)
    share = lambda pid: int(pss[pid] * 1024) if pid in pss else -1  # noqa: E731
    monkeypatch.setattr(platform_compat, "_proc_pss_kb", share)


def _linux_starts(monkeypatch: pytest.MonkeyPatch) -> None:
    """A process's ``start_ticks`` are the seconds after :data:`AT` it started."""
    monkeypatch.setattr(platform_compat, "boottime_now", lambda: 0.0)
    age = lambda ticks, now=None: 3000.0 - ticks  # noqa: E731
    monkeypatch.setattr(platform_compat, "process_age_secs", age)  # flake-ok: a fixed age
    monkeypatch.setattr(relief, "time", SimpleNamespace(time=lambda: AT + 3000.0))


@pytest.mark.parametrize("over_mb, victim", [(612, "private"), (613, "forked")])
def test_the_engine_limit_stops_the_linux_job_holding_the_memory_not_a_forked_one(
    monkeypatch, over_mb, victim
):
    # ``forked`` is a root and five children sharing one 192 MiB buffer: 1194 MiB
    # resident, 198 held. ``private`` is one process with 604 MiB of its own, and its 612
    # resident are enough until the engine is 613 over its limit.
    forked = range(201, 207)
    stats = {pid: ProcStat(pgrp=201, start_ticks=0) for pid in forked}
    stats |= {100: ProcStat(pgrp=100, start_ticks=0), 301: ProcStat(pgrp=301, start_ticks=300)}
    _linux_tree(monkeypatch, stats, {100: [201, 301], 201: list(forked[1:])})
    _linux_starts(monkeypatch)
    resident, pss = dict.fromkeys(forked, 199), dict.fromkeys(forked, 33.0)
    _linux_sizes(monkeypatch, resident | {301: 612}, pss | {301: 604.0})
    assert sorted(relief.job_groups(100)) == [(AT, 1194, 198), (AT + 300, 612, 604)]
    stopped: list[str] = []
    monkeypatch.setattr(
        dash_bt, "crew_stop", lambda _s, _sid, task, _r, _n: stopped.append(task.id) or True
    )
    for job_id, offset in (("forked", 0.0), ("private", 300.0)):
        bt.STORE.upsert(
            "sid-1",
            bt.BACKEND_KAS,
            job_id,
            status=bt.STATUS_RUNNING,
            started_at=_iso(offset),
            tool_call_id=f"call-{job_id}",
        )
    bt.STORE.bind("sid-1", "dashboard:chat-1", None)
    state = SimpleNamespace(_background_tasks=set())

    async def scenario() -> None:
        assert dash_bt._rss_relief(state)("dashboard:chat-1", 4096 + over_mb, 4096, 100) is True
        await asyncio.gather(*list(state._background_tasks))

    asyncio.run(scenario())
    assert stopped == [victim]


def test_a_linux_job_process_with_no_pss_reading_counts_by_its_resident_size(monkeypatch):
    # 203 cannot be read (another user's, or not dumpable); 204 exited after the walk
    # listed it, so neither reader has a figure for it. The halves add up to one more MiB.
    stats = {pid: ProcStat(pgrp=201, start_ticks=0) for pid in range(201, 205)}
    stats[100] = ProcStat(pgrp=100, start_ticks=0)
    _linux_tree(monkeypatch, stats, {100: [201], 201: [202, 203, 204]})
    _linux_starts(monkeypatch)
    _linux_sizes(monkeypatch, {201: 90, 202: 300, 203: 500}, {201: 10.5, 202: 20.5})
    assert relief.job_groups(100) == [(AT, 90 + 300 + 500, 10 + 20 + 1 + 500)]


@pytest.mark.parametrize("unread_mb, heaviest", [(250, "read"), (400, "unread")])
def test_a_linux_job_read_by_pss_is_ranked_beside_one_with_no_pss_reading(
    monkeypatch, unread_mb, heaviest
):
    # ``unread``'s two processes keep their resident sizes, so it can still read too large.
    stats = {100: ProcStat(pgrp=100, start_ticks=0), 201: ProcStat(pgrp=201, start_ticks=0)}
    stats |= {pid: ProcStat(pgrp=301, start_ticks=300) for pid in (301, 302)}
    _linux_tree(monkeypatch, stats, {100: [201, 301], 301: [302]})
    _linux_starts(monkeypatch)
    _linux_sizes(monkeypatch, {201: 900, 301: unread_mb, 302: unread_mb}, {201: 604.0})
    groups, jobs = relief.job_groups(100), [_job("read", 0.0), _job("unread", 300.0)]
    # What the guard's notice names stays the resident size.
    assert relief.job_sizes(jobs, groups) == [900, 2 * unread_mb]
    for over_mb, expected in ((1, heaviest), (2 * unread_mb + 1, "read")):
        picked = relief.heaviest_job(jobs, groups, over_mb)
        assert picked is not None and picked.id == expected


@pytest.mark.parametrize("over_mb", [1, 60, 61, 470, 471, 9000])
@pytest.mark.parametrize("host", ["linux-without-pss", "macos", "windows"])
def test_where_a_job_has_one_size_the_largest_is_stopped_whatever_the_overshoot(
    monkeypatch, host, over_mb
):
    # 200 is a 60 MiB job; 300 a later one of 400 MiB with a 70 MiB child, 301.
    tree, sizes, epoch = {100: [200, 300], 300: [301]}, {200: 60, 300: 400, 301: 70}, 0.0
    group = {100: 100, 200: 200, 300: 300, 301: 300}
    if host == "windows":
        _windows_tree(monkeypatch, {200: 100, 300: 100, 301: 300}, sizes)
    elif host == "macos":
        facts = {
            pid: DarwinProcessFacts(zombie=False, start_secs=float(pid), pgid=pgid)
            for pid, pgid in group.items()
        }
        _darwin_tree(monkeypatch, facts, tree, sizes)
    else:
        stats = {pid: ProcStat(pgrp=pgid, start_ticks=pid) for pid, pgid in group.items()}
        _linux_tree(monkeypatch, stats, tree)
        _linux_starts(monkeypatch)
        _linux_sizes(monkeypatch, sizes, {})
        epoch = AT
    small, big = _job("small"), _job("big")
    for job, start in ((small, 200.0), (big, 300.0)):
        job.started_at = datetime.fromtimestamp(epoch + start, timezone.utc).isoformat()
    groups = relief.job_groups(100)
    assert sorted(groups) == [(epoch + 200.0, 60, 60), (epoch + 300.0, 470, 470)]
    assert relief.heaviest_job([small, big], groups, over_mb) is big


def test_a_linux_job_is_its_process_group_and_the_engines_helpers_are_none(monkeypatch):
    from kiro_crew import session_pid

    stats = {
        100: ProcStat(pgrp=100, start_ticks=1),  # the engine
        101: ProcStat(pgrp=101, start_ticks=2),  # a job's group leader
        102: ProcStat(pgrp=101, start_ticks=3),  # its child, in the same group
        103: ProcStat(pgrp=100, start_ticks=4),  # an MCP server, in the engine's group
        104: ProcStat(pgrp=104, start_ticks=None),  # its start cannot be read
        105: ProcStat(pgrp=105, start_ticks=3),  # the group ``timeout`` runs its command in
    }
    _linux_tree(monkeypatch, stats, {100: [101, 103, 104], 101: [102], 102: [105]})
    _linux_sizes(monkeypatch, {101: 100, 102: 50, 103: 70, 105: 900}, {})  # a kernel with no PSS
    # The boot clock goes on while the process table is read; the ages must not.
    boot, tree_of = [500.0], session_pid._build_child_map
    monkeypatch.setattr(platform_compat, "boottime_now", lambda: boot[0])
    monkeypatch.setattr(session_pid, "_build_child_map", lambda: boot.insert(0, 503.0) or tree_of())
    age = lambda _ticks, now=None: (now or boot[0]) - 470.0  # noqa: E731
    monkeypatch.setattr(platform_compat, "process_age_secs", age)  # flake-ok: a fixed age
    # The subject's own clock binding, never the shared stdlib module.
    monkeypatch.setattr(relief, "time", SimpleNamespace(time=lambda: 1000.0))
    assert relief.job_groups(100) == [(970.0, 1050, 1050)]
    assert relief.job_groups(1) == []
    monkeypatch.setattr(platform_compat, "read_proc_stat", lambda _pid: None)
    assert relief.job_groups(100) == []


def _darwin_tree(
    monkeypatch: pytest.MonkeyPatch,
    facts: dict[int, DarwinProcessFacts],
    tree: dict[int, list[int]],
    footprint: dict[int, int],
) -> None:
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    monkeypatch.setattr(platform_compat, "darwin_process_facts", facts.get)
    monkeypatch.setattr(platform_compat, "darwin_child_pids", lambda pid: tree.get(pid, []))
    monkeypatch.setattr(
        platform_compat,
        "proc_phys_footprint_bytes_for_pid",
        lambda pid: None if pid not in footprint else footprint[pid] * 1024 * 1024,
    )


def test_a_macos_job_is_its_process_group_measured_by_footprint(monkeypatch):
    facts = {
        100: DarwinProcessFacts(zombie=False, start_secs=800.0, pgid=100),  # the engine
        101: DarwinProcessFacts(zombie=False, start_secs=900.0, pgid=101),  # a job's leader
        102: DarwinProcessFacts(zombie=False, start_secs=901.0, pgid=101),  # its child
        103: DarwinProcessFacts(zombie=False, start_secs=810.0, pgid=100),  # an MCP server
        104: DarwinProcessFacts(zombie=False, start_secs=950.0, pgid=104),  # unmeasurable
        105: DarwinProcessFacts(zombie=True, start_secs=960.0, pgid=105),  # a zombie
    }
    tree = {100: [101, 103, 104, 105, 106], 101: [102]}  # 106 is gone
    _darwin_tree(monkeypatch, facts, tree, {101: 100, 102: 50, 103: 70, 105: 9})
    assert relief.job_groups(100) == [(900.0, 150, 150)]
    assert relief.job_groups(1) == []
    monkeypatch.setattr(platform_compat, "darwin_child_pids", lambda _pid: None)
    assert relief.job_groups(100) == []
    monkeypatch.setattr(platform_compat, "darwin_process_facts", lambda _pid: None)
    assert relief.job_groups(100) == []


def test_a_macos_command_keeps_the_groups_it_started_and_a_sibling_command_is_its_own(
    monkeypatch,
):
    facts = {
        100: DarwinProcessFacts(zombie=False, start_secs=800.0, pgid=100),  # the engine
        101: DarwinProcessFacts(zombie=False, start_secs=900.0, pgid=101),  # ``timeout``
        102: DarwinProcessFacts(zombie=False, start_secs=900.1, pgid=102),  # its command
        103: DarwinProcessFacts(zombie=False, start_secs=900.2, pgid=102),  # and its child
        104: DarwinProcessFacts(zombie=False, start_secs=902.0, pgid=104),  # a sibling command
        105: DarwinProcessFacts(zombie=False, start_secs=850.0, pgid=100),  # the engine's shell
        106: DarwinProcessFacts(zombie=False, start_secs=903.0, pgid=106),  # the shell's command
    }
    tree = {100: [101, 104, 105], 101: [102], 102: [103], 105: [106]}
    footprint = {101: 1, 102: 2000, 103: 500, 104: 300, 105: 5, 106: 40}
    monkeypatch.setattr(platform_compat, "darwin_process_facts", facts.get)
    monkeypatch.setattr(platform_compat, "darwin_child_pids", lambda pid: tree.get(pid, []))
    monkeypatch.setattr(
        platform_compat,
        "proc_phys_footprint_bytes_for_pid",
        lambda pid: footprint[pid] * 1024 * 1024,
    )
    found = sorted(relief.darwin_job_groups(100))
    assert found == [((101, 102), 900.0, 2501), ((104,), 902.0, 300), ((106,), 903.0, 40)]


def test_nothing_is_measured_on_another_platform(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    assert relief.job_groups(100) == []


def test_the_process_group_is_read_from_the_bsd_info(monkeypatch):
    from kiro_crew import platform_compat_proctable as proctable

    record = bytearray(proctable._DARWIN_PROC_BSDINFO_SIZE)
    struct.pack_into("<I", record, proctable._DARWIN_PBI_PGID_OFFSET, 4321)
    struct.pack_into("<Q", record, proctable._DARWIN_PBI_START_TVSEC_OFFSET, 1_700_000_000)
    struct.pack_into("<Q", record, proctable._DARWIN_PBI_START_TVUSEC_OFFSET, 500_000)

    def proc_pidinfo(_pid, _flavor, _arg, buf, size):
        ctypes.memmove(buf, bytes(record), size)
        return size

    lib = SimpleNamespace(proc_pidinfo=proc_pidinfo)
    monkeypatch.setattr(proctable, "_darwin_libproc_handle", lambda: lib)
    assert proctable.darwin_process_facts(7) == DarwinProcessFacts(
        zombie=False, start_secs=1_700_000_000.5, pgid=4321
    )


@pytest.mark.skipif(not platform_compat.IS_MACOS, reason="reads this Mac's own libproc")
def test_this_macs_libproc_reports_the_process_group_os_getpgid_does():
    facts = platform_compat.darwin_process_facts(os.getpid())
    assert facts is not None and facts.pgid == os.getpgid(0)


def _windows_tree(
    monkeypatch: pytest.MonkeyPatch, parents: dict[int, int], held: dict[int, int]
) -> None:
    @contextlib.contextmanager
    def lineage(pid: int):
        yield {100, *held}

    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat, "windows_lineage_tree_pids", lineage)
    monkeypatch.setattr(
        platform_compat, "windows_held_bytes_for_pid", lambda pid: held[pid] * 1024 * 1024
    )
    monkeypatch.setattr(platform_compat, "_windows_process_parent_map", lambda: parents)
    # Each process was created its pid's number of seconds after the Unix epoch.
    monkeypatch.setattr(
        platform_compat_winproc,
        "_windows_process_query_creation",
        lambda pid: None if pid == 400 else (11_644_473_600 + pid) * 10_000_000,
    )


def test_a_windows_job_is_the_engines_child_with_all_below_it(monkeypatch):
    # PowerShell 200 runs Python 201, which runs 202; 300 is an MCP server; the start of
    # 400 cannot be read; the parent of 500 exited.
    _windows_tree(
        monkeypatch,
        {200: 100, 201: 200, 202: 201, 300: 100, 400: 100, 500: 499},
        {200: 54, 201: 409, 202: 7, 300: 60, 400: 1, 500: 33},
    )
    found = sorted(relief.job_groups(100))
    assert found == [(200.0, 470, 470), (300.0, 60, 60), (500.0, 33, 33)]


def test_a_windows_parent_loop_from_a_reused_pid_ends(monkeypatch):
    _windows_tree(monkeypatch, {200: 201, 201: 200}, {200: 5, 201: 6})
    assert sum(mb for _at, mb, _held in relief.job_groups(100)) == 11


def test_an_unreadable_windows_tree_measures_nothing(monkeypatch):
    @contextlib.contextmanager
    def unreadable(_pid: int):
        yield None

    _windows_tree(monkeypatch, {}, {})
    monkeypatch.setattr(platform_compat, "windows_lineage_tree_pids", unreadable)
    assert relief.job_groups(100) == []


# ── Linux: the kernel takes a job before the engine ──


def test_every_job_process_is_marked_and_the_engine_and_its_helpers_are_not(monkeypatch):
    stats = {
        pid: ProcStat(pgrp=group, start_ticks=1)
        for pid, group in {100: 100, 101: 101, 102: 101, 103: 100, 104: 101}.items()
    }
    tree: dict[int, list[int]] = {100: [101, 103], 101: [102]}
    _linux_tree(monkeypatch, stats, tree)
    marked: list[str] = []

    def mark(path: str) -> bool:
        if path in marked:
            return False
        marked.append(path)
        tree[102] = [104]  # forked while the first pass ran: the next one finds it
        return True

    monkeypatch.setattr(relief, "_mark_for_oom", mark)
    relief.prefer_for_oom(100)
    assert sorted(marked) == [f"/proc/{pid}/oom_score_adj" for pid in (101, 102, 104)]


def test_a_mark_is_written_once_and_a_gone_process_is_passed_over(tmp_path):
    score = tmp_path / "oom_score_adj"
    score.write_text("0\n")
    assert relief._mark_for_oom(str(score)) is True
    assert score.read_text().startswith("1000")
    assert relief._mark_for_oom(str(score)) is False
    assert relief._mark_for_oom(str(tmp_path / "gone")) is False


def test_only_linux_marks(monkeypatch):
    monkeypatch.setattr(platform_compat, "IS_LINUX", False)
    monkeypatch.setattr(relief, "_linux_job_trees", lambda _pid: pytest.fail("walked"))
    relief.prefer_for_oom(100)


def test_a_kas_job_is_marked_once_when_it_first_runs(host: _Host, monkeypatch):
    host.chat("a", 100)
    asked: list[int] = []
    monkeypatch.setattr(relief, "prefer_for_oom", asked.append)

    async def scenario() -> None:
        remove = bt.STORE.add_global_listener(relief._on_job_start(host.state))
        try:
            host.job("a", 100, "one", None)
            bt.STORE.upsert("a", bt.BACKEND_KAS, "one", status=bt.STATUS_RUNNING, summary="new")
            bt.STORE.upsert("a", bt.BACKEND_CLAUDE, "claude", status=bt.STATUS_RUNNING)
            host.job("elsewhere", 0, "no-engine", None)
            await asyncio.gather(*list(host.state._background_tasks))
        finally:
            remove()

    asyncio.run(scenario())
    assert asked == [100]


def test_a_job_the_store_forgot_without_an_end_is_let_go(host: _Host, monkeypatch):
    # A chat that replaces its session drops the old record with no terminal update
    # (``STORE.forget``): the listener must not keep that job for its lifetime.
    host.chat("a", 100)
    host.chat("b", 200)
    asked: list[int] = []
    monkeypatch.setattr(relief, "prefer_for_oom", asked.append)

    async def scenario() -> None:
        remove = bt.STORE.add_global_listener(relief._on_job_start(host.state))
        try:
            host.job("a", 100, "one", None)
            assert bt.STORE.forget("a")
            host.job("b", 200, "two", None)  # the next job to start lets the forgotten one go
            host.job("a", 100, "one", None)  # so the same id, seen again, is a new job
            await asyncio.gather(*list(host.state._background_tasks))
        finally:
            remove()

    asyncio.run(scenario())
    assert asked == [100, 200, 100]
