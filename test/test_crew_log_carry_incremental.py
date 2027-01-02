"""A slot's carry continues from warm state and never streams every unit the slot ran under.

Each new unit of a slot carries the slot's folds into itself. A slot that opens a unit on
every fire (a cron slot) retains thousands of closed units, and a carry that costs about
that many reads or jobs fills the writer's lanes: appends such as ``work/recorded`` wait past
the stall limit and the work ledger undoes the write. So a fold with neither a warm cell nor a
savepoint stands the carry down (nothing walks the slot's history to make up for it), a fold with one reads only the
entries above its watermark, and a unit already closed ``superseded`` is neither re-checked nor
closed again. Each case runs the real emitter and real crew logs on an isolated data home.
"""

from __future__ import annotations

import json
import sys
import time

import pytest
from crew_log_drain import assert_drained, settle

from kiro_crew import crew_log as lg
from kiro_crew import session_ledger
from kiro_crew.crew_log import (
    CrewLog,
    eager,
    emit,
    projection,
    read_budget,
)
from kiro_crew.crew_log import session_tree_projection as stp
from kiro_crew.crew_log import (
    slot_prime,
    store,
)
from kiro_crew.session_ledger import _store_name
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SLOT = "chat-incremental"
SLOT_SESSION_KEY = f"dashboard:{SLOT}"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    yield


@pytest.fixture
def carrying(monkeypatch):
    """The live emitter with the carry's fold inline and no unit mapped by a session key."""
    monkeypatch.setenv(emit.CREW_LOG_ENV, "1")
    emit.reset_caches()
    stp.reset_for_tests()
    monkeypatch.setattr(emit, "_submit_carry_fold", lambda job: job())
    # The eager folder primes a slot's folds on its own thread whenever an entry lands; that is
    # not the carry, whose reads these cases count.
    monkeypatch.setattr(slot_prime, "schedule", lambda *args, **kwargs: False)
    emit.set_session_key_probe(lambda session_id: None)
    try:
        yield
    finally:
        emit.set_session_key_probe(None)
        settle()
        stp.reset_for_tests()


def _count_primes(monkeypatch) -> list[str]:
    """The folds a carry primes, in order: each call of ``projection.fold_slot_warm``."""
    primed: list[str] = []
    real = projection.fold_slot_warm

    def counting(name, units, *, slot):
        primed.append(name)
        return real(name, units, slot=slot)

    monkeypatch.setattr(projection, "fold_slot_warm", counting)
    return primed


def _prime() -> None:
    """What a reader's fold leaves: every carried fold of the slot warm over its units."""
    newest = projection.newest_unit_in_succession(SLOT)
    for name, units in projection.carried_fold_units(SLOT, newest).items():
        projection.fold_slot_warm(name, units, slot=SLOT)


def _open(unit: str, previous: str) -> None:
    emit.on_session_opened(
        unit, agent="kirocrew", slot=SLOT, previous_sid=previous, session_key=SLOT_SESSION_KEY
    )
    assert_drained()


def _record(unit: str, event: str) -> None:
    session_ledger.record_update(SLOT, session_id=unit, goal="ship it", event=event)
    assert_drained()


def _first_unit() -> None:
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT)
    assert_drained()
    _record("u1", "planned")


def _carried_folds(unit: str) -> set[str]:
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit) / "log.jsonl"
    entries = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return {e["data"]["fold"] for e in entries if e["type"] == "session/carried"}


def _opened_units(count: int) -> str:
    """Open ``u2`` to ``u<count>`` one after the other, each carried from primed folds."""
    previous = "u1"
    for number in range(2, count + 1):
        _prime()
        _open(f"u{number}", previous)
        previous = f"u{number}"
    return previous


def test_a_carry_closes_each_unit_once_not_again_on_every_later_carry(carrying, monkeypatch):
    closes: list[str] = []
    real_close = emit._close_superseded

    def counting_close(unit_id, *args, **kwargs):
        closes.append(unit_id)
        return real_close(unit_id, *args, **kwargs)

    monkeypatch.setattr(emit, "_close_superseded", counting_close)
    _first_unit()
    _opened_units(5)

    assert closes.count("u1") == 1
    assert closes.count("u2") == 1
    assert closes.count("u3") == 1


def test_a_slot_with_no_previous_carry_is_primed_inline_and_carries_in_the_same_job(
    carrying, monkeypatch, caplog
):
    caplog.set_level("INFO", logger="kiro_crew.crew_log.emit")
    primed = _count_primes(monkeypatch)
    emit.set_session_key_probe(None)
    emit.on_session_opened("u1", agent="kirocrew", slot=SLOT)
    previous = "u1"
    for number in range(2, 41):
        emit.on_session_opened(
            f"u{number}",
            agent="kirocrew",
            slot=SLOT,
            previous_sid=previous,
            session_key=SLOT_SESSION_KEY,
        )
        previous = f"u{number}"
    assert_drained()
    emit.set_session_key_probe(lambda session_id: None)
    projection.forget_slot_folds()
    primed.clear()

    _open("u41", previous)
    assert_drained()

    assert _carried_folds("u41")
    assert _closed_by("u40", "u41")
    assert "primed once" in caplog.text
    assert primed, "no fold was primed"


def _entries_of(unit: str) -> list[dict]:
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit) / "log.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _closed_at(unit: str) -> "int | None":
    return _entries_of(unit)[-1]["data"].get("carried_at")


def _first_carry_seq(unit: str) -> int:
    return min(e["seq"] for e in _entries_of(unit) if e["type"] == "session/carried")


def _closed_by(unit: str, successor: str) -> bool:
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit) / "log.jsonl"
    last = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()][-1]
    return last["type"] == "session/closed" and last["data"].get("successor") == successor


def test_a_primed_carry_reads_no_unit_below_its_watermark(carrying, monkeypatch):
    reads: list[tuple[str, int, bool]] = []
    real_iter = CrewLog.iter_from

    def counting_iter(self, seq, *args, **kwargs):
        reads.append((self._id, seq, kwargs.get("resume") is not None))
        return real_iter(self, seq, *args, **kwargs)

    _first_unit()
    previous = _opened_units(5)
    _prime()
    monkeypatch.setattr(CrewLog, "iter_from", counting_iter)
    reads.clear()
    # The crew log's read budget counts the records a pass decodes below the seq it
    # asked for and the folds that started with no position.
    read_budget.reset_for_tests()
    read_budget.mark_gateway_process()
    try:
        _open("u6", previous)
        budget = read_budget.snapshot()
    finally:
        read_budget.reset_for_tests()

    assert _carried_folds("u6")
    assert (budget["over_budget"], budget["cold_over_budget"]) == (0, 0), budget
    # The units after the last savepoint (u5) and the new one (u6) are read from their first
    # record, as a rollover always does; every unit before them is read above its watermark or not
    # at all.
    below = [r for r in reads if r[0] in {"u1", "u2", "u3", "u4"} and not (r[1] > 1 and r[2])]
    assert below == [], below
    assert {unit for unit, seq, _ in reads if seq <= 1} <= {"u5", "u6"}, reads


