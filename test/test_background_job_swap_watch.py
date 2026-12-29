"""The macOS swap watch: when it stops jobs, which ones, and that a job has one stop only."""

from __future__ import annotations

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import platform_compat, session_memory_guard_hold
from kiro_crew.acp.kas_background_jobs import observe_frame
from kiro_crew.acp.session_handle_runtime_contract import AcpRequestTimeout, AcpRuntimeError
from kiro_crew.agent_sdk import background_job_moves
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_job_relief as relief
from kiro_crew.dashboard import background_job_swap_watch as sw
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import gateway_notice as gn
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import await_until

GIB = 1024**3
MIB = 1024**2
MARGIN = platform_compat.MACOS_SWAP_GROWTH_MARGIN_BYTES
CRITICAL = platform_compat.MEMORY_PRESSURE_CRITICAL
START = "2026-12-16T10:00:00.000Z"
AT = relief._epoch(START) or 0.0


@pytest.fixture(autouse=True)
def _no_claims():
    """Each test starts and ends with no watch counted and no stop taken."""
    sw._CLAIMS.watches = 0
    sw._CLAIMS.taken.clear()
    yield
    sw._CLAIMS.watches = 0
    sw._CLAIMS.taken.clear()


def _job(name: str, offset: float, engine: int = 50) -> sw.Job:
    return sw.Job(session_id="s", task_id=name, engine_pid=engine, started=AT + offset)


# ── how much it stops ──


def test_a_pass_stops_the_heaviest_jobs_until_the_target_room_is_back():
    sized = [(1600, _job("a", 0)), (3000, _job("b", 10)), (2500, _job("c", 20))]
    sized += [(900, _job("d", 30))]
    # 3 GiB of room: 5 GiB more makes the target.
    chosen = sw.plan(3 * GIB, 0.0, sized, already_mb=0)
    assert [job.task_id for _mb, job in chosen] == ["b", "c"]


def test_room_already_being_freed_and_the_fall_change_how_much_is_stopped():
    sized = [(3000, _job("b", 0)), (2500, _job("c", 10)), (1600, _job("a", 20))]
    # 5 000 MiB already stopping: only about 120 MiB more is wanted.
    assert [j.task_id for _m, j in sw.plan(3 * GIB, 0.0, sized, already_mb=5000)] == ["b"]
    # All of it under way: nothing more.
    assert sw.plan(3 * GIB, 0.0, sized, already_mb=6000) == []
    # Falling 400 MB/s adds about 4 GB to what is wanted.
    falling = sw.plan(3 * GIB, 400 * MIB, sized, already_mb=0)
    assert [j.task_id for _m, j in falling] == ["b", "c", "a"]


def test_the_fall_is_measured_over_the_readings_and_a_rise_is_no_fall():
    assert sw.fall_bytes_per_sec([(0.0, 10 * GIB), (4.0, 6 * GIB)]) == GIB
    assert sw.fall_bytes_per_sec([(0.0, 6 * GIB), (4.0, 10 * GIB)]) == 0.0
    assert sw.fall_bytes_per_sec([(0.0, 6 * GIB)]) == 0.0
    assert sw.fall_bytes_per_sec([(1.0, 6 * GIB), (1.0, 2 * GIB)]) == 0.0


# ── when it stops ──


