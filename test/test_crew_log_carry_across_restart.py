"""A carry an earlier process wrote still decides where a late write lands.

The writer job learns that a newer unit carried a slot from this process's cache
(``late_writes.note_carried``) or from the older unit's ``superseded`` close. A restart
clears the cache, and a unit a session-map key still maps is never closed, so a late
write naming it has neither. It must still land in the carrier, or the older unit folds
after the carry and replays its whole history over it: the job reads the carry off the
newer unit's log (``late_writes._read_carries``). ``emit.reset_caches()`` stands in for
the restart.
"""

from __future__ import annotations

import errno
import itertools
import json
import os
import threading
from pathlib import Path
from typing import Any

import pytest
from crew_log_drain import assert_drained, settle

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import eager, emit, emit_runtime, late_writes, projection
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import store, work_relay, writer_groups
from kiro_crew.crew_log.entry_types import CUSTOM_FOLD_NAME
from kiro_crew.crew_log.writer import JobKind
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, wait_until

SLOT = "chat-restart"
#: The session key SLOT's own dashboard turns run under.
SLOT_SESSION_KEY = f"dashboard:{SLOT}"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


@pytest.fixture
def carrying(monkeypatch):
    """The live emitter, the carry's fold inline, and a probe whose map is the yielded dict."""
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    stp.reset_for_tests()
    monkeypatch.setattr(emit, "_submit_carry_fold", lambda job: job())
    mapped: dict[str, str] = {}
    emit.set_session_key_probe(mapped.get)
    try:
        yield mapped
    finally:
        emit.set_session_key_probe(None)
        settle()
        tree = stp.projection()
        stp.reset_for_tests()
        wait_until(
            lambda: not tree._write_scheduled,
            describe=lambda: "the session tree's debounced checkpoint is still sleeping",
        )


def _entries(unit_id: str) -> "list[dict]":
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit_id) / "log.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _events(unit_id: str) -> "list[str]":
    return [e["data"].get("event", "") for e in _entries(unit_id) if e["type"] == "ledger/recorded"]


def _customs(unit_id: str) -> "list[str]":
    return [
        e["data"]["data"]["value"]
        for e in _entries(unit_id)
        if e["type"] == "dashboard/custom_value"
    ]


def _view(state: dict) -> tuple:
    return (
        state["phase"],
        [event["text"] for event in state["events"]],
        [row.get("approach") for row in state["tried"]],
    )


def _custom(value: str) -> dict:
    return {
        "type": "uptime",
        "data": {"value": value},
        "writer": "cron:restart",
        "member": SLOT,
        "crew_key": "a" * 40,
    }


def _carry_with_the_older_unit_still_mapped(carrying: "dict[str, str]") -> None:
    """``u1`` records, ``u2`` carries and records a newer phase; a key still maps ``u1``."""
    carrying["u1"] = "dashboard:imported-copy"
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT)
    assert_drained()
    session_ledger.record_update(
        SLOT, session_id="u1", goal="ship it", phase="design", event="planned", event_kind="phase"
    )
    session_ledger.record_update(
        SLOT,
        session_id="u1",
        tried_approach="patch the line",
        tried_rejected_because="wrong altitude",
        event="tried",
    )
    assert emit.on_dashboard_custom("u1", _custom("first"), timeout=FALLBACK_TIMEOUT_SECS)
    assert_drained()
    emit.on_session_opened(
        "u2", agent="kirocrew", slot=SLOT, previous_sid="u1", session_key=SLOT_SESSION_KEY
    )
    assert_drained()
    assert any(e["type"] == "session/carried" for e in _entries("u2"))
    assert [e["type"] for e in _entries("u1")][-1] != "session/closed"
    session_ledger.record_update(
        SLOT, session_id="u2", phase="build", event="building", event_kind="phase"
    )
    assert_drained()


@pytest.mark.parametrize("restart", [False, True], ids=["same-process", "after-restart"])
def test_a_late_ledger_update_naming_the_older_unit_lands_in_its_carrier(carrying, restart):
    _carry_with_the_older_unit_still_mapped(carrying)
    if restart:
        emit.reset_caches()
    projection.forget_slot_folds()

    _record, durable = session_ledger.record_update(SLOT, session_id="u1", event="late")
    assert_drained()
    projection.forget_slot_folds()
    after_late = _view(session_ledger.read_state(SLOT))
    _record, next_durable = session_ledger.record_update(SLOT, session_id="u2", event="next")
    assert_drained()
    projection.forget_slot_folds()
    after_next = _view(session_ledger.read_state(SLOT))

    assert durable is True
    assert next_durable is True
    assert "late" not in _events("u1")
    assert "late" in _events("u2")
    assert after_late == (
        "build",
        ["planned", "tried", "building", "late"],
        ["patch the line"],
    )
    assert after_next == (
        "build",
        ["planned", "tried", "building", "late", "next"],
        ["patch the line"],
    )