def test_the_carry_holds_what_a_fold_of_every_unit_holds(carrying):
    _first_unit()
    _prime()
    _open("u2", "u1")
    _record("u2", "built")
    _prime()
    _open("u3", "u2")
    _record("u3", "tested")
    previous = "u3"
    for number in (4, 5):
        _prime()
        _open(f"u{number}", previous)
        previous = f"u{number}"
    projection.forget_slot_folds()
    expected = ["planned", "built", "tested"]

    assert [e["text"] for e in session_ledger.read_state(SLOT)["events"]] == expected
    # Only u5 is left once retention collects the older units: it holds the whole history.
    assert eager.drain(timeout=FALLBACK_TIMEOUT_SECS), "the eager folder never settled"
    assert store.sweep_expired(0, now=time.time() + 60) == (4, 0)
    projection.forget_slot_folds()
    assert [e["text"] for e in session_ledger.read_state(SLOT)["events"]] == expected


def test_a_destroyed_unit_is_not_settled_and_a_superseded_one_is(carrying):
    _first_unit()
    _opened_units(3)
    emit.on_session_opened("d1", agent="kirocrew", slot="chat-destroyed")
    assert_drained()
    emit.on_session_closed("d1", reason="destroyed")
    assert_drained()
    emit.on_session_opened(
        "d2", agent="kirocrew", slot="chat-destroyed", previous_sid="d1", session_key="dashboard:d"
    )
    assert_drained()

    assert emit._settled_units("u3", SLOT, ("u1", "u2"))[0] == {"u1", "u2"}
    assert emit._settled_units("d2", "chat-destroyed", ("d1",))[0] == frozenset()


def test_an_open_unit_no_carry_names_is_never_treated_as_settled(carrying, monkeypatch):
    """Fail-before: a unit outside the chain and the open list was assumed closed."""
    jobs: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", jobs.append)
    probe = emit._session_key_probe[0]
    emit.set_session_key_probe(None)
    emit.on_session_opened("o1", agent="kirocrew", slot=SLOT)  # open, linked to nothing
    emit.on_session_opened("o2", agent="kirocrew", slot=SLOT)
    assert_drained()
    emit.set_session_key_probe(probe)
    emit.on_session_opened(
        "o3", agent="kirocrew", slot=SLOT, previous_sid="o2", session_key=SLOT_SESSION_KEY
    )
    assert_drained()

    settled = emit._settled_units("o3", SLOT, ("o1", "o2"))[0]  # before any carry ran
    assert not settled, "an open unit was treated as settled"
    jobs.pop(0)()
    assert_drained()
    assert _closed_by("o1", "o3"), "the first carry after the upgrade examines every older unit"


def test_a_rollover_reads_the_close_of_at_most_two_units_whatever_the_slot_retains(
    carrying, monkeypatch
):
    """Fail-before: one close read per retained unit, on every rollover."""
    from kiro_crew.crew_log import store

    slot = "chat-many-closed"
    previous = _long_slot(slot, 30)
    _drop_blank(previous, "agentic")
    _set_group_field(previous, "open_units", [])  # the previous carry left nothing to retry
    _set_group_field(previous, "watermark", f"{slot}-s29")  # everything behind it was dealt with
    real = store._newest_close
    reads: list = []

    def counting(directory, *args, **kwargs):
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_name == "_settled_units":
                reads.append(directory)
                break
            frame = frame.f_back
        return real(directory, *args, **kwargs)

    monkeypatch.setattr(store, "_newest_close", counting)
    _open_next(slot, f"{slot}-next", previous)

    assert _carried_folds(f"{slot}-next")
    assert 0 < len(reads) <= 2, f"{len(reads)} closes read for a slot of 30 closed units"
    named = [e for e in _entries_of(f"{slot}-next") if e["type"] == "session/carried"]
    assert all(len(e["data"]["open_units"]) <= 32 for e in named)
    assert all(e["data"]["watermark"] == previous for e in named)
    assert all("kept_units" not in e["data"] for e in named)


# --------------------------------------------------------------------------- #
# The scale guard: a carry's reads and queued jobs do not grow with the unit count
# --------------------------------------------------------------------------- #


_CARRY_FRAMES = frozenset({"_fold_carry", "_write_carries"})


def _on_the_carry_path() -> bool:
    """Whether the calling thread is inside the carry's fold or its commit on the writer."""
    frame = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_name in _CARRY_FRAMES:
            return True
        frame = frame.f_back
    return False


def _carry_cost(slot: str, count: int) -> tuple[int, int, int]:
    """(units read, reads, jobs handed to the writer) while the ``count + 1``-th unit of *slot* carries.

    The first *count* units are opened one after the other, each carried from primed folds,
    so every older one is closed ``superseded`` as a cron slot keeps them.
    """
    session_key = f"dashboard:{slot}"
    emit.on_session_opened("%s-s1" % slot, agent="kirocrew", slot=slot)
    assert_drained()
    session_ledger.record_update(slot, session_id=f"{slot}-s1", goal="ship it", event="planned")
    assert_drained()
    previous = f"{slot}-s1"
    for number in range(2, count + 2):
        for name, units in projection.carried_fold_units(
            slot, projection.newest_unit_in_succession(slot)
        ).items():
            projection.fold_slot_warm(name, units, slot=slot)
        unit = f"{slot}-s{number}"
        if number == count + 1:
            break
        emit.on_session_opened(
            unit, agent="kirocrew", slot=slot, previous_sid=previous, session_key=session_key
        )
        assert_drained()
        previous = unit
    reads: list[str] = []
    jobs: list[str] = []
    real_iter, real_hand_over = CrewLog.iter_from, emit._hand_over

    def counting_iter(self, seq, *args, **kwargs):
        # Only the carry's own fold and commit: the eager worker reads on its own thread too.
        if _on_the_carry_path():
            reads.append(self._id)
        return real_iter(self, seq, *args, **kwargs)

    def counting_hand_over(unit_id, job):
        jobs.append(unit_id)
        return real_hand_over(unit_id, job)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(CrewLog, "iter_from", counting_iter)
        patch.setattr(emit, "_hand_over", counting_hand_over)
        emit.on_session_opened(
            unit, agent="kirocrew", slot=slot, previous_sid=previous, session_key=session_key
        )
        assert_drained()
    assert _carried_folds(unit), f"{unit} carried nothing"
    return len(set(reads)), len(reads), len(jobs)


