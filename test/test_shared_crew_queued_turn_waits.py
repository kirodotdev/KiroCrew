"""A person's message sent from an open chat waits for capacity as long as that chat is open.

Without this, a message queued behind long turns ended after five minutes with
"This message did not start: Crew capacity (queue expired)", a dead end the
person could only answer by sending again. Every other queued work (an app, a
script cron, an agent, a channel reply) keeps the plain queue expiry.

The rule is decided once, at admission (``Ticket.wait_while``), and read at
each place that can end queued work for its age: the scheduler's expiry, the
promotion and start-time revalidation, and the parked-message sweep.
"""

from __future__ import annotations

import asyncio
import subprocess
from types import SimpleNamespace

import pytest

from kiro_crew.config.sections_shared_crew import (
    QUEUE_EXPIRY_SECONDS,
    effective_limits,
    shared_crew_config_from,
)
from kiro_crew.dashboard.agent_origin import note_person_send
from kiro_crew.dashboard.slot_queue_repository import SlotQueueRepository
from kiro_crew.shared_crew import admission_entry as entry
from kiro_crew.shared_crew import admission_gate as ag
from kiro_crew.shared_crew import turn_gate
from kiro_crew.shared_crew.admission import Liveness, OperationState, ReasonCode
from kiro_crew.shared_crew.attribution import author_meta
from kiro_crew.shared_crew.containment import ContainmentReport, SliceManager
from kiro_crew.shared_crew.contracts import (
    ActorContext,
    EnforcementLevel,
    Provenance,
    Transport,
)
from kiro_crew.shared_crew.identity import tailnet_principal
from kiro_crew.shared_crew.scheduler import FairScheduler, SchedulerLimits, Ticket, WorkClass
from kiro_crew.shared_crew.work_store import WorkStore
from kiro_crew.taskq import lanes
from kiro_crew.taskq.store import TaskStore
from kiro_crew.testing.clock import ManualClock
from kiro_crew.testing.wait import async_wait_until

S = OperationState
BOUND = 30.0
ALICE = tailnet_principal("alice@example.com", "laptop.tail.ts.net", Provenance.TAILSCALE_SERVE)


class _State:
    """The two slot lookups ``slot_is_live`` reads; closing a chat drops its slot."""

    def __init__(self) -> None:
        self._slots: dict[str, SimpleNamespace] = {}
        self.sessions = None

    def get_slot(self, key: str):
        return self._slots.get(key)

    def open(self, key: str) -> SimpleNamespace:
        self._slots[key] = SimpleNamespace(
            key=key, is_closing=False, linked_session_key="", _queue=[]
        )
        return self._slots[key]

    def close(self, key: str) -> None:
        self._slots.pop(key, None)


class _Req(dict):
    headers: dict = {}

    def __init__(self, state: _State, *, person: bool | None) -> None:
        super().__init__()
        self.app = {"state": state}
        if person is not None:
            note_person_send(state, person, self)


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(start=50_000.0)


@pytest.fixture
def state() -> _State:
    return _State()


@pytest.fixture
def service(tmp_path, clock, monkeypatch):
    store = WorkStore(TaskStore(tmp_path / "t.db", clock=clock.time).open(), clock=clock.time)
    limits = effective_limits(
        shared_crew_config_from({"admission_enabled": True, "principal_concurrency": 1}),
        auto_crew_concurrency=8,
    )
    report = ContainmentReport(
        platform="linux",
        available=True,
        reason="",
        cpu=True,
        memory=True,
        pids=True,
        level=EnforcementLevel.BEST_EFFORT,
        hard_ready=True,
        slices_enabled=True,
    )
    svc = ag.AdmissionService(
        store,
        limits=limits,
        clock=clock.time,
        containment_probe=lambda: report,
        slices=SliceManager(
            runner=lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
            systemctl="/usr/bin/systemctl",
        ),
        liveness=lambda ref: Liveness.STOPPED,
    )

    async def _current():
        return svc

    monkeypatch.setattr(ag, "current_service", _current)
    monkeypatch.setattr(ag, "_SERVICE", svc)
    monkeypatch.setattr(lanes, "_LANE_RESOLVER", svc.budget_for_session)
    yield svc
    entry._PENDING_SLOTS.clear()


