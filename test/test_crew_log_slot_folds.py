"""The slot-level crew-log folds on the projection kernel.

A slot folds the concatenation of its units, and ``seq`` restarts at 1 per unit, so the
kernel's watermark gets an ordinal: the seq plus the heights of earlier units.

:func:`test_a_warm_read_equals_a_cold_fold` is what makes keeping it warm safe. The rest
pin the cases that must fold cold (a unit listed ahead of held ones, a recreated newest
unit, an older unit that grew), since continuing there gives a wrong answer.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from crew_log_drain import assert_drained

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import eager as crew_log_eager
from kiro_crew.crew_log import emit as crew_log_emit
from kiro_crew.crew_log import projection as crew_log
from kiro_crew.crew_log import store as crew_log_store

SLOT = "chat-slotfold"
FIRST = "acp-first"
SECOND = "acp-second"
CREW = "crew-77"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    """Own data home, crew log on, and no warm fold carried between tests.

    The eager folder is silenced: this file counts ``CrewLog.iter_from`` calls on the
    class, and a ``work/recorded`` wakes a background fold whose reads would land in the
    count depending on runner load.
    """
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("KIROCREW_CREW_LOG", "1")
    monkeypatch.setattr(crew_log_eager, "note_commit", lambda *a, **k: None)
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()
    yield
    crew_log_emit.reset_caches()
    crew_log_eager.stop_for_tests()
    crew_log.forget_slot_folds()


def _unit(unit_id: str, *, slot: str = SLOT) -> None:
    """Create one session crew log, then drop the handle so it holds no lease."""
    CrewLog.create(lg.KIND_SESSION, unit_id, owner="owner", agent="kirocrew", slot=slot)


def _ledger(unit_id: str, **fields: Any) -> None:
    payload: dict[str, Any] = {"slot": SLOT}
    payload.update(fields)
    crew_log_emit.on_ledger_recorded(unit_id, payload)
    assert_drained()


def _radar(unit_id: str, *, number: int, event: str, kind: str = "investigate") -> None:
    crew_log_emit.on_radar_recorded(
        unit_id,
        {
            "crew_id": CREW,
            "owner": "kirodotdev",
            "repo": "KiroCrew",  # brand-ok: the repo half of the slug, an identifier
            "number": number,
            "event": event,
            "event_kind": kind,
        },
    )
    assert_drained()


def _work(unit_id: str, *, item_id: str, event: str) -> None:
    crew_log_emit.on_work_recorded(
        unit_id,
        {
            "slot": SLOT,
            "actor": "conductor",
            "by": "owner",
            "action": "create",
            "item_id": item_id,
            "title": event,
            "acceptance": {"kind": "human_approval"},
        },
        timeout=5.0,
    )
    assert_drained()


def _normalized(value: dict[str, Any]) -> str:
    """One fold value as canonical JSON, so two of them compare byte for byte."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _cold(name: str, units: tuple[str, ...]) -> str:
    """*name* folded from EMPTY over *units* -- the answer the warm path must match."""
    return _normalized(crew_log.fold_slot(name, units, slot=SLOT).value)


def _warm(name: str, units: tuple[str, ...]) -> str:
    return _normalized(
        crew_log.projection_of(crew_log.fold_slot_warm(name, units, slot=SLOT)).value
    )


# --------------------------------------------------------------------------- #
# warm equals cold
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", ["ledger", "radar", "work"])
def test_a_warm_read_equals_a_cold_fold(name):
    """After N appends across two units, the continued value IS the from-empty value.

    Read between the appends: a first read is always cold. ``moved`` guards against
    refused appends, which would leave two empty folds trivially equal.
    """
    _unit(FIRST)
    _unit(SECOND)
    units = (FIRST, SECOND)
    appended = {
        "ledger": lambda unit, n: _ledger(unit, goal=f"goal {n}", event=f"e{n}", event_kind="note"),
        "radar": lambda unit, n: _radar(unit, number=n, event=f"e{n}"),
        "work": lambda unit, n: _work(unit, item_id=f"it_{n:08x}", event=f"e{n}"),
    }[name]
    moved = {
        "ledger": lambda value: bool(value["events"]),
        "radar": lambda value: bool(value["events"]),
        "work": lambda value: bool(value["conductor"]["entries"]),
    }[name]

    for step in range(1, 4):
        appended(FIRST, step)
        assert _warm(name, units) == _cold(name, units)
    for step in range(4, 7):
        appended(SECOND, step)
        assert _warm(name, units) == _cold(name, units)

    assert _warm(name, units) == _cold(name, units)
    assert moved(json.loads(_warm(name, units))), "the appends landed and the fold moved"


