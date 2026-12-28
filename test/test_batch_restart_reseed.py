"""A batch start a gateway kill cut between its bind and its seed goes on at the next start.

``_start_one`` commits the bind before it sends the seed, and the worker's session is
made restorable only by the periodic flush, so a ``kill -9`` in between leaves the
item bound to a worker that does not come back (or comes back with no turn). A bound
item is never bound again, so the orphan sweep (``worker_orphans.report_orphans``)
hands a batch item to ``work_dispatch_batch.carry_on``, which restores the worker and
sends its stored seed again (or resumes it, when its seed row did land), counted in
``starts.log``; every other orphan gets the ``blocked`` report.

The kill is a ``BaseException`` raised from the seed's send while the batch's starts
run; the next boot is a fresh start queue, the worker's rows emptied or its slot gone,
and a zero orphan grace. No clock, no sleep. The create, the restore and the send are
doubles here; ``test_batch_restart_birth_record`` runs the same kill through the real
three, from the worker's birth record on disk.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from test_batch_restart_real_writes import (  # noqa: F401 - autouse fixtures
    CONDUCTOR,
    _dispatch,
    _Gateway,
    _live_crew_log,
    _Slot,
)

from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.dashboard import chat_persistence
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.testing.wait import finished, until_parked

pytestmark = pytest.mark.usefixtures("runtime_fabric_on")


class _Killed(BaseException):
    """``kill -9`` of the gateway: nothing in the process answers it."""


class _Boot:
    """The gateway at its next start: the sends, the restores and the audit rows it makes."""

    def __init__(self, monkeypatch, gateway: _Gateway) -> None:
        self.gateway = gateway
        self.sends: list[dict[str, Any]] = []
        self.restored: list[str] = []
        self.audits: list[tuple[str, str, str]] = []
        self.scheduled: list[tuple[str, str]] = []
        self.kill_at_send = False
        self.rows_on_disk: list[dict[str, Any]] = []
        monkeypatch.setattr(routes.session_control, "send_to_target", self.send)
        monkeypatch.setattr(chat_persistence, "rehydrate_slot_from_history_async", self.restore)
        monkeypatch.setattr(
            routes,
            "_audit",
            lambda key, op, outcome, resources="", error="": self.audits.append(
                (outcome, resources, error)
            ),
        )
        monkeypatch.setattr(worker_orphans, "ORPHAN_GRACE_SECS", 0.0)
        monkeypatch.setattr(wr, "_session_key", lambda slot: slot.key)
        boot = self

        class _Rec:
            def schedule(self, name: str, reason: str, detail: str, delay: float) -> None:
                boot.scheduled.append((name, reason))

        monkeypatch.setattr(wr, "recovery", lambda state: _Rec())

    async def send(self, state, *, target: str, **kw: Any) -> None:
        self.sends.append(dict(target=target, **kw))
        if self.kill_at_send:
            raise _Killed
        self.gateway.sent.append(target)

    async def restore(self, state, slot_name: str, **_kw: Any) -> Any:
        self.restored.append(slot_name)
        slot = _Slot(slot_name, created_by=CONDUCTOR)
        slot.messages = list(self.rows_on_disk)
        self.gateway.slots[slot_name] = slot
        return slot


def _kill_at_the_seed(monkeypatch, gateway: _Gateway) -> str:
    """One batch item, its start killed after its bind, at its seed."""

    async def killed(state, *, target: str, **_kw: Any) -> None:
        raise _Killed

    monkeypatch.setattr(routes.session_control, "send_to_target", killed)
    with pytest.raises(_Killed):
        _dispatch(gateway, 1, stop=False)
    (item,) = wl.list_work_items(CONDUCTOR)
    assert item.worker_session_key and item.status is None  # bound, never seeded
    return item.item_id


def _next_boot(monkeypatch, gateway: _Gateway, *, worker_back: bool) -> None:
    """A fresh process: an empty start queue; the worker's session back with no row, or gone."""
    monkeypatch.setattr(batch, "STARTS", batch._Starts())
    batch._TASKS.clear()
    for key in [k for k in gateway.slots if k != CONDUCTOR]:
        gateway.slots[key].messages = []  # its seed row never reached the disk
        if not worker_back:
            del gateway.slots[key]
    gateway.slots[CONDUCTOR].messages = [{"role": "user", "content": "goal"}]
    gateway.live_unit = ""


def _boot(gateway: _Gateway) -> int:
    """``resume_after_start``'s last two steps: the orphan sweep, then the start pass."""

    async def run() -> int:
        told = await worker_orphans.report_orphans(gateway.state)
        await batch.restart_unstarted(gateway.state)
        await asyncio.gather(*list(batch._TASKS))
        return told

    try:
        return asyncio.run(run())
    finally:
        crew_log_emit.flush()


def _starts(item_id: str) -> int:
    return batch.start_counts(wl.conductor_dir(CONDUCTOR))[item_id]


