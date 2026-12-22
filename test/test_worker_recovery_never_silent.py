"""A dead worker turn never ends in silence (dashboard/worker_recovery.py).

Every way out of the recovery that starts no turn leaves a later try, the bell or a
filed report; an item read as closed is the one exception, and only a read that
succeeded may say so. Here each await and each store read of ``_resume``,
``_missed`` and ``on_dead_turn`` fails in turn.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from test_worker_recovery import (
    _bound_item,
    _counting_harness,
    _parked,
    _patch_ring,
    _Slot,
    _trace_fails,
    _turn,
)
from work_ledger_helpers import CONDUCTOR, WORKER

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import worker_recovery as wr

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home


def _raise_once(monkeypatch, owner: Any, attr: str, exc: BaseException) -> None:
    """*owner.attr* raises *exc* on its first call, then is the real one."""
    real = getattr(owner, attr)
    left = [1]

    def fake(*a: Any, **k: Any) -> Any:
        if left[0]:
            left[0] = 0
            raise exc
        return real(*a, **k)

    async def afake(*a: Any, **k: Any) -> Any:
        if left[0]:
            left[0] = 0
            raise exc
        return await real(*a, **k)

    monkeypatch.setattr(owner, attr, afake if asyncio.iscoroutinefunction(real) else fake)


def _unreadable_on_read(monkeypatch, nth: int) -> None:
    """The *nth* item read meets a present file it cannot read: a strict read raises,
    any other answers None, as ``work_ledger_store.read_work_item`` documents."""
    real = wl.read_work_item
    calls = [0]

    def read(*a: Any, **k: Any) -> Any:
        calls[0] += 1
        if calls[0] != nth:
            return real(*a, **k)
        if k.get("strict"):
            raise OSError("ledger down")
        return None

    monkeypatch.setattr(wl, "read_work_item", read)


def _ends_loud(rec: wr._Recovery, rung: list[str], filed: list[str]) -> bool:
    return "w" in rec.due or bool(rung) or bool(filed) or "w" in _parked(rec)


def _case(monkeypatch, case: str):
    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard import chat_resume_all as cra
    from kiro_crew.dashboard import state as dstate
    from kiro_crew.memory_startup import MemoryStartupUnavailable

    if case == "first item read":
        _unreadable_on_read(monkeypatch, 1)
    elif case == "memory preparation":
        _raise_once(monkeypatch, cra, "_memory_preparation_settled", MemoryStartupUnavailable("x"))
    elif case == "window load":
        _raise_once(monkeypatch, dstate, "load_window_off_loop", OSError("disk"))
    elif case == "trace":
        _trace_fails(monkeypatch)
    elif case == "continue":
        _raise_once(monkeypatch, ch, "continue_slot_turn", RuntimeError("boom"))
    elif case == "unreadable item after a missed trace":
        _trace_fails(monkeypatch)
        _unreadable_on_read(monkeypatch, 2)
    elif case == "unreadable item after a failed step":
        _raise_once(monkeypatch, cra, "_memory_preparation_settled", OSError("memory store down"))
        _unreadable_on_read(monkeypatch, 2)


CASES = [
    "first item read",
    "memory preparation",
    "window load",
    "trace",
    "continue",
    "unreadable item after a missed trace",
    "unreadable item after a failed step",
]


@pytest.mark.parametrize("on", [True, False], ids=["auto_resume on", "auto_resume off"])
@pytest.mark.parametrize("case", CASES)
def test_a_failed_step_of_a_resume_ends_in_a_later_try(monkeypatch, case, on) -> None:
    monkeypatch.setattr(wr, "auto_resume_on", lambda: on)
    _bound_item()
    rec, resumed, filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    _case(monkeypatch, case)

    async def main() -> None:
        await rec._resume("w", "runtime_died", "")
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert resumed == [] and _ends_loud(rec, rung, filed), (sorted(rec.due), rung, filed)


@pytest.mark.parametrize("on", [True, False], ids=["auto_resume on", "auto_resume off"])
def test_a_failed_read_of_a_dead_turn_ends_in_a_later_try(monkeypatch, on) -> None:
    monkeypatch.setattr(wr, "auto_resume_on", lambda: on)
    _bound_item()
    rec, _resumed, filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    _raise_once(monkeypatch, wl, "read_binding", OSError("ledger down"))
    slot = rec.state._slots.pop("w")
    rec.state._slots[slot.key] = slot
    turn = _turn(WORKER, state=rec.state, slot=slot)

    async def main() -> None:
        await rec.on_dead_turn(turn, "runtime_died", "", "chat_stopped_error")
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert slot.key in rec.due or rung or filed


@pytest.mark.parametrize("step", ["trace", "memory preparation"])
def test_a_chat_closed_while_the_miss_reads_its_item_ends_quietly(monkeypatch, step) -> None:
    """At the bell's miss the chat closed: nothing is left to run, and nothing raises."""
    from kiro_crew.dashboard import chat_resume_all as cra

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    if step == "trace":
        _trace_fails(monkeypatch)
    else:
        _raise_once(monkeypatch, cra, "_memory_preparation_settled", OSError("memory store down"))
    wr.notes(rec.state._slots["w"]).trace_misses = wr.MAX_TRIES - 1
    real = wl.read_work_item
    calls = [0]

    def closes_on_second_read(*a: Any, **k: Any) -> Any:
        calls[0] += 1
        if calls[0] == 2:
            rec.state._slots.pop("w", None)
        return real(*a, **k)

    monkeypatch.setattr(wl, "read_work_item", closes_on_second_read)
    asyncio.run(rec._resume("w", "runtime_died", ""))
    assert rung == [] and "w" not in rec.due