def test_a_warm_read_of_an_unchanged_slot_reads_no_unit_again(monkeypatch):
    """Nothing appended means nothing re-read -- the whole point of keeping it warm.

    The memo's heights record what the pass folded; heights from the pre-read sample
    would sit short after a mid-fold append and re-open the newest unit every read.
    """
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="opened", event_kind="progress")
    units = (FIRST,)
    crew_log.fold_slot_warm("ledger", units, slot=SLOT)

    reads: list[int] = []
    real = CrewLog.iter_from

    def counted(self, start, **kwargs):
        reads.append(start)
        return real(self, start, **kwargs)

    monkeypatch.setattr(CrewLog, "iter_from", counted)
    crew_log.fold_slot_warm("ledger", units, slot=SLOT)

    assert reads == []


def test_an_unchanged_slot_reads_no_unit_even_after_an_append_raced_the_fold():
    """The memo's height is what the pass folded, so a raced read still settles warm."""
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="one", event_kind="progress")

    real_mark = crew_log._unit_mark
    calls = {"n": 0}

    def _one_short(unit_id: str):
        calls["n"] += 1
        mark = real_mark(unit_id)
        if calls["n"] == 1:
            # Only the HEIGHT is lowered: a real sample of a growing file reports the
            # file's own identity and fingerprint, and a stub that dropped either would
            # be standing in for a different situation than a raced append.
            return replace(mark, last_seq=mark.last_seq - 1)
        return mark

    crew_log._unit_mark = _one_short  # type: ignore[assignment]
    try:
        crew_log.fold_slot_warm("ledger", (FIRST,), slot=SLOT)
    finally:
        crew_log._unit_mark = real_mark  # type: ignore[assignment]

    held = crew_log._slot_memos[(str(crew_log.data_home()), SLOT, "ledger")]
    assert held.marks[-1].last_seq == real_mark(FIRST).last_seq
    assert held.reached == real_mark(FIRST).last_seq


def test_a_warm_read_after_one_append_reads_only_the_tail(monkeypatch):
    """The continuation starts ABOVE what it already folded, not at the file's start."""
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="one", event_kind="progress")
    units = (FIRST,)
    before = crew_log.fold_slot_warm("ledger", units, slot=SLOT)
    _ledger(FIRST, event="two", event_kind="progress")

    reads: list[int] = []
    real = CrewLog.iter_from

    def counted(self, start, **kwargs):
        reads.append(start)
        return real(self, start, **kwargs)

    monkeypatch.setattr(CrewLog, "iter_from", counted)
    crew_log.fold_slot_warm("ledger", units, slot=SLOT)

    assert reads == [before.last_seq + 1]


def test_a_repeated_slot_projection_read_of_the_work_fold_reads_no_unit_again(monkeypatch):
    """The work fold had no cache of its own and folded cold on every read.

    It gains one through ``read_slot_projection``'s shared fold. The unit discovery scan
    (``_slot_units_for_fold``) is counted separately, so the assertion is that the fold
    reads nothing.
    """
    _unit(FIRST)
    _work(FIRST, item_id="it_00000001", event="first item")
    first = crew_log.read_slot_projection(SLOT, "work")
    assert first.value["conductor"]["entries"] == 1

    reads: list[int] = []
    real = CrewLog.iter_from

    def counted(self, start, **kwargs):
        reads.append(start)
        return real(self, start, **kwargs)

    monkeypatch.setattr(CrewLog, "iter_from", counted)
    again = crew_log.read_slot_projection(SLOT, "work")
    whole_read = list(reads)
    reads.clear()
    crew_log._slot_units_for_fold(SLOT, "work")
    discovery = list(reads)

    assert whole_read == discovery, "every remaining read is unit discovery, not the fold"
    assert _normalized(again.value) == _normalized(first.value)


def test_a_repeated_ledger_slot_projection_read_reads_nothing_at_all():
    """The ledger fold's units come from the recorded order, so a repeat reads NO file.

    The work fold cannot reach this because it discovers its units by scanning; the
    ledger's owner keeps an order log, which is what makes a warm read free here.
    """
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="a", event_kind="progress")
    units = crew_log._slot_units_for_fold(SLOT, "ledger")
    crew_log.fold_slot_warm("ledger", units, slot=SLOT)

    reads: list[int] = []
    real = CrewLog.iter_from

    def counted(self, start, **kwargs):
        reads.append(start)
        return real(self, start, **kwargs)

    CrewLog.iter_from = counted  # type: ignore[assignment]
    try:
        crew_log.fold_slot_warm("ledger", units, slot=SLOT)
    finally:
        CrewLog.iter_from = real  # type: ignore[assignment]

    assert reads == []


