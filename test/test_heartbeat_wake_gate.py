"""The Heartbeat's wake gate (``dashboard.heartbeat_gate``) and its call in ``goal_reminder.fire``.

A Heartbeat wakes the model only when the Bot's own state changed since its last started
wake: goals or milestone text and targets, a worker report that wakes a conductor, a
person's message, a due ``wake_at``, or work the page owes. What a Heartbeat writes itself
(a reading, a closed item, a fixed stale field) is no news, so it never wakes itself.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from guide_route_helpers import FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    _owner_ok,
    _quiet_sel,
    _seed,
    _slug,
    _thread,
)

from kiro_crew import member_goals
from kiro_crew.dashboard import goal_reminder, heartbeat_gate, heartbeat_hooks, mate_welcome
from kiro_crew.probes import work_ledger as ledger_probe


def _rec(goal: str = "Keep docs current", target: str = "10", current: str = "1") -> dict:
    return {
        "goals": [{"id": "g00000001", "text": goal}],
        "key_results": [
            {
                "id": "k00000001",
                "text": "Pages fixed",
                "target": target,
                "current": current,
                "updated_at": 1.0,
                "readings": [{"value": current, "at": 1.0}],
                "goal_ids": ["g00000001"],
            }
        ],
    }


def _item(item_id: str, status: str | None, *, at: str = "", wake_at: str | None = None):
    return SimpleNamespace(
        item_id=item_id,
        worker_session_key="dashboard_w-" + item_id,
        last_report_status=status,
        last_report_at=at or None,
        summary="s",
        is_terminal=False,
        wake_at=wake_at,
        pending_wake_at=None,
        status=status,
        verdict=None,
    )


def _fp(items, *, rec=None, slot=None, upgrade: str = "", monkeypatch) -> dict:
    from kiro_crew import work_ledger

    monkeypatch.setattr(work_ledger, "list_work_items", lambda _key: list(items))
    monkeypatch.setattr(ledger_probe, "person_wait_fingerprint", lambda _key: None)
    return heartbeat_gate.fingerprint(
        rec or _rec(), "dashboard_dm-x", slot, slug="x", member="X", upgrade=upgrade
    )


def test_nothing_stored_wakes_and_the_same_state_holds(monkeypatch) -> None:
    state = SimpleNamespace()
    fp = _fp([], monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", fp) == (heartbeat_gate.FIRST,)
    heartbeat_gate.remember(state, "x", fp)
    assert heartbeat_gate.changes(state, "x", _fp([], monkeypatch=monkeypatch)) == ()


def test_a_goal_or_target_change_wakes_but_a_reading_does_not(monkeypatch) -> None:
    state = SimpleNamespace()
    heartbeat_gate.remember(state, "x", _fp([], monkeypatch=monkeypatch))
    reading = _fp([], rec=_rec(current="7"), monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", reading) == ()
    target = _fp([], rec=_rec(target="12"), monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", target) == ("goals",)
    text = _fp([], rec=_rec(goal="Keep every doc current"), monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", text) == ("goals",)


@pytest.mark.parametrize("status", ["done", "blocked", "question"])
def test_a_report_that_wakes_a_conductor_wakes_the_heartbeat(monkeypatch, status: str) -> None:
    state = SimpleNamespace()
    heartbeat_gate.remember(state, "x", _fp([_item("it_1", None)], monkeypatch=monkeypatch))
    later = _fp([_item("it_1", status, at="2027-01-01T01:00:00+00:00")], monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", later) == ("ledger",)


def test_a_progress_report_and_the_bots_own_ledger_writes_do_not(monkeypatch) -> None:
    state = SimpleNamespace()
    done = _item("it_1", "done", at="2027-01-01T01:00:00+00:00")
    heartbeat_gate.remember(state, "x", _fp([done], monkeypatch=monkeypatch))
    # A progress report on another item, and a new item the Bot created itself.
    progress = _item("it_2", "progress", at="2027-01-01T02:00:00+00:00")
    created = _item("it_3", None)
    assert (
        heartbeat_gate.changes(state, "x", _fp([done, progress, created], monkeypatch=monkeypatch))
        == ()
    )
    # The Bot closing or a purge dropping the reported item is its own work ending.
    assert heartbeat_gate.changes(state, "x", _fp([], monkeypatch=monkeypatch)) == ()


def test_entering_the_all_waiting_state_is_no_news_but_a_change_in_it_is(monkeypatch) -> None:
    from kiro_crew import work_ledger

    state = SimpleNamespace()
    waiting = _item("it_1", "blocked", at="2027-01-01T01:00:00+00:00")
    done = _item("it_2", "done", at="2027-01-01T01:00:00+00:00")
    monkeypatch.setattr(work_ledger, "list_work_items", lambda _key: [waiting, done])
    heartbeat_gate.remember(state, "x", _fp([waiting, done], monkeypatch=monkeypatch))
    # The Bot accepts it_2 (closed): now every open item waits on a person.
    done.is_terminal = True
    monkeypatch.setattr(work_ledger, "list_work_items", lambda _key: [waiting, done])
    monkeypatch.setattr(ledger_probe, "person_wait_fingerprint", lambda _key: "fp1")
    rec = _rec()
    first = heartbeat_gate.fingerprint(rec, "dashboard_dm-x", None, slug="x", member="X")
    assert heartbeat_gate.changes(state, "x", first) == ()
    heartbeat_gate.remember(state, "x", first)
    monkeypatch.setattr(ledger_probe, "person_wait_fingerprint", lambda _key: "fp2")
    later = heartbeat_gate.fingerprint(rec, "dashboard_dm-x", None, slug="x", member="X")
    assert heartbeat_gate.changes(state, "x", later) == ("waits",)


def test_a_worker_that_goes_stale_or_loses_a_report_wakes_once(monkeypatch) -> None:
    from kiro_crew import autonudge, ledger_attention, work_ledger

    state = SimpleNamespace()
    quiet = _item("it_1", "progress", at="2027-01-01T01:00:00+00:00")
    no = lambda _key: False  # noqa: E731 - the probe's resolvers
    service = SimpleNamespace(
        _worker_running=no, _worker_closed=no, _worker_looping=no, _worker_loop_held=no
    )
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)
    monkeypatch.setattr(ledger_attention, "rows", lambda *_a, **_k: [])
    monkeypatch.setattr(work_ledger, "read_undelivered", lambda *_a: None)
    heartbeat_gate.remember(state, "x", _fp([quiet], monkeypatch=monkeypatch))
    stale_row = SimpleNamespace(item_id="it_1", case=ledger_attention.STALE)
    monkeypatch.setattr(ledger_attention, "rows", lambda *_a, **_k: [stale_row])
    stale = _fp([quiet], monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", stale) == ("stalls",)
    heartbeat_gate.remember(state, "x", stale)
    assert heartbeat_gate.changes(state, "x", _fp([quiet], monkeypatch=monkeypatch)) == ()
    # The same item turning unanswered (a failed merge watch) is news of its own.
    unanswered = SimpleNamespace(item_id="it_1", case=ledger_attention.UNANSWERED)
    monkeypatch.setattr(ledger_attention, "rows", lambda *_a, **_k: [unanswered])
    turned = _fp([quiet], monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", turned) == ("stalls",)
    heartbeat_gate.remember(state, "x", turned)
    monkeypatch.setattr(work_ledger, "read_undelivered", lambda *_a: {"at": "t9"})
    lost = _fp([quiet], monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", lost) == ("stalls",)


def test_a_wake_at_that_comes_due_wakes_once(monkeypatch) -> None:
    state = SimpleNamespace()
    # Fixed instants far from any run's clock, in UTC: one still ahead, one long gone.
    soon = "2999-01-01T00:00:00+00:00"
    past = "2000-01-01T00:00:00+00:00"
    heartbeat_gate.remember(
        state, "x", _fp([_item("it_1", "progress", wake_at=soon)], monkeypatch=monkeypatch)
    )
    due = _fp([_item("it_1", "progress", wake_at=past)], monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", due) == ("due",)
    heartbeat_gate.remember(state, "x", due)
    assert heartbeat_gate.changes(state, "x", due) == ()


def test_a_person_message_wakes_and_a_machine_user_row_does_not(monkeypatch) -> None:
    class Slot:
        def __init__(self, rows):
            self.rows = rows

        def sidebar_messages(self):
            return self.rows

    state = SimpleNamespace()
    person = {"role": "user", "ts": "t1", "content": "hi", "meta": {"human": True}}
    heartbeat_gate.remember(state, "x", _fp([], slot=Slot([]), monkeypatch=monkeypatch))
    machine = {"role": "user", "ts": "t2", "content": "[Worker report] ..."}
    assert (
        heartbeat_gate.changes(state, "x", _fp([], slot=Slot([machine]), monkeypatch=monkeypatch))
        == ()
    )
    assert heartbeat_gate.changes(
        state, "x", _fp([], slot=Slot([machine, person]), monkeypatch=monkeypatch)
    ) == ("owner",)


def test_owed_page_work_wakes_when_it_appears_not_when_it_is_done(monkeypatch) -> None:
    from kiro_crew import dashboard_agentic

    state = SimpleNamespace()
    stale = [("build_status", "2027-01-01T00:00:00")]
    monkeypatch.setattr(dashboard_agentic, "member_stale_state", lambda *_a, **_k: ([], ""))
    heartbeat_gate.remember(state, "x", _fp([], monkeypatch=monkeypatch))
    monkeypatch.setattr(dashboard_agentic, "member_stale_state", lambda *_a, **_k: (stale, "line"))
    owed = _fp([], monkeypatch=monkeypatch)
    assert heartbeat_gate.changes(state, "x", owed) == ("owed",)
    heartbeat_gate.remember(state, "x", owed)
    # Still stale from the same write: the same token, so no second wake for it.
    assert heartbeat_gate.changes(state, "x", _fp([], monkeypatch=monkeypatch)) == ()
    # The Bot wrote the field: nothing owed now, which is no news either.
    monkeypatch.setattr(dashboard_agentic, "member_stale_state", lambda *_a, **_k: ([], ""))
    assert heartbeat_gate.changes(state, "x", _fp([], monkeypatch=monkeypatch)) == ()


def _job(slug: str):
    class Job:
        managed_by = goal_reminder.managed_key(slug, member_goals.CADENCE_HEARTBEAT)

    return Job()


def test_fire_skips_a_second_heartbeat_with_nothing_changed_and_calls_the_hook_once(
    _floor_monkeypatch,
) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    slot.task = None
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals.set_schedules(slug, ORDINARY, {member_goals.CADENCE_HEARTBEAT: True})
    sent: list[str] = []
    hooked: list[tuple] = []

    def dispatch(_state, slot, prompt, **_k) -> bool:
        sent.append(prompt)
        return True

    async def hook(_state, **kw) -> None:
        hooked.append(kw["changes"])

    _floor_monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    _floor_monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    _floor_monkeypatch.setattr(heartbeat_hooks, "after_gate", hook)
    _turns_reach_the_model(_floor_monkeypatch, slot)
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == "started"
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == heartbeat_gate.UNCHANGED_SKIP
    assert len(sent) == 1 and hooked == [(heartbeat_gate.FIRST,)]
    # A skip stores what it saw: an all-waiting state it entered is then already seen,
    # and a change inside it is.
    from kiro_crew import work_ledger

    waiting = _item("it_1", "blocked", at="2027-01-01T01:00:00+00:00")
    _floor_monkeypatch.setattr(work_ledger, "list_work_items", lambda _key: [waiting])
    _floor_monkeypatch.setattr(ledger_probe, "person_wait_fingerprint", lambda _key: "fp1")
    before = len(sent)
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == "started"  # blocked report
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == heartbeat_gate.UNCHANGED_SKIP
    _floor_monkeypatch.setattr(ledger_probe, "person_wait_fingerprint", lambda _key: "fp2")
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == "started"
    assert hooked[-1] == ("waits",) and len(sent) == before + 2
    _floor_monkeypatch.setattr(work_ledger, "list_work_items", lambda _key: [])
    # The owner changes the goal: the next Heartbeat wakes and says what changed.
    gid = member_goals.read_goals(slug, ORDINARY)["goals"][0]["id"]
    member_goals.set_goal(slug, ORDINARY, "Keep every doc current", by="user", goal_id=gid)
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == "started"
    assert hooked[-1] == ("goals",)
    assert "your goals or milestones were changed" in sent[-1]


def _turns_reach_the_model(monkeypatch, slot) -> None:
    """Each sent wake's turn completes on the model, as ``turn_stats`` records it."""
    sent = heartbeat_gate.sent

    def sent_and_reached(state, slug, current, landed_before) -> None:
        sent(state, slug, current, landed_before)
        heartbeat_gate.reached(slot.key)

    monkeypatch.setattr(heartbeat_gate, "sent", sent_and_reached)


