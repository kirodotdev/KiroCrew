"""A batch's starts stop with the gateway and its unstarted items start again after it.

Covers ``dashboard/work_dispatch_batch.py``: a stopping gateway starts nothing more and
the start in flight ends not started (open, no worker, no report, no decide); the start
pass after a restart starts exactly the unstarted items, once, for a live conductor on
its own board; a second chooser running at the same time starts none twice; and
``worker_recovery.resume_after_start`` runs that pass only after memory is ready.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from work_ledger_helpers import CONDUCTOR, _new_item

from kiro_crew import fabric_session_create as session_create_fabric
from kiro_crew import shutdown_event
from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import work_dispatch_batch as batch
from kiro_crew.dashboard import worker_orphans
from kiro_crew.dashboard import worker_recovery as wr
from kiro_crew.dashboard.handlers import fabric_work_ledger_conductor as batch_fabric
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.testing.wait import async_wait_until, await_until

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home


@pytest.fixture(autouse=True)
def _not_stopping():
    shutdown_event.clear()
    yield
    shutdown_event.clear()


class _Gateway:
    """The session-control verbs a start calls, recorded; a hook may run inside each."""

    def __init__(self, monkeypatch) -> None:
        self.created: list[str] = []
        self.closed: list[str] = []
        self.sent: list[str] = []
        self.on_create: Any = None
        self.on_send: Any = None
        monkeypatch.setattr(sc, "create_session", self.create)
        monkeypatch.setattr(sc, "close_target", self.close)
        monkeypatch.setattr(sc, "send_to_target", self.send)
        monkeypatch.setattr(sc, "prewarm_enabled_check", self.nothing)
        monkeypatch.setattr(session_create_fabric, "release_ledger_exempt", lambda *a, **k: None)
        monkeypatch.setattr(batch, "_seat_refusal", lambda *a, **k: None)

    async def nothing(self) -> None:
        return None

    async def create(self, state, *, ledger_item_id: str, **_kw) -> dict:
        target = f"chat-{100 + len(self.created)}-w"
        self.created.append(ledger_item_id)
        if self.on_create is not None:
            self.on_create()
        return {"target": target}

    async def close(self, state, *, caller_session_key: str, target: str) -> None:
        self.closed.append(target)

    async def send(self, state, *, target: str, **_kw) -> None:
        self.sent.append(target)
        if self.on_send is not None:
            self.on_send()


class _Writes:
    """The conductor's writes: ``bind`` is the real ledger bind, ``write`` is recorded."""

    def __init__(self) -> None:
        self.writes: list[tuple[str, dict]] = []

    async def write(self, action: str, fields: dict) -> str:
        self.writes.append((action, fields))
        return ""

    async def bind(self, item_id: str, worker: str) -> str:
        await asyncio.to_thread(
            wl.apply_conductor_action, CONDUCTOR, "bind", item_id=item_id, worker_session_key=worker
        )
        return ""


def _items(n: int) -> list[str]:
    return [_new_item(title=f"w{i}") for i in range(n)]


def _unstarted(item_id: str) -> bool:
    item = wl.read_work_item(CONDUCTOR, item_id)
    return (
        item is not None
        and item.state == "open"
        and not item.worker_session_key
        and item.status is None
        and not item.decision
    )


def _run_starts(gateway: _Gateway, writes: _Writes, ids: list[str]) -> None:
    (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).mkdir(parents=True, exist_ok=True)
    queue = [(i, {"title": "w", "seed": "go"}) for i in ids]
    batch.STARTS.add(CONDUCTOR, ids)
    asyncio.run(
        batch.start_items(
            SimpleNamespace(),
            CONDUCTOR,
            {},
            queue,
            fence=None,
            write=writes.write,
            bind=writes.bind,
        )
    )


