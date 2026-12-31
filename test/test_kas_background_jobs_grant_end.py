"""KAS background jobs and the end of a time-limited Trust grant (dashboard.background_tasks).

A job whose call a time-limited grant approved stops when that grant ends: turned off
or lapsed, whatever grant is on when the call moves to the background, and however many
calls were approved since.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_move_limits
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard.chat_utils_slots import effective_session_key
from kiro_crew.safety_override import safety_override
from kiro_crew.testing.wait import async_wait_until

#: How long the test grant lasts; it ends by hand long before.
_GRANT_SECS = 3600
CHAT = "dashboard:chat-1"
_NONE: frozenset[str] = frozenset()


class _State:
    def __init__(self, slot: Any) -> None:
        self._slots = {slot.key: slot}
        self.sessions = SimpleNamespace(get_provider=lambda _key: None)
        self._background_tasks: set = set()

    def broadcast_ws(self, kind: str, payload: dict) -> None:
        pass


def _slot(key: str = "chat-1") -> Any:
    return SimpleNamespace(key=key, agent="kirocrew", linked_session_key="", messages=[])


def _stops(monkeypatch) -> list[tuple[str, str]]:
    stopped: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dash_bt,
        "crew_stop",
        lambda _s, _sid, task, reason, _n: stopped.append((task.id, reason)) or True,
    )
    return stopped


def _move_to_background(state: Any, stopped: list, job: str, call: str, chat: str = "") -> None:
    """KAS's order: the job's first update, then the card that names its call. What
    ``stops_at_once`` says of the call before is what happens to its job."""
    stops = background_move_limits.stops_at_once(state)("s", call)
    bt.STORE.upsert("s", bt.BACKEND_KAS, job, status=bt.STATUS_RUNNING)
    if chat:
        bt.STORE.bind("s", chat, None)
    bt.STORE.upsert("s", bt.BACKEND_KAS, job, tool_call_id=call)
    assert stops is ((job, bt.STOP_TRUST_EXPIRED) in stopped)


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["turned-off", "lapsed"])
async def test_a_timed_grant_that_ends_stops_its_job_and_marks_the_end(monkeypatch, end):
    """Turning the gateway's grant off ends it like its own deadline does (a lapse reaches
    the job through the same grant transition)."""
    state = _State(_slot())
    stopped = _stops(monkeypatch)
    grant = safety_override()
    assert grant.activate("dashboard", _GRANT_SECS).active
    dash_bt.install(state)
    try:
        dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="c"), True)
        _move_to_background(state, stopped, "job", "c")
        assert [t.id for _sid, t in bt.STORE.under_timed_grant()] == ["job"]
        if end == "turned-off":
            grant.deactivate("dashboard")
        else:
            grant._expires_at = platform_compat.deadline_now() - 1
            assert grant.is_active() is False
        await async_wait_until(lambda: bool(stopped))
        assert stopped == [("job", bt.STOP_TRUST_EXPIRED)]
        assert dash_bt._GRANT_ENDED_AT[0] > 0  # a cron run's or sub-agent's job reads it
    finally:
        dash_bt.uninstall()


def test_a_call_approved_before_many_others_still_stops_at_the_grant_end(monkeypatch):
    """A call that stays in the foreground while more than the cap of newer calls are
    approved and come back is still tied; only calls whose end is never seen are capped."""
    state = _State(_slot())
    stopped = _stops(monkeypatch)
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: True)
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="first"), True)
    for n in range(dash_bt._GRANT_CALLS_MAX + 10):
        dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id=f"c{n}"), True)
        dash_bt.call_finished(f"c{n}")  # its result came back
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    dash_bt.on_timed_grant_expired(state)
    _move_to_background(state, stopped, "job", "first")
    assert stopped == [("job", bt.STOP_TRUST_EXPIRED)]
    for n in range(dash_bt._GRANT_CALLS_MAX + 5):  # calls whose result is never seen
        dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id=f"u{n}"), True, checked=True)
        dash_bt.note_card_call(SimpleNamespace(tool_call_id=f"u{n}", request_id="r"), "chat-1")
    assert len(dash_bt._GRANT_CALLS) == len(dash_bt._CARD_CALLS) == dash_bt._GRANT_CALLS_MAX


@pytest.mark.parametrize("approved_by", ["gateway-yolo", "card-sweep", "chat-yolo"])
def test_a_job_an_ended_grant_approved_stops_though_another_grant_is_on(monkeypatch, approved_by):
    """Grant A approves the call, A ends, grant B is on when the call moves to the
    background: B did not approve it, so it stops rather than run until B ends."""
    slot = _slot()
    chat = "dashboard:chat-1"
    state = _State(slot)
    stopped = _stops(monkeypatch)
    left = {chat: 0}
    timed = [True]
    monkeypatch.setattr(dash_bt, "_chat_yolo_left", lambda key: left.get(key, 0))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: timed[0])
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: False)
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    if approved_by == "chat-yolo":
        timed[0], left[chat] = False, 120  # the chat's own YOLO, not the gateway's
        dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="c"), True, chat)
        left[chat] = 0
        dash_bt._on_chat_yolo_change(state)  # A ends
        left[chat] = 120  # B
    else:
        if approved_by == "card-sweep":
            slot.messages = [
                {"role": "permission", "cls": json.dumps({"request_id": "r", "resolved": "yolo"})}
            ]
            dash_bt.note_card_call(SimpleNamespace(tool_call_id="c", request_id="r"), slot.key)
        else:
            dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="c"), True)
        timed[0] = False
        dash_bt.on_timed_grant_expired(state)  # A ends
        timed[0] = True  # B
    _move_to_background(state, stopped, "job", "c", chat)
    assert stopped == [("job", bt.STOP_TRUST_EXPIRED)]
    assert bt.STORE.under_timed_grant() == []


@pytest.mark.parametrize("resolved, stops", [("yolo", True), ("approved", False)])
def test_a_card_an_ended_yolo_answered_is_known_before_its_end_is_handled(
    monkeypatch, resolved, stops
):
    """The YOLO is over and its end not handled yet: the call has only its card."""
    slot = _slot()
    slot.messages = [
        {"role": "permission", "cls": json.dumps({"request_id": "r", "resolved": resolved})}
    ]
    state = _State(slot)
    stopped = _stops(monkeypatch)
    monkeypatch.setattr(dash_bt, "_chat_yolo_left", lambda _key: 0)
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: False)
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    dash_bt.note_card_call(SimpleNamespace(tool_call_id="c", request_id="r"), slot.key)
    _move_to_background(state, stopped, "job", "c", "dashboard:chat-1")
    assert bool(stopped) is stops


def test_the_gateway_grant_end_leaves_what_a_chats_own_yolo_still_holds(monkeypatch):
    """The gateway's time-limited grant ends while the chat's own one is on: the chat's
    job and its call not yet a job run on, and both stop when the chat's YOLO ends."""
    chat = "dashboard:chat-1"
    state = _State(_slot())
    stopped = _stops(monkeypatch)
    left = {chat: 120}
    timed = [True]
    monkeypatch.setattr(dash_bt, "_chat_yolo_left", lambda key: left.get(key, 0))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: timed[0])
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: False)
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="c1"), True, chat)
    _move_to_background(state, stopped, "job-1", "c1", chat)
    dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="c2"), True, chat)
    timed[0] = False
    dash_bt.on_timed_grant_expired(state)  # the gateway's grant ends
    _move_to_background(state, stopped, "job-2", "c2", chat)
    assert stopped == []
    assert sorted(t.id for _sid, t in bt.STORE.under_timed_grant()) == ["job-1", "job-2"]
    left[chat] = 0
    dash_bt._on_chat_yolo_change(state)  # the chat's own YOLO ends
    assert sorted(stopped) == [("job-1", bt.STOP_TRUST_EXPIRED), ("job-2", bt.STOP_TRUST_EXPIRED)]