def _heartbeat_bot():
    _seed()
    slug = _slug(ORDINARY)
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    slot.task = None
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals.set_schedules(slug, ORDINARY, {member_goals.CADENCE_HEARTBEAT: True})
    return state, slot, slug


def test_a_wake_that_never_reached_the_model_is_sent_again(_floor_monkeypatch) -> None:
    """A turn refused or failed before the provider leaves what it carried as news, and
    a check-in that landed before the send does not acknowledge it."""
    state, slot, slug = _heartbeat_bot()
    heartbeat_gate.reached(slot.key)  # an earlier check-in landed
    sent: list[str] = []
    _floor_monkeypatch.setattr(
        mate_welcome,
        "dispatch_hidden_turn",
        lambda _st, _sl, prompt, **_k: sent.append(prompt) or True,
    )
    _floor_monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == "started"
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == "started"
    assert len(sent) == 2


def test_another_check_in_landing_never_acknowledges_a_failed_heartbeat(
    _floor_monkeypatch,
) -> None:
    """A Heartbeat whose turn failed, then a Daily reminder that lands on the model:
    the next Heartbeat still carries the first one's news."""
    state, slot, slug = _heartbeat_bot()
    member_goals.set_schedules(slug, ORDINARY, {member_goals.CADENCE_DAILY: True})
    sent: list[str] = []

    def dispatch(_state, slot, prompt, **_k) -> bool:
        sent.append(prompt)
        if not prompt.startswith("[Heartbeat]"):
            heartbeat_gate.reached(slot.key)  # the reminder lands; the Heartbeat did not
        return True

    _floor_monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    _floor_monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    heartbeat = _job(slug)

    class Daily:
        managed_by = goal_reminder.managed_key(slug, member_goals.CADENCE_DAILY)

    assert asyncio.run(goal_reminder.fire(state, heartbeat)) == "started"
    assert asyncio.run(goal_reminder.fire(state, Daily())) == "started"
    assert asyncio.run(goal_reminder.fire(state, heartbeat)) == "started"
    assert sum(p.startswith("[Heartbeat]") for p in sent) == 2