def test_a_stop_during_a_batch_leaves_the_rest_unstarted_with_no_report(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    width = batch.BATCH_START_WIDTH
    ids = _items(width + 2)
    gateway.on_send = shutdown_event.set
    _run_starts(gateway, writes, ids)
    # The starts in flight when the stop lands end as one alone would: bound before it,
    # seeded; not yet bound, its session closed. None begins after it.
    assert 1 <= len(gateway.sent) <= len(gateway.created) <= width
    assert len(gateway.closed) == len(gateway.created) - len(gateway.sent)
    assert sum(_unstarted(i) for i in ids) == len(ids) - len(gateway.sent)
    assert writes.writes == []
    assert batch.queued_item_ids(CONDUCTOR) == frozenset()
    assert batch.queued_item_ids(CONDUCTOR) == frozenset()


def test_the_start_in_flight_ends_not_started_when_its_create_returns(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)
    gateway.on_create = shutdown_event.set
    _run_starts(gateway, writes, [item])
    assert gateway.created == [item] and gateway.closed == ["chat-100-w"]
    assert gateway.sent == [] and writes.writes == []
    assert _unstarted(item)


def test_a_create_that_fails_while_stopping_writes_no_decide(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)

    async def refused(*_a, **_k):
        shutdown_event.set()
        raise sc.SessionControlError("stopping", code="shutting_down", status=503)

    monkeypatch.setattr(sc, "create_session", refused)
    _run_starts(gateway, writes, [item])
    assert writes.writes == [] and _unstarted(item)


def test_a_start_waiting_for_a_seat_ends_not_started(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)

    def full(*_a, **_k):
        shutdown_event.set()
        return "the gateway's live-session cap"

    monkeypatch.setattr(batch, "_seat_refusal", full)
    _run_starts(gateway, writes, [item])
    assert gateway.created == [] and writes.writes == [] and _unstarted(item)


def test_the_same_item_queued_twice_is_started_once(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)
    queue = [(item, {"title": "w", "seed": "go"})]
    (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR).mkdir(parents=True, exist_ok=True)

    async def both() -> None:
        await asyncio.gather(
            *(
                batch.start_items(
                    SimpleNamespace(),
                    CONDUCTOR,
                    {},
                    list(queue),
                    fence=None,
                    write=writes.write,
                    bind=writes.bind,
                )
                for _ in range(2)
            )
        )

    asyncio.run(both())
    assert gateway.created == [item] and writes.writes == []


def test_an_item_closed_while_queued_is_not_started(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item, state="abandoned")
    _run_starts(gateway, writes, [item])
    assert gateway.created == [] and writes.writes == []


def _stored_batch(ids: list[str]) -> None:
    template = {"agent": "kirocrew-worker"}
    specs = {i: {"title": "w", "acceptance": {"kind": "human_approval"}, "seed": "go"} for i in ids}
    batch.store_specs(wl.conductor_dir(CONDUCTOR), "b_test", template, specs)


def _live(*keys: str) -> SimpleNamespace:
    return SimpleNamespace(_slots={k: SimpleNamespace(key=k) for k in keys})


def _admit(monkeypatch, writes: _Writes) -> None:
    """The session gate and fence admit; the gate's own pairing is tested below."""

    async def admitted(state, sk) -> str:
        return ""

    async def passes(state, slot, sk, *, answers=None) -> str:
        return ""

    monkeypatch.setattr(batch, "_session_refusal", admitted)
    monkeypatch.setattr(batch, "_tool_gate_refusal", passes)
    monkeypatch.setattr(batch, "scope_fence", lambda *_a: (None, ""))
    monkeypatch.setattr(
        batch_fabric,
        "_batch_writers",
        lambda state, key, attested_caller="": (writes.write, writes.bind),
    )


def _start_pass(monkeypatch, state: Any, writes: _Writes) -> int:
    _admit(monkeypatch, writes)

    async def run() -> int:
        started = await batch.restart_unstarted(state)
        await asyncio.gather(*list(batch._TASKS))
        return started

    return asyncio.run(run())


def test_the_start_pass_starts_exactly_the_unstarted_items_once(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    bound, unstarted, closed = _items(3)
    single = _new_item(title="dispatched alone")
    _stored_batch([bound, unstarted, closed])
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=bound, worker_session_key="chat-9-w")
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=closed, state="abandoned")
    audits: list[str] = []
    monkeypatch.setattr(
        routes, "_audit", lambda key, op, outcome, resources="": audits.append(resources)
    )
    assert _start_pass(monkeypatch, _live(CONDUCTOR), writes) == 1
    assert gateway.created == [unstarted] and audits == ["restart 1"]
    assert _unstarted(single)