@pytest.mark.parametrize("worker_back", [False, True], ids=["session-gone", "session-unseeded"])
def test_a_start_the_kill_cut_is_recovered_at_the_next_boot(monkeypatch, worker_back) -> None:
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    worker = wl.read_work_item(CONDUCTOR, item_id).worker_session_key
    _next_boot(monkeypatch, gateway, worker_back=worker_back)
    boot = _Boot(monkeypatch, gateway)
    assert _boot(gateway) == 0  # nothing told: it went on
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert (item.state, item.status, item.worker_session_key) == ("open", None, worker)
    assert boot.restored == ([] if worker_back else [worker])
    assert worker in gateway.slots
    (sent,) = boot.sends
    assert sent["target"] == worker and sent["caller_session_key"] == CONDUCTOR
    assert sent["caller_fenced"] is None  # the restart pass's own fence answer
    assert sent["message"] == batch.RESEED_PREFACE + "do 0"
    assert _starts(item_id) == 2  # counted, against auto_resume_tries
    assert ("ok", f"reseed {item_id}", "") in boot.audits


def test_a_restored_worker_whose_seed_row_landed_is_resumed_not_reseeded(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    worker = wl.read_work_item(CONDUCTOR, item_id).worker_session_key
    _next_boot(monkeypatch, gateway, worker_back=False)
    boot = _Boot(monkeypatch, gateway)
    boot.rows_on_disk = [{"role": "user", "content": "do 0"}]
    assert _boot(gateway) == 0
    assert boot.scheduled == [(worker, "restart")]  # today's resume, with its own bound
    assert boot.sends == [] and _starts(item_id) == 1
    assert wl.read_work_item(CONDUCTOR, item_id).status is None


def test_a_crash_loop_is_bounded_by_max_tries(monkeypatch) -> None:
    """Killed at the seed on every boot: each reseed is counted before it is sent, so
    after ``max_tries()`` starts the item gets the ``blocked`` report and no more sends."""
    monkeypatch.setattr(wr, "max_tries", lambda: 3)
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    for starts in (2, 3):
        _next_boot(monkeypatch, gateway, worker_back=True)
        boot = _Boot(monkeypatch, gateway)
        boot.kill_at_send = True
        with pytest.raises(_Killed):
            _boot(gateway)
        assert _starts(item_id) == starts
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)
    assert _boot(gateway) == 1
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.status == "blocked" and item.summary.startswith(worker_orphans.UNSEEDED_SUMMARY)
    assert "Not started again: it was started 3 times." in item.summary
    assert boot.sends == [] and _starts(item_id) == 3


def test_a_reseeds_start_record_waits_for_the_boards_record_lane(monkeypatch) -> None:
    """The start lane holds several starts at once, so a reseed appends its start record
    under the record lane, as every batch start does: one append at a time."""
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)

    async def run() -> int:
        record = batch.STARTS.record_lane()
        async with record:  # another start appending its record
            sweep = asyncio.ensure_future(worker_orphans.report_orphans(gateway.state))
            await until_parked(record, describe=lambda: boot.sends)
            assert boot.sends == [] and _starts(item_id) == 1
        return await finished(sweep, "the orphan sweep")

    try:
        assert asyncio.run(run()) == 0
    finally:
        crew_log_emit.flush()
    worker = wl.read_work_item(CONDUCTOR, item_id).worker_session_key
    assert [sent["target"] for sent in boot.sends] == [worker]
    assert _starts(item_id) == 2


def test_auto_resume_off_files_todays_exact_report(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    _next_boot(monkeypatch, gateway, worker_back=False)
    boot = _Boot(monkeypatch, gateway)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: False)
    assert _boot(gateway) == 1
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert (item.status, item.summary) == ("blocked", worker_orphans.ORPHAN_SUMMARY)
    assert boot.sends == [] and boot.restored == [] and _starts(item_id) == 1


@pytest.mark.parametrize("reads, starts", [(2, 1), (3, 2)], ids=["before-record", "before-send"])
def test_auto_resume_turned_off_while_a_reseed_waits_sends_nothing(
    monkeypatch, reads, starts
) -> None:
    """The sweep read the setting on; it is off at the *reads*-th reading, after a wait."""
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)
    answers = [True] * (reads - 1)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: bool(answers) and answers.pop())
    assert _boot(gateway) == 1
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.status == "blocked" and batch.AUTO_RESUME_OFF in item.summary
    assert boot.sends == [] and _starts(item_id) == starts


def test_a_one_item_dispatch_orphan_keeps_todays_exact_report(monkeypatch) -> None:
    """No stored batch holds the item (a one-item ``work_dispatch``): no seed to send."""
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    for path in (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).glob("*.json"):
        path.unlink()
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)
    assert _boot(gateway) == 1
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert (item.status, item.summary) == ("blocked", worker_orphans.UNSEEDED_SUMMARY)
    assert boot.sends == [] and _starts(item_id) == 1