@pytest.mark.parametrize("restart", [False, True], ids=["same-process", "after-restart"])
def test_a_read_naming_the_carried_unit_as_live_folds_its_carrier_last(carrying, restart):
    """A read whose key still maps ``u1`` after ``u2`` carried reads the carried record."""
    _carry_with_the_older_unit_still_mapped(carrying)
    if restart:
        emit.reset_caches()
    projection.forget_slot_folds()

    named = _view(session_ledger.read_state(SLOT, "u1"))
    projection.forget_slot_folds()
    unnamed = _view(session_ledger.read_state(SLOT))

    assert named == unnamed
    assert named == ("build", ["planned", "tried", "building"], ["patch the line"])


def test_a_late_dashboard_value_naming_the_older_unit_lands_in_its_carrier_after_a_restart(
    carrying,
):
    """The dashboard's record route resolved ``u1`` before the reset; the gateway restarted."""
    _carry_with_the_older_unit_still_mapped(carrying)
    emit.reset_caches()

    assert emit.on_dashboard_custom("u1", _custom("late"), timeout=FALLBACK_TIMEOUT_SECS)
    assert_drained()

    assert _customs("u1") == ["first"]
    assert _customs("u2") == ["late"]
    projection.forget_slot_folds()
    custom = projection.read_slot_projection(SLOT, CUSTOM_FOLD_NAME).value
    assert custom["latest"]["uptime"]["data"] == {"value": "late"}
    assert custom["wrote"] == 2


def test_a_dashboard_waiter_that_gave_up_after_a_restart_gets_nothing_landed(carrying):
    """``False`` stays final when the hand-over was decided off the newer unit's log."""
    _carry_with_the_older_unit_still_mapped(carrying)
    emit.reset_caches()
    held: "list[tuple[str, Any]]" = []
    real = emit_runtime._hand_over

    def _hold_follow_ons(unit: str, job: Any) -> None:
        if job.kind is JobKind.FOLLOW_ON:
            held.append((unit, job))
            return
        real(unit, job)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(emit, "_hand_over", _hold_follow_ons)
        # The handed-on job is held, so nothing can wake this waiter: a 0 s wait gives up.
        answered = emit.on_dashboard_custom("u1", _custom("late"), timeout=0.0)

    assert [unit for unit, _job in held] == ["u2"], "the job was handed to the carrier"
    assert answered is False
    for unit, job in held:
        real(unit, job)
    assert_drained()

    assert _customs("u1") == ["first"]
    assert _customs("u2") == []


def test_a_later_unit_is_read_once_and_the_newest_opens_no_log(carrying, monkeypatch):
    """The read pays once per process; a write naming the newest unit reads nothing at all."""
    _carry_with_the_older_unit_still_mapped(carrying)
    emit.reset_caches()
    reads: "list[str]" = []
    real = late_writes._read_carries

    def _counted(slot: str, unit: str) -> "frozenset[str] | None":
        reads.append(unit)
        return real(slot, unit)

    monkeypatch.setattr(late_writes, "_read_carries", _counted)
    session_ledger.record_update(SLOT, session_id="u2", event="newest")
    assert_drained()
    assert reads == []

    session_ledger.record_update(SLOT, session_id="u1", event="late-1")
    session_ledger.record_update(SLOT, session_id="u1", event="late-2")
    assert_drained()

    assert _events("u2")[-3:] == ["newest", "late-1", "late-2"]
    assert reads == ["u2"]