def test_the_conductors_retry_during_the_start_pass_starts_none_twice(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    ids = _items(4)
    _stored_batch(ids)
    _admit(monkeypatch, writes)

    async def run() -> None:
        state = _live(CONDUCTOR)
        await asyncio.gather(
            batch.restart_unstarted(state),
            batch_fabric.retry_unbound_as(state, CONDUCTOR, None, "retry"),
        )
        while batch._TASKS:
            await asyncio.gather(*list(batch._TASKS))

    asyncio.run(run())
    assert sorted(gateway.created) == sorted(ids)


def test_a_closed_conductor_or_a_missing_board_starts_nothing(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    ids = _items(2)
    _stored_batch(ids)
    assert _start_pass(monkeypatch, _live(), writes) == 0
    assert _start_pass(monkeypatch, _live("chat-3-other"), writes) == 0
    (wl.conductor_dir(CONDUCTOR) / "conductor.json").unlink()
    assert _start_pass(monkeypatch, _live(CONDUCTOR), writes) == 0
    assert gateway.created == []


def test_items_already_queued_are_not_queued_again(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    ids = _items(2)
    _stored_batch(ids)
    _admit(monkeypatch, writes)
    batch.STARTS.add(CONDUCTOR, ids)
    try:
        got = asyncio.run(
            batch_fabric.retry_unbound_as(SimpleNamespace(), CONDUCTOR, None, "retry")
        )
    finally:
        for i in ids:
            batch.STARTS.done(CONDUCTOR, i)
    assert got == (0, 2) and gateway.created == []


def test_the_start_pass_runs_only_after_memory_is_ready(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_resume_all

    entered, release = asyncio.Event(), asyncio.Event()
    calls: list[str] = []

    async def settled(state) -> None:
        entered.set()
        await release.wait()

    async def no_orphans(state) -> int:
        return 0

    async def start_pass(state) -> int:
        calls.append("start pass")
        return 0

    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", settled)
    monkeypatch.setattr(chat_resume_all, "collect_interrupted_idle", lambda *a, **k: [])
    monkeypatch.setattr(worker_orphans, "report_orphans", no_orphans)
    monkeypatch.setattr(batch, "restart_unstarted", start_pass)

    async def run() -> None:
        task = asyncio.ensure_future(wr.resume_after_start(SimpleNamespace(_slots={})))
        await async_wait_until(lambda: entered.is_set() or task.done())
        assert entered.is_set(), task.result()
        assert calls == []
        release.set()
        await await_until(task, what="the start pass")

    asyncio.run(run())
    assert calls == ["start pass"]


def test_no_start_pass_when_memory_preparation_failed(monkeypatch) -> None:
    from kiro_crew.dashboard import chat_resume_all
    from kiro_crew.memory_startup import MemoryStartupUnavailable

    calls: list[str] = []

    async def failed(state) -> None:
        raise MemoryStartupUnavailable("Memory startup is stopping. Retry after restart.")

    async def start_pass(state) -> int:
        calls.append("start pass")
        return 0

    monkeypatch.setattr(chat_resume_all, "_memory_preparation_settled", failed)
    monkeypatch.setattr(batch, "restart_unstarted", start_pass)
    asyncio.run(wr.resume_after_start(SimpleNamespace(_slots={})))
    assert calls == []


def test_an_item_that_had_a_remote_worker_is_never_started_again(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)
    _stored_batch([item])
    peer = {"worker_session_key": "chat-7-peer", "worker_instance_id": "crew-a"}
    wl.apply_remote_bind(CONDUCTOR, item, **peer)
    wl.apply_remote_retire(CONDUCTOR, item, **peer, reason="crew_unreachable")
    assert wl.read_work_item(CONDUCTOR, item).worker_session_key is None
    assert _start_pass(monkeypatch, _live(CONDUCTOR), writes) == 0
    assert not batch_fabric.batch_item_unstarted(CONDUCTOR, item)
    _run_starts(gateway, writes, [item])
    assert gateway.created == []


def test_one_boards_error_ends_only_that_boards_pass(monkeypatch, caplog) -> None:
    import logging

    writes = _Writes()
    _admit(monkeypatch, writes)
    calls: list[str] = []

    async def first_board_breaks(state, key, fence, label, **_kw):
        if _kw.get("dry_run"):
            return 1, 0  # the board has something to start
        calls.append(key)
        if len(calls) == 1:
            raise wl.WorkLedgerError("unreadable board", code="invalid_value")
        return 1, 0

    monkeypatch.setattr(batch_fabric, "retry_unbound_as", first_board_breaks)
    monkeypatch.setattr(batch_fabric, "batch_board_ready", lambda key: True)
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.work_dispatch_batch"):
        started = asyncio.run(batch.restart_unstarted(_live("chat-1-a", "chat-2-b")))
    assert calls == ["chat-1-a", "chat-2-b"] and started == 1
    assert any("start pass" in r.getMessage() for r in caplog.records)


def test_a_failed_start_tells_the_conductor_to_close_what_should_not_restart(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)

    async def refused(*_a, **_k):
        raise sc.SessionControlError("no capacity", code="engine_busy", status=409)

    monkeypatch.setattr(sc, "create_session", refused)
    _run_starts(gateway, writes, [item])
    ((action, fields),) = writes.writes
    assert action == "decide"
    assert "starts it again after a restart unless you close it" in fields["decision"]


def test_two_slots_of_one_board_run_its_pass_once(monkeypatch) -> None:
    writes = _Writes()
    _admit(monkeypatch, writes)
    calls: list[str] = []

    async def record(state, key, fence, label, **_kw):
        if _kw.get("dry_run"):
            return 1, 0  # the board has something to start
        calls.append(key)
        return 0, 0

    monkeypatch.setattr(batch_fabric, "retry_unbound_as", record)
    monkeypatch.setattr(batch_fabric, "batch_board_ready", lambda key: True)
    same = SimpleNamespace(key=CONDUCTOR)
    state = SimpleNamespace(_slots={"tab": same, "result": SimpleNamespace(key=CONDUCTOR)})
    asyncio.run(batch.restart_unstarted(state))
    assert calls == [CONDUCTOR]


def test_a_board_with_no_stored_batch_is_not_a_batch_board() -> None:
    (item,) = _items(1)
    assert not batch_fabric.batch_board_ready(CONDUCTOR)
    _stored_batch([item])
    assert batch_fabric.batch_board_ready(CONDUCTOR)
    assert not batch_fabric.batch_board_ready("chat-9-none")


def test_a_board_the_tool_gate_refuses_is_left_unstarted_and_said_once(monkeypatch, caplog) -> None:
    import logging

    gateway, writes = _Gateway(monkeypatch), _Writes()
    ids = _items(2)
    _stored_batch(ids)
    _admit(monkeypatch, writes)

    async def refused(state, slot, sk, *, answers=None) -> str:
        return "needs a person"

    monkeypatch.setattr(batch, "_tool_gate_refusal", refused)
    audits: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        routes,
        "_audit",
        lambda key, op, outcome, resources="", error="": audits.append((outcome, resources, error)),
    )
    with caplog.at_level(logging.INFO, logger="kiro_crew.dashboard.work_dispatch_batch"):
        assert asyncio.run(batch.restart_unstarted(_live(CONDUCTOR))) == 0
    assert gateway.created == [] and [a for a, _f in writes.writes] == ["decide", "decide"]
    assert all("(needs a person)" in f["decision"] for _a, f in writes.writes)
    assert audits == [("denied", "restart 2", "needs a person")]
    said = [r.getMessage() for r in caplog.records if r.name == batch.__name__]
    said = [line for line in said if "left unstarted" in line]
    assert said == ["batch dispatch: 2 item(s) of a board left unstarted: needs a person"]


def _starts_on_disk() -> list[str]:
    path = wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / "starts.log"
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def test_every_start_is_recorded_before_its_create(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    ids = _items(2)
    _stored_batch(ids)
    unrecorded_at_create: list[str] = []

    def check() -> None:  # starts run side by side: the one being created is on disk
        made = gateway.created[-1]
        if made not in _starts_on_disk():
            unrecorded_at_create.append(made)

    gateway.on_create = check
    _run_starts(gateway, writes, ids)
    assert sorted(gateway.created) == sorted(ids)
    assert unrecorded_at_create == []
    lines = _starts_on_disk()
    assert sorted(line for line in lines if " " not in line) == sorted(ids)
    # Beside each, the session it opened, for a start cut before its bind.
    assert sorted(line.split()[0] for line in lines if " " in line) == sorted(ids)


def test_the_restart_pass_stops_at_the_limit_and_says_so_once(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    spent, fresh = _items(2)
    _stored_batch([spent, fresh])
    path = wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / "starts.log"
    path.write_text(f"{spent}\n" * wr.MAX_TRIES + f"{fresh}\n", encoding="utf-8")

    async def decide_for_real(action: str, fields: dict) -> str:
        writes.writes.append((action, fields))
        await asyncio.to_thread(
            wl.apply_conductor_action,
            CONDUCTOR,
            action,
            item_id=fields["item_id"],
            decision=fields["decision"],
        )
        return ""

    writes.write = decide_for_real  # type: ignore[method-assign]
    assert _start_pass(monkeypatch, _live(CONDUCTOR), writes) == 1
    assert gateway.created == [fresh]
    decides = [f for a, f in writes.writes if a == "decide"]
    assert [d["item_id"] for d in decides] == [spent]
    assert f"was started {wr.MAX_TRIES} times" in decides[0]["decision"]
    assert "the conductor's own retries count too" in decides[0]["decision"]
    _start_pass(monkeypatch, _live(CONDUCTOR), writes)
    assert [f["item_id"] for a, f in writes.writes if a == "decide"] == [spent]


def test_the_conductors_own_retry_is_not_limited(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)
    _stored_batch([item])
    path = wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / "starts.log"
    path.write_text(f"{item}\n" * (wr.MAX_TRIES + 3), encoding="utf-8")
    _admit(monkeypatch, writes)

    async def run() -> tuple[int, int]:
        got = await batch_fabric.retry_unbound_as(SimpleNamespace(), CONDUCTOR, None, "retry")
        await asyncio.gather(*list(batch._TASKS))
        return got

    assert asyncio.run(run()) == (1, 0)
    assert gateway.created == [item]


def test_a_start_that_cannot_be_recorded_is_not_made(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (item,) = _items(1)

    def unrecordable(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(batch, "note_start", unrecordable)
    _run_starts(gateway, writes, [item])
    assert gateway.created == [] and [a for a, _f in writes.writes] == ["decide"]
    assert "step note_start" in writes.writes[0][1]["decision"]


def _quiet_pass(monkeypatch, caplog, verdict: str) -> tuple[list[str], list[tuple]]:
    """Run the pass with *verdict* from the tool gate; ``(gate calls, audit rows)``."""
    import logging

    writes = _Writes()
    _admit(monkeypatch, writes)
    calls: list[str] = []

    async def gate(state, slot, sk, *, answers=None) -> str:
        calls.append(sk)
        return verdict

    audits: list[tuple] = []
    monkeypatch.setattr(batch, "_tool_gate_refusal", gate)
    monkeypatch.setattr(routes, "_audit", lambda *a, **k: audits.append((a, k)))
    with caplog.at_level(logging.INFO, logger="kiro_crew.dashboard.work_dispatch_batch"):
        asyncio.run(batch.restart_unstarted(_live(CONDUCTOR)))
    return calls, audits


@pytest.mark.parametrize("verdict", ["needs a person", ""], ids=["default", "trust"])
def test_a_board_with_nothing_to_start_asks_and_records_nothing(
    monkeypatch, caplog, verdict
) -> None:
    (item,) = _items(1)
    _stored_batch([item])
    wl.apply_conductor_action(CONDUCTOR, "bind", item_id=item, worker_session_key="chat-9-w")
    calls, audits = _quiet_pass(monkeypatch, caplog, verdict)
    assert calls == [] and audits == []
    noted = [
        r.getMessage()
        for r in caplog.records
        if r.name == batch.__name__ and "board" in r.getMessage()
    ]
    assert noted == []


def test_a_board_with_one_unstarted_item_is_still_asked(monkeypatch, caplog) -> None:
    (item,) = _items(1)
    _stored_batch([item])
    calls, audits = _quiet_pass(monkeypatch, caplog, "needs a person")
    assert len(calls) == 1 and len(audits) == 1


def test_a_board_whose_only_item_is_at_the_limit_still_gets_its_decide(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    (spent,) = _items(1)
    _stored_batch([spent])
    path = wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / "starts.log"
    path.write_text(f"{spent}\n" * wr.MAX_TRIES, encoding="utf-8")
    assert _start_pass(monkeypatch, _live(CONDUCTOR), writes) == 0
    assert gateway.created == []
    assert [f["item_id"] for a, f in writes.writes if a == "decide"] == [spent]


def _spent_board(times: int = 0) -> str:
    (spent,) = _items(1)
    _stored_batch([spent])
    path = wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / "starts.log"
    path.write_text(f"{spent}\n" * (times or wr.MAX_TRIES), encoding="utf-8")
    return spent


def test_a_refused_board_still_gets_its_owed_decide_once(monkeypatch) -> None:
    writes = _Writes()
    spent = _spent_board()
    _admit(monkeypatch, writes)

    async def refused(state, slot, sk, *, answers=None) -> str:
        return "needs a person"

    async def decide_for_real(action: str, fields: dict) -> str:
        writes.writes.append((action, fields))
        await asyncio.to_thread(
            wl.apply_conductor_action,
            CONDUCTOR,
            action,
            item_id=fields["item_id"],
            decision=fields["decision"],
        )
        return ""

    writes.write = decide_for_real  # type: ignore[method-assign]
    monkeypatch.setattr(batch, "_tool_gate_refusal", refused)
    for _ in range(2):
        asyncio.run(batch.restart_unstarted(_live(CONDUCTOR)))
    assert [f["item_id"] for a, f in writes.writes if a == "decide"] == [spent]


def test_the_owed_decide_is_not_written_over_an_open_ask(monkeypatch) -> None:
    import dataclasses

    writes = _Writes()
    spent = _spent_board()
    asking = dataclasses.replace(wl.read_work_item(CONDUCTOR, spent), ask={"q": "?"})
    monkeypatch.setattr(wl, "list_work_items", lambda key: [asking])
    assert _start_pass(monkeypatch, _live(CONDUCTOR), writes) == 0
    assert writes.writes == []


def test_a_refused_restart_writes_no_decide_over_an_open_ask(monkeypatch) -> None:
    import dataclasses

    writes = _Writes()
    asked, plain = _items(2)
    _stored_batch([asked, plain])
    asking = dataclasses.replace(wl.read_work_item(CONDUCTOR, asked), ask={"q": "?"})
    rows = [asking, wl.read_work_item(CONDUCTOR, plain)]
    monkeypatch.setattr(wl, "list_work_items", lambda key: rows)
    _admit(monkeypatch, writes)

    async def refused(state, slot, sk, *, answers=None) -> str:
        return "needs a person"

    monkeypatch.setattr(batch, "_tool_gate_refusal", refused)
    asyncio.run(batch.restart_unstarted(_live(CONDUCTOR)))
    assert [f["item_id"] for a, f in writes.writes if a == "decide"] == [plain]


def test_a_decide_that_raises_keeps_its_reason_and_the_queue_goes_on(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    first, second = _items(2)

    def fails_first() -> None:
        if len(gateway.created) == 1:
            raise RuntimeError("no engine")

    async def raising(*_a, **_k) -> tuple[int, dict]:
        raise OSError("board volume failing")

    gateway.on_create = fails_first
    monkeypatch.setattr(batch_fabric, "_batch_record", raising)
    writes.write, writes.bind = batch_fabric._batch_writers(SimpleNamespace(), CONDUCTOR)
    batch.STARTS.failed.clear()
    try:
        _run_starts(gateway, writes, [first, second])
        assert sorted(gateway.created) == sorted([first, second])
        assert set(batch.STARTS.failed[CONDUCTOR]) == {first, second}
        assert batch.STARTS.queued(CONDUCTOR) == frozenset()
    finally:
        batch.STARTS.failed.clear()


def test_a_writer_that_raises_ends_neither_restart_loop(monkeypatch) -> None:
    spent, *ids = _items(3)
    _stored_batch([spent, *ids])
    log = wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / "starts.log"
    log.write_text(f"{spent}\n" * wr.MAX_TRIES, encoding="utf-8")

    async def raising(*_a, **_k) -> tuple[int, dict]:
        raise OSError("board volume failing")

    audits: list[str] = []
    monkeypatch.setattr(batch_fabric, "_batch_record", raising)
    monkeypatch.setattr(routes, "_audit", lambda key, op, outcome, **_k: audits.append(outcome))
    batch.STARTS.failed.clear()
    try:
        asyncio.run(
            batch_fabric.retry_unbound_as(
                SimpleNamespace(), CONDUCTOR, None, "restart", refused="x", max_starts=wr.MAX_TRIES
            )
        )
        assert set(batch.STARTS.failed[CONDUCTOR]) == {spent, *ids} and audits == ["denied"]
    finally:
        batch.STARTS.failed.clear()


def test_a_refused_owed_decide_is_logged(monkeypatch, caplog) -> None:
    import logging

    writes = _Writes()
    _spent_board()

    async def refusing(action: str, fields: dict) -> str:
        return "crew_log_unit_unknown"

    writes.write = refusing  # type: ignore[method-assign]
    with caplog.at_level(logging.WARNING, logger="kiro_crew.dashboard.handlers.work_ledger"):
        _start_pass(monkeypatch, _live(CONDUCTOR), writes)
    assert any(
        "decide on item" in r.getMessage() and "crew_log_unit_unknown" in r.getMessage()
        for r in caplog.records
    )


def test_a_damaged_start_record_stops_the_start_pass_but_not_a_retry(monkeypatch) -> None:
    gateway, writes = _Gateway(monkeypatch), _Writes()
    ids = _items(2)
    _stored_batch(ids)
    record = wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / batch.STARTS_FILE
    record.write_bytes(b"it_\xff\xfe\n")
    assert _start_pass(monkeypatch, _live(CONDUCTOR), writes) == 0

    async def retry() -> tuple[int, int]:
        got = await batch_fabric.retry_unbound_as(_live(CONDUCTOR), CONDUCTOR, None, "retry")
        await asyncio.gather(*list(batch._TASKS))
        return got

    assert asyncio.run(retry()) == (2, 0)
    assert sorted(gateway.created) == sorted(ids)


def test_a_retry_names_the_stored_plan_it_could_not_read(monkeypatch) -> None:
    _Gateway(monkeypatch)
    _stored_batch(_items(1))
    (wl.conductor_dir(CONDUCTOR) / batch.BATCH_DIR / "b_torn.json").write_text("{", "utf-8")
    unreadable: list[str] = []
    got = asyncio.run(
        batch_fabric.retry_unbound_as(
            SimpleNamespace(), CONDUCTOR, None, "retry", dry_run=True, unreadable=unreadable
        )
    )
    assert got == (1, 0) and unreadable == ["b_torn"]


@pytest.mark.parametrize("text", ["null", "[]", '{"items": [1]}', '{"items": {"i": 1}}'])
def test_a_plan_of_the_wrong_shape_hides_no_other(text) -> None:
    (item,) = _items(1)
    _stored_batch([item])
    board = wl.conductor_dir(CONDUCTOR)
    (board / batch.BATCH_DIR / "a_bad.json").write_text(text, "utf-8")
    unreadable: list[str] = []
    assert set(batch.stored_specs(board, unreadable=unreadable)) == {item}
    assert unreadable == ["a_bad"]