class _Mac:
    """The readings the thread takes, the groups under each engine, and what it killed."""

    def __init__(self) -> None:
        self.now = 100.0
        self.level: int | None = CRITICAL
        self.room: int | None = 3 * GIB
        #: engine pid -> [((pgid, ...), start, MiB)], a command and the groups it started
        self.groups: dict[int, list[tuple[tuple[int, ...], float, int]]] = {}
        self.killed: list[int] = []
        self.refuse: set[int] = set()
        self.reports: list[list[sw.Stopped]] = []
        #: the room the next readings give, before ``room``
        self.rooms: list[int | None] = []
        self.taken: set[tuple[str, str]] = set()
        self.other_stop: set[tuple[str, str]] = set()
        self.given_back: list[tuple[str, str]] = []
        self.watch = sw.SwapWatch(
            self.reports.append,
            read_level=lambda: self.level,
            read_room=lambda: self.rooms.pop(0) if self.rooms else self.room,
            read_groups=lambda pid: [
                g for g in self.groups.get(pid, []) if g[0][0] not in self.killed
            ],
            kill=self._kill,
            take=self._take,
            give_back=lambda sid, tid: self.given_back.append((sid, tid)),
            clock=lambda: self.now,
        )

    def _kill(self, pgid: int) -> bool:
        if pgid in self.refuse:
            return False
        self.killed.append(pgid)
        return True

    def _take(self, sid: str, tid: str) -> bool:
        if (sid, tid) in self.other_stop:
            return False
        self.taken.add((sid, tid))
        return True

    def jobs(self, *sizes: int, engine: int = 50) -> list[sw.Job]:
        """One job per size, 10 s apart, each its own process group."""
        found = []
        for i, mb in enumerate(sizes):
            job = _job(f"j{i}", 10.0 * i, engine)
            self.groups.setdefault(engine, []).append(((1000 + i,), job.started + 0.1, mb))
            found.append(job)
        self.watch.set_jobs(found)
        return found

    def stopped(self) -> list[str]:
        """One reading; the jobs it stopped."""
        before = len(self.reports)
        self.watch.step()
        return [s.task_id for batch in self.reports[before:] for s in batch]


@pytest.fixture
def mac() -> _Mac:
    return _Mac()


def test_critical_with_little_room_stops_the_heaviest_jobs_at_once(mac: _Mac):
    mac.jobs(1600, 3000, 2500, 900)
    assert mac.stopped() == ["j1", "j2"]
    assert mac.killed == [1001, 1002]
    assert mac.reports[-1] == [sw.Stopped("s", "j1", 3000), sw.Stopped("s", "j2", 2500)]


def test_room_above_the_margin_stops_nothing_even_at_critical(mac: _Mac):
    mac.jobs(1600, 3000)
    mac.room = MARGIN
    assert mac.stopped() == []
    mac.room = None  # unreadable
    assert mac.stopped() == []


def test_little_room_below_critical_stops_nothing(mac: _Mac):
    mac.jobs(1600, 3000)
    for level in (platform_compat.MEMORY_PRESSURE_WARN, 1, None):
        mac.level = level
        assert mac.stopped() == []
    assert mac.killed == []