async def _queue_behind_a_long_turn(state, *, person: bool | None = True):
    """Run turn "a" until released, and queue chat "b"'s send behind it on one budget."""
    state.open("a")
    state.open("b")
    first = await entry.admit_chat_turn(
        _Req(state, person=True), session_key="s1", slot_key="a", message="one"
    )
    second = await entry.admit_chat_turn(
        _Req(state, person=person), session_key="s2", slot_key="b", message="two"
    )
    assert first.admitted and second.queued
    release = asyncio.Event()
    ran: list[str] = []
    ended: list[bool] = []

    async def turn(name):
        ran.append(name)
        if name == "a":
            await release.wait()
        return name

    long = asyncio.ensure_future(
        entry.admitted_chat_turn("a", first, turn("a"), still_live=lambda: True, on_ended=list)
    )
    waiting = asyncio.ensure_future(
        entry.admitted_chat_turn(
            "b",
            second,
            turn("b"),
            still_live=lambda: state.get_slot("b") is not None,
            on_ended=lambda: ended.append(True),
        )
    )
    await async_wait_until(lambda: entry.admission_pending("b"))
    return second, release, ran, ended, long, waiting


async def _ended_reason(service, work_id):
    rec = service.live_work(work_id) or await service.current_work(work_id)
    return rec.reason


@pytest.mark.asyncio
async def test_a_persons_send_in_an_open_chat_outlives_the_queue_expiry(service, clock, state):
    second, release, ran, ended, long, waiting = await _queue_behind_a_long_turn(state)
    for _ in range(3):
        clock.advance(QUEUE_EXPIRY_SECONDS + 1)
        await service.tick()
    assert service.live_work(second.work.work_id).state is S.QUEUED
    assert ended == []
    release.set()
    assert await asyncio.wait_for(long, BOUND) == "a"
    assert await asyncio.wait_for(waiting, BOUND) == "b"
    assert ran == ["a", "b"]


@pytest.mark.asyncio
async def test_capacity_freed_past_the_expiry_before_any_tick_starts_the_turn(
    service, clock, state
):
    second, release, ran, ended, long, waiting = await _queue_behind_a_long_turn(state)
    # No tick has run since the expiry passed: the promotion and the start-time
    # revalidation read the open chat themselves.
    clock.advance(QUEUE_EXPIRY_SECONDS + 10)
    release.set()
    assert await asyncio.wait_for(long, BOUND) == "a"
    assert await asyncio.wait_for(waiting, BOUND) == "b"
    assert ran == ["a", "b"] and ended == []


@pytest.mark.asyncio
async def test_a_send_no_person_typed_keeps_the_plain_expiry(service, clock, state):
    second, release, ran, ended, long, waiting = await _queue_behind_a_long_turn(
        state, person=False
    )
    clock.advance(QUEUE_EXPIRY_SECONDS + 1)
    await service.tick()
    assert await asyncio.wait_for(waiting, BOUND) is None
    assert await _ended_reason(service, second.work.work_id) is ReasonCode.QUEUE_EXPIRED
    release.set()
    assert await asyncio.wait_for(long, BOUND) == "a"
    assert ran == ["a"]


@pytest.mark.asyncio
async def test_a_persons_send_whose_chat_closed_ends_at_once_and_frees_its_place(
    service, clock, state
):
    second, release, ran, ended, long, waiting = await _queue_behind_a_long_turn(state)
    state.close("b")
    await service.tick()  # at once: no expiry has to pass
    assert await asyncio.wait_for(waiting, BOUND) is None
    assert await _ended_reason(service, second.work.work_id) is ReasonCode.QUEUE_EXPIRED
    assert not service._scheduler.is_queued(second.work.work_id) and ended == [True]
    assert _queued(service, second.work.budget_key) == (0, 0)
    release.set()
    assert await asyncio.wait_for(long, BOUND) == "a"
    assert ran == ["a"]


@pytest.mark.parametrize(
    ("person", "waits"),
    [(True, True), (False, False), (None, False)],
    ids=["person", "app-cron-or-agent", "route-never-said"],
)
def test_only_a_send_the_route_judged_a_persons_waits(state, person, waits):
    state.open("b")
    check = entry._person_wait(_Req(state, person=person), "b")
    assert (check is not None) is waits
    if check is not None:
        assert check() is True
        state.close("b")
        assert check() is False