def test_a_later_unit_holding_no_carry_is_read_once(carrying, monkeypatch):
    """Proving a unit holds no carry reads all of it, so that is paid once per process too.

    The writes still land in the older unit: no carry replaced it, and the one still to
    land reads them when it does.
    """
    carrying["u1"] = "dashboard:imported-copy"
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT)
    assert_drained()
    session_ledger.record_update(SLOT, session_id="u1", goal="ship it", event="planned")
    assert_drained()
    # The new unit's carry never folds, so it holds none.
    monkeypatch.setattr(emit, "_submit_carry_fold", lambda job: None)
    emit.on_session_opened(
        "u2", agent="kirocrew", slot=SLOT, previous_sid="u1", session_key=SLOT_SESSION_KEY
    )
    assert_drained()
    assert not any(e["type"] == "session/carried" for e in _entries("u2"))
    reads: "list[str]" = []
    real = late_writes._read_carries

    def _counted(slot: str, unit: str) -> "frozenset[str] | None":
        reads.append(unit)
        return real(slot, unit)

    monkeypatch.setattr(late_writes, "_read_carries", _counted)
    session_ledger.record_update(SLOT, session_id="u1", event="late-1")
    session_ledger.record_update(SLOT, session_id="u1", event="late-2")
    assert_drained()

    assert _events("u1")[-2:] == ["late-1", "late-2"]
    assert reads == ["u2"]


def test_a_carry_whose_read_failed_is_read_again_by_the_next_write(carrying, monkeypatch):
    """A failed read proves nothing: that write is not landed anywhere, the next one reads."""
    _carry_with_the_older_unit_still_mapped(carrying)
    emit.reset_caches()
    monkeypatch.setattr(emit, "_retry_delay", lambda _attempts: 0.0)
    failed: "list[str]" = []

    def _unreadable(raw: bytes, slot: str) -> "frozenset[str] | None":
        failed.append(slot)
        raise ValueError("a segment would not read")

    with pytest.MonkeyPatch.context() as patch:
        # Both reads of this write fail: the first guess off the lane and the job's own.
        patch.setattr(late_writes, "_carry_keys", _unreadable)
        _record, durable = session_ledger.record_update(SLOT, session_id="u1", event="unread")
        assert_drained()
    session_ledger.record_update(SLOT, session_id="u1", event="read")
    assert_drained()

    # Never landed in the unit the carry replaced, and the caller is told it is not durable.
    assert "unread" not in _events("u1") and "unread" not in _events("u2")
    assert durable is False
    assert "read" in _events("u2") and "read" not in _events("u1")
    assert failed and set(failed) == {SLOT}


# --------------------------------------------------------------------------- #
# A lookup the store cannot prove is never "no carry"
# --------------------------------------------------------------------------- #


@pytest.fixture
def cold(monkeypatch):
    """Retries without a wait, and a store that never confirms a listing by time alone.

    The store's clock is frozen, so a listing is never confirmed and every listing of the
    session root reads it again: each fault below is met by a real listing. Every header's
    ``createdAt`` is a later stamp than the one before, so two units opened within one
    millisecond still list in the order they were opened, never by their ids.
    """
    stamps = itertools.count(1_700_000_000_000, 1000)
    monkeypatch.setattr(store, "now_ms", lambda: next(stamps))  # flake-ok: stepped header stamps
    monkeypatch.setattr(emit, "_retry_delay", lambda _attempts: 0.0)
    monkeypatch.setattr(store, "_monotonic_ns", lambda: 0)


def _restart(patch: pytest.MonkeyPatch) -> None:
    """A new process: the writer, the carriers, the slot index and the orders are cold."""
    # The setup's commits woke the eager folder and the primes it schedules, and each reads
    # the slot's listing and order: one that read them after the reset would cache the
    # proved order the job must read again, so they finish before it.
    assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS), "the eager folder never settled"
    emit.reset_caches()
    patch.setattr(store, "_slot_index", None)
    # Fresh cells, written through the facade, which reaches the owner that reads them.
    patch.setattr(store, "_PROVED_ROWS", [None])
    patch.setattr(store, "_SLOT_INDEX_TRUST", [None])
    patch.setattr(projection, "_NEWEST_UNITS", {})


def _ledger(event: str) -> dict:
    return {"slot": SLOT, "event": event, "event_kind": "note"}


#: Set on the thread running a writer job's hand-over decision (:func:`_count_in_jobs`).
_IN_JOB = threading.local()


class _Countdown:
    """A read of one unit that fails from call *start* on: *times* times, or while armed.

    With *in_job*, only the reads a writer job's hand-over decision makes are counted, and
    every other read of the unit fails while armed: a reader on another thread can neither
    use the fault up first nor cache an order the job would then read instead.
    """

    def __init__(
        self, unit: str, *, start: int = 1, times: "int | None" = None, in_job: bool = False
    ) -> None:
        self.name = _store_name(unit)
        self.start = start
        self.times = times
        self.in_job = in_job
        self.calls = 0
        self.failed = 0

    def hits(self, path: Any) -> bool:
        if Path(path).parent.name != self.name:
            return False
        if self.in_job and not getattr(_IN_JOB, "on", False):
            return True
        self.calls += 1
        if self.calls < self.start or (self.times is not None and self.failed >= self.times):
            return False
        self.failed += 1
        return True


