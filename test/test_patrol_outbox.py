"""The Event side's patrol outbox (``events/patrol_outbox.py``): one owed wake per loop,
carried across a restart only while its loop row still matches the charge."""

from __future__ import annotations

import stat
import sys

import pytest

from kiro_crew.events import patrol_outbox as po
from kiro_crew.events.patrol_wake_record import Fingerprint, PatrolWake

FP = Fingerprint(cycle_count=2, last_fire_ts=1_000.0, gate_fallbacks=0)


def _wake(briefs: str = "[work-ledger wake] item=it_1 status=done", **fields) -> PatrolWake:
    values = {
        "board": "chat-conductor",
        "loop_id": "loop-patrol",
        "briefs": briefs,
        "charged_at": 2_000.0,
        "fingerprint": FP,
    }
    values.update(fields)
    return PatrolWake(**values)


@pytest.fixture
def outbox(tmp_path) -> po.PatrolOutbox:
    return po.PatrolOutbox(po.store_path(tmp_path))


def test_nothing_is_created_until_the_first_write(outbox):
    assert outbox.get("loop-patrol") is None
    outbox.settle("loop-patrol")
    assert not outbox.path.exists()


def test_a_kept_wake_reads_back_whole(outbox):
    outbox.put(_wake())
    assert outbox.get("loop-patrol") == _wake()
    assert outbox.path.parent.name == "events"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits")
def test_the_file_is_owner_only(outbox):
    outbox.put(_wake())
    assert stat.S_IMODE(outbox.path.stat().st_mode) & 0o077 == 0


def test_a_second_charge_on_the_same_row_joins_the_owed_wake(outbox):
    outbox.put(_wake("[work-ledger wake] item=it_1 status=done"))
    kept = outbox.put(_wake("[work-ledger wake] item=it_2 status=question", charged_at=2_030.0))
    assert kept.briefs.splitlines() == [
        "[work-ledger wake] item=it_1 status=done",
        "[work-ledger wake] item=it_2 status=question",
    ]
    assert kept.charged_at == 2_000.0, "the first charge names the owed turn"
    assert outbox.get("loop-patrol") == kept


def test_a_repeated_brief_line_is_kept_once(outbox):
    outbox.put(_wake())
    assert outbox.put(_wake(charged_at=2_010.0)).briefs == _wake().briefs


def test_a_wake_on_a_moved_row_replaces_the_old_one(outbox):
    outbox.put(_wake("old"))
    moved = Fingerprint(cycle_count=3, last_fire_ts=1_300.0, gate_fallbacks=0)
    kept = outbox.put(_wake("new", charged_at=2_400.0, fingerprint=moved))
    assert kept.briefs == "new" and outbox.get("loop-patrol") == kept


def test_settle_drops_the_wake(outbox):
    outbox.put(_wake())
    outbox.settle("loop-patrol")
    assert outbox.get("loop-patrol") is None


class TestAtStart:
    def test_a_set_marker_on_an_unmoved_row_re_sends_the_wake(self, outbox):
        outbox.put(_wake())
        assert outbox.at_start("loop-patrol", marker=True, now=FP) == _wake()
        assert outbox.get("loop-patrol") == _wake(), "kept until its delivery settles it"

    def test_a_cleared_marker_drops_the_wake(self, outbox):
        outbox.put(_wake())
        assert outbox.at_start("loop-patrol", marker=False, now=FP) is None
        assert outbox.get("loop-patrol") is None
        assert outbox.get("loop-patrol") is None

    def test_the_downgrade_and_back_sequence_drops_the_wake(self, outbox):
        """An older build answered the marker (a fallback counted, a turn delivered) and
        set it again before a kill: the boolean is set, but the row moved."""
        outbox.put(_wake())
        now = Fingerprint(cycle_count=3, last_fire_ts=1_300.0, gate_fallbacks=1)
        assert outbox.at_start("loop-patrol", marker=True, now=now) is None
        assert outbox.get("loop-patrol") is None
        assert outbox.get("loop-patrol") is None

    def test_a_consumed_marker_alone_drops_the_wake(self, outbox):
        outbox.put(_wake())
        now = Fingerprint(cycle_count=2, last_fire_ts=1_000.0, gate_fallbacks=1)
        assert outbox.at_start("loop-patrol", marker=True, now=now) is None

    def test_no_wake_is_no_answer(self, outbox):
        assert outbox.at_start("loop-patrol", marker=True, now=FP) is None


def test_the_rows_are_bounded_and_no_owed_wake_is_evicted(outbox, monkeypatch):
    """Full, a new loop's wake is refused (its sender fires it as before); the wakes
    still owed stay, and a loop that already has a row can still replace it."""
    monkeypatch.setattr(po, "MAX_ROWS", 3)
    for n in range(3):
        outbox.put(_wake(loop_id=f"loop-{n}", charged_at=2_000.0 + n))
    with pytest.raises(po.OutboxFull):
        outbox.put(_wake(loop_id="loop-3", charged_at=2_003.0))
    assert [n for n in range(4) if outbox.get(f"loop-{n}") is not None] == [0, 1, 2]
    later = Fingerprint(cycle_count=3, last_fire_ts=2_500.0, gate_fallbacks=0)
    assert outbox.put(_wake(loop_id="loop-0", fingerprint=later)).fingerprint == later


def test_an_over_long_brief_list_is_cut(outbox):
    kept = outbox.put(_wake("x" * (po.BRIEFS_MAX * 2)))
    assert len(outbox.get("loop-patrol").briefs) <= po.BRIEFS_MAX
    assert kept == outbox.get("loop-patrol")


def test_the_sent_mark_names_its_charge(outbox):
    assert outbox.marked(_wake()) is False
    assert outbox.mark(_wake(), 3_000.0) is False
    outbox.put(_wake())
    assert outbox.mark(_wake(), 3_000.0) is True
    assert outbox.marked(_wake()) is True
    later = _wake(fingerprint=Fingerprint(cycle_count=3, last_fire_ts=2_500.0, gate_fallbacks=0))
    assert outbox.marked(later) is False
    assert outbox.mark(later, 3_100.0) is False
    outbox.unmark(_wake())
    assert outbox.marked(_wake()) is False


def test_a_joined_charge_keeps_its_mark_and_a_new_one_starts_without(outbox):
    outbox.put(_wake())
    outbox.mark(_wake(), 3_000.0)
    outbox.put(_wake("[work-ledger wake] item=it_2 status=question"))
    assert outbox.marked(_wake()) is True
    later = _wake(fingerprint=Fingerprint(cycle_count=3, last_fire_ts=2_500.0, gate_fallbacks=0))
    outbox.put(later)
    assert outbox.marked(later) is False
    assert outbox.marked(_wake()) is False