def test_the_scheduler_keeps_a_waiting_ticket_in_its_place():
    clock = ManualClock(start=1_000.0)
    limits = SchedulerLimits(
        principal_active=1,
        principal_children=3,
        principal_queue=4,
        crew_active=4,
        crew_children=6,
        crew_queue=10,
    )
    s = FairScheduler(limits, clock=clock.time)
    open_chat = [True]

    def ticket(work_id, **kw):
        return Ticket(
            work_id=work_id,
            budget_key="p_alice",
            session_key="s",
            work_class=WorkClass.ROOT,
            expires_at=clock.time() + 300,
            **kw,
        )

    s.submit(ticket("run"))
    s.submit(ticket("waits", wait_while=lambda: open_chat[0]))
    s.submit(ticket("plain"))
    clock.advance(301)
    assert [t.work_id for t in s.expire()] == ["plain"]
    # Still first in line: the next freed slot goes to it.
    assert [t.work_id for t in s.release("run").admitted] == ["waits"]

    # Its chat closing ends it on the next check, long before its expiry.
    s.submit(ticket("later", wait_while=lambda: open_chat[0]))
    assert s.expire() == ()
    open_chat[0] = False
    assert [t.work_id for t in s.expire()] == ["later"]


def _queued(service, budget_key):
    """(principal, crew) queued counts, parked messages included."""
    principal, crew = service._scheduler.usage(budget_key)
    return principal.queued, crew.queued


async def _park(service, state, key="b", *, person=True, text="two"):
    """A message sent to busy chat *key*: parked work, its queue entry, the stamp."""
    slot = state.get_slot(key) or state.open(key)
    admission = await entry.admit_queued_send(
        _Req(state, person=person), session_key="s-" + key, slot_key=key, message=text
    )
    assert admission.queued, admission
    queue_id = "q%d" % len(service._live)
    slot._queue.append({"id": queue_id, "content": text, "meta": {}})
    entry.stamp_queued_work(slot, queue_id, admission)
    await service.tick()  # the entry is seen in the queue: still wanted
    assert service.live_work(admission.work.work_id).state is S.QUEUED
    return admission, queue_id


def _cancel_card(state, key, queue_id):  # also a second device's cancel, a steer, a stale drop
    SlotQueueRepository().queue_remove_by_id(state.get_slot(key), queue_id)


def _clear_queue(state, key, queue_id):  # Stop clears the queue
    state.get_slot(key)._queue.clear()


def _rewrite_queue(state, key, queue_id):  # rewind or reorder rebuilds it without the entry
    state.get_slot(key)._queue[:] = []


def _close_chat(state, key, queue_id):  # close, delete, archive, the bot or session removed
    state.close(key)


def _replace_chat(state, key, queue_id):  # reset or handed off: a new slot, an empty queue
    state.close(key)
    state.open(key)


EXITS = [_cancel_card, _clear_queue, _rewrite_queue, _close_chat, _replace_chat]


@pytest.fixture
def probed(service, state):
    from kiro_crew.shared_crew import host_hooks

    service.set_parked_probe(host_hooks.parked_probe(state))
    return service