def test_a_reseed_whose_send_fails_names_why_on_the_blocked_report(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)

    async def refused(state, *, target: str, **kw: Any) -> None:
        boot.sends.append(dict(target=target, **kw))
        raise routes.session_control.SessionControlError("not yours", code="not_creator")

    monkeypatch.setattr(routes.session_control, "send_to_target", refused)
    assert _boot(gateway) == 1
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.status == "blocked"
    assert "Not started again: its seed was not delivered (not_creator: not yours)." in item.summary
    assert len(boot.sends) == 1 and _starts(item_id) == 2  # tried once, counted


def test_a_reseed_the_conductor_session_refuses_files_the_report_with_why(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)

    async def restricted(state, sk) -> str:
        return "restricted"

    monkeypatch.setattr(batch, "_session_refusal", restricted)
    assert _boot(gateway) == 1
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.summary == f"{worker_orphans.UNSEEDED_SUMMARY} Not started again: restricted."
    assert boot.sends == [] and _starts(item_id) == 1


def test_a_worker_whose_session_cannot_be_restored_keeps_the_report_with_why(monkeypatch) -> None:
    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    _next_boot(monkeypatch, gateway, worker_back=False)
    boot = _Boot(monkeypatch, gateway)

    async def gone(state, slot_name: str, **_kw: Any) -> None:
        boot.restored.append(slot_name)
        return None

    monkeypatch.setattr(chat_persistence, "rehydrate_slot_from_history_async", gone)
    assert _boot(gateway) == 1
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert (
        item.summary
        == f"{worker_orphans.ORPHAN_SUMMARY} Not started again: its session could not be restored."
    )
    assert boot.sends == []


def test_one_unreadable_orphan_does_not_stop_the_sweep(monkeypatch) -> None:
    """The first orphan's report raises; the second is still reported."""
    import kiro_crew.dashboard.memory_guard_report as mgr

    orphans = [("chat-1-w", CONDUCTOR, "it_00000001"), ("chat-2-w", CONDUCTOR, "it_00000002")]
    monkeypatch.setattr(worker_orphans, "orphaned_items", lambda live: list(orphans))
    monkeypatch.setattr(worker_orphans, "ORPHAN_GRACE_SECS", 0.0)
    told: list[str] = []

    async def record(
        state, worker_key, conductor_key, item_id, summary, *, apply, operation, **_kw
    ):
        if item_id == "it_00000001":
            raise OSError("its item events cannot be read")
        told.append(item_id)
        return item_id

    monkeypatch.setattr(mgr, "record_gateway_report", record)
    assert asyncio.run(worker_orphans.report_orphans(SimpleNamespace(_slots={}))) == 1
    assert told == ["it_00000002"]


def test_a_sweep_that_raises_still_lets_the_start_pass_run(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_resume_all as cra
    from kiro_crew.dashboard import transient_resume

    ran: list[str] = []

    async def settled(state) -> None:
        return None

    async def sweep(state) -> int:
        ran.append("sweep")
        raise RuntimeError("the sweep broke")

    async def start_pass(state) -> int:
        ran.append("start pass")
        return 0

    async def nothing(*_a: Any) -> None:
        return None

    monkeypatch.setattr(cra, "_memory_preparation_settled", settled)
    monkeypatch.setattr(cra, "collect_interrupted_idle", lambda *a, **k: [])
    monkeypatch.setattr(transient_resume, "reschedule_after_start", nothing)
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    monkeypatch.setattr(worker_orphans, "report_orphans", sweep)
    monkeypatch.setattr(batch, "restart_unstarted", start_pass)
    asyncio.run(wr.resume_after_start(SimpleNamespace(_slots={})))
    assert ran == ["sweep", "start pass"]


def test_the_longest_seed_a_batch_takes_is_sent_again_whole(monkeypatch) -> None:
    """With the restart notice in front it would pass the send's own limit."""
    from kiro_crew.dashboard.session_control_parts.session_messaging import MAX_SEND_MESSAGE_CHARS

    gateway = _Gateway(monkeypatch)
    item_id = _kill_at_the_seed(monkeypatch, gateway)
    board = wl.conductor_dir(CONDUCTOR)
    session, spec = batch.stored_specs(board)[item_id]
    seed = "s" * MAX_SEND_MESSAGE_CHARS
    batch.store_specs(board, "b_00000001", session, {item_id: {**spec, "seed": seed}})
    for path in (board / batch.BATCH_DIR).glob("b_*.json"):
        if path.name != "b_00000001.json":
            path.unlink()
    _next_boot(monkeypatch, gateway, worker_back=True)
    boot = _Boot(monkeypatch, gateway)
    assert _boot(gateway) == 0
    assert [sent["message"] == seed for sent in boot.sends] == [True]