def test_the_chat_holding_a_job_is_kept_however_many_jobs_run(monkeypatch):
    """The chat whose YOLO holds a job lives on the job's record, so no number of other
    running jobs drops it: past the call bound, the gateway grant's end still stops none."""
    chat = "dashboard:chat-1"
    state = _State(_slot())
    stopped = _stops(monkeypatch)
    left = {chat: 120}
    timed = [True]
    monkeypatch.setattr(dash_bt, "_GRANT_CALLS_MAX", 2)
    monkeypatch.setattr(dash_bt, "_chat_yolo_left", lambda key: left.get(key, 0))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: timed[0])
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: False)
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    jobs = [f"job-{n}" for n in range(dash_bt._GRANT_CALLS_MAX + 3)]
    for job in jobs:
        dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="c-" + job), True, chat)
        _move_to_background(state, stopped, job, "c-" + job, chat)
    timed[0] = False
    dash_bt.on_timed_grant_expired(state)  # the gateway's grant ends
    assert stopped == []
    left[chat] = 0
    dash_bt._on_chat_yolo_change(state)  # the chat's own YOLO ends
    assert sorted(stopped) == sorted((job, bt.STOP_TRUST_EXPIRED) for job in jobs)


@pytest.mark.parametrize("end", ["timed-grant-ends", "replaced-by-no-end-grant-then-off"])
def test_what_only_the_gateway_grant_approved_stops_once_no_gateway_grant_holds_it(
    monkeypatch, end
):
    """Calls only the gateway's grant approved (a turn the chat's own YOLO never reaches,
    such as one a channel steered) are noted with no chat: once no grant of the gateway's
    holds them, the job and the call not yet a job stop, though the chat's own YOLO is on."""
    chat = "dashboard:chat-1"
    state = _State(_slot())
    stopped = _stops(monkeypatch)
    left = {chat: 120}  # the chat's own YOLO, on throughout
    timed, permanent = [True], [False]
    monkeypatch.setattr(dash_bt, "_chat_yolo_left", lambda key: left.get(key, 0))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: timed[0])
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: permanent[0])
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    for call in ("c1", "c2"):
        dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id=call), True, "", checked=True)
    _move_to_background(state, stopped, "job-1", "c1", chat)
    timed[0] = False
    if end == "timed-grant-ends":
        dash_bt.on_timed_grant_expired(state)  # the gateway's grant ends
    else:
        # Neither transition ends a time-limited grant: each is heard as a change.
        permanent[0] = True  # the gateway's grant with no end takes over
        dash_bt._on_chat_yolo_change(state)
        assert stopped == []
        permanent[0] = False  # and is turned off
        dash_bt._on_chat_yolo_change(state)
    assert stopped == [("job-1", bt.STOP_TRUST_EXPIRED)]
    _move_to_background(state, stopped, "job-2", "c2", chat)
    assert stopped == [("job-1", bt.STOP_TRUST_EXPIRED), ("job-2", bt.STOP_TRUST_EXPIRED)]