def test_the_checkpoint_reports_the_newest_units_own_seq_not_an_ordinal():
    """The writer advances this checkpoint over an entry whose seq comes from its FILE.

    An ordinal -- the seq plus the earlier units' heights -- would sit far above that
    entry, and ``advance`` would refuse it as already folded, so the record a write
    answers with would come back empty.
    """
    _unit(FIRST)
    _unit(SECOND)
    _ledger(FIRST, goal="first", event="a", event_kind="progress")
    _ledger(SECOND, event="b", event_kind="progress")
    units = (FIRST, SECOND)

    warm = crew_log.fold_slot_warm("ledger", units, slot=SLOT)
    cold = crew_log.fold_slot_checkpoint("ledger", units, slot=SLOT)

    assert warm.last_seq == cold.last_seq
    handle = CrewLog.open(lg.KIND_SESSION, SECOND)
    try:
        assert warm.last_seq == handle.last_seq
    finally:
        del handle


# --------------------------------------------------------------------------- #
# what must NOT be continued
# --------------------------------------------------------------------------- #


def _read_starts(monkeypatch, read):
    """Run *read*; return its value and every ``iter_from`` it made as (unit, first seq)."""
    reads: list[tuple[str, int]] = []
    real = CrewLog.iter_from

    def counted(self, start, **kwargs):
        reads.append((self.id, start))
        return real(self, start, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(CrewLog, "iter_from", counted)
        value = read()
    return value, reads


@pytest.mark.parametrize("name", ["ledger", "radar", "work"])
def test_a_new_unit_appended_continues_the_warm_cell(name, monkeypatch):
    """A session rollover folds only what is new, and reaches the cold fold's value.

    A crewmate's DM slot gains a unit on every rollover, and folding every earlier unit
    again from its first record made a long-lived slot's first read after each one cost
    the whole history, once per fold. The held units are read only from above what the
    cell folded, and the new unit from its start.
    """
    appended = {
        "ledger": lambda unit, n: _ledger(unit, goal=f"goal {n}", event=f"e{n}", event_kind="note"),
        "radar": lambda unit, n: _radar(unit, number=n, event=f"e{n}"),
        "work": lambda unit, n: _work(unit, item_id=f"it_{n:08x}", event=f"e{n}"),
    }[name]
    _unit(FIRST)
    for step in range(1, 4):
        appended(FIRST, step)
    held = crew_log.fold_slot_warm(name, (FIRST,), slot=SLOT)

    _unit(SECOND)
    for step in range(4, 6):
        appended(SECOND, step)
    warm, continued = _read_starts(monkeypatch, lambda: _warm(name, (FIRST, SECOND)))

    assert continued == [(FIRST, held.last_seq + 1), (SECOND, 1)]
    assert warm == _cold(name, (FIRST, SECOND))
    # The cell carried on stays continuable: a later append is a tail read again.
    appended(SECOND, 6)
    assert _warm(name, (FIRST, SECOND)) == _cold(name, (FIRST, SECOND))


def test_a_rollover_folds_what_the_held_newest_unit_gained_meanwhile():
    """The held newest unit may still be written when the next opens, and that lands."""
    _unit(FIRST)
    _ledger(FIRST, goal="first", event="a", event_kind="progress")
    assert _warm("ledger", (FIRST,)) == _cold("ledger", (FIRST,))

    _ledger(FIRST, event="late from the older unit", event_kind="progress")
    _unit(SECOND)
    _ledger(SECOND, goal="second", event="b", event_kind="progress")

    warm = json.loads(_warm("ledger", (FIRST, SECOND)))
    assert warm == json.loads(_cold("ledger", (FIRST, SECOND)))
    assert warm["goal"] == "second"
    assert [event["text"] for event in warm["events"]] == ["a", "late from the older unit", "b"]


def _counted_copies(monkeypatch, read) -> tuple[Any, int]:
    """Run *read*; return its value and how many times a fold copied its whole state."""
    from kiro_crew.crew_log import projection_catalogue

    copies = [0]
    real = projection_catalogue._Fold.copied

    def counted(self, state):
        copies[0] += 1
        return real(self, state)

    with monkeypatch.context() as patched:
        patched.setattr(projection_catalogue._Fold, "copied", counted)
        value = read()
    return value, copies[0]


TAIL = 40


def test_a_warm_tail_copies_the_state_once_not_per_entry(monkeypatch):
    """MUTATION-SENSITIVE: a warm read of N appended entries copies the state once.

    Each entry stepped through ``apply`` copied the whole state, so a long tail was
    O(tail x state) on one thread holding the slot lock.
    """
    _unit(FIRST)
    _ledger(FIRST, goal="first", event="e0", event_kind="note")
    assert _warm("ledger", (FIRST,)) == _cold("ledger", (FIRST,))
    for step in range(1, TAIL + 1):
        _ledger(FIRST, event=f"e{step}", event_kind="note")
    warm, copies = _counted_copies(monkeypatch, lambda: _warm("ledger", (FIRST,)))
    assert warm == _cold("ledger", (FIRST,))
    assert copies == 1, copies


def test_a_rollover_copies_the_state_once_per_stream_not_per_entry(monkeypatch):
    """MUTATION-SENSITIVE: the held unit's tail and the new unit each cost one copy."""
    _unit(FIRST)
    _ledger(FIRST, goal="first", event="e0", event_kind="note")
    assert _warm("ledger", (FIRST,)) == _cold("ledger", (FIRST,))
    for step in range(1, TAIL + 1):
        _ledger(FIRST, event=f"late {step}", event_kind="note")
    _unit(SECOND)
    for step in range(1, TAIL + 1):
        _ledger(SECOND, event=f"new {step}", event_kind="note")
    units = (FIRST, SECOND)
    warm, copies = _counted_copies(monkeypatch, lambda: _warm("ledger", units))
    assert warm == _cold("ledger", units)
    assert copies == 2, copies


def test_a_rollover_that_raises_mid_fold_drops_the_cell(monkeypatch):
    """A half-carried cell is not kept: the next read folds cold, never applies twice."""
    _unit(FIRST)
    _ledger(FIRST, goal="first", event="a", event_kind="progress")
    crew_log.fold_slot_warm("ledger", (FIRST,), slot=SLOT)
    _unit(SECOND)
    _ledger(SECOND, event="b", event_kind="progress")
    key = (str(crew_log.data_home()), SLOT, "ledger")
    real = CrewLog.iter_from

    def broken(self, start, **kwargs):
        if self.id == SECOND:
            raise OSError("read failed")
        return real(self, start, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(CrewLog, "iter_from", broken)
        with pytest.raises(OSError):
            crew_log.fold_slot_warm("ledger", (FIRST, SECOND), slot=SLOT)
    assert key not in crew_log._slot_memos

    _ledger(FIRST, event="late from the older unit", event_kind="progress")
    warm = json.loads(_warm("ledger", (FIRST, SECOND)))
    assert warm == json.loads(_cold("ledger", (FIRST, SECOND)))
    assert [event["text"] for event in warm["events"]] == ["a", "late from the older unit", "b"]


def test_a_rollover_whose_persist_raises_after_the_fold_drops_the_cell(monkeypatch):
    """The new units are already folded in place when the savepoint write runs."""
    from kiro_crew.crew_log import projection_slot_memo

    _unit(FIRST)
    _ledger(FIRST, goal="first", event="a", event_kind="progress")
    crew_log.fold_slot_warm("ledger", (FIRST,), slot=SLOT)
    _unit(SECOND)
    _ledger(SECOND, event="b", event_kind="progress")
    key = (str(crew_log.data_home()), SLOT, "ledger")

    def broken(*_args, **_kwargs):
        raise OSError("savepoint write failed")

    with monkeypatch.context() as patched:
        patched.setattr(projection_slot_memo, "_persist_slot_fold", broken)
        with pytest.raises(OSError):
            crew_log.fold_slot_warm("ledger", (FIRST, SECOND), slot=SLOT)
    assert key not in crew_log._slot_memos

    _ledger(FIRST, event="late from the older unit", event_kind="progress")
    warm = json.loads(_warm("ledger", (FIRST, SECOND)))
    assert warm == json.loads(_cold("ledger", (FIRST, SECOND)))
    assert [event["text"] for event in warm["events"]] == ["a", "late from the older unit", "b"]


def test_a_unit_listed_before_the_held_ones_folds_cold(monkeypatch):
    """Only an APPEND is continued: a unit ordered ahead of the cell's folds from empty."""
    _unit(SECOND)
    _ledger(SECOND, goal="second", event="b", event_kind="progress")
    assert _warm("ledger", (SECOND,)) == _cold("ledger", (SECOND,))

    _unit(FIRST)
    _ledger(FIRST, goal="first", event="a", event_kind="progress")
    warm, starts = _read_starts(monkeypatch, lambda: _warm("ledger", (FIRST, SECOND)))

    assert starts == [(FIRST, 1), (SECOND, 1)]
    assert warm == _cold("ledger", (FIRST, SECOND))


def test_a_newest_unit_recreated_with_a_lower_seq_folds_cold():
    """A removed and recreated log describes DIFFERENT bytes, whatever its seq says."""
    _unit(FIRST)
    _unit(SECOND)
    for step in range(3):
        _ledger(SECOND, goal=f"g{step}", event=f"e{step}", event_kind="progress")
    units = (FIRST, SECOND)
    assert _warm("ledger", units) == _cold("ledger", units)

    for path in crew_log.segment_paths(lg.KIND_SESSION, SECOND):
        path.unlink()
    crew_log_emit.reset_caches()
    _unit(SECOND)
    _ledger(SECOND, goal="after the recreate", event="fresh", event_kind="progress")

    warm = json.loads(_warm("ledger", units))
    assert warm == json.loads(_cold("ledger", units))
    assert warm["goal"] == "after the recreate"
    assert [event["text"] for event in warm["events"]] == ["fresh"]


def test_an_older_unit_that_grew_folds_cold():
    """An earlier unit is NOT closed to writes, and its new entry has to land.

    A forced reset tears a session down while a turn is still running, and that turn
    goes on appending through the handle it already holds. Continuing only the newest
    unit would leave those entries permanently outside the record.
    """
    _unit(FIRST)
    _unit(SECOND)
    _ledger(FIRST, goal="first", event="a", event_kind="progress")
    _ledger(SECOND, event="b", event_kind="progress")
    units = (FIRST, SECOND)
    assert _warm("ledger", units) == _cold("ledger", units)

    _ledger(FIRST, event="late from the older unit", event_kind="progress")

    warm = json.loads(_warm("ledger", units))
    assert warm == json.loads(_cold("ledger", units))
    assert "late from the older unit" in [event["text"] for event in warm["events"]]


def _rewrite_in_place(unit_id: str, old: str, new: str) -> None:
    """Replace *old* with *new* inside an entry already written, leaving every seq alone.

    Damage, or a history rewritten under a reader: the bytes a fold has already consumed
    say something different now, and nothing about how far the file goes has moved.
    """
    for path in crew_log.segment_paths(lg.KIND_SESSION, unit_id):
        text = path.read_text()
        if old in text:
            path.write_text(text.replace(old, new))
            return
    raise AssertionError(f"{old!r} was not in {unit_id}'s log to rewrite")


def _cut_back(unit_id: str, old: str, new: str) -> None:
    """What one of the store's recovery paths leaves behind, including its accounting.

    Those paths cut the file back and reuse the freed seqs, raising the cut counter, so
    the stand-in moves it too; without it this would stand for a hand-edit. The counter
    is what settles the newest unit.
    """
    _rewrite_in_place(unit_id, old, new)
    _a_completed_cut(lg.crew_log_path(lg.KIND_SESSION, unit_id).parent)


def test_an_earlier_unit_rewritten_in_place_folds_cold():
    """An already-folded entry can CHANGE without its seq moving, and must not be served.

    Identity and height match after an in-place edit, and ``rebuild_from_projection``
    would store the stale cell. The newest unit grows too, so without the earlier unit's
    fingerprint the tail-only route would be taken.
    """
    _unit(FIRST)
    _unit(SECOND)
    _ledger(FIRST, goal="the original goal", event="a", event_kind="progress")
    _ledger(SECOND, event="b", event_kind="progress")
    units = (FIRST, SECOND)
    assert _warm("ledger", units) == _cold("ledger", units)

    _rewrite_in_place(FIRST, "the original goal", "the goal as rewritten underneath")
    _ledger(SECOND, event="c", event_kind="progress")

    warm = json.loads(_warm("ledger", units))
    assert warm == json.loads(_cold("ledger", units))
    assert warm["goal"] == "the goal as rewritten underneath"


def test_the_newest_unit_rewritten_under_a_grown_file_folds_cold():
    """Growth is not proof of an append, and the newest unit is admitted FOR growing.

    Two recovery paths truncate a committed prefix and reuse its seqs, leaving a grown
    file that stats and seqs read as a plain append. The unit's cut counter, raised
    before each truncation, is the evidence, so a warm read stays constant-cost.

    Asserts on an event text because events accumulate; a later ``goal`` would hide a
    stale one.
    """
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="ORIGINAL-ONE", event_kind="progress")
    _ledger(FIRST, goal="g", event="ORIGINAL-TWO", event_kind="progress")
    units = (FIRST,)
    assert _warm("ledger", units) == _cold("ledger", units)

    _cut_back(FIRST, "ORIGINAL-TWO", "REWRITTEN-UNDER-A-GROWN-FILE")
    crew_log_emit.reset_caches()
    _ledger(FIRST, goal="g", event="ORIGINAL-THREE", event_kind="progress")

    warm = json.loads(_warm("ledger", units))
    assert warm == json.loads(_cold("ledger", units))
    assert [event["text"] for event in warm["events"]] == [
        "ORIGINAL-ONE",
        "REWRITTEN-UNDER-A-GROWN-FILE",
        "ORIGINAL-THREE",
    ]


def test_a_slot_with_no_units_folds_to_the_empty_record():
    """The zero-unit fold answers, because a caller asks it before any log exists."""
    assert _warm("ledger", ()) == _cold("ledger", ())


def test_a_unit_with_no_log_is_skipped_rather_than_refused():
    """A slot whose oldest unit was collected by retention still folds the ones it has."""
    _unit(SECOND)
    _ledger(SECOND, goal="kept", event="a", event_kind="progress")
    units = ("acp-collected", SECOND)

    assert _warm("ledger", units) == _cold("ledger", units)
    assert json.loads(_warm("ledger", units))["goal"] == "kept"


def _held_cell_bytes() -> int:
    """What every warm cell is charged together, the way the eviction loop counts it."""
    return sum(memo.weight for memo in crew_log._slot_memos.values())


def _ledger_cell() -> int:
    """What FIRST's one ledger cell is charged, read off a real stored memo.

    The charge is ``(rows + 1) x`` the fold's row cost, and the row count is the fold's
    own counter's to give, so the figure is read rather than recomputed here.
    """
    crew_log.fold_slot_warm("ledger", (FIRST,), slot="chat-weigh")
    weight = next(m.weight for k, m in crew_log._slot_memos.items() if k[1] == "chat-weigh")
    crew_log.forget_slot_folds("chat-weigh")
    return weight


def test_the_warm_store_is_bounded_by_resident_bytes(monkeypatch):
    """Many slots cannot grow the store without limit; the oldest is evicted.

    By BYTES, through the operator's own variable: the ceiling here is eight ``ledger``
    cells, so a ninth slot evicts the first.
    """
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="a", event_kind="progress")
    cell = _ledger_cell()
    monkeypatch.setenv(crew_log.SLOT_FOLD_CACHE_BYTES_ENV, str(cell * 8))
    for index in range(16):
        crew_log.fold_slot_warm("ledger", (FIRST,), slot=f"chat-{index}")

    assert _held_cell_bytes() <= cell * 8
    assert len(crew_log._slot_memos) == 8, (
        f"a budget of eight ledger cells holds {len(crew_log._slot_memos)}; the charge is "
        "not what each cell is charged"
    )