@pytest.mark.asyncio
@pytest.mark.parametrize("leave", EXITS, ids=lambda f: f.__name__.strip("_"))
async def test_a_parked_message_that_leaves_the_queue_frees_its_place_on_the_next_tick(
    probed, state, leave
):
    admission, queue_id = await _park(probed, state)
    leave(state, "b", queue_id)
    await probed.tick()  # no expiry has to pass
    assert probed.live_work(admission.work.work_id) is None
    assert _queued(probed, admission.work.budget_key) == (0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("leave", EXITS, ids=lambda f: f.__name__.strip("_"))
async def test_queue_then_leave_never_fills_the_queue(probed, state, leave):
    cycles = probed._limits.principal_queue + 2
    for n in range(cycles):
        admission, queue_id = await _park(probed, state, text="m%d" % n)
        leave(state, "b", queue_id)
        await probed.tick()
    assert _queued(probed, admission.work.budget_key) == (0, 0)
    # So cancelling can never reach principal_queue_full.
    await _park(probed, state, text="after")


@pytest.mark.asyncio
async def test_an_edited_queued_message_stays_wanted(probed, state):
    admission, queue_id = await _park(probed, state)
    assert SlotQueueRepository().queue_edit_by_id(state.get_slot("b"), queue_id, "new words")
    await probed.tick()
    assert probed.live_work(admission.work.work_id).state is S.QUEUED


@pytest.mark.asyncio
async def test_the_drain_taking_the_entry_keeps_the_work_for_its_turn(probed, clock, state):
    """Between the drain taking the queue entry and the turn starting the work the
    entry is gone; the hand-off keeps the work for one expiry at most."""
    admission, queue_id = await _park(probed, state)
    work_id = admission.work.work_id
    clock.advance(QUEUE_EXPIRY_SECONDS - 1)  # its expiry is a second away when the drain takes it
    await probed.tick()
    taken = list(state.get_slot("b")._queue)
    _cancel_card(state, "b", queue_id)  # the drain's pop
    with turn_gate.queued_work(taken):
        pass
    await probed.tick()
    assert probed.live_work(work_id).state is S.QUEUED
    clock.advance(QUEUE_EXPIRY_SECONDS - 1)
    await probed.tick()
    assert probed.live_work(work_id).state is S.QUEUED
    # A turn that never started it does not hold the place forever.
    clock.advance(2)
    await probed.tick()
    assert probed.live_work(work_id) is None
    assert _queued(probed, admission.work.budget_key) == (0, 0)


@pytest.mark.asyncio
async def test_a_restart_leaves_no_queued_work(probed, state, tmp_path, clock):
    admission, _queue_id = await _park(probed, state)
    restarted = ag.AdmissionService(
        probed._store,
        limits=probed._limits,
        clock=clock.time,
        containment_probe=probed._containment_probe,
        slices=probed._slices,
        liveness=lambda ref: Liveness.STOPPED,
    )
    await restarted.ensure_ready()
    assert _queued(restarted, admission.work.budget_key) == (0, 0)
    assert (await restarted.current_work(admission.work.work_id)).state is S.CANCELLED


def _entry(author=None, **extra):
    meta = {"author": author} if author is not None else {}
    return {"id": "q", "meta": meta, **extra}


def _people_author():
    return author_meta(ActorContext(principal=ALICE, request_id="r", transport=Transport.HTTP))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entries", "waits"),
    [
        ([_entry(_people_author())], True),
        ([_entry(_people_author()), _entry()], False),
        ([_entry(_people_author(), _restored_from_disk=True)], False),
    ],
    ids=["a-persons", "with-automation", "restored"],
)
async def test_a_drained_turn_admitted_afresh_waits_only_for_peoples_messages(
    monkeypatch, state, entries, waits
):
    slot = state.open("b")
    seen: list = []

    class _Stop(Exception):
        pass

    async def no_parked(*_a, **_kw):
        return None

    async def admit_turn(**kw):
        seen.append(kw.get("wait_while"))
        raise _Stop

    monkeypatch.setattr(turn_gate, "_start_parked", no_parked)
    monkeypatch.setattr(turn_gate, "admit_turn", admit_turn)

    async def run():
        raise AssertionError("never runs here")

    with turn_gate.queued_work(entries):
        with pytest.raises(_Stop):
            await turn_gate.gate_turn(state, slot, "two", {}, run)
    (check,) = seen
    assert (check is not None) is waits
    if check is not None:
        assert check() is True
        state.close("b")
        assert check() is False


# -- who may end a parked message's work: the states in the shared-crew spec ----------


async def _held(service, monkeypatch, attr_owner, name, run):
    """Run *run()* while ``attr_owner.name`` is held at its call; return (task, release)."""
    reached, release = asyncio.Event(), asyncio.Event()
    original = getattr(attr_owner, name)

    async def held(*args, **kwargs):
        reached.set()
        await release.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(attr_owner, name, held)
    task = asyncio.ensure_future(run())
    await asyncio.wait_for(reached.wait(), BOUND)
    return task, release


@pytest.mark.asyncio
@pytest.mark.parametrize("hold", ["accept", "charge"], ids=["record-write", "storage-charge"])
async def test_a_tick_while_the_send_is_still_admitting_keeps_its_work(
    probed, clock, state, monkeypatch, hold
):
    state.open("b")
    owner = probed._store if hold == "accept" else probed._storage
    await probed.ensure_ready()
    # The send waits behind another admission first, so its expires_at (taken
    # before the lock) is already past when it reserves its place.
    await probed._lock.acquire()
    send = asyncio.ensure_future(
        entry.admit_queued_send(
            _Req(state, person=True), session_key="s-b", slot_key="b", message="two"
        )
    )
    await async_wait_until(lambda: bool(probed._lock._waiters))  # past its expires_at read
    clock.advance(QUEUE_EXPIRY_SECONDS + 1)
    probed._lock.release()
    waiting, release = await _held(probed, monkeypatch, owner, hold, lambda: send)
    (reserved,) = probed._scheduler.parked_tickets()
    await probed.tick()
    await probed.tick()
    assert probed._scheduler.is_parked(reserved.work_id)
    release.set()
    admission = await asyncio.wait_for(waiting, BOUND)
    assert admission.work.work_id == reserved.work_id
    slot = state.get_slot("b")
    slot._queue.append({"id": "q1", "content": "two", "meta": {}})
    entry.stamp_queued_work(slot, "q1", admission)
    await probed.tick()
    started = await probed.start_parked([reserved.work_id])
    assert started is not None and started.work.work_id == reserved.work_id