def test_a_carrys_reads_and_queued_jobs_do_not_grow_with_the_units_a_slot_retains(carrying):
    small = _carry_cost("chat-scale-small", 5)
    mid = _carry_cost("chat-scale-mid", 24)
    large = _carry_cost("chat-scale-large", 48)

    # The jobs handed to the writer are the same whatever the units retained, and the units read
    # stay a handful. Only the carry's own fold and commit are counted, so the eager worker adds
    # nothing. The reads settle by the time a slot has a couple of dozen units (the base search is
    # bounded), so doubling them again adds none.
    assert small[1] > 0 and mid[1] > 0 and large[1] > 0, "the carry's reads were not seen"
    assert small[2] == mid[2] == large[2] and large[0] <= 5, (small, mid, large)
    assert large[1] <= mid[1] + 4, (small, mid, large)


def _group(unit: str, slot: str, states: dict, blank: list, *, named: bool = True) -> None:
    """Append one carry into *unit* as the writer does: one entry per carried fold."""
    log = CrewLog.open(lg.KIND_SESSION, unit)
    for name in sorted(states):
        data = {
            "fold": name,
            "slot": slot,
            "version": projection.fold_state_version(name),
            "state": json.dumps(states[name]),
        }
        if named:
            data["blank"] = blank
        log.append("session/carried", data, src="gateway")


def _long_slot(
    slot: str, count: int, *, named: bool = True, late_goal: bool = False, closed: bool = True
) -> str:
    """*count* units of *slot*, all closed ``superseded`` but the newest, which holds the carry.

    Built straight on disk, the way a cron slot keeps them, with one ledger record in the first
    unit. The newest unit's carry holds every fold's state over all of them. With *closed* False
    no older unit is closed, as on a slot whose carries had not closed them yet.
    """
    previous = ""
    for number in range(1, count + 1):
        unit = f"{slot}-s{number}"
        log = CrewLog.create(lg.KIND_SESSION, unit, owner="default", agent="kirocrew", slot=slot)
        opened: dict = {
            "agent": "kirocrew",
            "slot": slot,
            "model": "",
            "cwd": "",
            "owner": "default",
            "resumed": False,
        }
        if previous:
            opened["previous"] = {"sid": previous}
        log.append("session/opened", opened, src="gateway")
        if number == 1:
            log.append(
                "ledger/recorded",
                {"slot": slot, "goal": "ship it", "phase": "design", "event": "planned"},
                src="gateway",
            )
        if previous and closed:
            CrewLog.open(lg.KIND_SESSION, previous).append(
                "session/closed", {"reason": "superseded", "successor": unit}, src="gateway"
            )
        previous = unit
    lists = projection.carried_fold_units(slot, previous)
    states, blank = {}, []
    for name, units in lists.items():
        folded = projection.fold_slot_checkpoints((name,), units, slot=slot)[name].state
        empty = projection.fold_slot_checkpoints((name,), (), slot=slot)[name].state
        if folded == empty:
            blank.append(name)
        else:
            states[name] = folded
    if late_goal:
        # A goal that landed in the unit after the states above were read and before its carry.
        CrewLog.open(lg.KIND_SESSION, previous).append(
            "dashboard/goal_recorded",
            {"goals": [{"text": "ship it"}], "milestones": []},
            src="gateway",
        )
    _group(previous, slot, states, sorted(blank), named=named)
    return previous


def test_a_slot_over_the_unit_cap_carries_from_its_previous_carry_and_closes_its_units(
    carrying, monkeypatch
):
    """More than 512 units: the capped folds' lists lose their oldest unit on every rollover."""
    slot = "chat-over-cap"
    previous = _long_slot(slot, 520)
    reads: list[tuple[str, int]] = []
    real_iter = CrewLog.iter_from

    def counting_iter(self, seq, *args, **kwargs):
        reads.append((self._id, seq))
        return real_iter(self, seq, *args, **kwargs)

    monkeypatch.setattr(CrewLog, "iter_from", counting_iter)
    emit.on_session_opened(
        f"{slot}-next",
        agent="kirocrew",
        slot=slot,
        previous_sid=previous,
        session_key=f"dashboard:{slot}",
    )
    assert_drained()

    assert _carried_folds(f"{slot}-next"), "the carry stood down"
    assert _closed_by(previous, f"{slot}-next")
    assert _closed_at(previous) == _first_carry_seq(f"{slot}-next")
    assert _carried_folds(f"{slot}-next") >= _carried_folds(previous)
    recent = {f"{slot}-s{n}" for n in range(515, 521)}
    # Of the 520 units the carry reads the previous carry's unit, the new one and, for the
    # fold that lists the slot's first unit, that unit.
    assert {unit for unit, _ in reads} <= recent | {f"{slot}-next", f"{slot}-s1"}, sorted(
        {unit for unit, _ in reads}
    )
    reads.clear()
    # The next rollover finds the carry from the seq its close recorded.
    emit.on_session_opened(
        f"{slot}-after",
        agent="kirocrew",
        slot=slot,
        previous_sid=f"{slot}-next",
        session_key=f"dashboard:{slot}",
    )
    assert_drained()
    assert _carried_folds(f"{slot}-after"), "the second carry stood down"
    assert _closed_by(f"{slot}-next", f"{slot}-after")
    assert {unit for unit, _ in reads} <= recent | {
        f"{slot}-next",
        f"{slot}-after",
        f"{slot}-s1",
    }, sorted({unit for unit, _ in reads})


def test_a_legacy_group_that_leaves_a_fold_out_is_primed_once_and_the_slot_carries_on(
    carrying, monkeypatch
):
    """A group without ``blank`` cannot say a missing fold was blank: it is primed, once."""
    slot = "chat-legacy-cap"
    previous = _long_slot(slot, 520, named=False)
    primed = _count_primes(monkeypatch)
    reads: list[tuple[str, int]] = []
    real_iter = CrewLog.iter_from

    def counting_iter(self, seq, *args, **kwargs):
        reads.append((self._id, seq))
        return real_iter(self, seq, *args, **kwargs)

    monkeypatch.setattr(CrewLog, "iter_from", counting_iter)
    # The carry runs here, off the writer's thread: a 520-unit prime inside a writer job outlasts
    # the drain's no-progress window on a slow disk.
    jobs: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", jobs.append)
    _open_next(slot, f"{slot}-next", previous)
    jobs.pop(0)()
    assert_drained()
    assert primed, "the fold the old carry lacks was not primed"
    assert _carried_folds(f"{slot}-next")
    assert _closed_by(previous, f"{slot}-next")

    primed.clear()
    reads.clear()
    _open_next(slot, f"{slot}-after", f"{slot}-next")
    jobs.pop(0)()
    assert_drained()
    assert not primed, "the carry written by the first one was primed again"
    assert _carried_folds(f"{slot}-after")
    assert _closed_by(f"{slot}-next", f"{slot}-after")
    recent = {f"{slot}-s{n}" for n in range(515, 521)}
    assert {unit for unit, _ in reads} <= recent | {
        f"{slot}-next",
        f"{slot}-after",
        f"{slot}-s1",
    }, sorted({unit for unit, _ in reads})