def test_a_card_the_chats_own_yolo_answered_outlives_the_gateway_grant_end(monkeypatch):
    """A card the chat's own YOLO answered when it was switched on is that YOLO's: the
    gateway's time-limited grant ending stops neither its job nor its call not yet a job,
    and the chat's own YOLO ending stops both."""
    slot = _slot()
    chat = "dashboard:chat-1"
    state = _State(slot)
    stopped = _stops(monkeypatch)
    left = {chat: 120}
    timed = [True]
    monkeypatch.setattr(dash_bt, "_chat_yolo_left", lambda key: left.get(key, 0))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: timed[0])
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: False)
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    slot.messages = [
        {"role": "permission", "cls": json.dumps({"request_id": rid, "resolved": "yolo"})}
        for rid in ("r1", "r2")
    ]
    for n in ("1", "2"):
        dash_bt.note_card_call(SimpleNamespace(tool_call_id="c" + n, request_id="r" + n), slot.key)
    _move_to_background(state, stopped, "job-1", "c1", chat)
    timed[0] = False
    dash_bt.on_timed_grant_expired(state)  # the gateway's grant ends
    _move_to_background(state, stopped, "job-2", "c2", chat)
    assert stopped == []
    assert sorted(t.id for _sid, t in bt.STORE.under_timed_grant()) == ["job-1", "job-2"]
    left[chat] = 0
    dash_bt._on_chat_yolo_change(state)  # the chat's own YOLO ends
    assert sorted(stopped) == [("job-1", bt.STOP_TRUST_EXPIRED), ("job-2", bt.STOP_TRUST_EXPIRED)]


