"""A windowed crew-log listing must not report ``truncated`` for logs outside its window.

``list_session_units(active_within_ms=...)`` keeps only units whose log was written
inside the window. The candidate walk retains the newest ``MAX_LISTED_CANDIDATES``
directories by log mtime and drops the rest. A dropped directory whose log was written
before the window could never have been listed, so a cut that drops only such
directories leaves the listing complete. The same holds when the row cap is reached
exactly and every candidate left is outside the window. An unwindowed listing has no
such bound, so every dropped directory is a cut. ``crew_log_list`` tells a Bot
that ``truncated`` means a cut list, so a false one sends it looking for rows that
do not exist.

Real units written through ``CrewLog``; only the log mtimes are set, so "active" and
"old" are decided by the same stat the listing reads. The listing's clock is passed
in as ``now_ms``. The candidate cap is lowered to keep the test small; the shape is
the same at the real cap.
"""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from crew_log_emit_helpers import (  # noqa: F401 -- the autouse fixture registers by import
    _isolated_home,
)

from kiro_crew import crew_log as lg
from kiro_crew.crew_log import CrewLog
from kiro_crew.crew_log import read as crew_read

HOUR_MS = 3_600_000
#: The listing's "now". Fixed rather than read from a clock: every mtime below is
#: set relative to it, and the entries' own timestamps (written at the real time)
#: are later than it, so they never fall outside the window.
NOW_S = 1_700_000_000.0


def _unit(unit_id: str, *, written_s: float) -> None:
    slot = f"chat-{unit_id}"
    handle = CrewLog.create(lg.KIND_SESSION, unit_id, owner="o", agent="a", slot=slot)
    handle.append(
        "session/opened",
        {"agent": "a", "slot": slot, "model": "m", "cwd": "/w", "owner": "o", "resumed": False},
        src="gateway",
    )
    handle.release_ownership()
    for child in lg.crew_log_root(lg.KIND_SESSION).iterdir():
        if crew_read._unit_id_in(child) == unit_id:
            os.utime(child / crew_read.LOG_FILE, (written_s, written_s))
            return
    raise AssertionError(f"no directory for {unit_id}")


def _host(*, active: int, old: int) -> None:
    """*active* logs last written a minute ago, *old* logs last written two days ago."""
    for index in range(active):
        _unit(f"acp-active-{index}", written_s=NOW_S - 60 - index)
    for index in range(old):
        _unit(f"acp-old-{index}", written_s=NOW_S - 2 * 86_400 - index)


def _listing(limit: int) -> dict:
    return crew_read.list_session_units(
        active_within_ms=HOUR_MS, now_ms=int(NOW_S * 1000), limit=limit
    )


def test_a_candidate_cut_of_only_old_logs_is_not_reported_truncated(monkeypatch):
    """5 logs in the window, 6 two days old, candidate cap 8: the 3 dropped are old."""
    monkeypatch.setattr(crew_read, "MAX_LISTED_CANDIDATES", 8)
    _host(active=5, old=6)
    payload = _listing(50)
    assert sorted(row["unit"] for row in payload["units"]) == [f"acp-active-{i}" for i in range(5)]
    assert payload["truncated"] is False, (
        "every log the candidate walk dropped is older than the window, "
        "so the windowed listing is complete"
    )


def test_newer_logs_evicting_old_ones_from_a_full_walk_is_not_a_cut(monkeypatch):
    """The walk meets the old logs first, so the in-window ones evict them from the heap.

    ``os.scandir`` order is the filesystem's, so it is fixed here (oldest first): the
    dropped entries are then the evicted heap roots, never the arriving ones.
    """
    monkeypatch.setattr(crew_read, "MAX_LISTED_CANDIDATES", 4)
    _host(active=4, old=3)
    real_scandir = os.scandir

    class _OldestFirst:
        def __init__(self, entries):
            self._entries = entries

        def __enter__(self):
            return iter(self._entries)

        def __exit__(self, *exc):
            return False

    def scandir(path):
        with real_scandir(path) as scan:
            entries = sorted(scan, key=lambda e: crew_read._written_at(e.path))
        return _OldestFirst(entries)

    # Only ``read.py``'s own ``os`` binding is replaced, never the stdlib module.
    monkeypatch.setattr(crew_read, "os", SimpleNamespace(**{**vars(os), "scandir": scandir}))
    payload = _listing(50)
    assert sorted(row["unit"] for row in payload["units"]) == [f"acp-active-{i}" for i in range(4)]
    assert (
        payload["truncated"] is False
    ), "only old logs were evicted, so nothing in the window was cut"


def test_a_full_page_followed_only_by_old_logs_is_not_reported_truncated():
    """Exactly ``limit`` logs are in the window; the rest are two days old."""
    _host(active=3, old=4)
    payload = _listing(3)
    assert len(payload["units"]) == 3
    assert payload["truncated"] is False, (
        "the only candidates past the row cap are outside the window, "
        "so no admissible row was left out"
    )


def test_a_cut_that_drops_a_log_inside_the_window_still_reports_truncated(monkeypatch):
    """6 logs in the window, candidate cap 4: the cut drops in-window logs."""
    monkeypatch.setattr(crew_read, "MAX_LISTED_CANDIDATES", 4)
    _host(active=6, old=2)
    payload = _listing(50)
    assert len(payload["units"]) == 4
    assert payload["truncated"] is True


def test_a_full_page_with_another_log_in_the_window_still_reports_truncated():
    _host(active=4, old=2)
    payload = _listing(3)
    assert len(payload["units"]) == 3
    assert payload["truncated"] is True


def test_an_unwindowed_listing_of_a_cut_root_still_reports_truncated(monkeypatch):
    monkeypatch.setattr(crew_read, "MAX_LISTED_CANDIDATES", 3)
    _host(active=2, old=3)
    payload = crew_read.list_session_units(limit=50)
    assert payload["truncated"] is True


def test_an_unwindowed_cut_counts_a_dropped_log_whatever_time_it_reads(monkeypatch):
    """Control: with no window, a dropped directory is a cut even when its time reads below zero."""
    monkeypatch.setattr(crew_read, "MAX_LISTED_CANDIDATES", 2)
    _host(active=2, old=1)
    real_written_at = crew_read._written_at

    def written_at(directory):
        if crew_read._unit_id_in(Path(directory)) == "acp-old-0":
            return -5.0
        return real_written_at(directory)

    monkeypatch.setattr(crew_read, "_written_at", written_at)
    payload = crew_read.list_session_units(limit=50)
    assert sorted(row["unit"] for row in payload["units"]) == ["acp-active-0", "acp-active-1"]
    assert payload["truncated"] is True, "an unwindowed listing counts every dropped log as a cut"