def test_the_miss_count_is_in_a_row(monkeypatch) -> None:
    """Misses, a resume that dispatched, misses again: no bell until MAX_TRIES in a row."""
    import kiro_crew.dashboard.memory_guard_report as mgr

    _bound_item()
    rec, resumed, _filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    landed = mgr.record_gateway_report
    _trace_fails(monkeypatch)
    failing = mgr.record_gateway_report

    async def misses(n: int) -> None:
        for _ in range(n):
            await rec._resume("w", "runtime_died", "")
            rec.due.pop("w", None)

    async def main() -> None:
        await misses(wr.MAX_TRIES - 1)
        monkeypatch.setattr(mgr, "record_gateway_report", landed)
        await rec._resume("w", "runtime_died", "")
        monkeypatch.setattr(mgr, "record_gateway_report", failing)
        await misses(wr.MAX_TRIES - 1)
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert len(resumed) == 1 and rung == []


def test_a_start_the_recovery_took_is_forgotten_once_its_resume_runs(monkeypatch) -> None:
    """A later client-less death that nothing took then rings its bell again."""
    _bound_item()
    rec, resumed, _filed = _counting_harness(monkeypatch)
    wr.notes(rec.state._slots["w"]).start_taken = True
    asyncio.run(rec._resume("w", "start_failed", ""))
    assert resumed and not wr.notes(rec.state._slots["w"]).start_taken
    turn = SimpleNamespace(
        state=rec.state,
        session_key=WORKER,
        slot=SimpleNamespace(key="w"),
        client=None,
        worker_bound=True,
    )
    assert wr.takes_dead_turn(turn, "chat_stopped_connection_dropped") is False