class _GuardedOnly(dict):
    """A warm store that refuses any access while the guard is NOT held.

    Get, set and the two-step eviction must run under ``_slot_memo_guard``, or two
    worker threads can pop the same key; this turns that race into a visible failure.
    """

    def _held(self):
        assert crew_log._slot_memo_guard.locked(), "warm store touched without the guard"

    def get(self, key, default=None):
        self._held()
        return super().get(key, default)

    def __setitem__(self, key, value):
        self._held()
        super().__setitem__(key, value)

    def pop(self, key, *default):
        self._held()
        return super().pop(key, *default)

    def __iter__(self):
        self._held()
        return super().__iter__()


def test_every_warm_store_access_holds_the_guard(monkeypatch):
    monkeypatch.setattr(crew_log, "_slot_memos", _GuardedOnly())
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="a", event_kind="progress")

    # The write path's remember, then the read path's get.
    assert crew_log.fold_slot_warm("ledger", (FIRST,), slot=SLOT).state["goal"] == "g"
    assert crew_log.fold_slot_warm("ledger", (FIRST,), slot=SLOT).state["goal"] == "g"
    cell = next(m.weight for k, m in crew_log._slot_memos.items() if k[1] == SLOT)
    # Fill past the budget so the eviction loop runs under the guard too.
    monkeypatch.setenv(crew_log.SLOT_FOLD_CACHE_BYTES_ENV, str(cell * 4))
    for index in range(8):
        crew_log.fold_slot_warm("ledger", (FIRST,), slot=f"chat-guard-{index}")

    assert len(crew_log._slot_memos) == 4
    crew_log.forget_slot_folds(SLOT)


