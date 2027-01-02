"""KAS background jobs in a native Slack thread: the store's idle hold for a wake.

A thread session whose job's wake turn runs, or ended and is not read yet, is held
from idle expiry and from the store's trim (``background_tasks._trim_sessions``),
and its owner-only data stays closed meanwhile.
Split from ``test_slack_kas_wake_turns.py``, whose helpers these reuse.
"""

from __future__ import annotations

import asyncio

import pytest
from test_slack_kas_wake_turns import (
    _KEY,
    _SID,
    _engine_runs_a_wake,
    _GateRequest,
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


def test_a_job_that_just_ended_holds_its_slack_session_until_its_wake_starts(monkeypatch):
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, bt)
    bt.STORE.bind(_SID, _KEY, _ignore_listener)
    bt.STORE.upsert(_SID, bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING)
    bt.STORE.upsert(_SID, bt.BACKEND_KAS, "j1", status=bt.STATUS_COMPLETED)
    # No task runs and the wake's turn_start has not come yet: its reply is due.
    assert _KEY in bt.STORE.busy_session_keys()
    clock.advance(bt.WAKE_GRACE_SECS + 1)
    assert _KEY not in bt.STORE.busy_session_keys()  # no wake came: main's rules again


def test_a_store_full_keeps_a_slack_record_whose_wake_is_due(monkeypatch):
    monkeypatch.setattr(bt, "MAX_SESSIONS", 2)
    bt.STORE.bind(_SID, _KEY, _ignore_listener)
    bt.STORE.upsert(_SID, bt.BACKEND_KAS, "j1", status=bt.STATUS_RUNNING)
    bt.STORE.upsert(_SID, bt.BACKEND_KAS, "j1", status=bt.STATUS_COMPLETED)  # wake due
    bt.STORE.bind("sess-idle", "slack:1800000001.000100", _ignore_listener)
    bt.STORE.bind("sess-new", "slack:1800000002.000100", _ignore_listener)
    assert bt.STORE.session_key_of(_SID) == _KEY  # the idle record went instead
    assert bt.STORE.wake_may_follow(_SID) is True


def test_a_dashboard_tab_on_a_native_slack_session_answers_no_wake_card():
    from types import SimpleNamespace

    from kiro_crew.dashboard import background_tasks as dash_bt

    tab = SimpleNamespace(key="chat-7", linked_session_key=_KEY, mode="")
    assert dash_bt.wake_asks_nobody(SimpleNamespace(_kas_wake=True), tab) is True
    assert dash_bt.wake_asks_nobody(SimpleNamespace(_kas_wake=False), tab) is False
    plain = SimpleNamespace(key="chat-1", linked_session_key="", mode="")
    assert dash_bt.wake_asks_nobody(SimpleNamespace(_kas_wake=True), plain) is False


def test_a_plain_chats_ended_job_does_not_outrank_an_unread_slack_wake_in_the_trim(monkeypatch):
    from kiro_crew.acp.kas_background_jobs import observe_frame

    _engine_runs_a_wake()
    observe_frame(_SID, _kas_boundary("turn_end", stopReason="end_turn"))  # ended, unread
    monkeypatch.setattr(bt, "MAX_SESSIONS", 2)
    bt.STORE.bind("sess-plain", "dashboard:chat-1", _ignore_listener)
    bt.STORE.upsert("sess-plain", bt.BACKEND_KAS, "j2", status=bt.STATUS_RUNNING)
    bt.STORE.upsert("sess-plain", bt.BACKEND_KAS, "j2", status=bt.STATUS_CANCELLED)
    bt.STORE.bind("sess-new", "slack:1800000002.000100", _ignore_listener)
    assert bt.STORE.session_key_of(_SID) == _KEY  # the plain chat's record went
    assert bt.STORE.session_key_of("sess-plain") == ""


def test_a_slack_session_tabs_wake_is_marked_before_admission(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.dashboard import background_tasks as dash_bt

    monkeypatch.setattr(bt, "provider_session", lambda p: (_SID, bt.BACKEND_KAS))
    state = SimpleNamespace(sessions=SimpleNamespace(get_provider=lambda key: object()))
    tab = SimpleNamespace(key="chat-7", linked_session_key=_KEY, mode="")
    # Marked at the wake's open, so the grant written at admission sees it (no "auto").
    assert dash_bt.bot_wake_session(state, tab) == _SID
    plain = SimpleNamespace(key="chat-1", linked_session_key="", mode="")
    assert dash_bt.bot_wake_session(state, plain) == ""


def test_a_running_wakes_record_outlives_the_store_trim(monkeypatch):
    from kiro_crew.dashboard import shared_turn

    _engine_runs_a_wake()
    monkeypatch.setattr(bt, "MAX_SESSIONS", 3)
    for n in range(5):  # typed turns in new threads bind new sessions
        bt.STORE.bind(f"sess-other-{n}", f"slack:1800000{n:03d}.000100", _ignore_listener)
        bt.STORE.note_wake_notification(f"sess-other-{n}", "jx")
    assert shared_turn._marked_for(_GateRequest(), _KEY) is True


def test_a_member_lesson_save_is_refused_while_a_wake_runs(monkeypatch):
    from kiro_crew.dashboard import shared_turn

    _engine_runs_a_wake()
    monkeypatch.setattr(shared_turn, "session_all_members", lambda key: True)
    monkeypatch.setattr(shared_turn, "running_turn_member", lambda key: ("person:m", object()))
    called: list[bool] = []

    async def _handler(request):
        called.append(True)

    request = _GateRequest(internal_auth=True)
    request.method, request.path = "POST", "/api/lessons"
    request.headers = {"X-Session-Key": _KEY}
    request.remote = ""
    response = asyncio.run(shared_turn.shared_turn_owner_data_middleware(request, _handler))
    # Even a member-only thread's lesson save: no member's message opened the wake.
    assert called == [] and response.status == 403


def test_an_unreadable_wake_state_fails_closed_for_native_slack_only(monkeypatch):
    from kiro_crew.dashboard import shared_turn

    def _broken():
        raise RuntimeError("store unreadable")

    monkeypatch.setattr(bt.STORE, "unattended_wake_keys", _broken)
    assert shared_turn._marked_for(_GateRequest(), _KEY) is True
    assert shared_turn._marked_for(_GateRequest(), "dashboard:chat-1") is False
