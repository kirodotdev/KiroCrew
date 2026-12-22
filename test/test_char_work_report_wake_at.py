"""Characterization: a worker's ``wake_at`` defers its stale flag and wakes nobody.

Event-routing plan, Phase 0 (contract row "``wake_at`` stored, defers staleness
only"). ``rfc-work-report-wake-at.md`` is ``partial``: the field, its storage and
the staleness deferral ship; the ``wait_due`` wake does not (``ledger_wake.py``
names it only in a docstring). Pinned as ``main`` behaves today:

* a ``progress`` report is never an actionable event, ``wake_at`` or not, and the
  waking statuses are ``done``, ``blocked`` and ``question`` (plus ``reply`` with
  remote dispatch);
* a declared ``wake_at`` moves the start of the quiet window to that time, so the
  item is not stale before ``wake_at + window``;
* reaching ``wake_at`` itself changes nothing: the item turns stale only once the
  ordinary window has run past it, and that flag is what the patrol reads.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from routing_matrix import routing_matrix  # noqa: F401 -- each test runs under every routing row

from kiro_crew.ledger_wake import is_actionable_event
from kiro_crew.work_ledger_records import DEFAULT_STALE_WINDOW_SECS, WorkItem
from kiro_crew.work_ledger_rules import is_stale, quiet_since
from kiro_crew.work_vocab import wake_statuses

_REPORT = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)
_WAKE = _REPORT + timedelta(hours=2)
_WINDOW = timedelta(seconds=DEFAULT_STALE_WINDOW_SECS)


def _waiting_item() -> WorkItem:
    return WorkItem(
        item_id="it_1",
        title="wait for the rate limit",
        status="progress",
        last_report_at=_REPORT.isoformat(),
        created_at=(_REPORT - timedelta(minutes=5)).isoformat(),
        wake_at=_WAKE.isoformat(),
        worker_session_key="dashboard:chat-9",
    )


def test_a_progress_report_never_wakes_the_conductor() -> None:
    assert wake_statuses(False) == ("done", "blocked", "question")
    assert "reply" in wake_statuses(True)
    assert is_actionable_event("report", "progress") is False
    assert is_actionable_event("report", "progress", remote_dispatch=True) is False


def test_wake_at_moves_the_quiet_window_start() -> None:
    assert quiet_since(_waiting_item()) == _WAKE.isoformat()
    assert quiet_since(_waiting_item(), wake=False) == _REPORT.isoformat()


def _stale_at(now: datetime) -> bool:
    return is_stale(_waiting_item(), worker_running=False, now=now)


def test_reaching_wake_at_flags_nothing_until_the_window_has_run_past_it() -> None:
    assert _stale_at(_REPORT + _WINDOW + timedelta(seconds=1)) is False  # deferred
    assert _stale_at(_WAKE + timedelta(seconds=1)) is False  # wake_at itself: no change
    assert _stale_at(_WAKE + _WINDOW + timedelta(seconds=1)) is True
