"""``kirocrew ledger-sweep`` says which window applied and why it left each ledger alone.

A report with nothing to list read "no ledger is older than the threshold and
finished" and "N left alone", so an operator could not tell that the window was
30 days, that ``--older-than-days`` changes it, or whether a shorter window would
list anything at all. Every keep rule in both scanners gives one of two reasons --
the ledger is not finished, or it was used inside the window -- and the summary
line counts each.
"""

from __future__ import annotations

import json
import os

import work_ledger_helpers

from kiro_crew import ledger_sweep as sweep
from kiro_crew import session_ledger as sl
from kiro_crew import work_ledger as wl

# The shared fixture, bound here by name so pytest registers it for this module.
_isolated_home = work_ledger_helpers._isolated_home

#: A fixed moment years before any test runs, so "old" needs no clock.
_LONG_AGO = 1_000_000_000


def _session_store(key: str, state_text: str) -> None:
    """A legacy session-ledger store whose ``state.json`` holds *state_text*."""
    directory = sl.ledger_dir(key)
    directory.mkdir(parents=True)
    (directory / "state.json").write_text(state_text, encoding="utf-8")
    (directory / "slot_key").write_text(key, encoding="utf-8")


def _board(conductor: str, *, close: bool) -> None:
    """A conductor holding one item, closed or left open."""
    wl.ensure_conductor(conductor, goal="drive the fleet")
    created = wl.apply_conductor_action(
        conductor, "create", title="port the gate", acceptance={"kind": "human_approval"}
    )
    item_id = str(created["item"].item_id)
    if close:
        wl.apply_conductor_action(conductor, "verdict", item_id=item_id, verdict="pass")
        wl.apply_conductor_action(conductor, "close", item_id=item_id, state="accepted")


def test_an_empty_report_names_the_window_and_the_flag_that_changes_it():
    lines = sweep.render(sweep.scan(older_than_days=30))

    assert lines == [
        "  no ledger is finished and idle past the 30-day window "
        "(change it with --older-than-days)",
        "  0 candidate(s) · 0 unreadable · 0 report-only · 0 left alone",
    ]


def test_the_summary_says_why_each_kept_ledger_was_left_alone():
    # Not finished: an in-flight session, a conductor with an open item, and two
    # conductors that never created one, an old one and one opened just now.
    _session_store("chat-1-busy", json.dumps({"phase": "implementing"}))
    _board("chat-2-open", close=False)
    wl.ensure_conductor("chat-3-empty", goal="never dispatched")
    os.utime(wl.conductor_dir("chat-3-empty") / "conductor.json", (_LONG_AGO, _LONG_AGO))
    wl.ensure_conductor("chat-7-new", goal="opened just now")
    # Used inside the window: a finished session, a damaged one, and a finished conductor.
    _session_store("chat-4-young", json.dumps({"phase": "done"}))
    _session_store("chat-5-torn", "{")
    _board("chat-6-young", close=True)

    report = sweep.scan(older_than_days=30)

    assert report.candidates == ()
    assert sweep.render(report)[-1] == (
        "  0 candidate(s) · 0 unreadable · 0 report-only · "
        "7 left alone (4 not finished, 3 used within the 30-day window)"
    )