def test_forgetting_one_slots_fold_leaves_another_slots_warm():
    """The drop is scoped, so one test's isolation does not cost every slot its cell."""
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="a", event_kind="progress")
    crew_log.fold_slot_warm("ledger", (FIRST,), slot="chat-a")
    crew_log.fold_slot_warm("ledger", (FIRST,), slot="chat-b")

    crew_log.forget_slot_folds("chat-a")

    held = {key[1] for key in crew_log._slot_memos}
    assert "chat-a" not in held
    assert "chat-b" in held


# --------------------------------------------------------------------------- #
# The push revision
# --------------------------------------------------------------------------- #


def _revision(units: "tuple[str, ...]", name: str = "ledger") -> int:
    """The revision the read path reports for *name* over *units*."""
    return crew_log.fold_slot_warm_revised(name, units, slot=SLOT)[1]


def test_a_fold_that_advanced_reports_a_higher_revision():
    """The base case: something new folded, so the number a client orders by moved."""
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="a", event_kind="progress")
    first = _revision((FIRST,))

    _ledger(FIRST, event="b", event_kind="progress")
    second = _revision((FIRST,))

    assert first > 0, "a slot read has to vouch for a revision, or nothing can be pushed"
    assert second > first, (
        f"the revision stood at {first} and is {second} after an entry folded; a client "
        "ordering frames by it would discard the new value"
    )


