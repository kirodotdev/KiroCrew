"""Start now on a real admission service: the forced write, the memory floor, restart, audit."""

from __future__ import annotations

import asyncio
import dataclasses
from unittest.mock import AsyncMock, patch

import pytest
from shared_crew_host_isolation import host_isolation  # noqa: F401
from test_shared_crew_admission import A, S, _admit, _Gate, _open, _service

from kiro_crew.shared_crew import admission_start_now as sn
from kiro_crew.shared_crew.admission import Liveness, ReasonCode, RuntimeOwnershipRef
from kiro_crew.shared_crew.contracts import ActionOutcome, ActionType
from kiro_crew.shared_crew.identity import unknown_actor
from kiro_crew.shared_crew.scheduler import Ticket
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import until_parked

pytestmark = pytest.mark.usefixtures("host_isolation")
BOUND = 30.0


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(start=20_000.0)


def _memory(available: float, floor: float = 1.0, cause: str = ""):
    return AsyncMock(return_value=(floor, available, cause))


_ROOMY = _memory(64.0)


_raises = AsyncMock(side_effect=OSError("no reading"))


async def _queued_turn(svc, who=A):
    gate = _Gate()
    running = await _admit(svc, who=who, session="busy", digest="busy")
    queued = await _admit(svc, who=who, session="waiting", digest="waiting")
    assert running.admitted and queued.queued
    task = asyncio.ensure_future(queued.run(gate.body()))
    return queued, gate, task


@pytest.mark.asyncio
async def test_a_forced_start_writes_admitted_and_the_waiter_runs(tmp_path, clock):
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    queued, gate, task = await _queued_turn(svc)
    outcome = await sn.start_now(svc, queued.work.work_id, memory_reader=_ROOMY)
    assert outcome.started and outcome.forced and outcome.over == ("principal",)
    assert outcome.in_use == 1
    await asyncio.wait_for(gate.started.wait(), BOUND)
    record = await svc.current_work(queued.work.work_id)
    assert record.extra[sn.FORCED_KEY] is True
    assert record.extra[sn.FORCED_OVER_KEY] == ["principal"]
    assert record.deadline_at is not None
    gate.release.set()
    assert await asyncio.wait_for(task, BOUND) == "done"
    assert svc.scheduler.forced_in_use() == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("available", "cause", "refused"),
    [(0.5, "", True), (1.0, "", False), (None, "", True), (-1.0, "unanswered", True)]
    + [(-1.0, "", True), (64.0, "cgroup_usage_unreadable", True)],
)
@pytest.mark.parametrize("floor", [1.0, 0.0])
async def test_the_memory_floor_refuses(tmp_path, clock, available, cause, refused, floor):
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    queued, gate, task = await _queued_turn(svc)
    reader = _memory(available, floor=floor, cause=cause) if available is not None else _raises
    outcome = await sn.start_now(svc, queued.work.work_id, memory_reader=reader)
    unreadable = available is None or available < 0 or cause == "cgroup_usage_unreadable"
    refused = refused if floor else unreadable
    assert outcome.started is (not refused)
    if refused:
        assert outcome.reason is ReasonCode.MEMORY_FLOOR
        assert outcome.detail["memory"] == ("unreadable" if unreadable else "below_floor")
        assert svc.scheduler.is_queued(queued.work.work_id)
        assert svc.live_work(queued.work.work_id).state is S.QUEUED
    task.cancel()
    gate.release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), BOUND)


@pytest.mark.asyncio
async def test_the_memory_is_read_only_for_a_turn_that_would_be_forced(tmp_path, clock):
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    running = await _admit(svc, session="busy", digest="busy")
    calls: list[int] = []

    async def counting():
        calls.append(1)
        return 1.0, 64.0, ""

    assert (await sn.start_now(svc, running.work.work_id, memory_reader=counting)).started
    unknown = await sn.start_now(svc, "w_unknown", memory_reader=counting)
    assert unknown.reason is ReasonCode.NOT_QUEUED
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_a_parked_message_or_admission_off_is_not_queued(tmp_path, clock, enabled):
    svc = _service(_open(tmp_path / "t.db", clock), clock, admission_enabled=enabled)
    parked = await _admit(svc, session="busy", digest="p", park=True) if enabled else None
    work_id = parked.work.work_id if parked else "w_any"
    outcome = await sn.start_now(svc, work_id, memory_reader=_ROOMY)
    assert outcome.reason is ReasonCode.NOT_QUEUED