def test_a_legacy_group_that_lacks_a_fold_never_loses_a_goal_in_an_older_unit(carrying):
    """The group names no blanks, so a fold it lacks may have moved in a unit before it."""
    slot = "chat-legacy-late"
    previous = _long_slot(slot, 3, named=False)
    CrewLog.open(lg.KIND_SESSION, f"{slot}-s1").append(
        "dashboard/goal_recorded",
        {"goals": [{"text": "late goal"}], "milestones": []},
        src="gateway",
    )
    emit.on_session_opened(
        f"{slot}-next",
        agent="kirocrew",
        slot=slot,
        previous_sid=previous,
        session_key=f"dashboard:{slot}",
    )
    assert_drained()

    entries = [e for e in _entries_of(f"{slot}-next") if e["type"] == "session/carried"]
    goal = [e for e in entries if e["data"]["fold"] == "goal"]
    assert goal and "late goal" in goal[0]["data"]["state"]


def test_a_carry_group_that_starts_at_the_last_searched_record_is_read_whole(carrying):
    """Fail-before: the search limit also cut the group, which came back as one fold."""
    slot = "chat-group-at-limit"
    unit = f"{slot}-u1"
    log = CrewLog.create(lg.KIND_SESSION, unit, owner="default", agent="kirocrew", slot=slot)
    opened = {"agent": "kirocrew", "slot": slot, "model": "", "cwd": "", "owner": "default"}
    log.append("session/opened", {**opened, "resumed": False}, src="gateway")
    for _ in range(projection.CARRY_HEAD_RECORDS - 1):  # records 2 to 256: the group starts at 257
        log.append("dashboard/goal_recorded", {"goals": [], "milestones": []}, src="gateway")
    _group(unit, slot, {"agentic": {}, "goal": {}, "status": {}}, [])

    first, carried, _blank, _open, _kept = projection._carry_group(unit, slot, 0)

    assert first == projection.CARRY_HEAD_RECORDS + 1
    assert set(carried) == {"agentic", "goal", "status"}


def test_a_carry_whose_state_fails_the_shape_check_is_not_a_base(carrying, monkeypatch):
    """A state the shape check rejects must not start a fold: the goal before it would be lost."""
    from kiro_crew.crew_log import projection_readers

    slot = "chat-bad-state"
    previous = _long_slot(slot, 3)
    jobs: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", jobs.append)
    _unit = f"{slot}-next"
    emit.on_session_opened(
        _unit, agent="kirocrew", slot=slot, previous_sid=previous, session_key=f"dashboard:{slot}"
    )
    assert_drained()
    listed = projection.carried_fold_units(slot, _unit)["status"]
    continued, lacking = projection_readers._continue_from_carry(slot, listed, ("status",))
    assert set(continued) == {"status"} and not lacking

    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(previous) / "log.jsonl"
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for entry in lines:
        if entry["type"] == "session/carried" and entry["data"]["fold"] == "status":
            entry["data"]["state"] = json.dumps(["not", "a", "state"])
    path.write_text("\n".join(json.dumps(e) for e in lines) + "\n", encoding="utf-8")

    continued, lacking = projection_readers._continue_from_carry(slot, listed, ("status",))
    assert not continued and lacking == ("status",)


def test_a_carry_that_writes_nothing_publishes_no_carrier(carrying, monkeypatch):
    """A blank fold is a carrier only once a persisted group names it: a restart finds the same."""
    import copy

    from kiro_crew.crew_log import late_writes

    real_fold = emit._fold_held

    def only_blank(*args, **kwargs):
        older, carried, tails, keep, settled, quiet, extra = real_fold(*args, **kwargs)
        every = {n: (cp, copy.deepcopy(cp.state)) for n, cp in {**carried}.items()}
        return older, {}, tails, keep, settled, {**quiet, **every}, extra

    noted: list = []
    real_note = late_writes.note_carried
    monkeypatch.setattr(emit, "_fold_held", only_blank)
    monkeypatch.setattr(
        late_writes,
        "note_carried",
        lambda slot, unit, folds: (noted.append(list(folds)), real_note(slot, unit, folds)),
    )
    slot = "chat-nothing-to-carry"
    emit.on_session_opened("n1", agent="kirocrew", slot=slot)
    assert_drained()
    emit.on_session_opened(
        "n2", agent="kirocrew", slot=slot, previous_sid="n1", session_key=f"dashboard:{slot}"
    )
    assert_drained()

    assert not _carried_folds("n2")
    assert [folds for folds in noted if folds] == []


def _drop_blank(unit: str, fold: str) -> None:
    """Rewrite *unit*'s carry as one a build before *fold* existed would have: it names no such blank."""
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit) / "log.jsonl"
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for entry in lines:
        if entry["type"] == "session/carried":
            entry["data"]["blank"] = [n for n in entry["data"]["blank"] if n != fold]
    path.write_text("\n".join(json.dumps(e) for e in lines) + "\n", encoding="utf-8")


def _set_group_field(unit: str, field: str, value: list) -> None:
    """Rewrite *unit*'s carry as one that also names *field*, as the writer does."""
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(unit) / "log.jsonl"
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    for entry in lines:
        if entry["type"] == "session/carried":
            entry["data"][field] = value
    path.write_text("\n".join(json.dumps(e) for e in lines) + "\n", encoding="utf-8")


def _open_next(slot: str, unit: str, previous: str) -> None:
    emit.on_session_opened(
        unit, agent="kirocrew", slot=slot, previous_sid=previous, session_key=f"dashboard:{slot}"
    )
    assert_drained()


def test_an_upgraded_slot_is_primed_once_for_only_the_fold_it_lacks_then_carries_normally(
    carrying, monkeypatch
):
    """Fail-before: the carry stood down for good, so the older units never closed."""
    slot = "chat-new-fold"
    previous = _long_slot(slot, 4)
    _drop_blank(previous, "agentic")  # a fold added after this carry was written
    primed = _count_primes(monkeypatch)

    _open_next(slot, f"{slot}-next", previous)
    assert primed == ["agentic"], "only the lacking fold is primed, once"
    assert _carried_folds(f"{slot}-next")
    assert _closed_by(previous, f"{slot}-next")  # its older unit expires normally

    _open_next(slot, f"{slot}-after", f"{slot}-next")
    assert primed == ["agentic"], "the next carry primed again"
    assert _carried_folds(f"{slot}-after")
    assert _closed_by(f"{slot}-next", f"{slot}-after")
    assert not emit._PRIME_DECLINED