@pytest.mark.parametrize("ended_at, stops", [(20.0, True), (5.0, False)])
def test_a_runs_call_moves_unless_a_grant_ended_during_the_run(monkeypatch, ended_at, stops):
    """A cron run or a sub-agent has no card that says who approved its call."""
    state = _State(_slot())
    stopped = _stops(monkeypatch)
    monkeypatch.setattr(dash_bt, "_run_started", lambda _state, _sid: 10.0)
    monkeypatch.setattr(dash_bt, "_GRANT_ENDED_AT", [ended_at])
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    _move_to_background(state, stopped, "job", "c")
    assert bool(stopped) is stops


@pytest.mark.parametrize("reaches", [True, False])
def test_a_call_is_noted_under_its_chat_only_when_that_chats_own_yolo_reaches_it(
    monkeypatch, reaches
):
    """``grant_chat`` names the turn's chat only when the chat's own YOLO reaches the
    turn (a turn a channel opened is asked as one), else ``""``; ``timed_grant_chat``
    names it only while a time-limited grant reaches that name."""
    from kiro_crew.dashboard import effective_mode

    chat = "dashboard:chat-1"
    asked: list[bool] = []

    def chat_yolo_reaches(_s: Any, *, channel_origin: bool = False) -> bool:
        asked.append(channel_origin)
        return reaches

    monkeypatch.setattr(effective_mode, "chat_yolo_reaches", chat_yolo_reaches)
    left = {chat: 0}
    timed = [False]
    monkeypatch.setattr(dash_bt, "_chat_yolo_left", lambda key: left.get(key, 0))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: timed[0])
    slot = _slot()
    steered = SimpleNamespace(session_key=chat, _directive_channel_origin=True)
    own = SimpleNamespace(session_key=chat)
    noted = chat if reaches else ""
    assert dash_bt.grant_chat(slot, steered) == noted
    assert dash_bt.grant_chat(slot, own) == noted
    assert asked == [True, False]
    assert dash_bt.timed_grant_chat(slot, own) is None  # no time-limited grant is on
    left[chat] = 120  # the chat's own
    assert dash_bt.timed_grant_chat(slot, own) == (chat if reaches else None)
    left[chat], timed[0] = 0, True  # the gateway's alone
    assert dash_bt.timed_grant_chat(slot, own) == noted


def _yolo_chat(monkeypatch, *, trust: bool) -> tuple[_State, Any, list[tuple[str, str]], dict]:
    """A chat whose own time-limited YOLO is on, with the text of each stop it gets."""
    slot = _slot()
    slot._trust = trust
    state = _State(slot)
    told: list[tuple[str, str]] = []
    monkeypatch.setattr(
        dash_bt,
        "crew_stop",
        lambda _s, _sid, task, _reason, text: told.append((task.id, text)) or True,
    )
    left = {CHAT: 120}
    monkeypatch.setattr(dash_bt, "_chat_yolo_left", lambda key: left.get(key, 0))
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    monkeypatch.setattr(dash_bt, "_permanent_grant_active", lambda: False)
    bt.STORE.add_global_listener(dash_bt._on_any_change(state))
    return state, slot, told, left


def _yolo_approves(call: str, *, chat: str = CHAT, trusted: bool = True) -> None:
    """A time-limited YOLO approves *call*; *trusted*: Trust would have too, with no card."""
    dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id=call), True, chat)
    if trusted:
        dash_bt.grant_end.TRUSTED_CALLS[call] = None