def _count_in_jobs(patch: pytest.MonkeyPatch) -> None:
    """Mark the thread inside ``late_writes.hand_to_carrier`` for :class:`_Countdown`."""
    real = late_writes.hand_to_carrier

    def _decide(*args: Any, **kwargs: Any) -> bool:
        _IN_JOB.on = True
        try:
            return real(*args, **kwargs)
        finally:
            _IN_JOB.on = False

    patch.setattr(late_writes, "hand_to_carrier", _decide)


def _fail_headers(patch: pytest.MonkeyPatch, countdown: _Countdown) -> None:
    real = store._read_header_line

    def _read(path: Path) -> "bytes | None":
        if countdown.hits(path):
            raise OSError(errno.EMFILE, "too many open files")
        return real(path)

    patch.setattr(store, "_read_header_line", _read)


def _fail_openings(patch: pytest.MonkeyPatch, countdown: _Countdown) -> None:
    real = store.read_head

    def _read(path: Path) -> Any:
        if countdown.hits(path):
            raise OSError(errno.EIO, "the disk did not answer")
        return real(path)

    patch.setattr(store, "read_head", _read)


def _fail_root_listing(patch: pytest.MonkeyPatch) -> None:
    root = lg.crew_log_root(lg.KIND_SESSION)
    real = os.listdir

    def _listdir(path: Any = ".") -> "list[str]":
        if Path(path) == root:
            raise PermissionError(errno.EACCES, "permission denied", str(path))
        return real(path)

    patch.setattr(os, "listdir", _listdir)


@pytest.mark.usefixtures("cold")
@pytest.mark.parametrize(
    "case", ["successor-header-ledger", "successor-header-dashboard", "root-listing"]
)
def test_a_late_write_is_not_landed_while_the_listing_cannot_prove_a_unit(carrying, case):
    """The carrier may be the unit the listing cannot see: the write is reported not landed.

    After a restart nothing in this process knows that ``u2`` carried the slot, so only
    the store's listing can say it. A header that will not read, or a root that will not
    list, leaves ``u2`` out of a reader's listing; the lookup refuses to answer from that.
    """
    _carry_with_the_older_unit_still_mapped(carrying)
    with pytest.MonkeyPatch.context() as patch:
        _restart(patch)
        before = (_events("u1"), _events("u2"), _customs("u1"), _customs("u2"))
        with pytest.MonkeyPatch.context() as fault:
            if case == "root-listing":
                _fail_root_listing(fault)
            else:
                _fail_headers(fault, _Countdown("u2"))
            if case == "successor-header-dashboard":
                landed = emit.on_dashboard_custom(
                    "u1", _custom("late"), timeout=FALLBACK_TIMEOUT_SECS
                )
            else:
                receipt = emit.on_ledger_recorded("u1", _ledger("late"), slot=SLOT)
                assert_drained()
                landed = receipt.landed
            assert_drained()
        assert landed is False
        assert (_events("u1"), _events("u2"), _customs("u1"), _customs("u2")) == before

        if case == "successor-header-dashboard":
            assert emit.on_dashboard_custom("u1", _custom("next"), timeout=FALLBACK_TIMEOUT_SECS)
            assert_drained()
            assert _customs("u2")[-1:] == ["next"]
        else:
            receipt = emit.on_ledger_recorded("u1", _ledger("next"), slot=SLOT)
            assert_drained()
            assert (receipt.landed, receipt.unit) == (True, "u2")
            assert "next" in _events("u2") and "next" not in _events("u1")


def _bridged(carrying: "dict[str, str]", first: str, middle: str, last: str) -> None:
    """*first* records and stays mapped; *middle* opens without carrying; *last* carries."""
    carrying[first] = "dashboard:imported-copy"
    emit.on_session_opened(first, agent="kirocrew", slot=SLOT)
    assert_drained()
    session_ledger.record_update(SLOT, session_id=first, goal="ship it", event="planned")
    assert_drained()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(emit, "_submit_carry_fold", lambda job: None)
        emit.on_session_opened(
            middle, agent="kirocrew", slot=SLOT, previous_sid=first, session_key=SLOT_SESSION_KEY
        )
        assert_drained()
    emit.on_session_opened(
        last, agent="kirocrew", slot=SLOT, previous_sid=middle, session_key=SLOT_SESSION_KEY
    )
    assert_drained()
    assert any(e["type"] == "session/carried" for e in _entries(last))
    assert not any(e["type"] == "session/carried" for e in _entries(middle))