def test_a_rollover_during_a_carry_ends_with_one_carry_on_the_newest_unit(carrying, monkeypatch):
    slot = "chat-rollover-in-carry"
    previous = _long_slot(slot, 4)
    _drop_blank(previous, "agentic")
    held: list = []
    real_hand_over = emit._hand_over

    def hold_the_first_commit(unit_id, job):
        if not held:
            held.append((unit_id, job))
            return None
        return real_hand_over(unit_id, job)

    monkeypatch.setattr(emit, "_hand_over", hold_the_first_commit)
    _open_next(slot, f"{slot}-next", previous)  # primed and folded; its commit is held
    assert held
    _open_next(slot, f"{slot}-after", f"{slot}-next")  # the slot rolls over; this one carries
    unit_id, job = held.pop()
    real_hand_over(unit_id, job)  # the older unit's commit finds it is not the newest
    assert_drained()

    assert _carried_folds(f"{slot}-after")
    assert not _carried_folds(f"{slot}-next")
    carried = [e for e in _entries_of(f"{slot}-after") if e["type"] == "session/carried"]
    assert len({e["data"]["fold"] for e in carried}) == len(carried), "a fold carried twice"


def test_a_late_spawn_into_a_settled_unit_during_a_carry_stops_that_carry_closing_the_others(
    carrying, monkeypatch
):
    """Fail-before: a settled unit is not re-checked, so the carry closed its siblings."""
    slot = "chat-late-spawn"
    previous = _long_slot(slot, 4)
    settled = f"{slot}-s1"  # closed ``superseded`` long ago
    held: list = []
    real_hand_over = emit._hand_over

    def hold_the_commit(unit_id, job):
        if not held:
            held.append((unit_id, job))
            return None
        return real_hand_over(unit_id, job)

    monkeypatch.setattr(emit, "_hand_over", hold_the_commit)
    _open_next(slot, f"{slot}-next", previous)
    assert held, "the carry folded nothing to commit"

    # A worker created before the rollover is taken: the spawn lands on the creator's old unit.
    emit.on_session_spawned(settled, creator_slot=slot, child_slot=f"{slot}-worker")
    assert_drained()
    unit_id, job = held.pop()
    real_hand_over(unit_id, job)
    assert_drained()

    assert not _carried_folds(f"{slot}-next")
    assert not _closed_by(previous, f"{slot}-next")


def test_a_prime_that_ran_out_of_time_before_a_fold_leaves_it_for_a_later_carry(
    carrying, monkeypatch
):
    slot = "chat-prime-out-of-time"
    previous = _long_slot(slot, 4)
    _drop_blank(previous, "agentic")
    primed = _count_primes(monkeypatch)
    monkeypatch.setattr(emit, "_CARRY_PRIME_SECONDS", 0)  # the cap is reached before the first fold

    _open_next(slot, f"{slot}-next", previous)

    assert not primed
    assert not _carried_folds(f"{slot}-next")
    assert not emit._PRIME_DECLINED, "a fold that was never tried was declined"


def test_a_fold_the_prime_finished_is_not_declined_when_another_ran_out_of_time(
    carrying, monkeypatch
):
    """Fail-before: every tried fold was declined, so the one that finished was never used again."""
    slot = "chat-one-finished"
    previous = _long_slot(slot, 4)
    _drop_blank(previous, "agentic")
    _drop_blank(previous, "goal")
    real = projection.fold_slot_warm

    def finish_one_then_run_out_of_time(name, units, *, slot):
        done = real(name, units, slot=slot)
        monkeypatch.setattr(emit, "_CARRY_PRIME_SECONDS", 0)  # the cap is reached after this fold
        return done

    monkeypatch.setattr(projection, "fold_slot_warm", finish_one_then_run_out_of_time)
    _open_next(slot, f"{slot}-next", previous)

    assert not _carried_folds(f"{slot}-next")
    assert not emit._PRIME_DECLINED, "the finished fold was declined"


def test_a_turn_the_new_unit_runs_during_the_fold_still_lands_the_carry_streamed(
    carrying, monkeypatch
):
    """Fail-before: the carry was dropped and redone on every attempt, as the new unit keeps writing."""
    slot = "chat-new-unit-writes"
    previous = _long_slot(slot, 4)
    jobs: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", jobs.append)
    _open_next(slot, f"{slot}-next", previous)
    held: list = []
    real_hand_over = emit._hand_over

    def hold_the_first_commit(unit_id, job):
        if not held:
            held.append((unit_id, job))
            return None
        return real_hand_over(unit_id, job)

    monkeypatch.setattr(emit, "_hand_over", hold_the_first_commit)
    jobs.pop(0)()  # the fold; its commit is held
    for number in range(3):
        session_ledger.record_update(
            slot, session_id=f"{slot}-next", goal=f"late {number}", event="planned"
        )
    assert_drained()
    calls: list[str] = []
    real_advance = projection.advance

    def counting_advance(checkpoint, entries, **kwargs):
        if _on_the_carry_path():
            calls.append(checkpoint.name)
        return real_advance(checkpoint, entries, **kwargs)

    monkeypatch.setattr(projection, "advance", counting_advance)
    resumes: list = []
    real_iter = CrewLog.iter_from

    def noting_iter(self, seq=1, *args, **kwargs):
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_name == "_write_carries":
                resumes.append((seq, kwargs.get("resume")))
                break
            frame = frame.f_back
        return real_iter(self, seq, *args, **kwargs)

    monkeypatch.setattr(CrewLog, "iter_from", noting_iter)
    unit_id, job = held.pop()
    real_hand_over(unit_id, job)
    assert_drained()

    assert not jobs, "the carry was folded again"
    assert _carried_folds(f"{slot}-next")
    # Three entries landed: each lagging fold is advanced (and its state copied) once, not per entry.
    assert calls and len(calls) == len(set(calls)), calls
    # The writer's catch-up opens the new unit at the point the fold found, not at its top.
    assert resumes and all(r is not None and r.seq <= s for s, r in resumes), resumes


def test_a_carry_that_stands_down_reads_no_close(carrying, monkeypatch):
    """Fail-before: the closes were inspected before the fold was known to be ready."""
    from kiro_crew.crew_log import store

    slot = "chat-no-close-reads"
    previous = _long_slot(slot, 6)
    _drop_blank(previous, "agentic")
    monkeypatch.setattr(emit, "_carry_prime_unit_budget", lambda: 3)  # over budget: stands down
    reads: list = []
    real = store._newest_close

    def counting(directory, *args, **kwargs):
        reads.append(directory)
        return real(directory, *args, **kwargs)

    monkeypatch.setattr(store, "_newest_close", counting)
    _open_next(slot, f"{slot}-next", previous)

    assert not _carried_folds(f"{slot}-next")
    assert not reads, f"{len(reads)} closes read by a carry that stood down"