def _start_job(job: str, call: str) -> None:
    bt.STORE.upsert("s", bt.BACKEND_KAS, job, status=bt.STATUS_RUNNING)
    bt.STORE.bind("s", CHAT, None)
    bt.STORE.upsert("s", bt.BACKEND_KAS, job, tool_call_id=call)


def test_a_chat_moved_from_yolo_to_trust_keeps_its_job_and_its_call(monkeypatch):
    """The job and a call not yet a job both run on, and a later move to Normal, with
    another chat's YOLO changing after it, stops neither: Trust took them over."""
    state, slot, told, left = _yolo_chat(monkeypatch, trust=False)
    for call in ("c1", "c2"):
        _yolo_approves(call)
    _start_job("job-1", "c1")
    slot._trust = True  # the pick writes the mode first, then ends the chat's YOLO
    left[CHAT] = 0
    dash_bt._on_chat_yolo_change(state)
    assert bt.STORE.under_timed_grant() == []
    slot._trust = False
    dash_bt._on_chat_yolo_change(state)
    assert background_move_limits.stops_at_once(state)("s", "c2") is False
    _start_job("job-2", "c2")
    assert told == []


@pytest.mark.parametrize("trust", [True, False])
def test_a_call_that_becomes_a_job_as_its_yolo_ends_follows_the_chats_mode(monkeypatch, trust):
    """The YOLO is over and its end not handled yet when the card names the call."""
    state, _slot_, told, left = _yolo_chat(monkeypatch, trust=trust)
    _yolo_approves("c")
    left[CHAT] = 0
    bt.STORE.bind("s", CHAT, lambda _sid, _task: None)  # every turn binds its session
    assert background_move_limits.stops_at_once(state)("s", "c") is not trust
    _start_job("job", "c")
    assert bool(told) is not trust


@pytest.mark.parametrize("trust", [True, False])
def test_the_gateways_yolo_turned_off_leaves_the_job_of_a_chat_on_trust(monkeypatch, trust):
    state, slot, told, left = _yolo_chat(monkeypatch, trust=False)
    left[CHAT] = 0  # no YOLO of its own
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: True)
    _yolo_approves("c", chat="")
    _start_job("job", "c")
    slot._trust = trust  # All chats: Trust, pressed while the gateway's YOLO is on
    monkeypatch.setattr(dash_bt, "_timed_grant_active", lambda: False)
    assert dash_bt.on_timed_grant_expired(state) == (0 if trust else 1)
    assert bool(told) is not trust


def test_a_chat_moved_from_yolo_to_normal_stops_its_job_and_names_yolo(monkeypatch):
    state, _slot_, told, left = _yolo_chat(monkeypatch, trust=False)
    _yolo_approves("c")
    _start_job("job", "c")
    left[CHAT] = 0
    dash_bt._on_chat_yolo_change(state)
    [(job, text)] = told
    assert job == "job"
    assert "the YOLO that approved it ended" in text and "Trust" not in text


def test_a_call_trust_would_ask_about_stops_with_its_yolo_in_a_chat_on_trust(monkeypatch):
    """YOLO ran what Trust shows a card for, so moving the chat to Trust approves neither
    the job nor the call not yet a job; the ordinary job beside them runs on."""
    state, slot, told, left = _yolo_chat(monkeypatch, trust=False)
    for call in ("asks-1", "asks-2", "plain"):
        _yolo_approves(call, trusted=call == "plain")
    _start_job("job-1", "asks-1")
    _start_job("job-plain", "plain")
    slot._trust = True
    left[CHAT] = 0
    dash_bt._on_chat_yolo_change(state)
    assert [job for job, _text in told] == ["job-1"]
    assert background_move_limits.stops_at_once(state)("s", "asks-2") is True
    _start_job("job-2", "asks-2")
    assert [job for job, _text in told] == ["job-1", "job-2"]