def test_a_thread_without_the_session_tools_is_not_gated(_floor_monkeypatch) -> None:
    """It works in small steps, one per wake, so every Heartbeat runs and says so."""
    state, _slot, slug = _heartbeat_bot()
    sent: list[str] = []

    def dispatch(_state, slot, prompt, **_k) -> bool:
        sent.append(prompt)
        return True

    _floor_monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", dispatch)
    _floor_monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: False)
    _turns_reach_the_model(_floor_monkeypatch, _slot)
    from kiro_crew.dashboard import mate_thread_wakes

    _floor_monkeypatch.setattr(mate_thread_wakes, "dispatch_mounted", lambda *_a: False)
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == "started"
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == "started"
    assert "It comes only when something changed" not in sent[-1]
    assert "still leave a next step that needs no one" in sent[-1]


def test_a_hook_that_raises_does_not_stop_the_wake(_floor_monkeypatch) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    slot.task = None
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals.set_schedules(slug, ORDINARY, {member_goals.CADENCE_HEARTBEAT: True})

    async def broken(_state, **_kw) -> None:
        raise RuntimeError("boom")

    _floor_monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", lambda *a, **k: True)
    _floor_monkeypatch.setattr(mate_welcome, "hidden_turn_language", lambda *a: "")
    _floor_monkeypatch.setattr(heartbeat_hooks, "after_gate", broken)
    assert asyncio.run(goal_reminder.fire(state, _job(slug))) == "started"