def test_a_fold_that_found_nothing_new_keeps_its_revision():
    """MUTATION-SENSITIVE: an idle board produces no new number, so it produces no frame.

    Minting on every read instead would push the same value to every client on every
    dashboard poll -- which is the cost eager folding exists to remove, re-added on the
    socket instead of the read.
    """
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="a", event_kind="progress")
    held = _revision((FIRST,))

    assert _revision((FIRST,)) == held
    assert _revision((FIRST,)) == held, (
        "a second read of an unmoved board minted a new revision; every poll would then "
        "look like a change"
    )


def test_the_revision_rises_across_a_new_unit_even_though_the_seq_falls():
    """THE CASE THE WHOLE CONTRACT EXISTS FOR: seq is not orderable, revision is.

    A slot fold's ``last_seq`` is the NEWEST unit's own, and a fresh unit starts at 1 --
    so adding a unit to a board can move the folded VALUE while moving the seq DOWN. A
    client ordering frames by seq discards the newer value; the revision is what it orders
    by instead.
    """
    _unit(FIRST)
    for step in range(5):
        _ledger(FIRST, goal=f"g{step}", event=f"e{step}", event_kind="progress")
    before, first_revision = crew_log.fold_slot_warm_revised("ledger", (FIRST,), slot=SLOT)

    _unit(SECOND)
    _ledger(SECOND, event="from the new unit", event_kind="progress")
    after, second_revision = crew_log.fold_slot_warm_revised("ledger", (FIRST, SECOND), slot=SLOT)

    assert after.last_seq < before.last_seq, (
        f"the fixture did not reproduce the case: seq went {before.last_seq} -> "
        f"{after.last_seq}, so this proves nothing about ordering by seq"
    )
    assert "from the new unit" in [
        event["text"] for event in after.state["events"]
    ], "the new unit's entry is not in the value, so there is no change to order"
    assert second_revision > first_revision, (
        f"the revision went {first_revision} -> {second_revision} while the value changed; "
        "the frame carrying it would be discarded as stale"
    )


