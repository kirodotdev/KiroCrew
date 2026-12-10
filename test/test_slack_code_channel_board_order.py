"""The code-channel board keeps the ledger listing's order: the instant of creation.

``list_work_items`` lists items by the instant of ``created_at``, ties by id. The
stamp itself is local time carrying the offset in force when it was written, so
across a daylight-saving change or a zone move its text order is not its time
order, and the board must not sort the listing again by that text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from kiro_crew.slack.code_channels.board import model, source


@dataclass
class _Item:
    item_id: str
    created_at: str = ""
    title: str = "Do a thing"
    state: str = "open"
    status: str | None = None
    reason: str | None = None
    summary: str = ""
    artifacts: dict = field(default_factory=dict)
    pr: int | None = None
    worker_session_key: str | None = None
    last_report_at: str | None = None
    round: int = 1


def _project(listed):
    """The board over *listed*, given in the ledger listing's order."""
    return source.project(SimpleNamespace(goal="g", round=1), listed, lambda key: model.LIVE_IDLE)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        # Fall-back: 01:50 at -07:00 is 08:50Z, the later 01:10 at -08:00 is 09:10Z.
        pytest.param("2026-11-01T01:50:00-07:00", "2026-11-01T01:10:00-08:00", id="fall-back"),
        # The host moved west: 10:00 at +10:00 is 00:00Z, 01:00 at +00:00 is 01:00Z.
        pytest.param("2026-12-07T10:00:00+10:00", "2026-12-07T01:00:00+00:00", id="zone-move"),
        # Spring-forward: 01:50 at -08:00 is 09:50Z, 03:10 at -07:00 is 10:10Z. Its text
        # order is already right; it guards a case the fix must not break.
        pytest.param("2026-03-08T01:50:00-08:00", "2026-03-08T03:10:00-07:00", id="spring-forward"),
    ],
)
def test_rows_keep_the_creation_order_the_ledger_lists(first, second):
    # The later item has the smaller id, so neither text nor id can put it second.
    listed = [_Item("it_00000002", created_at=first), _Item("it_00000001", created_at=second)]

    snap = _project(listed)

    assert [r.item_id for r in snap.rows] == ["it_00000002", "it_00000001"]


def _settled_across_a_fall_back(later_count):
    """One accepted item stamped before a fall-back, then *later_count* abandoned
    items stamped after it whose local-time text sorts before it, in listing order."""
    oldest = _Item("it_ffffffff", created_at="2026-11-01T01:55:00-07:00", state="accepted")
    after = datetime(2026, 11, 1, 1, 0, tzinfo=timezone(timedelta(hours=-8)))
    later = [
        _Item(
            f"it_{i:08x}",
            created_at=(after + timedelta(seconds=i)).isoformat(),
            state="abandoned",
        )
        for i in range(later_count)
    ]
    return oldest, later


def test_the_oldest_settled_item_is_the_one_dropped_past_the_cap():
    oldest, later = _settled_across_a_fall_back(model.MAX_SETTLED)

    snap = _project([oldest, *later])

    assert [r.item_id for r in snap.rows] == [i.item_id for i in later]
    assert (snap.dropped_done, snap.dropped_closed) == (1, 0)


def test_nothing_is_dropped_at_the_cap():
    oldest, later = _settled_across_a_fall_back(model.MAX_SETTLED - 1)

    snap = _project([oldest, *later])

    assert [r.item_id for r in snap.rows] == [oldest.item_id, *(i.item_id for i in later)]
    assert snap.dropped == 0