@pytest.mark.asyncio
async def test_two_concurrent_calls_force_exactly_once(tmp_path, clock):
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    queued, gate, task = await _queued_turn(svc)
    work_id = queued.work.work_id
    both = await asyncio.gather(*(sn.start_now(svc, work_id, memory_reader=_ROOMY) for _ in "ab"))
    assert sorted(o.forced for o in both) == [False, True]
    assert all(o.started for o in both)
    assert svc.scheduler.forced_in_use() == 1
    gate.release.set()
    await asyncio.wait_for(task, BOUND)


@pytest.mark.asyncio
async def test_a_failed_admission_write_is_not_reported_started(tmp_path, clock, monkeypatch):
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    queued, gate, task = await _queued_turn(svc)
    store = svc._store
    real = store.advance
    entered = asyncio.Event()
    release = asyncio.Event()

    async def failing(work, state, **kw):
        if state is S.ADMITTED and work.work_id == queued.work.work_id:
            entered.set()
            await release.wait()
            raise OSError("disk full")
        return await real(work, state, **kw)

    monkeypatch.setattr(store, "advance", failing)
    first = asyncio.ensure_future(sn.start_now(svc, queued.work.work_id, memory_reader=_ROOMY))
    await asyncio.wait_for(entered.wait(), BOUND)
    second = asyncio.ensure_future(sn.start_now(svc, queued.work.work_id, memory_reader=_ROOMY))
    await asyncio.sleep(0)
    assert not second.done()
    release.set()
    for outcome in await asyncio.wait_for(asyncio.gather(first, second), BOUND):
        assert not outcome.started
        assert outcome.reason is ReasonCode.RUNTIME_ERROR
    gate.release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), BOUND)
    assert not gate.started.is_set()


@pytest.mark.asyncio
@pytest.mark.parametrize("sender_waits", [False, True])
async def test_an_expired_turn_ends_unless_its_sender_still_waits(tmp_path, clock, sender_waits):
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    queued, gate, task = await _queued_turn(svc)
    live = svc._live[queued.work.work_id]
    live.ticket.wait_while = (lambda: True) if sender_waits else None
    clock.advance(live.ticket.expires_at - clock.time() + 1)
    reader = _ROOMY if sender_waits else _memory(0.5)
    outcome = await sn.start_now(svc, queued.work.work_id, memory_reader=reader)
    assert outcome.started is outcome.forced is sender_waits
    gate.release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), BOUND)
    if not sender_waits:
        assert (outcome.reason, outcome.detail) == (ReasonCode.NOT_QUEUED, {"queue": "expired"})
        assert (await svc.current_work(queued.work.work_id)).state is S.EXPIRED
        assert not gate.started.is_set() and svc.scheduler.forced_in_use() == 0


@pytest.mark.asyncio
async def test_admission_turned_off_during_the_memory_read_forces_nothing(tmp_path, clock):
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    queued, gate, task = await _queued_turn(svc)

    async def disabling():
        svc._limits = dataclasses.replace(svc._limits, enabled=False)
        return 1.0, 64.0, ""

    outcome = await sn.start_now(svc, queued.work.work_id, memory_reader=disabling)
    assert outcome.reason is ReasonCode.NOT_QUEUED and svc.scheduler.forced_in_use() == 0
    task.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [64.0, 0.5])