def test_a_chat_closed_before_a_failed_step_is_counted_ends_quietly(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_resume_all as cra

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    worker = rec.state._slots["w"]

    async def closes_then_fails(_state: Any) -> None:
        rec.state._slots.pop("w", None)
        raise OSError("memory store down")

    monkeypatch.setattr(cra, "_memory_preparation_settled", closes_then_fails)
    asyncio.run(rec._resume("w", "runtime_died", ""))
    assert "w" not in rec.due and wr.notes(worker).trace_misses == 0


def test_a_hold_whose_release_fails_is_held_again(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    worker = rec.state._slots["w"]
    worker._queue.append({"kind": "synthetic_recovery", "content": "retry"})

    async def fails(_state: Any, _slot: Any) -> None:
        raise RuntimeError("drain failed")

    monkeypatch.setattr(ch, "_start_next_queued_turn", fails)
    rec.state.push_slots_update = lambda: None

    async def main() -> None:
        await rec._release_hold("w")
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert "w" in rec.holds  # held again: the retry is still queued


def test_a_signed_out_release_resets_the_miss_count(monkeypatch) -> None:
    """The release dispatched, as a resume does: the next miss starts a new run."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    worker = SimpleNamespace(
        key=WORKER.split(":")[-1], running=False, messages=[], _queue=[{"kind": "", "content": "x"}]
    )
    worker._last_turn_auth_required = True
    rec.state._slots["w"] = worker
    rec.state.push_slots_update = lambda: None
    wr.notes(rec.state._slots["w"]).trace_misses = wr.MAX_TRIES - 1
    released: list[str] = []

    async def start_next(_state: Any, slot: Any, *, before_dispatch: Any = None) -> bool:
        if before_dispatch is not None and not before_dispatch():
            return False
        released.append(slot.key)
        return True

    monkeypatch.setattr(ch, "_start_next_queued_turn", start_next)
    asyncio.run(rec._resume("w", "signed_out", ""))
    assert released == [worker.key] and wr.notes(worker).trace_misses == 0


def test_an_unreadable_binding_on_the_resume_path_ends_in_a_later_try(monkeypatch) -> None:
    _bound_item()
    rec, resumed, filed = _counting_harness(monkeypatch)
    real = wl.read_binding
    left = [1]

    def read(*a: Any, **k: Any) -> Any:
        if left[0]:
            left[0] = 0
            if k.get("strict"):
                raise OSError("ledger down")
            return None  # what a non-strict read makes of an unreadable file
        return real(*a, **k)

    monkeypatch.setattr(wl, "read_binding", read)

    async def main() -> None:
        await rec._resume("w", "runtime_died", "")
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())
    assert resumed == [] and "w" in rec.due


def test_the_delay_after_a_miss_grows_with_the_miss_count(monkeypatch) -> None:
    monkeypatch.setattr(wr.random, "uniform", lambda a, b: 1.0)  # no jitter
    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    delays: list[float] = []
    monkeypatch.setattr(rec, "schedule", lambda _n, _r, _d, delay: delays.append(delay))
    for _ in range(3):
        asyncio.run(rec._missed("w", "runtime_died", ""))
    assert delays == [wr.backoff_secs(1), wr.backoff_secs(2), wr.backoff_secs(3)]
    assert delays[0] < delays[1] < delays[2]


def test_a_signed_out_release_that_starts_nothing_keeps_the_miss_count(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    rec, _resumed, _filed = _counting_harness(monkeypatch)
    worker = SimpleNamespace(
        key=WORKER.split(":")[-1], running=False, messages=[], _queue=[{"kind": "", "content": "x"}]
    )
    worker._last_turn_auth_required = True
    rec.state._slots["w"] = worker
    rec.state.push_slots_update = lambda: None
    wr.notes(rec.state._slots["w"]).trace_misses = wr.MAX_TRIES - 1

    async def held(_state: Any, _slot: Any, **_kw: Any) -> bool:
        return False  # a crew pause or the memory barrier holds it

    monkeypatch.setattr(ch, "_start_next_queued_turn", held)
    asyncio.run(rec._resume("w", "signed_out", ""))
    assert wr.notes(worker).trace_misses == wr.MAX_TRIES - 1


# -- a report the recovery files that wrote nothing ---------------------------------

#: Each way ``record_gateway_report`` writes nothing while the item stays open.
FAILED_WRITES = ("acting unit refused", "board dirty", "ledger error", "crew log did not land")
#: Each way it writes nothing because the item stopped being open between the
#: recovery's item read and the write: the item already says where it stands.
ITEM_ANSWERS = ("done", "reasoned", "closed")


def _recording(monkeypatch, item_id: str, cause: str) -> list[dict[str, Any]]:
    """The real ``record_gateway_report`` over a crew log that keeps its entries in a
    list, with *cause* planted; the list it returns is what landed."""
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.dashboard.handlers import work_ledger as wlh
    from kiro_crew.work_ledger_records import CODE_CACHE_DIRTY, WorkLedgerError

    landed: list[dict[str, Any]] = []

    def acting_unit(*_a: Any, **_k: Any) -> Any:
        if cause == "done":
            wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="theirs")
        elif cause == "reasoned":
            wl.apply_worker_report(
                CONDUCTOR, item_id, status="blocked", summary="theirs", reason="needs_human"
            )
        elif cause == "closed":
            wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
        return (None, object()) if cause == "acting unit refused" else ("unit-w", None)

    def on_work_recorded(_unit: str, entry: dict[str, Any], **_k: Any) -> bool:
        if cause == "crew log did not land":
            return False
        landed.append(entry)
        return True

    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(crew_log_emit, "on_work_recorded", on_work_recorded)
    monkeypatch.setattr(wlh, "_acting_unit", acting_unit)
    monkeypatch.setattr(wlh, "_conductor_unit", lambda *_a, **_k: "unit-c")
    if cause == "board dirty":

        async def dirty(*_a: Any, **_k: Any) -> Any:
            return object()

        monkeypatch.setattr(wlh, "_refuse_if_dirty", dirty)
    if cause == "ledger error":

        def refused(*_a: Any, **_k: Any) -> Any:
            raise WorkLedgerError("the store refused", code=CODE_CACHE_DIRTY)

        monkeypatch.setattr(wl, "apply_setup_failure_report", refused)
    return landed


def _report_site(monkeypatch, site: str):
    """A worker whose next recovery step files *site*'s report: the give-up (its tries
    are spent) or the gone conductor's (its conductor has no slot here)."""
    item_id = _bound_item()
    if site == "give-up":
        wl.apply_setup_failure_report(
            CONDUCTOR, item_id, summary=f"{wr.GAVE_UP_PREFIX} {wr.MAX_TRIES} tries. Last: x"
        )
    slot = _Slot(WORKER)
    slots: dict[str, Any] = {slot.key: slot}
    if site == "give-up":
        slots[CONDUCTOR] = _Slot(CONDUCTOR)
    monkeypatch.setattr(wr, "_session_key", lambda s: "dashboard:" + s.key)
    monkeypatch.setattr(wr, "auto_resume_on", lambda: True)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    return wr._Recovery(SimpleNamespace(_slots=slots)), slot, item_id, rung


def _step(rec: wr._Recovery, slot: Any, entry: str) -> None:
    async def main() -> None:
        if entry == "death":
            await rec.on_dead_turn(_turn(WORKER, state=rec.state, slot=slot), "error", "", None)
        else:
            await rec._resume(slot.key, "error", "")
        if rec.task:
            rec.task.cancel()

    asyncio.run(main())


@pytest.mark.parametrize("cause", FAILED_WRITES)
def test_a_give_up_that_wrote_nothing_at_a_new_death_is_tried_again_then_rings(
    monkeypatch, cause
) -> None:
    """A given-up worker dies again: ``takes_dead_turn`` silenced the bell, so a give-up
    that wrote nothing is a miss. It is tried again, and the bell rings from the
    ``MAX_TRIES``-th miss in a row on."""
    rec, slot, item_id, rung = _report_site(monkeypatch, "give-up")
    before = wl.read_work_item(CONDUCTOR, item_id).summary
    landed = _recording(monkeypatch, item_id, cause)
    _step(rec, slot, "death")
    assert slot.key in rec.due and rung == []
    for _ in range(wr.MAX_TRIES - 1):
        _when, reason, detail = rec.due.pop(slot.key)
        asyncio.run(rec._resume(slot.key, reason, detail))
    assert rung == ["chat_stopped_error"] and slot.key not in rec.due
    assert landed == [] and wl.read_work_item(CONDUCTOR, item_id).summary == before


@pytest.mark.parametrize("cause", FAILED_WRITES + ITEM_ANSWERS)
@pytest.mark.parametrize("entry", ["death", "resume"])
@pytest.mark.parametrize("site", ["give-up", "gone conductor"])
def test_a_recovery_report_that_wrote_nothing_is_a_miss_unless_the_item_answers(
    monkeypatch, site, entry, cause
) -> None:
    """Every report the recovery files at the end of a dead turn's path, from the death
    and from a resume, with each way of writing nothing planted alone. A failed write
    leaves a later try; an item that is done, reasoned or closed by then leaves
    nothing: no try, no bell."""
    rec, slot, item_id, rung = _report_site(monkeypatch, site)
    landed = _recording(monkeypatch, item_id, cause)
    _step(rec, slot, entry)
    assert landed == [] and rung == []
    assert (slot.key in rec.due) is (cause in FAILED_WRITES)
    item = wl.read_work_item(CONDUCTOR, item_id)
    if cause == "closed":
        assert item.is_terminal
    elif cause in ITEM_ANSWERS:
        assert item.summary == "theirs"


# -- a failed start of a worker whose item cannot be read as open --------------------


def _start_fails(monkeypatch, *, real_unit: bool):
    """A worker's start fails the way the turn reports it: ``note_turn_failure`` hands it
    to ``retries_start``, then the turn's bell asks ``takes_dead_turn``. Returns the
    bells rung and the crew-log entries that landed."""
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.dashboard import setup_failure_report as sfr
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams
    from kiro_crew.dashboard.handlers import work_ledger as wlh
    from kiro_crew.testing.wait import finished

    landed: list[dict[str, Any]] = []
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(
        crew_log_emit, "on_work_recorded", lambda _u, entry, **_k: landed.append(entry) or True
    )
    if not real_unit:
        monkeypatch.setattr(wlh, "_acting_unit", lambda *_a, **_k: ("unit-w", None))
        monkeypatch.setattr(wlh, "_conductor_unit", lambda *_a, **_k: "unit-c")
    monkeypatch.setattr(wr, "auto_resume_on", lambda: True)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    tracked: list[asyncio.Task[Any]] = []
    monkeypatch.setattr(wr, "_track", lambda _s, task: tracked.append(task))
    turn = _turn(WORKER, state=SimpleNamespace(_slots={}), client=None)
    turn.died_notice = "chat_stopped_error"

    async def main() -> None:
        await sfr.note_turn_failure(turn, "MCP timeout")
        seams._notify_turn_died(turn, "chat_stopped_error")
        await finished(asyncio.gather(*tracked), "asyncio.gather(*tracked)")

    asyncio.run(main())
    return rung, landed


def test_a_hub_workers_failed_start_rings_the_bell_once(monkeypatch) -> None:
    """Its item is on a ``hub:`` board: no slot here holds a crew log for it, so the
    setup-failure report writes nothing, and the bell its start silenced rings."""
    from kiro_crew import remote_dispatch_mailbox as mailbox

    request = mailbox.parse_work_item(
        {
            "conductor_key": "dashboard:chat-9-hub-conductor",
            "item_id": "it_0000abcd",
            "title": "port the gate",
            "acceptance": {"kind": "human_approval"},
        }
    )
    mailbox.open_mailbox(request, WORKER)
    rung, landed = _start_fails(monkeypatch, real_unit=True)
    assert rung == ["chat_stopped_error"] and landed == []
    item = wl.read_work_item(request.board, request.item_id)
    assert (item.status, item.summary) == (None, "")


def test_a_failed_start_whose_report_lands_rings_no_bell(monkeypatch) -> None:
    """An ordinary board whose item read answers nothing at the death (a torn read):
    the setup-failure report lands, and that report is the one word; no bell."""
    item_id = _bound_item()
    monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: None)
    rung, landed = _start_fails(monkeypatch, real_unit=False)
    assert rung == [] and len(landed) == 1
    assert wl.read_work_item(CONDUCTOR, item_id).status == "blocked"