def test_jobs_under_the_floor_are_not_what_fills_the_mac(mac: _Mac):
    from kiro_crew.session_memory_guard import TREE_FLOOR_MB

    mac.jobs(TREE_FLOOR_MB // 2 - 1, TREE_FLOOR_MB // 2 - 1)
    assert mac.stopped() == []


def test_the_next_pass_waits_skips_what_it_killed_and_counts_it_as_freeing(mac: _Mac):
    mac.jobs(3000, 2500, 2000, 1500)
    assert mac.stopped() == ["j0", "j1"]
    mac.now += 1.0
    assert mac.stopped() == []  # under the pass gap
    # The killed groups still show while they exit: neither stopped nor counted again,
    # and the 5 500 MiB under way covers the same room.
    mac.groups[50] = [((1000,), AT + 0.1, 3000), ((1001,), AT + 10.1, 2500)] + mac.groups[50][2:]
    mac.killed = [1000, 1001]
    mac.now += sw.PASS_GAP_SECS
    assert mac.stopped() == []
    # Once the stops it made are past the counting window, the room still short stops the next one.
    mac.now += sw.STOPPED_COUNTS_SECS
    mac.room = 2 * GIB
    assert mac.stopped() == ["j2", "j3"]


def test_a_job_another_stop_took_is_left_to_it(mac: _Mac):
    mac.jobs(3000, 2500, 2000)
    mac.other_stop.add(("s", "j0"))
    assert mac.stopped() == ["j1", "j2"]  # the next heaviest makes up for it
    assert 1000 not in mac.killed


def test_a_job_whose_group_would_not_die_gives_its_stop_back(mac: _Mac):
    mac.jobs(3000, 2500)
    mac.refuse.add(1000)
    assert mac.stopped() == ["j1"]
    assert mac.given_back == [("s", "j0")]


def test_commands_are_matched_per_engine_and_every_group_of_one_is_killed(mac: _Mac):
    a = _job("a", 0, engine=50)
    b = _job("b", 0, engine=60)
    mac.groups = {
        # a's command and the group it started (``timeout`` runs its command in one)
        50: [((1, 2), a.started + 0.1, 6000), ((3,), a.started - 30, 9000)],
        60: [((4,), b.started + 0.1, 3000)],
    }
    mac.watch.set_jobs([a, b])
    assert mac.stopped() == ["a"]  # 6 000 MiB; command 3 is no job's
    assert mac.killed == [1, 2]


def test_the_heaviest_job_is_stopped_when_a_person_moved_it_to_the_background(mac: _Mac):
    [_small] = mac.jobs(1600)
    # Moved by hand; a foreground command began a minute later.
    moved = sw.Job("s", "moved", 50, AT + 100.0, asked=AT + 112.0)
    mac.groups[50] += [((2000,), AT + 100.1, 6000), ((3000,), AT + 160.1, 9000)]
    mac.watch.set_jobs([_small, moved])
    assert mac.stopped() == ["moved"]
    assert mac.killed == [2000]


def test_the_foreground_command_that_followed_a_move_is_never_signalled(mac: _Mac):
    [_small] = mac.jobs(1600)
    # Moved 3 s in; its own command has exited, and its end has not been read yet.
    moved = sw.Job("s", "moved", 50, AT + 100.0, asked=AT + 103.0)
    mac.groups[50] += [((3000,), AT + 103.1, 9000)]
    mac.watch.set_jobs([_small, moved])
    assert mac.stopped() == ["j0"]
    assert mac.killed == [1000]


def test_a_command_started_beside_a_job_in_the_foreground_is_never_signalled(mac: _Mac):
    job = _job("job", 0)
    # The job's own command, and a foreground command the agent ran two seconds later.
    mac.groups = {50: [((1,), job.started + 0.1, 3000), ((2,), job.started + 2.0, 8000)]}
    mac.watch.set_jobs([job])
    assert mac.stopped() == ["job"]
    assert mac.killed == [1]
    assert mac.reports[-1] == [sw.Stopped("s", "job", 3000)]


def test_a_mac_that_got_its_room_back_while_the_jobs_were_measured_stops_nothing(mac: _Mac):
    mac.jobs(3000, 2500)
    mac.rooms = [3 * GIB, MARGIN]  # below the margin, then back above it
    assert mac.stopped() == []
    assert mac.killed == []
    mac.now += sw.PASS_GAP_SECS
    mac.rooms = [3 * GIB, 3 * GIB]
    assert mac.stopped() == ["j0", "j1"]


def test_a_stopped_watch_signals_no_more_groups(mac: _Mac):
    mac.jobs(3000, 2500)
    mac.watch.stop()
    assert mac.stopped() == []
    assert mac.killed == []


def test_a_watch_stopped_during_a_pass_signals_no_more_groups(mac: _Mac):
    mac.jobs(3000, 2500)
    kill = mac._kill

    def kill_then_shut_down(pgid: int) -> bool:
        mac.watch.stop()  # the gateway stops the watch while this pass runs
        return kill(pgid)

    mac.watch._kill = kill_then_shut_down
    assert mac.stopped() == ["j0"]
    assert mac.killed == [1000]


def test_a_watch_stopped_between_a_jobs_groups_signals_none_of_the_rest(mac: _Mac):
    job = _job("job", 0)
    mac.groups = {50: [((1, 2), job.started + 0.1, 6000)]}  # a command and a group it started
    mac.watch.set_jobs([job])
    kill = mac._kill

    def kill_then_shut_down(pgid: int) -> bool:
        mac.watch.stop()
        return kill(pgid)

    mac.watch._kill = kill_then_shut_down
    assert mac.stopped() == ["job"]
    assert mac.killed == [1]


def test_a_pass_plans_by_the_fall_up_to_the_reading_after_measuring(mac: _Mac):
    mac.jobs(2048, 2048, 2048, 2048, 2048)
    mac.level = None  # no pass: the first reading only starts the fall
    mac.room = 3584 * MIB
    assert mac.stopped() == []
    mac.level, mac.now = CRITICAL, mac.now + 5.0
    # 2 GiB lower five seconds later, and back at 3.5 GiB once the jobs are measured.
    mac.rooms = [1536 * MIB, 3584 * MIB]
    # No fall up to now: 4.5 GiB more is wanted, so three of the five 2 GiB jobs.
    assert len(mac.stopped()) == 3


def test_a_failing_reading_is_logged_and_the_watch_goes_on(mac: _Mac):
    def broken() -> int:
        raise OSError("sysctl")

    mac.watch._read_room = broken
    mac.watch.step()  # does not raise
    assert mac.reports == []


# ── one stop per job ──


def test_with_no_watch_running_every_claim_is_granted_and_none_is_kept():
    assert sw.claim("s", "t")
    assert sw.claim("s", "t")
    assert sw._CLAIMS.taken == {}


def test_with_a_watch_running_a_job_is_claimed_once_until_it_expires_or_is_released():
    sw._CLAIMS.watches = 1
    assert sw.claim("s", "t", now=0.0)
    assert not sw.claim("s", "t", now=1.0)
    assert sw.claim("s", "other", now=1.0)
    assert sw.claim("s", "t", now=sw.CLAIM_SECS)  # expired
    sw.release("s", "t")
    assert sw.claim("s", "t", now=sw.CLAIM_SECS + 1)


def test_stopping_the_last_watch_drops_its_claims():
    watch = sw.SwapWatch(lambda _s: None, read_level=lambda: None, read_room=lambda: None)
    watch._poll = 3600.0
    watch.start()
    try:
        assert sw._CLAIMS.watches == 1
        assert sw.claim("s", "t")
        assert not sw.claim("s", "t")
    finally:
        watch.stop()
    assert watch._thread is None
    assert sw._CLAIMS.watches == 0 and sw._CLAIMS.taken == {}
    watch.stop()  # a second stop is nothing
    assert sw._CLAIMS.watches == 0


def test_the_thread_ends_when_the_watch_stops():
    steps: list[int] = []
    watch = sw.SwapWatch(
        lambda _s: None, read_level=lambda: None, read_room=lambda: steps.append(1) or None
    )
    watch._poll = 3600.0
    watch.start()
    thread = watch._thread
    assert thread is not None and thread.is_alive()
    watch.stop()  # on the loop: it does not wait
    assert watch.join(5.0)
    assert not thread.is_alive()
    assert steps == []


# ── the loop's half ──


class _Loop:
    """A chat on an engine with KAS jobs, its notice rows, and what KAS was asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rows: list[tuple[str, Any]] = []
        self.asked: list[str] = []
        self.told: list[str] = []
        self.state = SimpleNamespace(
            _slots={"s": SimpleNamespace(key="s")},
            _background_tasks=set(),
            broadcast_ws=lambda *_a: None,
            sessions=SimpleNamespace(get_provider=lambda _key: SimpleNamespace()),
        )
        reg = dash_bt._registry(self.state)
        reg["slot_by_sid"]["s"] = "s"
        reg["sid_by_slot"]["s"] = "s"

        async def cancel(_provider: Any, task_id: str) -> Any:
            self.asked.append(task_id)
            return {"jobs": []}

        async def tell_model(
            _provider: Any, _sid: str, task: bt.BackgroundTask, _text: str
        ) -> None:
            self.told.append(task.id)

        monkeypatch.setattr(dash_bt, "cancel_job", cancel)
        monkeypatch.setattr(dash_bt.stop_notices, "tell_model", tell_model)
        monkeypatch.setattr(dash_bt, "_provider_for", lambda _state, _sid: SimpleNamespace())
        monkeypatch.setattr(
            dash_bt, "_notice", lambda _st, _slot, text, meta=None: self.rows.append((text, meta))
        )
        monkeypatch.setattr(
            session_memory_guard_hold, "session_engines", lambda _m: [("s", None, 50)]
        )

    def job(self, job_id: str) -> bt.BackgroundTask:
        bt.STORE.upsert(
            "s",
            bt.BACKEND_KAS,
            job_id,
            status=bt.STATUS_RUNNING,
            started_at=START,
            description=job_id,
            tool_call_id=f"call-{job_id}",
        )
        task = bt.STORE.get("s", job_id)
        assert task is not None
        return task


@pytest.fixture
def loop_side(monkeypatch: pytest.MonkeyPatch) -> _Loop:
    return _Loop(monkeypatch)


def test_the_jobs_offered_are_the_running_kas_jobs_no_stop_asked_for(loop_side: _Loop):
    loop_side.job("free")
    asked = loop_side.job("asked")
    bt.STORE.mark_crew_stop("s", asked.id, bt.STOP_TIME_LIMIT, "2 h")
    refused = loop_side.job("refused")
    bt.STORE.mark_crew_stop("s", refused.id, bt.STOP_TIME_LIMIT, "2 h")
    bt.STORE.clear_crew_stop("s", refused.id)  # KAS did not stop it
    assert refused.stop_failed
    jobs = sw._stoppable_jobs(loop_side.state)
    # The watch asks KAS nothing, so a job KAS refused to stop is still one it may stop.
    assert jobs == [sw.Job("s", "free", 50, AT), sw.Job("s", "refused", 50, AT)]


def _card(call_id: str, status: str) -> SimpleNamespace:
    """KAS's ``tool_call_update`` frame for *call_id*, as the runtime reads it."""
    update = {"sessionUpdate": "tool_call_update", "toolCallId": call_id, "status": status}
    return SimpleNamespace(id=None, method="session/update", params={"update": update})


def _press(call_id: str, job_id: str) -> None:
    """A person moves *call_id*: the button and a steer both ask KAS this way."""

    async def kas_job_call(method: str, params: Any, _timeout: float) -> Any:
        assert (method, params) == (bt.METHOD_JOB_MOVE, {"toolCallId": call_id})
        return {"outcome": "moved", "jobId": job_id}

    provider = SimpleNamespace(kas_job_call=kas_job_call)
    asyncio.run(bt.provider_job_call(provider, bt.METHOD_JOB_MOVE, {"toolCallId": call_id}, 5.0))


def test_a_job_a_person_moved_to_the_background_is_offered_to_the_watch(loop_side: _Loop):
    observe_frame("s", _card("call-moved", "in_progress"))
    _press("call-moved", "moved")
    loop_side.job("moved")
    assert [job.task_id for job in sw._stoppable_jobs(loop_side.state)] == ["moved"]


def test_a_job_a_person_moved_to_the_background_is_offered_by_its_commands_own_start(
    loop_side: _Loop, monkeypatch: pytest.MonkeyPatch
):
    clock = ManualClock(AT - 30.0)
    clock.install(monkeypatch, background_job_moves)
    observe_frame("s", _card("call-moved", "in_progress"))
    clock.advance(20.0)
    observe_frame("s", _card("call-moved", "in_progress"))  # KAS may say it again
    _press("call-moved", "moved")
    loop_side.job("moved")  # KAS's start is when it moved, not when its command began
    loop_side.job("started")
    assert sw._stoppable_jobs(loop_side.state) == [
        sw.Job("s", "moved", 50, AT - 30.0, asked=AT - 10.0),
        sw.Job("s", "started", 50, AT),
    ]


def test_a_moved_job_whose_calls_start_was_not_seen_is_never_offered(loop_side: _Loop):
    observe_frame("s", _card("call-moved", "in_progress"))
    observe_frame("s", _card("call-moved", "completed"))  # the start goes with the call
    _press("call-moved", "moved")
    loop_side.job("moved")
    assert sw._stoppable_jobs(loop_side.state) == []


def test_the_calls_whose_start_is_kept_are_bounded(caplog: pytest.LogCaptureFixture):
    for n in range(background_job_moves.MOVED_MAX + 2):
        observe_frame("s", _card(f"call-{n}", "in_progress"))
    kept = bt.STORE.calls_running
    assert len(kept) == background_job_moves.MOVED_MAX and "call-1" not in kept
    assert bt.STORE.calls_dropped == 2
    assert caplog.text.count("the oldest one's start is forgotten") == 1  # said once


def test_a_second_ask_keeps_the_moment_of_the_first(monkeypatch: pytest.MonkeyPatch):
    # The first ask got no answer, and KAS may have moved the call all the same.
    clock = ManualClock(AT)
    clock.install(monkeypatch, background_job_moves)
    background_job_moves.asking(bt.STORE, "call-1")
    clock.advance(9.0)
    background_job_moves.asking(bt.STORE, "call-1")
    assert bt.STORE.hand_moved["call-1"].asked == AT


@pytest.mark.parametrize("other", ["ended", "refused"])
def test_a_move_answered_after_another_ask_for_its_call_keeps_the_commands_own_start(
    loop_side: _Loop, monkeypatch: pytest.MonkeyPatch, other: str
):
    # The button and a steer ask for one call, and KAS answers the ask it did not act on first.
    clock = ManualClock(AT - 30.0)
    clock.install(monkeypatch, background_job_moves)
    observe_frame("s", _card("call-moved", "in_progress"))
    clock.advance(20.0)

    async def scenario() -> None:
        asked, answer = asyncio.Event(), asyncio.Event()

        async def moved(_method: str, _params: Any, _timeout: float) -> Any:
            asked.set()
            await await_until(answer, what="the other ask to be answered")
            return {"outcome": "moved", "jobId": "moved"}

        async def not_moved(_method: str, _params: Any, _timeout: float) -> Any:
            if other == "refused":
                refused = AcpRuntimeError("no such call")
                refused.rpc_error = {"code": -32602, "message": "no such call"}
                raise refused
            return {"outcome": other}

        def ask(call: Any) -> Any:
            provider = SimpleNamespace(kas_job_call=call)
            params = {"toolCallId": "call-moved"}
            return bt.provider_job_call(provider, bt.METHOD_JOB_MOVE, params, 5.0)

        first = asyncio.create_task(ask(moved))
        await await_until(asked, what="the first ask to reach the engine")
        with contextlib.suppress(bt.JobCallError):
            await ask(not_moved)
        assert "call-moved" not in bt.STORE.hand_moved
        answer.set()
        await first

    asyncio.run(scenario())
    loop_side.job("moved")
    assert sw._stoppable_jobs(loop_side.state) == [
        sw.Job("s", "moved", 50, AT - 30.0, asked=AT - 10.0)
    ]


def test_a_job_whose_first_frame_names_only_its_call_is_moved_by_hand_from_the_ask():
    asked: list[str] = []

    async def kas_job_call(_method: str, params: Any, _timeout: float) -> Any:
        asked.append(params["toolCallId"])
        task = bt.BackgroundTask(id="job", backend=bt.BACKEND_KAS, tool_call_id="call-2")
        assert background_job_moves.move_of(bt.STORE, task)  # before the answer
        raise TimeoutError

    provider = SimpleNamespace(kas_job_call=kas_job_call)
    with pytest.raises(TimeoutError):
        asyncio.run(
            bt.provider_job_call(provider, bt.METHOD_JOB_MOVE, {"toolCallId": "call-2"}, 5.0)
        )
    assert asked == ["call-2"]


def test_a_killed_job_is_recorded_and_told_with_its_token_and_kas_is_not_asked(loop_side: _Loop):
    loop_side.job("big")

    async def scenario() -> None:  # the thread's report runs on the loop
        sw._report(loop_side.state, [sw.Stopped("s", "big", 3000)])
        await asyncio.gather(*list(loop_side.state._background_tasks))

    asyncio.run(scenario())
    task = bt.STORE.get("s", "big")
    assert task is not None and task.stop_reason == bt.STOP_MEMORY_WATCHDOG
    [(text, meta)] = loop_side.rows
    assert '"big"' in text and "3000 MB" in text and "too little disk space left for swap" in text
    token = gn.gateway_notice_meta(
        gn.GATEWAY_NOTICE_BACKGROUND_JOB_MEMORY_STOPPED, description="big", mb=3000
    )
    assert meta == {**dash_bt._STOP_ROW, **token}
    assert loop_side.told == ["big"]  # the model hears why, as for any stop Kiro Crew makes
    assert loop_side.asked == []


def test_a_job_the_time_limit_marked_first_is_reported_by_it_only(loop_side: _Loop):
    loop_side.job("old")
    bt.STORE.mark_crew_stop("s", "old", bt.STOP_TIME_LIMIT, "2 h")
    sw._report(loop_side.state, [sw.Stopped("s", "old", 3000), sw.Stopped("s", "gone", 9)])
    task = bt.STORE.get("s", "old")
    assert task is not None and task.stop_reason == bt.STOP_TIME_LIMIT
    assert loop_side.rows == [] and loop_side.told == []


def test_crew_stop_leaves_a_job_the_watch_killed_and_a_failed_stop_gives_it_back(
    loop_side: _Loop, monkeypatch: pytest.MonkeyPatch
):
    sw._CLAIMS.watches = 1
    task = loop_side.job("big")
    assert sw.claim("s", "big")  # the thread took it
    assert dash_bt.crew_stop(loop_side.state, "s", task, bt.STOP_TIME_LIMIT, "2 h")
    assert task.stop_reason is None and loop_side.rows == [] and loop_side.asked == []

    other = loop_side.job("other")

    async def no_answer(_provider: Any, task_id: str) -> Any:
        loop_side.asked.append(task_id)
        return None

    monkeypatch.setattr(dash_bt, "cancel_job", no_answer)

    async def scenario() -> None:
        assert dash_bt.crew_stop(loop_side.state, "s", other, bt.STOP_TIME_LIMIT, "2 h")
        await asyncio.gather(*list(loop_side.state._background_tasks))

    asyncio.run(scenario())
    assert loop_side.asked == ["other"]
    assert sw.claim("s", "other")  # the stop that failed gave it back


def _move(answer: Any = None, error: BaseException | None = None) -> Any:
    """Ask KAS, through the path the button and a steer take, to move ``call-3``."""

    async def kas_job_call(_method: str, _params: Any, _timeout: float) -> Any:
        if error is not None:
            raise error
        return answer

    provider = SimpleNamespace(kas_job_call=kas_job_call)
    return asyncio.run(
        bt.provider_job_call(provider, bt.METHOD_JOB_MOVE, {"toolCallId": "call-3"}, 5.0)
    )


@pytest.mark.parametrize("outcome", sorted(background_job_moves.NOT_MOVED))
def test_a_call_kas_did_not_move_is_forgotten_so_its_own_later_move_is_offered(
    loop_side: _Loop, outcome: str
):
    assert _move({"outcome": outcome}) == {"outcome": outcome}
    # KAS moves the call itself later: that job's start is a fixed time after its command's.
    bt.STORE.upsert(
        "s",
        bt.BACKEND_KAS,
        "auto",
        status=bt.STATUS_RUNNING,
        started_at=START,
        tool_call_id="call-3",
    )
    assert [job.task_id for job in sw._stoppable_jobs(loop_side.state)] == ["auto"]


def test_a_refused_move_is_forgotten_and_an_unanswered_one_is_kept(loop_side: _Loop):
    refused = AcpRuntimeError("the engine said no")
    refused.rpc_error = {"code": -32000, "message": "no"}
    with pytest.raises(bt.JobCallError):
        _move(error=refused)
    assert "call-3" not in bt.STORE.hand_moved
    with pytest.raises(bt.JobCallError):
        _move(error=AcpRequestTimeout("no answer"))
    assert "call-3" in bt.STORE.hand_moved  # KAS may have moved it all the same
    # Its job's update names only the job, then its card names the call: neither is offered.
    bt.STORE.upsert("s", bt.BACKEND_KAS, "late", status=bt.STATUS_RUNNING, started_at=START)
    assert sw._stoppable_jobs(loop_side.state) == []
    bt.STORE.upsert("s", bt.BACKEND_KAS, "late", tool_call_id="call-3")
    assert sw._stoppable_jobs(loop_side.state) == []


def test_a_job_whose_call_kas_has_not_named_is_not_offered_until_its_card(loop_side: _Loop):
    # ``_kiro/job/update`` names only the job; the card that names its call follows.
    bt.STORE.upsert("s", bt.BACKEND_KAS, "new", status=bt.STATUS_RUNNING, started_at=START)
    assert sw._stoppable_jobs(loop_side.state) == []
    bt.STORE.upsert("s", bt.BACKEND_KAS, "new", tool_call_id="call-new")
    assert sw._stoppable_jobs(loop_side.state) == [sw.Job("s", "new", 50, AT)]


def test_install_does_nothing_off_macos(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(platform_compat, "IS_MACOS", False)
    started: list[object] = []
    monkeypatch.setattr(sw, "SwapWatch", lambda *_a, **_k: started.append(1))
    sw.install(SimpleNamespace())()
    assert started == []


def test_install_on_macos_publishes_the_jobs_and_its_undo_stops_the_watch(
    loop_side: _Loop, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)

    class FakeWatch:
        made: list["FakeWatch"] = []

        def __init__(self, report: Any) -> None:
            self.report = report
            self.jobs: list[sw.Job] = []
            self.running = False
            self.published = asyncio.Event()
            FakeWatch.made.append(self)

        def set_jobs(self, jobs: list[sw.Job]) -> None:
            self.jobs = list(jobs)
            self.published.set()

        def start(self) -> None:
            self.running = True

        def stop(self) -> None:
            self.running = False

    monkeypatch.setattr(sw, "SwapWatch", FakeWatch)

    loop_side.job("before")  # running before the watch starts

    async def scenario() -> None:
        undo = sw.install(loop_side.state)
        [watch] = FakeWatch.made
        assert watch.running
        assert [job.task_id for job in watch.jobs] == ["before"]
        watch.published.clear()
        bt.STORE.mark_crew_stop("s", "before", bt.STOP_TIME_LIMIT, "2 h")
        loop_side.job("j")
        await asyncio.wait_for(watch.published.wait(), 30)
        assert [job.task_id for job in watch.jobs] == ["j"]
        # The thread's report reaches the loop: it runs before a callback queued after it.
        watch.report([sw.Stopped("s", "j", 2000)])
        done = asyncio.Event()
        asyncio.get_running_loop().call_soon(done.set)
        await asyncio.wait_for(done.wait(), 30)
        assert len(loop_side.rows) == 1
        undo()
        assert not watch.running

    asyncio.run(scenario())
    task = bt.STORE.get("s", "j")
    assert task is not None and task.stop_reason == bt.STOP_MEMORY_WATCHDOG


def test_the_memory_guards_pass_stops_no_job_on_macos(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(platform_compat, "IS_MACOS", True)
    relieve = relief.job_relief(SimpleNamespace(), clock=lambda: 0.0)
    assert asyncio.run(relieve("low")) is False