async def test_a_turn_promoted_during_the_memory_read_is_started(tmp_path, clock, available):
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    queued, gate, task = await _queued_turn(svc)
    work_id = queued.work.work_id
    live = svc._live[work_id]

    async def promoting():
        svc.scheduler.cancel_queued(work_id)
        svc.scheduler._activate(live.ticket)
        await svc._promote(work_id)
        clock.advance(live.ticket.expires_at - clock.time() + 1)
        return 1.0, available, ""

    outcome = await sn.start_now(svc, work_id, memory_reader=promoting)
    assert outcome.started and not outcome.forced
    assert (await svc.current_work(work_id)).state is S.ADMITTED
    gate.release.set()
    await asyncio.wait_for(task, BOUND)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "race",
    ["expired", "cancelled", "lapses", "write_fails", "fails_before", "fails_during"]
    + ["settle_fails_before", "settle_fails_during", "settle_hangs"],
)
async def test_an_end_that_wins_the_race_answers_by_how_it_ends(tmp_path, clock, monkeypatch, race):
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    queued, gate, task = await _queued_turn(svc)
    work_id = queued.work.work_id
    live = svc._live[work_id]
    real, written = svc._store.advance, asyncio.Event()

    async def promote_expired():
        svc.scheduler.cancel_queued(work_id)
        svc.scheduler._activate(live.ticket)
        clock.advance(live.ticket.expires_at - clock.time() + 1)
        asyncio.ensure_future(svc._promote(work_id))
        return 1.0, 64.0, ""

    async def end_failing():  # the ticker's expiry, whose write fails
        await svc._end(live, S.EXPIRED, reason=ReasonCode.QUEUE_EXPIRED)
        return 1.0, 64.0, ""

    async def end_settling():  # the expiry's write is still in flight when this returns
        asyncio.ensure_future(svc._end(live, S.EXPIRED, reason=ReasonCode.QUEUE_EXPIRED))
        await asyncio.sleep(0)
        return 1.0, 64.0, ""

    async def advance(work, state, **kw):
        if "settle" in race and state is S.EXPIRED:
            await written.wait()
        if race == "cancelled" and state is S.ADMITTED:
            await real(work, S.CANCELLED)
        if "fail" in race and state is S.EXPIRED:
            raise OSError("disk full")
        return await real(work, state, **kw)

    monkeypatch.setattr(svc._store, "advance", advance)
    if race == "write_fails":
        clock.advance(live.ticket.expires_at - clock.time() + 1)
    if race == "lapses":  # expires between start_now's check and ``_promote``'s
        monkeypatch.setattr(Ticket, "lapsed", lambda self, now, c=iter([False]): next(c, True))
    if race == "settle_hangs":
        monkeypatch.setattr(sn, "END_SETTLE_SECS", 0)
    if race in ("fails_before", "settle_fails_before", "settle_hangs"):
        await (end_failing if race == "fails_before" else end_settling)()
    readers = {"fails_during": end_failing, "settle_fails_during": end_settling}
    reader = {"expired": promote_expired, **readers}.get(race, _ROOMY)
    call = asyncio.ensure_future(sn.start_now(svc, work_id, memory_reader=reader))
    if "settle_fails" in race:  # the write fails only once Start now waits on the end
        await until_parked(live.ended)
        written.set()
    outcome = await asyncio.wait_for(call, BOUND)
    expected = ReasonCode.RUNTIME_ERROR if "fail" in race else ReasonCode.NOT_QUEUED
    assert (outcome.started, outcome.reason) == (False, expected)
    assert (outcome.detail.get("queue") == "end_unsettled") is (race == "settle_hangs")
    written.set()
    gate.release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), BOUND)
    assert not gate.started.is_set()


@pytest.mark.asyncio
async def test_a_third_start_is_refused_while_two_forced_turns_run(tmp_path, clock):
    store = _open(tmp_path / "t.db", clock)
    svc = _service(store, clock, principal_concurrency=1, crew_concurrency=8)
    await _admit(svc, session="busy", digest="busy")
    cap = sn.START_NOW_EXTRA_MAX
    waiting = [await _admit(svc, session=f"w{i}", digest=f"w{i}") for i in range(cap + 1)]
    *allowed, extra = (w.work.work_id for w in waiting)
    for work_id in allowed:
        assert (await sn.start_now(svc, work_id, memory_reader=_ROOMY)).forced
    refused = await sn.start_now(svc, extra, memory_reader=_ROOMY)
    assert refused.reason is ReasonCode.START_NOW_LIMIT and refused.work.work_id == extra
    assert refused.start_now_usage() == {"in_use": cap, "max": cap}


@pytest.mark.asyncio
@pytest.mark.parametrize("force", [True, False])
async def test_a_restart_counts_only_a_forced_turn_still_running(tmp_path, clock, force):
    path = tmp_path / "t.db"
    store = _open(path, clock)
    svc = _service(store, clock, principal_concurrency=1)
    running = await _admit(svc, session="busy", digest="busy")
    queued = await _admit(svc, session="waiting", digest="waiting")
    if force:
        assert (await sn.start_now(svc, queued.work.work_id, memory_reader=_ROOMY)).forced
    work = store.get_sync((queued if force else running).work.work_id)
    ref = RuntimeOwnershipRef(work.work_id, containment_unit="kirocrew-rt-x.scope")
    store.advance_sync(work, S.RUNNING, runtime=ref)
    store.tasks.close()
    store2 = _open(path, clock)
    alive = lambda r: Liveness.ALIVE if r.containment_unit else Liveness.STOPPED  # noqa: E731
    svc2 = _service(store2, clock, principal_concurrency=1, liveness=alive)
    await svc2.ensure_ready()
    assert sn.forced_in_use(svc2) == {"in_use": int(force), "max": sn.START_NOW_EXTRA_MAX}