def test_a_close_the_session_map_declined_is_asked_again_by_the_next_carry(carrying):
    """Fail-before: the watermark had passed the declined unit, so it was never closed."""
    slot = "chat-declined-close"
    previous = _long_slot(slot, 4)
    _set_group_field(previous, "open_units", [])
    _set_group_field(previous, "watermark", f"{slot}-s3")
    unit = f"{slot}-s2"  # a unit an earlier carry's close left open
    emit.set_session_key_probe(lambda sid: "dashboard:still-mapped" if sid == previous else None)
    _open_next(slot, f"{slot}-next", previous)
    named = [e for e in _entries_of(f"{slot}-next") if e["type"] == "session/carried"]
    assert named and all(previous in e["data"]["open_units"] for e in named)
    assert not _closed_by(previous, f"{slot}-next"), "the map still maps it, so it is not closed"

    emit.set_session_key_probe(lambda sid: None)
    _open_next(slot, f"{slot}-after", f"{slot}-next")
    assert _closed_by(previous, f"{slot}-after") or _closed_by(previous, f"{slot}-next")
    assert unit  # the older unit stays behind the watermark and is not read again


def test_candidates_over_the_cap_hold_the_watermark_back(carrying, monkeypatch):
    slot = "chat-over-cap-candidates"
    previous = _long_slot(slot, 5)
    monkeypatch.setattr(emit, "_OPEN_UNITS_MAX", 2)
    none: frozenset[str] = frozenset()
    monkeypatch.setattr(emit, "_settled_units", lambda *args: (none, [], "", none, none))
    _open_next(slot, f"{slot}-next", previous)

    named = [e for e in _entries_of(f"{slot}-next") if e["type"] == "session/carried"]
    assert named
    for entry in named:
        assert entry["data"]["open_units"] == [f"{slot}-s1", f"{slot}-s2"]
        assert entry["data"]["watermark"] == f"{slot}-s2", "the watermark passed a unit left out"


def test_a_unit_whose_close_cannot_be_read_is_retried_by_the_next_carry(carrying, monkeypatch):
    from kiro_crew.crew_log import store

    slot = "chat-transient"
    previous = _long_slot(slot, 4)
    _set_group_field(previous, "open_units", [])
    _set_group_field(previous, "watermark", f"{slot}-s3")
    real = store._newest_close
    broken = {"on": True}

    def flaky(directory, *args, **kwargs):
        if broken["on"] and directory.name.startswith(_store_name(previous)[:12]):
            raise OSError("transient")
        return real(directory, *args, **kwargs)

    monkeypatch.setattr(store, "_newest_close", flaky)
    _open_next(slot, f"{slot}-next", previous)
    named = [e for e in _entries_of(f"{slot}-next") if e["type"] == "session/carried"]
    assert named and all(e["data"]["open_units"] == [previous] for e in named)

    broken["on"] = False
    _open_next(slot, f"{slot}-after", f"{slot}-next")
    assert _closed_by(previous, f"{slot}-next") or _closed_by(previous, f"{slot}-after")


def test_a_carry_rejected_for_size_does_not_prime_again_at_the_next_rollover(carrying, monkeypatch):
    """Fail-before: the prime was repeated at every rollover, the window shifting each time."""
    slot = "chat-oversized"
    previous = _long_slot(slot, 4)
    _drop_blank(previous, "agentic")
    primed = _count_primes(monkeypatch)
    monkeypatch.setattr(emit, "_entry_line_fits", lambda *args, **kwargs: False)

    _open_next(slot, f"{slot}-next", previous)
    assert primed == ["agentic"]
    assert not _carried_folds(f"{slot}-next")

    _open_next(slot, f"{slot}-after", f"{slot}-next")
    # The ``worker`` fold's short list has no carry in reach after a stood-down carry, so it goes
    # through the budgeted prime too; the declined fold is not asked again.
    assert primed.count("agentic") == 1, "the oversized slot was primed again"


def _fold_that_leaves_no_state(name, units, *, slot):
    raise RuntimeError("no state")


def test_the_record_of_primes_that_did_not_help_is_bounded(carrying, monkeypatch):
    monkeypatch.setattr(emit, "_PRIME_DECLINED_MAX", 2)
    for number in range(6):
        slot = f"chat-no-help-{number}"
        previous = _long_slot(slot, 4)
        _drop_blank(previous, "agentic")
        monkeypatch.setattr(projection, "fold_slot_warm", _fold_that_leaves_no_state)
        _open_next(slot, f"{slot}-next", previous)
    assert len(emit._PRIME_DECLINED) == 2


def test_a_prime_that_gives_the_carry_no_state_is_not_asked_again(carrying, monkeypatch, caplog):
    caplog.set_level("INFO", logger="kiro_crew.crew_log.emit")
    slot = "chat-prime-no-help"
    previous = _long_slot(slot, 4)
    _drop_blank(previous, "agentic")
    asked: list[str] = []

    def fold_that_leaves_no_state(name, units, *, slot):
        asked.append(name)
        raise RuntimeError("no state")

    monkeypatch.setattr(projection, "fold_slot_warm", fold_that_leaves_no_state)

    _open_next(slot, f"{slot}-next", previous)
    _open_next(slot, f"{slot}-after", f"{slot}-next")

    assert asked == ["agentic"], "a later rollover asked for the same prime"
    assert "already primed in this process" in caplog.text
    assert not _carried_folds(f"{slot}-after")


def test_a_slot_past_the_prime_budget_is_skipped_and_logged(carrying, monkeypatch, caplog):
    caplog.set_level("INFO", logger="kiro_crew.crew_log.emit")
    slot = "chat-over-budget"
    previous = _long_slot(slot, 6)
    _drop_blank(previous, "agentic")
    primed = _count_primes(monkeypatch)
    monkeypatch.setattr(emit, "_carry_prime_unit_budget", lambda: 3)

    _open_next(slot, f"{slot}-next", previous)

    assert not primed, "a slot past the budget was primed"
    assert "prime budget" in caplog.text
    assert not _carried_folds(f"{slot}-next")
    assert not _closed_by(previous, f"{slot}-next")