def test_a_failed_start_of_a_closed_items_worker_rings_the_bell_once(monkeypatch) -> None:
    """No item takes the report, so the person gets main's dead-turn bell, once."""
    item_id = _bound_item()
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    rung, landed = _start_fails(monkeypatch, real_unit=False)
    assert rung == ["chat_stopped_error"] and landed == []


@pytest.mark.parametrize("item_state", ["report landed", "closed", "done", "reasoned"])
def test_a_failed_start_rings_unless_its_report_landed(monkeypatch, item_state) -> None:
    """A failed start whose report no item took rings main's dead-turn bell, on any
    board; one whose report landed is told by that report alone."""
    from kiro_crew.crew_log import emit as crew_log_emit
    from kiro_crew.dashboard.handlers import work_ledger as wlh

    item_id = _bound_item()
    if item_state == "report landed":
        monkeypatch.setattr(wr, "open_item", lambda *_a, **_k: None)
    elif item_state == "closed":
        wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    elif item_state == "done":
        wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="theirs")
    else:
        wl.apply_worker_report(
            CONDUCTOR, item_id, status="blocked", summary="theirs", reason="needs_human"
        )
    landed: list[dict[str, Any]] = []
    monkeypatch.setattr(crew_log_emit, "enabled", lambda: True)
    monkeypatch.setattr(
        crew_log_emit, "on_work_recorded", lambda _u, entry, **_k: landed.append(entry) or True
    )
    monkeypatch.setattr(wlh, "_acting_unit", lambda *_a, **_k: ("unit-w", None))
    monkeypatch.setattr(wlh, "_conductor_unit", lambda *_a, **_k: "unit-c")
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    rec = wr._Recovery(SimpleNamespace(_slots={}))
    turn = _turn(WORKER, state=rec.state, client=None)
    asyncio.run(rec.on_dead_turn(turn, "start_failed", "MCP timeout", "chat_stopped_error"))
    assert rung == ([] if item_state == "report landed" else ["chat_stopped_error"])
    assert not rec.due
    assert len(landed) == (1 if item_state == "report landed" else 0)