def _header_only(unit: str, like: str) -> None:
    """A unit of SLOT whose header landed and whose opening never did: an old leftover."""
    header = dict(_entries(like)[0])
    header.update({"id": unit, "createdAt": 1})
    directory = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit)
    directory.mkdir()
    (directory / "log.jsonl").write_text(json.dumps(header) + "\n", encoding="utf-8")


@pytest.mark.usefixtures("cold")
@pytest.mark.parametrize("case", ["bridge-cleared", "bridge-persistent", "named-persistent"])
def test_a_late_write_waits_while_its_slots_order_rests_on_a_failed_read(carrying, case):
    """The order the carrier is found by is read again after the listing proved each unit.

    A header or opening that fails on that second read is no order: ``X`` read as a chain
    start dated 0 sorts ahead of the chain it bridges, and the named unit then reads as
    the slot's newest (``bridge``) or as one whose carrier is another unit (``named``).
    The write waits for the reads instead: once they clear it lands in the carrier and
    the order is cached; while they fail it is reported not landed and nothing is cached.
    """
    first, middle, last = ("N", "X", "Y") if case.startswith("bridge") else ("P", "N", "Y")
    _bridged(carrying, first, middle, last)
    faulted = "X" if case.startswith("bridge") else "N"
    times = 1 if case.endswith("cleared") else None
    with pytest.MonkeyPatch.context() as patch:
        _restart(patch)
        before = {unit: _events(unit) for unit in (first, middle, last)}
        # The listing proves every unit first; the job's own reads of the order then fail.
        assert store.session_units_for_slot(SLOT) == (first, middle, last)
        assert SLOT not in projection._NEWEST_UNITS
        with pytest.MonkeyPatch.context() as fault:
            _count_in_jobs(fault)
            _fail_headers(fault, _Countdown(faulted, times=times, in_job=times is not None))
            _fail_openings(fault, _Countdown(faulted, times=times, in_job=times is not None))
            receipt = emit.on_ledger_recorded("N", _ledger("late"), slot=SLOT)
            # The receipt, not a drain: the loss marker for a dropped write waits on the
            # very reads the fault fails.
            assert receipt.wait(FALLBACK_TIMEOUT_SECS), "the write was never settled"
            newest = dict(projection._NEWEST_UNITS)
        assert_drained()
        if case == "bridge-cleared":
            assert (receipt.landed, receipt.unit) == (True, "Y")
            assert _events("N") == before["N"]
            assert newest[SLOT][1] == ("N", "X", "Y")
            return
        assert receipt.landed is False
        # No order resting on the failed read is cached. A reader's own listing, which
        # leaves a unit it cannot prove out, may cache the shorter order it read.
        assert faulted not in newest.get(SLOT, ((), ()))[1]
        assert {unit: _events(unit) for unit in (first, middle, last)} == before
        receipt = emit.on_ledger_recorded("N", _ledger("next"), slot=SLOT)
        assert_drained()
        assert (receipt.landed, receipt.unit) == (True, "Y")


@pytest.mark.usefixtures("cold")
def test_a_header_only_unit_in_the_slot_refuses_no_late_write(carrying):
    """A unit whose opening never landed has no place in the order, and refuses nothing."""
    _carry_with_the_older_unit_still_mapped(carrying)
    _header_only("u0", like="u1")
    with pytest.MonkeyPatch.context() as patch:
        _restart(patch)
        late = emit.on_ledger_recorded("u1", _ledger("late"), slot=SLOT)
        newest = emit.on_ledger_recorded("u2", _ledger("newest"), slot=SLOT)
        assert_drained()
    assert (late.landed, late.unit) == (True, "u2")
    assert (newest.landed, newest.unit) == (True, "u2")