def test_the_default_hook_does_nothing() -> None:
    assert (
        asyncio.run(
            heartbeat_hooks.after_gate(
                None, slug="x", member="X", slot_key="k", rec={}, changes=("goals",)
            )
        )
        is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "checkin,stop,stamped",
    [(True, "end_turn", True), (False, "end_turn", False), (True, "timeout", False)],
    ids=["check-in", "ordinary", "check-in-timeout"],
)
async def test_a_check_in_turn_that_lands_on_the_model_is_recorded(
    tmp_path, checkin, stop, stamped
) -> None:
    """``turn_stats`` stamps the thread when a check-in turn lands on the model; an
    ordinary turn, and a check-in that timed out, stamp nothing."""
    from dashboard_approval_helpers import (
        _async_iter,
        _make_slot,
        _make_state,
        _patch_stats,
    )

    from kiro_crew.dashboard.chat import _run_chat

    state, client = _make_state(tmp_path)
    from kiro_crew.providers.base import EVENT_COMPLETE, LLMEvent

    done = LLMEvent(kind=EVENT_COMPLETE, stop_reason=stop)
    client.stream = MagicMock(side_effect=lambda *a, **k: _async_iter([done]))
    client.context_usage_pct = MagicMock(return_value=0.0)
    client._client = client
    client.last_prompt_stats = None
    slot = _make_slot()
    with _patch_stats():
        await asyncio.wait_for(_run_chat(state, slot, "hello", _goal_checkin=checkin), 60)
    assert (slot.key in heartbeat_gate._REACHED) is stamped