@pytest.mark.asyncio
async def test_a_call_dropped_past_the_bound_stops_with_its_yolo(monkeypatch):
    """Nothing recorded is never read as Trust's yes."""
    monkeypatch.setattr(dash_bt.grant_end, "TRUSTED_CALLS_MAX", 2)
    for call in ("a", "b", "", "a", "c"):
        await dash_bt.grant_end.note_trusted_call(
            _slot(), SimpleNamespace(tool_call_id=call), mode="", held=False, term="", allowed=_NONE
        )
    assert list(dash_bt.grant_end.TRUSTED_CALLS) == ["a", "c"]
    state, _slot_, told, left = _yolo_chat(monkeypatch, trust=True)
    for call in ("a", "b"):
        dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id=call), True, CHAT)
        _start_job(f"job-{call}", call)
        dash_bt.call_finished(call)
    assert list(dash_bt.grant_end.TRUSTED_CALLS) == ["c"]  # the jobs keep the answer
    left[CHAT] = 0
    dash_bt._on_chat_yolo_change(state)
    assert [job for job, _text in told] == ["job-b"]


def test_a_trust_grant_that_lapses_holds_no_job(monkeypatch):
    """A scoped grant (an app's, a remote conductor's) approves calls until its end only."""
    state, slot, told, left = _yolo_chat(monkeypatch, trust=False)
    slot._trust_scope = "remote-dispatch:hub"
    _yolo_approves("c")
    _start_job("job", "c")
    left[CHAT] = 0
    dash_bt._on_chat_yolo_change(state)
    assert [job for job, _text in told] == ["job"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "normal"])
async def test_a_pick_for_every_chat_decides_a_job_of_the_gateways_yolo(
    monkeypatch, tmp_path, mode
):
    """The pick ends the gateway's YOLO before it writes the chats' mode; the job is judged
    by the mode that was picked."""
    from chat_test_helpers import _make_state

    from kiro_crew.dashboard.chat_api.slot_approval import apply_approval_mode

    state = _make_state(tmp_path)
    slot = state.get_or_create_slot("chat-1")
    stopped = _stops(monkeypatch)
    grant = safety_override()
    assert grant.activate("dashboard", _GRANT_SECS).active
    dash_bt.install(state)
    try:
        _yolo_approves("c", chat="")
        bt.STORE.upsert("s", bt.BACKEND_KAS, "job", status=bt.STATUS_RUNNING)
        bt.STORE.bind("s", effective_session_key(slot), None)
        bt.STORE.upsert("s", bt.BACKEND_KAS, "job", tool_call_id="c")
        assert [t.id for _sid, t in bt.STORE.under_timed_grant()] == ["job"]
        resp = await apply_approval_mode(
            state,
            mode=mode,
            slot=None,
            slot_key=None,
            request_app="",
            cron_creator="",
            audit_caller=lambda tag: tag,
        )
        assert resp.status == 200, resp.text
        await async_wait_until(lambda: mode == "trust" or bool(stopped))
        assert stopped == ([] if mode == "trust" else [("job", bt.STOP_TRUST_EXPIRED)])
        assert grant.has_grant() is False
        assert bool(bt.STORE.under_timed_grant()) is (mode == "normal")
    finally:
        dash_bt.uninstall()


@pytest.mark.asyncio
async def test_ends_held_by_a_trust_pick_run_after_the_last_one_even_when_it_fails():
    ran: list[str] = []
    with dash_bt.grant_end.ends_wait_for_pick("trust"):
        with pytest.raises(OSError):
            with dash_bt.grant_end.ends_wait_for_pick("trust"):
                dash_bt.grant_end.after_trust_pick(lambda: ran.append("end"))
                raise OSError("refused")
        assert ran == []
        await asyncio.sleep(0)
        assert ran == []  # the other pick is still ending the YOLO
    assert ran == []  # and has not written its mode yet
    await asyncio.sleep(0)
    assert ran == ["end"]
    dash_bt.grant_end.after_trust_pick(lambda: ran.append("now"))
    assert ran == ["end", "now"]