@pytest.mark.usefixtures("cold")
@pytest.mark.parametrize("case", ["caller-spelling", "forgotten-before-submit"])
def test_a_late_write_for_a_unit_with_no_key_waits_for_its_slots_lane(carrying, monkeypatch, case):
    """A job claimed off its slot's lane cannot decide exactly, so it moves onto the lane.

    ``u2``'s carry is held between its commit check and its append. A job for ``u1`` keyed
    under the caller's spelling (``hook:x``), or claimed alone because its key went
    between the caller's note and the submit, would run beside it, find no carry yet and
    append into ``u1``, which the carry then replaces. Its red is that lane violation: the
    entry lands in ``u1`` while the carry is held.
    """
    carrying["u1"] = "dashboard:imported-copy"
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT)
    assert_drained()
    session_ledger.record_update(SLOT, session_id="u1", goal="ship it", event="planned")
    assert_drained()
    entered = threading.Event()
    release = threading.Event()
    real_handle = emit._handle
    held = {"armed": True}

    def _held_handle(session_id: str) -> Any:
        if session_id == "u2" and held["armed"] and not entered.is_set():
            held["armed"] = False
            entered.set()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "the test never released the carry"
        return real_handle(session_id)

    real_carry = emit._write_carries

    def _carry_held(*args: Any, **kwargs: Any) -> None:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(emit, "_handle", _held_handle)
            real_carry(*args, **kwargs)

    monkeypatch.setattr(emit, "_write_carries", _carry_held)
    emit.on_session_opened(
        "u2", agent="kirocrew", slot=SLOT, previous_sid="u1", session_key=SLOT_SESSION_KEY
    )
    assert entered.wait(FALLBACK_TIMEOUT_SECS), "u2's carry never reached its append"
    try:
        writer_groups.forget("u1")
        if case == "caller-spelling":
            receipt = emit.on_ledger_recorded("u1", _ledger("late"), slot="hook:x")
        else:
            real_submit = emit._submit

            def _forgets(*args: Any, **kwargs: Any) -> Any:
                writer_groups.forget("u1")
                return real_submit(*args, **kwargs)

            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(emit, "_submit", _forgets)
                receipt = emit.on_ledger_recorded("u1", _ledger("late"), slot=SLOT)
        wait_until(
            lambda: writer_groups.slot_of("u1") == SLOT or "late" in _events("u1"),
            describe=lambda: "u1's job neither took its slot's key nor landed",
        )
        assert "late" not in _events("u1"), "the job appended off its slot's lane"
    finally:
        release.set()
    assert_drained()
    assert (receipt.landed, receipt.unit) == (True, "u2")
    assert "late" in _events("u2")


def _work(item: str) -> dict:
    return {
        "slot": SLOT,
        "actor": "conductor",
        "by": SLOT,
        "action": "create",
        "item_id": item,
        "title": f"item {item}",
    }


def _panel(title: str) -> dict:
    return {
        "template": "default",
        "data": {"cycle": title},
        "title": title,
        "crew": "restart-panel",
        "crew_key": "a" * 40,
    }


def _relay(item: str) -> None:
    copy = dict(_work(item), slot=f"{SLOT}-sub", by=f"{SLOT}-sub", relay=f"{item}:1")
    work_relay.hand_over([work_relay.Copy(SLOT, "u1", "work/recorded", copy)])


#: Each writer that lands a carried fold's entry through ``late_writes.hand_to_carrier``:
#: the entry type it appends, and the write naming ``u1`` (returning whether it landed,
#: where its caller waits for that, else None).
_SLOT_LANE_WRITERS: "dict[str, tuple[str, Any]]" = {
    "ledger": (
        "ledger/recorded",
        lambda: emit.on_ledger_recorded("u1", _ledger("late"), slot=SLOT),
    ),
    "work": (
        "work/recorded",
        lambda: emit.on_work_recorded("u1", _work("late"), timeout=FALLBACK_TIMEOUT_SECS),
    ),
    "panel": (
        "panel/published",
        lambda: emit.on_panel_published("u1", _panel("late"), timeout=FALLBACK_TIMEOUT_SECS),
    ),
    "dashboard": (
        "dashboard/custom_value",
        lambda: emit.on_dashboard_custom("u1", _custom("late"), timeout=FALLBACK_TIMEOUT_SECS),
    ),
    "relay": ("work/recorded", lambda: _relay("relayed")),
}