async def _in_state(service, clock, state, name):
    """A parked message in state *name*; returns (admission, message_still_wanted)."""
    slot = state.get_slot("b") or state.open("b")
    admission = await entry.admit_queued_send(
        _Req(state, person=True), session_key="s-b", slot_key="b", message=name
    )
    queue_id = "q-" + name
    if name == "being_sent":
        return admission, True
    slot._queue.append({"id": queue_id, "content": name, "meta": {}})
    entry.stamp_queued_work(slot, queue_id, admission)
    if name == "in_queue":
        return admission, True
    taken = [item for item in slot._queue if item["id"] == queue_id]
    _cancel_card(state, "b", queue_id)
    if name == "handed_off":
        with turn_gate.queued_work(taken):
            pass
        return admission, True
    return admission, False  # left_queue


# (state, after its expiry?) -> whether one tick ends the work.
STATE_TABLE = {
    ("being_sent", False): False,
    ("being_sent", True): True,  # a send that never finished
    ("in_queue", False): False,
    ("in_queue", True): False,
    ("left_queue", False): True,
    ("left_queue", True): True,
    ("handed_off", False): False,
    ("handed_off", True): True,  # a turn that never started it
}


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "late"), list(STATE_TABLE), ids=lambda v: str(v))
async def test_one_tick_follows_the_state_table(probed, clock, state, name, late):
    admission, wanted = await _in_state(probed, clock, state, name)
    work_id = admission.work.work_id
    if late:
        clock.advance(QUEUE_EXPIRY_SECONDS + 1)
    await probed.tick()
    ends = STATE_TABLE[(name, late)]
    # Never ends work whose message is still in the queue; always ends it once gone.
    assert not (ends and name == "in_queue")
    assert ends or wanted
    durable = await probed.current_work(work_id)
    assert (durable.state in (S.CANCELLED, S.EXPIRED)) is ends
    assert probed._scheduler.is_parked(work_id) is not ends
    assert _queued(probed, admission.work.budget_key) == ((0, 0) if ends else (1, 1))


@pytest.mark.asyncio
async def test_a_sweep_does_not_end_work_the_drain_adopted_while_it_paused(
    probed, clock, state, monkeypatch
):
    gone, _ = await _in_state(probed, clock, state, "left_queue")
    follower, _ = await _in_state(probed, clock, state, "handed_off")
    clock.advance(QUEUE_EXPIRY_SECONDS + 1)  # both are due on this tick
    primary, _ = await _in_state(probed, clock, state, "handed_off")
    original_end = probed._end
    paused, resume = asyncio.Event(), asyncio.Event()

    async def end(live, *args, **kwargs):
        if live.work.work_id == gone.work.work_id:
            paused.set()
            await resume.wait()
        return await original_end(live, *args, **kwargs)

    monkeypatch.setattr(probed, "_end", end)
    sweep = asyncio.ensure_future(probed.tick())
    await asyncio.wait_for(paused.wait(), BOUND)
    # While the sweep waits on one end, the drain merges the overdue one into a turn.
    started = await probed.start_parked([primary.work.work_id, follower.work.work_id])
    assert started is not None and started.work.work_id == primary.work.work_id
    resume.set()
    await asyncio.wait_for(sweep, BOUND)
    merged = probed._live[follower.work.work_id]
    assert merged.work.state is S.QUEUED and merged.merged_into == primary.work.work_id


@pytest.mark.asyncio
async def test_a_stamp_survives_the_queue_id_cache(probed, state):
    admission, queue_id = await _park(probed, state)
    probed._queue_ids.clear()  # the bounded cache dropped it
    _cancel_card(state, "b", queue_id)
    await probed.tick()
    assert probed.live_work(admission.work.work_id) is None