def test_the_revision_rises_across_a_unit_recreated_under_the_same_id():
    """A recreated log folds cold, and the value after it must still be orderable.

    Its seq climbs back from 1, so the number can land at or below where it already was.
    The revision is minted by the folding process and never read off a file, which is what
    makes it rise here.
    """
    _unit(FIRST)
    _unit(SECOND)
    for step in range(4):
        _ledger(SECOND, goal=f"g{step}", event=f"e{step}", event_kind="progress")
    units = (FIRST, SECOND)
    before = _revision(units)

    for path in crew_log.segment_paths(lg.KIND_SESSION, SECOND):
        path.unlink()
    crew_log_emit.reset_caches()
    _unit(SECOND)
    _ledger(SECOND, goal="after the recreate", event="fresh", event_kind="progress")

    checkpoint, after = crew_log.fold_slot_warm_revised("ledger", units, slot=SLOT)
    assert checkpoint.state["goal"] == "after the recreate", "the cold refold did not happen"
    assert after > before, (
        f"the revision went {before} -> {after} across a recreated unit; a client would "
        "keep the retired file's value"
    )


def test_the_revision_rises_across_a_rewritten_prefix():
    """A prefix rewritten under a grown file folds cold, and that value must order too.

    The store rewrites a committed prefix on its recovery paths, which every stat and seq
    comparison reads as a plain append -- so the fold is redone and the value changes while
    the seq only grows by the one appended entry. The revision rises because a cold fold
    mints one.
    """
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="ORIGINAL-ONE", event_kind="progress")
    _ledger(FIRST, goal="g", event="ORIGINAL-TWO", event_kind="progress")
    units = (FIRST,)
    before = _revision(units)

    _cut_back(FIRST, "ORIGINAL-TWO", "REWRITTEN-UNDER-A-GROWN-FILE")
    crew_log_emit.reset_caches()
    _ledger(FIRST, goal="g", event="ORIGINAL-THREE", event_kind="progress")

    checkpoint, after = crew_log.fold_slot_warm_revised("ledger", units, slot=SLOT)
    assert [event["text"] for event in checkpoint.state["events"]] == [
        "ORIGINAL-ONE",
        "REWRITTEN-UNDER-A-GROWN-FILE",
        "ORIGINAL-THREE",
    ]
    assert after > before, (
        f"the revision went {before} -> {after} across a rewritten prefix; the client "
        "would hold the pre-rewrite value"
    )