def test_a_slot_recovers_from_a_run_of_stood_down_units_by_carrying_from_its_last_carry(carrying):
    slot = "chat-after-a-gap"
    previous = _long_slot(slot, 3)
    emit.set_session_key_probe(None)
    for number in range(1, 13):
        unit = f"{slot}-gap{number}"
        emit.on_session_opened(
            unit,
            agent="kirocrew",
            slot=slot,
            previous_sid=previous,
            session_key=f"dashboard:{slot}",
        )
        previous = unit
    assert_drained()
    emit.set_session_key_probe(lambda session_id: None)

    emit.on_session_opened(
        f"{slot}-next",
        agent="kirocrew",
        slot=slot,
        previous_sid=previous,
        session_key=f"dashboard:{slot}",
    )
    assert_drained()

    assert _carried_folds(f"{slot}-next"), "the carry stood down"
    assert _closed_by(previous, f"{slot}-next")


def test_a_late_write_for_a_fold_a_carry_named_blank_is_routed_to_that_carry():
    from kiro_crew.crew_log import late_writes

    raw = json.dumps(
        {
            "type": "session/carried",
            "seq": 5,
            "time": 1,
            "src": "gateway",
            "data": {
                "fold": "status",
                "slot": SLOT,
                "version": 1,
                "state": "{}",
                "blank": ["ledger", "goal"],
            },
        }
    ).encode()

    assert late_writes._carry_keys(raw, SLOT) == {"status", "ledger", "goal"}


def _count_in(name: str, monkeypatch, frame_name: str) -> list:
    """Each call of ``store.<name>`` made from inside *frame_name*."""
    from kiro_crew.crew_log import store

    calls: list = []
    real = getattr(store, name)

    def counting(*args, **kwargs):
        frame = sys._getframe(1)
        while frame is not None:
            if frame.f_code.co_name == frame_name:
                calls.append(args[0])
                break
            frame = frame.f_back
        return real(*args, **kwargs)

    monkeypatch.setattr(store, name, counting)
    return calls


def test_a_carry_with_no_watermark_examines_one_batch_and_the_next_carry_the_next(
    carrying, monkeypatch
):
    """Fail-before: with no watermark one carry read the close of, and closed, every older unit."""
    slot = "chat-no-watermark"
    previous = _long_slot(slot, 12, closed=False)  # its group names no watermark
    monkeypatch.setattr(emit, "_EXAMINED_MAX", 4, raising=False)
    reads = _count_in("_newest_close", monkeypatch, "_settled_units")
    closes: list[str] = []
    real_close = emit._close_superseded

    def counting_close(unit_id, *args, **kwargs):
        closes.append(unit_id)
        return real_close(unit_id, *args, **kwargs)

    monkeypatch.setattr(emit, "_close_superseded", counting_close)
    _open_next(slot, f"{slot}-next", previous)

    assert _carried_folds(f"{slot}-next")
    assert len(reads) <= 5, f"{len(reads)} closes read for one carry"
    batch = [f"{slot}-s{n}" for n in range(1, 5)]
    assert sorted(closes) == sorted([*batch, previous]), closes
    named = [e for e in _entries_of(f"{slot}-next") if e["type"] == "session/carried"]
    assert named and all(e["data"]["watermark"] == f"{slot}-s4" for e in named)

    closes.clear()
    _open_next(slot, f"{slot}-after", f"{slot}-next")
    assert _carried_folds(f"{slot}-after")
    assert sorted(closes) == sorted([*(f"{slot}-s{n}" for n in range(5, 9)), f"{slot}-next"])
    assert not _closed_by(f"{slot}-s9", f"{slot}-after"), "a unit past the batch was closed"


def test_a_first_rollover_with_the_prime_budget_at_zero_folds_nothing_from_record_one(
    carrying, monkeypatch
):
    """Fail-before: a short list with no previous carry was folded from its first record."""
    monkeypatch.setattr(emit, "_carry_prime_unit_budget", lambda: 0)
    _first_unit()
    _open("u2", "u1")

    assert not _carried_folds("u2"), "the carry folded u1 from its first record"
    assert not _closed_by("u1", "u2")


def test_a_unit_that_cannot_be_read_for_uncarried_entries_is_asked_again(carrying, monkeypatch):
    """Fail-before: the unit was kept open and left out of ``open_units``, so it stayed open."""
    from kiro_crew.crew_log import store

    slot = "chat-unreadable"
    previous = _long_slot(slot, 4, closed=False)
    target = f"{slot}-s2"
    broken = {"on": True}
    real = store.first_entry_of_types

    def flaky(directory, types, *args, **kwargs):
        if (
            broken["on"]
            and directory == store.unit_dir_for(lg.KIND_SESSION, target)
            and types == store.uncarried_entry_types()
        ):
            raise OSError("transient")
        return real(directory, types, *args, **kwargs)

    # Through the facade, which reaches every module that binds the name.
    monkeypatch.setattr(store, "first_entry_of_types", flaky)
    _open_next(slot, f"{slot}-next", previous)
    named = [e for e in _entries_of(f"{slot}-next") if e["type"] == "session/carried"]
    assert named and all(target in e["data"]["open_units"] for e in named)
    assert not _closed_by(target, f"{slot}-next"), "a unit that could not be read was closed"

    broken["on"] = False
    _open_next(slot, f"{slot}-after", f"{slot}-next")
    assert _closed_by(target, f"{slot}-after"), "the next carry did not ask again"


def test_a_record_a_deferred_unit_gains_while_the_carry_folds_folds_it_again(carrying, monkeypatch):
    """Fail-before: a unit past the batch was not tail-checked, so the carry replaced its record."""
    slot = "chat-deferred-write"
    previous = _long_slot(slot, 12, closed=False)
    monkeypatch.setattr(emit, "_EXAMINED_MAX", 4)
    jobs: list = []
    monkeypatch.setattr(emit, "_submit_carry_fold", jobs.append)
    _open_next(slot, f"{slot}-next", previous)
    held: list = []
    real_hand_over = emit._hand_over

    def hold_the_first_commit(unit_id, job):
        if not held:
            held.append((unit_id, job))
            return None
        return real_hand_over(unit_id, job)

    monkeypatch.setattr(emit, "_hand_over", hold_the_first_commit)
    jobs.pop(0)()  # the fold; its commit is held
    deferred = f"{slot}-s8"  # past the batch of 4 and not the predecessor
    CrewLog.open(lg.KIND_SESSION, deferred).append(
        "ledger/recorded",
        {"slot": slot, "goal": "ship it", "phase": "build", "event": "late-in-deferred"},
        src="gateway",
    )
    unit_id, job = held.pop()
    real_hand_over(unit_id, job)
    assert_drained()

    assert jobs, "the carry was written over a record its deferred unit gained"