@pytest.mark.usefixtures("cold")
@pytest.mark.parametrize("writer", sorted(_SLOT_LANE_WRITERS))
def test_a_late_write_whose_key_came_back_before_it_asked_still_waits_for_its_slots_lane(
    carrying, monkeypatch, writer
):
    """The writer's hold decides whether a job is on its slot's lane, never the key map.

    ``u1``'s key is known when its writer submits the job and is forgotten before the writer
    claims it (a reset's close), so the bucket is claimed alone, beside ``u2``'s carry held
    at its append. Another write then notes ``u1``'s key again before the job asks. Read
    off the map, the job would look keyed, find no carry yet and append into ``u1``, which
    the carry then replaces. Its red is that decision: the first ask for ``u1`` answers
    "lands here" while the job is off the lane, instead of queueing itself onto it.
    """
    entry_type, write = _SLOT_LANE_WRITERS[writer]
    carrying["u1"] = "dashboard:imported-copy"
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT)
    assert_drained()
    session_ledger.record_update(SLOT, session_id="u1", goal="ship it", event="planned")
    assert emit.on_work_recorded("u1", _work("first"), timeout=FALLBACK_TIMEOUT_SECS)
    assert emit.on_panel_published("u1", _panel("first"), timeout=FALLBACK_TIMEOUT_SECS)
    assert emit.on_dashboard_custom("u1", _custom("first"), timeout=FALLBACK_TIMEOUT_SECS)
    assert_drained()
    entered = threading.Event()
    release = threading.Event()
    real_handle = emit._handle

    def _held_handle(session_id: str) -> Any:
        if session_id == "u2" and not entered.is_set():
            entered.set()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "the test never released the carry"
        return real_handle(session_id)

    real_carry = emit._write_carries

    def _carry_held(*args: Any, **kwargs: Any) -> None:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(emit, "_handle", _held_handle)
            real_carry(*args, **kwargs)

    monkeypatch.setattr(emit, "_write_carries", _carry_held)
    emit.on_session_opened(
        "u2", agent="kirocrew", slot=SLOT, previous_sid="u1", session_key=SLOT_SESSION_KEY
    )
    assert entered.wait(FALLBACK_TIMEOUT_SECS), "u2's carry never reached its append"
    before = [e["type"] for e in _entries("u1")].count(entry_type)
    armed = {"forget": True, "note": True}
    answers: "list[bool]" = []
    asked = threading.Event()
    real_hand_over = emit_runtime._hand_over
    real_lookup = late_writes._carrier_after
    real_ask = late_writes.hand_to_carrier

    def _forgets(unit: str, job: Any) -> None:
        if unit == "u1" and armed["forget"]:
            armed["forget"] = False
            writer_groups.forget("u1")
        real_hand_over(unit, job)

    def _noted_again(slot: str, unit_id: str, folds: Any) -> Any:
        found = real_lookup(slot, unit_id, folds)
        if unit_id == "u1" and armed["note"]:
            armed["note"] = False
            writer_groups.note_unit_slot("u1", SLOT)
        return found

    def _ask(slot: str, unit: str, *args: Any, **kwargs: Any) -> bool:
        handed = real_ask(slot, unit, *args, **kwargs)
        if unit == "u1" and not asked.is_set():
            answers.append(handed)
            asked.set()
        return handed

    outcome: "list[Any]" = []
    thread = threading.Thread(target=lambda: outcome.append(write()), daemon=True)
    try:
        monkeypatch.setattr(emit, "_hand_over", _forgets)
        monkeypatch.setattr(late_writes, "_carrier_after", _noted_again)
        monkeypatch.setattr(late_writes, "hand_to_carrier", _ask)
        thread.start()
        assert asked.wait(FALLBACK_TIMEOUT_SECS), "u1's job never asked where its entry goes"
        assert not armed["forget"] and not armed["note"], "the control: both steps ran"
        assert answers == [True], "Outcome: the job decided off its slot's lane"
    finally:
        release.set()
    thread.join(FALLBACK_TIMEOUT_SECS)
    assert not thread.is_alive(), "the write never returned"
    assert_drained()
    assert outcome, f"the {writer} write raised"
    result = outcome[0]
    landed = result.landed if isinstance(result, late_writes.Receipt) else result
    assert landed in (None, True), f"the {writer} write was reported not landed"
    assert [e["type"] for e in _entries("u1")].count(entry_type) == before
    assert entry_type in [e["type"] for e in _entries("u2")], "the write missed the carrier"


