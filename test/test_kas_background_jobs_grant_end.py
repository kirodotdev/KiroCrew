"""KAS background jobs and the end of a time-limited Trust grant (dashboard.background_tasks).

A job whose call a time-limited grant approved stops when that grant ends: turned off
or lapsed, whatever grant is on when the call moves to the background, and however many
calls were approved since.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import platform_compat
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.safety_override import safety_override
from kiro_crew.testing.wait import async_wait_until

#: How long the test grant lasts; it ends by hand long before.
_GRANT_SECS = 3600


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


def _move_to_background(job: str, call: str, chat: str = "") -> None:
    """KAS's order: the job's first update, then the card that names its call."""
    bt.STORE.upsert("s", bt.BACKEND_KAS, job, status=bt.STATUS_RUNNING)
    if chat:
        bt.STORE.bind("s", chat, None)
    bt.STORE.upsert("s", bt.BACKEND_KAS, job, tool_call_id=call)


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
        _move_to_background("job", "c")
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
    _move_to_background("job", "first")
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
    _move_to_background("job", "c", chat)
    assert stopped == [("job", bt.STOP_TRUST_EXPIRED)]
    assert bt.STORE.under_timed_grant() == []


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
    _move_to_background("job-1", "c1", chat)
    dash_bt.note_timed_grant_call(SimpleNamespace(tool_call_id="c2"), True, chat)
    timed[0] = False
    dash_bt.on_timed_grant_expired(state)  # the gateway's grant ends
    _move_to_background("job-2", "c2", chat)
    assert stopped == []
    assert sorted(t.id for _sid, t in bt.STORE.under_timed_grant()) == ["job-1", "job-2"]
    left[chat] = 0
    dash_bt._on_chat_yolo_change(state)  # the chat's own YOLO ends
    assert sorted(stopped) == [("job-1", bt.STOP_TRUST_EXPIRED), ("job-2", bt.STOP_TRUST_EXPIRED)]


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
    _move_to_background("job-1", "c1", chat)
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
    _move_to_background("job-2", "c2", chat)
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
    _move_to_background("job-1", "c1", chat)
    timed[0] = False
    dash_bt.on_timed_grant_expired(state)  # the gateway's grant ends
    _move_to_background("job-2", "c2", chat)
    assert stopped == []
    assert sorted(t.id for _sid, t in bt.STORE.under_timed_grant()) == ["job-1", "job-2"]
    left[chat] = 0
    dash_bt._on_chat_yolo_change(state)  # the chat's own YOLO ends
    assert sorted(stopped) == [("job-1", bt.STOP_TRUST_EXPIRED), ("job-2", bt.STOP_TRUST_EXPIRED)]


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