def test_the_revision_never_repeats_across_two_folds_and_two_slots():
    """One counter for every key, so a number identifies one value of one board.

    A per-key counter would have to live in the memo table, and that table is EVICTED --
    an evicted key's next cell would restart low and a client holding the earlier number
    would discard every value after it.
    """
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="a", event_kind="progress")
    _radar(FIRST, number=1, event="looked")

    seen = [
        crew_log.fold_slot_warm_revised("ledger", (FIRST,), slot=SLOT)[1],
        crew_log.fold_slot_warm_revised("radar", (FIRST,), slot=SLOT)[1],
        crew_log.fold_slot_warm_revised("ledger", (FIRST,), slot="chat-other")[1],
        crew_log.fold_slot_warm_revised("radar", (FIRST,), slot="chat-other")[1],
    ]

    assert len(set(seen)) == len(seen), f"two cells share a revision: {seen}"
    assert seen == sorted(seen), f"the counter went backwards across keys: {seen}"


def test_an_evicted_cell_refolds_to_a_higher_revision_not_a_lower_one(monkeypatch):
    """MUTATION-SENSITIVE: eviction must not reset the number a client has already seen.

    This is what the process-wide counter buys. Hold the revision for a board, evict its
    cell through the byte budget, then read it again: the refold is cold and its revision
    has to be ABOVE the one the client holds, or the client discards the value it just
    asked for and the board freezes for the life of the tab.
    """
    _unit(FIRST)
    _ledger(FIRST, goal="g", event="a", event_kind="progress")
    held = _revision((FIRST,))

    # A budget of one ledger cell, so every further board evicts the one before it.
    monkeypatch.setenv(crew_log.SLOT_FOLD_CACHE_BYTES_ENV, str(_ledger_cell()))
    for index in range(4):
        crew_log.fold_slot_warm("ledger", (FIRST,), slot=f"chat-evict-{index}")
    assert (
        str(crew_log.data_home()),
        SLOT,
        "ledger",
    ) not in crew_log._slot_memos, (
        "the fixture did not evict the cell under test, so this measured nothing"
    )
    after = _revision((FIRST,))

    assert after > held, (
        f"a cold refold after eviction reported revision {after} against the {held} a "
        "client already holds; every later frame for this board would be discarded"
    )


def _a_completed_cut(directory) -> None:
    """Record a cut of *directory*'s log that has FINISHED, as the store records one.

    Both ``_open_cut`` and ``_close_cut``, in order: one raise would leave the counter
    odd, which reads as a cut still in flight.
    """
    crew_log_store._open_cut(directory)
    crew_log_store._close_cut(directory)