@pytest.mark.usefixtures("cold")
@pytest.mark.parametrize("case", ["forgotten", "evicted"])
def test_a_carry_whose_unit_lost_its_key_while_it_folded_commits_on_the_slots_lane(
    carrying, monkeypatch, case
):
    """``u2``'s key goes between its fold and its commit, so the writer claims the commit alone.

    ``forgotten`` is ``u2``'s session closing (``_forget_session``), ``evicted`` the bounded
    map dropping it; either way ``u2`` owes nothing, so the writer froze no key for it.
    Claimed alone, the commit runs beside a ledger job for ``u1``, which appends between the
    commit's tail check and its append, and the carry, read before that entry, replaces it:
    the update is acknowledged and hidden from the slot's reads. Its red is that lane
    violation: ``u1``'s job lands while the commit is held at its append.
    """
    carrying["u1"] = "dashboard:imported-copy"
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT)
    assert_drained()
    session_ledger.record_update(SLOT, session_id="u1", goal="ship it", event="planned")
    assert_drained()
    real_fold = emit._fold_held

    def _key_goes(session_id: str, slot: str) -> Any:
        folded = real_fold(session_id, slot)
        if session_id == "u2" and folded is not None:
            if case == "forgotten":
                writer_groups.forget("u2")
            else:
                for n in range(writer_groups.UNIT_SLOTS_LIMIT):
                    writer_groups.note_unit_slot(f"filler-{n}", "elsewhere")
            assert not writer_groups.known("u2"), "the control: u2's key is gone"
        return folded

    entered = threading.Event()
    release = threading.Event()
    real_handle = emit._handle

    def _held_handle(session_id: str) -> Any:
        if session_id == "u2" and not entered.is_set():
            entered.set()
            assert release.wait(FALLBACK_TIMEOUT_SECS), "the test never released the carry"
        return real_handle(session_id)

    real_carry = emit._write_carries

    def _carry_held(*args: Any, **kwargs: Any) -> None:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(emit, "_handle", _held_handle)
            real_carry(*args, **kwargs)

    monkeypatch.setattr(emit, "_fold_held", _key_goes)
    monkeypatch.setattr(emit, "_write_carries", _carry_held)
    emit.on_session_opened(
        "u2", agent="kirocrew", slot=SLOT, previous_sid="u1", session_key=SLOT_SESSION_KEY
    )
    assert entered.wait(FALLBACK_TIMEOUT_SECS), "u2's carry never reached its append"
    holds = writer_groups.PROCESS_HOLDS
    real_taken = holds._taken_locked
    fenced = threading.Event()

    def _taken(unit: str, names: "frozenset[str]", key_of: Any) -> bool:
        taken = real_taken(unit, names, key_of)
        # Refused because u2 is held, not because u1's own last job is still finishing.
        if taken and unit == "u1" and "u2" in holds._units and "u1" not in holds._units:
            fenced.set()
        return taken

    try:
        monkeypatch.setattr(holds, "_taken_locked", _taken)
        receipt = emit.on_ledger_recorded("u1", _ledger("late"), slot=SLOT)
        wait_until(
            lambda: fenced.is_set() or "late" in _events("u1"),
            describe=lambda: "u1's job was neither fenced by u2's commit nor landed",
        )
        assert "late" not in _events("u1"), "Outcome: u1's job ran beside u2's commit"
    finally:
        release.set()
    assert_drained()
    assert (receipt.landed, receipt.unit) == (True, "u2")
    projection.forget_slot_folds()
    events = [event["text"] for event in session_ledger.read_state(SLOT)["events"]]
    assert "late" in events, "Outcome: the acknowledged update is hidden"


@pytest.mark.usefixtures("cold")
def test_a_later_unit_whose_log_will_not_list_is_not_read_as_carrying_nothing(carrying):
    """A later unit's directory that will not list holds an unread carry, not no carry."""
    _carry_with_the_older_unit_still_mapped(carrying)
    assert projection.units_in_succession(SLOT) == ("u1", "u2")
    late_writes.clear()
    name = _store_name("u2")
    real_is_dir = Path.is_dir
    real_iterdir = Path.iterdir

    def _is_dir(self: Path, *args: Any, **kwargs: Any) -> bool:
        return False if self.name == name else real_is_dir(self, *args, **kwargs)

    def _iterdir(self: Path) -> Any:
        if self.name == name:
            raise PermissionError(errno.EACCES, "permission denied", str(self))
        return real_iterdir(self)

    with pytest.MonkeyPatch.context() as fault:
        fault.setattr(Path, "is_dir", _is_dir)
        fault.setattr(Path, "iterdir", _iterdir)
        receipt = emit.on_ledger_recorded("u1", _ledger("late"), slot=SLOT)
        assert_drained()
    assert receipt.landed is False
    assert "late" not in _events("u1") and "late" not in _events("u2")
    receipt = emit.on_ledger_recorded("u1", _ledger("next"), slot=SLOT)
    assert_drained()
    assert (receipt.landed, receipt.unit) == (True, "u2")
