"""KAS background jobs in a native Slack thread: the store's idle hold for a wake.

A thread session whose job's wake turn runs, or ended and is not read yet, is held
from idle expiry and from the store's trim (``background_tasks._trim_sessions``).
Split from ``test_slack_kas_wake_turns.py``, whose helpers these reuse.
"""

from __future__ import annotations

import pytest
from test_slack_kas_wake_turns import (
    _KEY,
    _SID,
    _engine_runs_a_wake,
    _ignore_listener,
    _kas_boundary,
    _kas_job_end,
)

from kiro_crew.agent_sdk import background_tasks as bt


@pytest.fixture(autouse=True)
def _typed_turn_ran_it_unbound():
    """The thread's typed turn ran with no Bot binding, as each one records first."""
    bt.note_slack_binding(_KEY, bound=False)


def test_a_running_wake_holds_its_slack_session_from_idle_expiry():
    from kiro_crew.acp.kas_background_jobs import observe_frame

    _engine_runs_a_wake()
    assert _KEY in bt.STORE.busy_session_keys()  # its reply is still to be read
    observe_frame(_SID, _kas_boundary("turn_end", stopReason="end_turn"))
    assert _KEY in bt.STORE.busy_session_keys()  # ended, still unread: held
    bt.STORE.take_wake(_SID)
    assert _KEY not in bt.STORE.busy_session_keys()  # read: main's hold again
    _engine_runs_a_wake("dashboard:chat-1")
    assert "dashboard:chat-1" not in bt.STORE.busy_session_keys()  # main's rules there


def test_the_unread_wake_hold_ends_with_its_session_and_outlives_the_trim(monkeypatch):
    from kiro_crew.acp.kas_background_jobs import observe_frame

    _engine_runs_a_wake()
    observe_frame(_SID, _kas_boundary("turn_end", stopReason="end_turn"))  # ended, unread
    monkeypatch.setattr(bt, "MAX_SESSIONS", 3)
    for n in range(5):  # the store fills with other threads' records
        bt.STORE.bind(f"sess-other-{n}", f"slack:1800000{n:03d}.000100", _ignore_listener)
        bt.STORE.note_wake_notification(f"sess-other-{n}", "jx")
    assert _KEY in bt.STORE.busy_session_keys()  # its record was not evicted
    bt.STORE.bind("sess-successor", _KEY, _ignore_listener)  # the session was replaced
    assert _KEY not in bt.STORE.busy_session_keys()  # nothing will read the old wake


def test_a_store_full_of_unread_wakes_still_takes_a_new_session(monkeypatch):
    from kiro_crew.acp.kas_background_jobs import observe_frame

    for n in range(2):  # wakes that ended and nobody read yet
        sid = f"sess-other-{n}"
        bt.STORE.note_wake_notification(sid, "j1")
        bt.STORE.bind(sid, f"slack:1800000{n:03d}.000100", _ignore_listener)
        observe_frame(sid, _kas_job_end())
        observe_frame(sid, _kas_boundary("turn_start", turnStart=True))
        observe_frame(sid, _kas_boundary("turn_end", stopReason="end_turn"))
    _engine_runs_a_wake()  # this one's wake turn runs: its record stays
    monkeypatch.setattr(bt, "MAX_SESSIONS", 3)
    assert "slack:1800000000.000100" in bt.STORE.busy_session_keys()  # the store is full
    bt.STORE.bind("sess-new", "slack:1800000999.000100", _ignore_listener)
    assert bt.STORE.session_key_of("sess-new") == "slack:1800000999.000100"  # kept
    assert bt.STORE.session_key_of(_SID) == _KEY  # the running wake's mark survives
    assert _KEY in bt.STORE.unattended_wake_keys()
    observe_frame(_SID, _kas_boundary("turn_end", stopReason="end_turn"))


def test_an_unread_wake_holds_its_slack_session_for_an_hour_at_most(monkeypatch):
    from kiro_crew.acp.kas_background_jobs import observe_frame
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, bt)
    _engine_runs_a_wake()
    observe_frame(_SID, _kas_boundary("turn_end", stopReason="end_turn"))  # ended, unread
    assert _KEY in bt.STORE.busy_session_keys()
    clock.advance(bt.WAKE_HOLD_SECS + 1)
    # A thread taken over, or in review with no further message, never reads it:
    # the session expires as it would on main.
    assert _KEY not in bt.STORE.busy_session_keys()