def _recorded(outcome=None, refusal="", caller=sn.CALLER_DASHBOARD):
    kw = {"session_key": "dashboard:waiting", "target": "w_1", "outcome": outcome}
    with (
        patch("kiro_crew.shared_crew.audit.schedule_action_audit") as audit,
        patch("kiro_crew.metrics.events.emit_counter") as counter,
    ):
        sn.record_attempt(actor=unknown_actor(None), caller=caller, refusal=refusal, **kw)
    return audit, counter


_O, _R, _A = sn.StartNowOutcome, ReasonCode, ActionOutcome


@pytest.mark.parametrize(
    ("outcome", "refusal", "expected"),
    [
        (
            _O(True, forced=True, over=("principal", "crew")),
            "",
            ("started", "none", "both", _A.APPLIED),
        ),
        (_O(True), "", ("already_started", "none", "none", _A.APPLIED)),
        (
            _O(False, reason=_R.START_NOW_LIMIT),
            "",
            ("refused", "start_now_limit", "none", _A.REJECTED),
        ),
        (_O(False, reason=_R.MEMORY_FLOOR), "", ("refused", "memory_floor", "none", _A.REJECTED)),
        (_O(False, reason=_R.NOT_QUEUED), "", ("refused", "not_queued", "none", _A.REJECTED)),
        (None, sn.REASON_OWNER_ONLY, ("refused", "owner_only", "none", _A.REJECTED)),
        (None, sn.REASON_APP_TOKEN, ("refused", "app_token", "none", _A.REJECTED)),
        (_O(False, reason=_R.RUNTIME_ERROR), "", ("failed", "runtime_error", "none", _A.FAILED)),
    ],
)
def test_each_attempt_is_one_audit_row_and_one_closed_set_count(outcome, refusal, expected):
    audit, counter = _recorded(outcome, refusal)
    metric_outcome, reason, over, audit_outcome = expected
    assert audit.call_count == 1 and counter.call_count == 1
    args, kwargs = audit.call_args
    assert args == (ActionType.START_NOW,)
    assert kwargs["outcome"] is audit_outcome
    assert kwargs["target"] == "w_1"
    assert kwargs["extra"]["code"] == reason
    name, attrs = counter.call_args.args
    assert name == "kirocrew.shared_crew.start_now"
    assert attrs == dict(outcome=metric_outcome, reason=reason, over=over, caller="dashboard")


def test_the_audit_event_keeps_the_extra_and_no_free_text():
    from kiro_crew.shared_crew.audit import new_action_record, security_event

    audit, _counter = _recorded(sn.StartNowOutcome(True, forced=True, over=("crew",), in_use=1))
    extra = (kwargs := audit.call_args.kwargs)["extra"]
    assert set(extra) == {"over", "in_use", "max", "code", "forced", "caller"}
    record = new_action_record(*audit.call_args.args, **kwargs)
    metadata = security_event(record).metadata
    assert {k: metadata[k] for k in extra} == extra


@pytest.mark.parametrize(
    ("caller", "counted"),
    [("dashboard", "dashboard"), ("app", "app"), ("internal", "internal"), ("x", "dashboard")],
)
def test_the_caller_type_reaches_the_audit_and_the_count(caller, counted):
    audit, counter = _recorded(None, sn.REASON_OWNER_ONLY, caller=caller)
    assert audit.call_args.kwargs["extra"]["caller"] == counted
    assert counter.call_args.args[1]["caller"] == counted


@pytest.mark.asyncio
async def test_a_refusal_records_the_measured_forced_count(tmp_path, clock, monkeypatch):
    from kiro_crew.shared_crew import admission_gate

    monkeypatch.setattr(admission_gate, "_SERVICE", None)
    assert "in_use" not in _recorded(None, sn.REASON_OWNER_ONLY)[0].call_args.kwargs["extra"]
    svc = _service(_open(tmp_path / "t.db", clock), clock, principal_concurrency=1)
    queued, gate, task = await _queued_turn(svc)
    assert (await sn.start_now(svc, queued.work.work_id, memory_reader=_ROOMY)).forced
    monkeypatch.setattr(admission_gate, "_SERVICE", svc)
    for outcome in (None, sn.StartNowOutcome(False, reason=ReasonCode.NOT_QUEUED)):
        audit, _counter = _recorded(outcome, sn.REASON_OWNER_ONLY if outcome is None else "")
        assert audit.call_args.kwargs["extra"]["in_use"] == 1
    gate.release.set()
    await asyncio.wait_for(task, BOUND)