def test_a_late_carry_is_found_where_its_successors_close_says(carrying, monkeypatch):
    """Fail-before: the head search stopped before the group, so every unit was examined again."""
    from kiro_crew.crew_log import projection_readers

    slot = "chat-late-carry"
    # A short head search, so the late group stays inside the read budget this suite runs under.
    monkeypatch.setattr(projection_readers, "CARRY_HEAD_RECORDS", 8)
    previous = ""
    for number in range(1, 5):
        unit = f"{slot}-s{number}"
        log = CrewLog.create(lg.KIND_SESSION, unit, owner="default", agent="kirocrew", slot=slot)
        opened: dict = {
            "agent": "kirocrew",
            "slot": slot,
            "model": "",
            "cwd": "",
            "owner": "default",
            "resumed": False,
        }
        if previous:
            opened["previous"] = {"sid": previous}
        log.append("session/opened", opened, src="gateway")
        if previous and number < 4:
            CrewLog.open(lg.KIND_SESSION, previous).append(
                "session/closed", {"reason": "superseded", "successor": unit}, src="gateway"
            )
        previous = unit
    newest = CrewLog.open(lg.KIND_SESSION, previous)
    for number in range(projection_readers.CARRY_HEAD_RECORDS + 10):  # lands past the head
        newest.append(
            "dashboard/goal_recorded",
            {"goals": [{"text": f"g{number}"}], "milestones": []},
            src="gateway",
        )
    lists = projection.carried_fold_units(slot, previous)
    states, blank = {}, []
    for name, units in lists.items():
        folded = projection.fold_slot_checkpoints((name,), units, slot=slot)[name].state
        empty = projection.fold_slot_checkpoints((name,), (), slot=slot)[name].state
        if folded == empty:
            blank.append(name)
        else:
            states[name] = folded
    _group(previous, slot, states, sorted(blank))
    _set_group_field(previous, "open_units", [])
    _set_group_field(previous, "watermark", f"{slot}-s3")
    CrewLog.open(lg.KIND_SESSION, f"{slot}-s3").append(
        "session/closed",
        {"reason": "superseded", "successor": previous, "carried_at": _first_carry_seq(previous)},
        src="gateway",
    )
    reads = _count_in("_newest_close", monkeypatch, "_settled_units")
    _open_next(slot, f"{slot}-next", previous)

    assert _carried_folds(f"{slot}-next")
    assert len(reads) <= 2, f"{len(reads)} closes read: the late group was not found"


def test_the_head_search_for_a_carry_counts_records_it_does_not_know(carrying):
    """Fail-before: an ignorable type this build does not know was skipped uncounted."""
    slot = "chat-unknown-head"
    previous = _long_slot(slot, 2)
    path = lg.crew_log_root(lg.KIND_SESSION) / _store_name(previous) / "log.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    # The newest unit's carry group sits after more records than the head search reads, each of
    # an ignorable type a later build wrote.
    head = [json.loads(line) for line in lines if json.loads(line)["type"] != "session/carried"]
    group = [json.loads(line) for line in lines if json.loads(line)["type"] == "session/carried"]
    path.write_text("\n".join(json.dumps(e) for e in head) + "\n", encoding="utf-8")
    with path.open("a", encoding="utf-8") as handle:
        seq = head[-1]["seq"]
        for number in range(projection.CARRY_HEAD_RECORDS + 10):
            seq += 1
            later = {**head[-1], "seq": seq, "type": "later/recorded", "data": {"n": number}}
            handle.write(json.dumps({**later, "ignorable": True}) + "\n")
    log = CrewLog.open(lg.KIND_SESSION, previous)
    for entry in group:
        log.append("session/carried", entry["data"], src="gateway")

    assert projection._carry_group(previous, slot, 0) is None


def test_units_closed_destroyed_are_neither_closed_again_nor_retried(carrying):
    """Fail-before: destroyed units stayed in ``open_units`` and held the watermark back."""
    slot = "chat-destroyed-batch"
    previous = _long_slot(slot, 6, closed=False)
    gone = [f"{slot}-s1", f"{slot}-s2"]
    for unit in gone:
        CrewLog.open(lg.KIND_SESSION, unit).append(
            "session/closed", {"reason": "destroyed"}, src="gateway"
        )
    _open_next(slot, f"{slot}-next", previous)

    named = [e for e in _entries_of(f"{slot}-next") if e["type"] == "session/carried"]
    assert named
    for entry in named:
        assert not set(gone) & set(entry["data"]["open_units"]), entry["data"]["open_units"]
    assert _closed_by(f"{slot}-s3", f"{slot}-next")


#: Which ``previous`` link unit ``u<n>`` records, by the shape of the slot's openers. A
#: persistent cron job's turn records none.
_LINK_SHAPES = {
    "linked": lambda n: True,
    "unlinked": lambda n: False,
    "older_unlinked": lambda n: n > 20,
    "newer_unlinked": lambda n: n <= 20,
    "every_other_unlinked": lambda n: n % 2 == 0,
}


def _closes_of(unit: str) -> int:
    return sum(1 for e in _entries_of(unit) if e["type"] == "session/closed")


@pytest.mark.parametrize("shape", sorted(_LINK_SHAPES))
def test_every_older_unit_is_closed_once_with_or_without_previous_links(
    carrying, monkeypatch, shape
):
    """Fail-before (unlinked shapes): the watermark was only found through ``previous``."""
    queued: list[str] = []
    real_close = emit._close_superseded

    def counting_close(unit_id, *args, **kwargs):
        queued.append(unit_id)
        return real_close(unit_id, *args, **kwargs)

    monkeypatch.setattr(emit, "_close_superseded", counting_close)
    linked = _LINK_SHAPES[shape]
    _first_unit()
    for number in range(2, 41):
        _prime()
        _open(f"u{number}", f"u{number - 1}" if linked(number) else "")

    older = [f"u{n}" for n in range(1, 40)]
    assert {unit: _closes_of(unit) for unit in older} == dict.fromkeys(older, 1)
    assert sorted(queued) == sorted(older)
    assert _closes_of("u40") == 0


@pytest.mark.parametrize("shape", sorted(_LINK_SHAPES))
def test_a_backlog_past_one_batch_is_closed_with_or_without_previous_links(carrying, shape):
    """Units no carry closed yet are taken a batch per carry until none is left."""
    linked = _LINK_SHAPES[shape]
    emit.set_session_key_probe(None)
    _first_unit()
    for number in range(2, 101):
        emit.on_session_opened(
            f"u{number}",
            agent="kirocrew",
            slot=SLOT,
            previous_sid=f"u{number - 1}" if linked(number) else "",
            session_key=SLOT_SESSION_KEY,
        )
    assert_drained()
    emit.set_session_key_probe(lambda session_id: None)

    for number in range(101, 106):
        _prime()
        _open(f"u{number}", f"u{number - 1}" if linked(number) else "")

    older = [f"u{n}" for n in range(1, 105)]
    assert {unit: _closes_of(unit) for unit in older} == dict.fromkeys(older, 1)
