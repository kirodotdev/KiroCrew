"""Crewmate heartbeat: the fourth check-in, which wakes the crewmate to work on its own.

What these tests pin (RFC "Crewmate heartbeat"):

* the switch is off by default, and a record written before it reads as off at
  the default 60-minute interval;
* the interval is one of 10, 30, 60, 120 or 240 minutes, and its cron
  expression follows the clock's marks;
* optional active hours narrow that expression's hours, and the whole day
  (the default) leaves it as it was;
* the switch keeps exactly one gateway schedule of its own, hidden from the
  Schedule page and replaced when the interval changes;
* only the owner's route and an applied card write it: the crewmate's
  ``set_check_ins`` becomes a card and writes nothing;
* a wake is one hidden gateway turn in the crewmate's thread with the same skips
  as the other check-ins, and that turn may end quietly with ``nothing_to_do``.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from guide_route_helpers import DashboardTurn, FakeState
from member_goals_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    ORDINARY,
    PROPOSE,
    _call,
    _owner,
    _owner_ok,
    _quiet_sel,
    _reminder_state,
    _schedules,
    _seed,
    _slug,
    _thread,
)

from kiro_crew import member_goals, member_goals_hours
from kiro_crew.dashboard import goal_reminder, mate_welcome
from kiro_crew.dashboard import session_directive_apply as directive_apply

# ── the record ──


def test_the_heartbeat_is_off_by_default_and_an_older_record_reads_as_off() -> None:
    _seed()
    slug = _slug(ORDINARY)
    assert member_goals.empty_record()["schedules"]["heartbeat"] is False
    path = member_goals.member_goals_path(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    old = {
        "member": ORDINARY,
        "slug": slug,
        "goals": [{"id": "g0000000a", "text": "Ship"}],
        "schedules": {"time": "09:00", "daily": True, "weekly": False, "monthly": False},
    }
    path.write_text(json.dumps(old), encoding="utf-8")
    sched = member_goals.read_goals(slug, ORDINARY)["schedules"]
    assert (sched["daily"], sched["heartbeat"], sched["interval"]) == (True, False, 60)


def test_a_stored_interval_outside_the_list_reads_as_the_default() -> None:
    _seed()
    slug = _slug(ORDINARY)
    path = member_goals.member_goals_path(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"member": ORDINARY, "slug": slug, "schedules": {"heartbeat": True, "interval": 7}}
    path.write_text(json.dumps(rec), encoding="utf-8")
    assert member_goals.read_goals(slug, ORDINARY)["schedules"]["interval"] == 60


@pytest.mark.parametrize("interval", [0, 15, 45, 300, True, "30", 30.0])
def test_an_interval_outside_the_list_is_refused(interval: Any) -> None:
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    with pytest.raises(member_goals.GoalError) as exc:
        member_goals.set_schedules(slug, ORDINARY, {"interval": interval})
    assert exc.value.code == "invalid_interval"


def test_the_heartbeat_needs_a_goal_and_removing_the_last_goal_turns_it_off() -> None:
    _seed()
    slug = _slug(ORDINARY)
    with pytest.raises(member_goals.GoalError) as exc:
        member_goals.set_schedules(slug, ORDINARY, {"heartbeat": True})
    assert exc.value.code == "no_goal"
    added = member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    member_goals.set_schedules(slug, ORDINARY, {"heartbeat": True, "interval": 30})
    member_goals.remove_goal(slug, ORDINARY, added["goal_id"])
    sched = member_goals.read_goals(slug, ORDINARY)["schedules"]
    assert (sched["heartbeat"], sched["interval"]) == (False, 30)


@pytest.mark.parametrize(
    ("interval", "expr"),
    [
        (10, "*/10 * * * *"),
        (30, "*/30 * * * *"),
        (60, "0 * * * *"),
        (120, "0 */2 * * *"),
        (240, "0 */4 * * *"),
    ],
)
def test_each_interval_has_its_cron_expression(interval: int, expr: str) -> None:
    sched = {**member_goals.default_schedules(), "interval": interval}
    assert goal_reminder.cron_expr_for(member_goals.CADENCE_HEARTBEAT, sched) == expr


def test_every_interval_has_an_expression() -> None:
    assert set(goal_reminder._HEARTBEAT_FIELDS) == set(member_goals.HEARTBEAT_INTERVALS)


@pytest.mark.parametrize(
    ("interval", "hours", "expr"),
    [
        (30, (8, 20), "*/30 8-19 * * *"),
        (60, (8, 20), "0 8-19 * * *"),
        (120, (9, 20), "0 9-19/2 * * *"),
        (240, (8, 9), "0 8-8/4 * * *"),
    ],
)
def test_active_hours_narrow_the_heartbeats_hours(
    interval: int, hours: tuple[int, int], expr: str
) -> None:
    sched = {
        **member_goals.default_schedules(),
        "interval": interval,
        "active_from": hours[0],
        "active_to": hours[1],
    }
    assert goal_reminder.cron_expr_for(member_goals.CADENCE_HEARTBEAT, sched) == expr


@pytest.mark.parametrize(
    "changes",
    [
        {"active_from": 20, "active_to": 8},
        {"active_from": 8, "active_to": 8},
        {"active_to": 0},
        {"active_from": 24},
        {"active_from": True},
        {"active_to": "20"},
        {"active_from": 8.0},
    ],
)
def test_active_hours_that_make_no_window_are_refused(changes: dict[str, Any]) -> None:
    _seed()
    slug = _slug(ORDINARY)
    member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    with pytest.raises(member_goals.GoalError) as exc:
        member_goals.set_schedules(slug, ORDINARY, changes)
    assert exc.value.code == "invalid_active_hours"
    sched = member_goals.read_goals(slug, ORDINARY)["schedules"]
    assert (sched["active_from"], sched["active_to"]) == member_goals_hours.ACTIVE_HOURS_ALL_DAY


def test_the_daily_bound_counts_only_the_wakes_inside_the_window() -> None:
    """One number everywhere: the card's bound is the one its schedule fires."""
    from kiro_crew import change_card_catalog_plans as plans

    assert [member_goals.wakes_per_day(m) for m in member_goals.HEARTBEAT_INTERVALS] == [
        144,
        48,
        24,
        12,
        6,
    ]
    assert member_goals.wakes_per_day(60, [8, 20]) == 12
    assert member_goals.wakes_per_day(30, [8, 20]) == 24
    # A window whose hours do not divide by the interval still names every wake.
    assert member_goals.wakes_per_day(120, [9, 20]) == 6
    # Anything that is not a window is the whole day.
    for hours in (None, [20, 8], [0, 24], (8,), "8-20"):
        assert member_goals.wakes_per_day(60, hours) == 24
    assert plans._check_in_value("interval", 60, [8, 20]) == "Every 1 hr (up to 12 runs a day)"
    assert plans._check_in_value("interval", 60) == "Every 1 hr (up to 24 runs a day)"


def test_the_window_is_no_conflict_for_a_check_ins_card() -> None:
    """The card reads the window for its bound; moving it is not a card conflict.

    An Apply or an Undo compares the whole snapshot, so a window the user moved
    on the Schedules tab meanwhile — a field this card cannot set — would refuse
    the card for good, and a card stored before the window existed would never
    undo.
    """
    from kiro_crew import change_card_catalog as cards
    from kiro_crew.dashboard import change_cards_readers as readers

    kind = cards.KIND_CREWMATE_CHECK_INS
    shown = {"slug": "scout", "schedules": {"heartbeat": True, "interval": 60}}
    assert not readers.undo_snapshot_changed(
        kind, {**shown, "heartbeat_hours": [8, 20]}, {**shown, "heartbeat_hours": [0, 24]}
    )
    # A snapshot stored before the window existed carries no key at all.
    assert not readers.undo_snapshot_changed(kind, {**shown, "heartbeat_hours": [8, 20]}, shown)
    # A field the card does set is still a conflict.
    assert readers.undo_snapshot_changed(
        kind,
        {**shown, "schedules": {"heartbeat": True, "interval": 120}},
        {**shown, "heartbeat_hours": [8, 20]},
    )


def test_the_wake_prompt_names_the_window_only_when_there_is_one() -> None:
    rec = member_goals.empty_record()
    assert goal_reminder.active_hours_line(rec) == ""
    rec["schedules"].update({"active_from": 8, "active_to": 20})
    assert goal_reminder.active_hours_line(rec) == " between 08:00 and 20:00"


def test_a_stored_window_that_is_not_one_reads_as_the_whole_day() -> None:
    _seed()
    slug = _slug(ORDINARY)
    path = member_goals.member_goals_path(slug)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {"member": ORDINARY, "slug": slug, "schedules": {"active_from": 20, "active_to": 8}}
    path.write_text(json.dumps(rec), encoding="utf-8")
    sched = member_goals.read_goals(slug, ORDINARY)["schedules"]
    assert (sched["active_from"], sched["active_to"]) == member_goals_hours.ACTIVE_HOURS_ALL_DAY


# ── the owner's route and its schedule ──


def test_the_switch_keeps_one_schedule_replaced_when_its_interval_changes(tmp_path: Path) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    _owner(state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship"})
    status, body = _owner(
        state, "PUT", base + "/schedules", {"member": ORDINARY, "heartbeat": True}
    )
    assert status == 200, body
    assert (body["schedules"]["heartbeat"], body["schedules"]["interval"]) == (True, 60)
    (first,) = _schedules(state, slug, "heartbeat")
    assert first.schedule.cron_expr == "0 * * * *"
    assert first.managed_by == f"goal-heartbeat:{slug}"
    assert goal_reminder.is_reminder_job(first)
    status, body = _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "interval": 120})
    assert status == 200, body
    (second,) = _schedules(state, slug, "heartbeat")
    assert second.schedule.cron_expr == "0 */2 * * *" and second.id != first.id
    status, body = _owner(
        state, "PUT", base + "/schedules", {"member": ORDINARY, "heartbeat": False}
    )
    assert status == 200 and body["schedules"]["heartbeat"] is False
    assert _schedules(state, slug, "heartbeat") == []


def test_the_route_keeps_the_heartbeat_inside_its_active_hours(tmp_path: Path) -> None:
    from datetime import datetime, timezone

    from kiro_crew.cron_service.schedule import compute_next_run_ts

    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    _owner(state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship"})
    window = {"heartbeat": True, "timezone": "UTC", "active_from": 8, "active_to": 20}
    status, body = _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, **window})
    assert status == 200, body
    assert (body["schedules"]["active_from"], body["schedules"]["active_to"]) == (8, 20)
    (job,) = _schedules(state, slug, "heartbeat")
    assert job.schedule.cron_expr == "0 8-19 * * *"
    late = datetime(2026, 11, 13, 23, 0, tzinfo=timezone.utc).timestamp()
    morning = datetime(2026, 11, 14, 8, 0, tzinfo=timezone.utc).timestamp()
    assert compute_next_run_ts(job, late) == morning
    status, body = _owner(
        state, "PUT", base + "/schedules", {"member": ORDINARY, "active_from": 21}
    )
    assert (status, body["code"]) == (400, "invalid_active_hours")
    assert [j.id for j in _schedules(state, slug, "heartbeat")] == [job.id]


def test_the_route_refuses_an_interval_outside_the_list(tmp_path: Path) -> None:
    _seed()
    slug = _slug(ORDINARY)
    state = _reminder_state(tmp_path)
    base = f"/api/members/{slug}/goals"
    _owner(state, "PUT", base + "/long-term", {"member": ORDINARY, "long_term": "Ship"})
    status, body = _owner(state, "PUT", base + "/schedules", {"member": ORDINARY, "interval": 45})
    assert (status, body["code"]) == (400, "invalid_interval")


# ── the crewmate proposes, the user decides ──


def test_the_crewmates_set_check_ins_with_a_heartbeat_is_a_card_and_writes_nothing(
    _floor_monkeypatch,
) -> None:
    from aiohttp import web

    from kiro_crew.dashboard.handlers import change_cards as card_routes

    seen: list[dict] = []

    async def capture(_request, _slot_key, _sk, *, kind, params, reason):
        seen.append({"kind": kind, "params": params})
        return web.json_response({"ok": True})

    _floor_monkeypatch.setattr(card_routes, "propose_for_caller", capture)
    _seed()
    slug = _slug(ORDINARY)
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    member_goals.set_goal(slug, ORDINARY, "Ship", by="user")
    params = {"heartbeat": True, "interval": 30}
    status, body = _call(state, PROPOSE, {"request": "check_ins", "params": params}, slot.key)
    assert status == 200, body
    assert seen == [{"kind": "crewmate.check_ins", "params": {"member": ORDINARY, **params}}]
    assert member_goals.read_goals(slug, ORDINARY)["schedules"]["heartbeat"] is False


def test_the_tool_schema_offers_the_heartbeat_and_its_intervals() -> None:
    from kiro_crew import mcp_mate

    (tool,) = [t for t in mcp_mate._list_tools() if t["name"] == "set_check_ins"]
    props = tool["inputSchema"]["properties"]
    assert props["heartbeat"] == {"type": "boolean"}
    assert props["interval"]["enum"] == list(member_goals.HEARTBEAT_INTERVALS)


# ── a wake ──


def _armed(state: FakeState, *, user_sent: bool = False) -> tuple[str, Any]:
    _seed()
    slug = _slug(ORDINARY)
    slot = _thread(state, ORDINARY, user_sent=user_sent)
    slot.task = None
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals.set_key_results(slug, ORDINARY, [{"text": "pages reviewed", "target": "40"}])
    member_goals.set_schedules(slug, ORDINARY, {"heartbeat": True, "interval": 60})
    return slug, slot


class _Job:
    def __init__(self, slug: str) -> None:
        self.managed_by = goal_reminder.managed_key(slug, member_goals.CADENCE_HEARTBEAT)


@pytest.mark.parametrize("has_tools", [True, False])
def test_a_wake_is_one_hidden_turn_whose_handoff_follows_the_session_tools(
    _floor_monkeypatch, has_tools: bool
) -> None:
    state = FakeState()
    slug, slot = _armed(state)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: has_tools)
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    ((args, kwargs),) = sent
    assert args[1] is slot and kwargs == {
        "human_seen": False,
        "mirror_reply_only": True,
        "sound_automation": True,
        "goal_checkin": True,
    }
    prompt = args[2]
    assert prompt.startswith("[Heartbeat]")
    assert "Keep docs current" in prompt and "pages reviewed" in prompt
    assert "nothing_to_do" in prompt and "[OPTIONS:" in prompt
    assert ("session_create" in prompt) is has_tools
    # The worker's report wakes the thread, so the wake does not poll it.
    assert ("[Worker report]" in prompt) is has_tools
    # The next wake is the patrol, whichever hand-off applies: a heartbeat turn
    # cannot arm a monitor loop.
    assert "next heartbeat is the patrol" in prompt and "monitor loop" in prompt
    # Naming a template or leaving the agent out are both the crewmate's call.
    assert "agent out" not in prompt and "template" not in prompt
    for word in ("must", "never", "exactly", "do not"):
        assert word not in prompt.lower()


@pytest.mark.parametrize("ledger", [True, False])
def test_a_ledger_bots_heartbeat_carries_its_needs_you_list(
    _floor_monkeypatch, ledger: bool
) -> None:
    from kiro_crew import member_mate_tools

    state = FakeState()
    slug, _slot = _armed(state)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: True)
    _floor_monkeypatch.setattr(member_mate_tools, "member_has_ledger_tools", lambda _m: ledger)
    _floor_monkeypatch.setattr(goal_reminder, "needs_you_for", lambda _k: "[needs you] LIST")
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    ((args, _kwargs),) = sent
    assert ("[needs you] LIST" in args[2]) is ledger


@pytest.mark.parametrize("mounted", [True, False])
def test_the_live_dispatch_mount_outranks_the_configured_answer(
    _floor_monkeypatch, mounted: bool
) -> None:
    from kiro_crew.dashboard import mate_thread_wakes

    state = FakeState()
    slug, _slot = _armed(state)
    sent: list[str] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda _s, _slot, prompt, **_k: sent.append(prompt)
    )
    # The configuration says the opposite of what the live session mounted.
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: not mounted)
    _floor_monkeypatch.setattr(mate_thread_wakes, "dispatch_mounted", lambda _st, _sl: mounted)
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert ("session_create" in sent[0]) is mounted


def test_with_the_ledger_a_heartbeat_handoff_is_a_tracked_item() -> None:
    rec = {"goals": [{"id": "g1", "text": "Keep docs current"}], "key_results": [], "schedules": {}}
    plain = goal_reminder.heartbeat_prompt(rec, has_session_tools=True)
    tracked = goal_reminder.heartbeat_prompt(rec, has_session_tools=True, ledger=True)
    assert "bind it to the item" not in plain
    order = [
        tracked.index(w)
        for w in ("item in your work ledger", "session_create", "bind it", "session_send")
    ]
    assert order == sorted(order)
    assert "[Worker report]" in tracked
    # Without the session tools the ledger changes nothing.
    assert goal_reminder.heartbeat_prompt(
        rec, has_session_tools=False, ledger=True
    ) == goal_reminder.heartbeat_prompt(rec, has_session_tools=False)
    for word in ("must", "never", "exactly", "do not"):
        assert word not in goal_reminder._HEARTBEAT_WORKERS_LEDGER.lower()


@pytest.mark.parametrize(
    ("ledger", "board_read", "kept_handoff"),
    [
        # The chat cannot record in the ledger: one piece per wake, and no note there.
        (False, True, goal_reminder._HEARTBEAT_ONE_PIECE + ". "),
        (False, False, goal_reminder._HEARTBEAT_ONE_PIECE + ". "),
        # It records and reads: the board read, then small steps with the note.
        (True, True, goal_reminder._HEARTBEAT_BOARD_READ + goal_reminder._HEARTBEAT_SMALL_STEPS),
        # It records and cannot read the board: small steps with the note, no board read.
        (True, False, goal_reminder._HEARTBEAT_SMALL_STEPS),
    ],
)
def test_a_thread_with_the_tools_and_no_handoff_is_asked_for_what_its_chat_can_do(
    ledger: bool, board_read: bool, kept_handoff: str
) -> None:
    rec = {"goals": [{"id": "g1", "text": "Keep docs current"}], "key_results": [], "schedules": {}}
    handed = goal_reminder.heartbeat_prompt(rec, has_session_tools=True, ledger=ledger)
    kept = goal_reminder.heartbeat_prompt(
        rec, has_session_tools=True, ledger=ledger, worker_handoff=False, board_read=board_read
    )
    for word in ("session_create", "session_send", "[Worker report]", "your worker"):
        assert word in handed and word not in kept
    # Only the hand-off changes.
    assert kept == handed.replace(goal_reminder._heartbeat_handoff(ledger), kept_handoff)
    assert "one piece per wake" in kept
    assert ("note in your work ledger where you stopped" in kept) is ledger
    assert (goal_reminder._HEARTBEAT_BOARD_READ in kept) is (ledger and board_read)
    assert ("work_ledger_read" in kept) is (ledger and board_read)
    # A thread without the session tools reads the same either way.
    assert goal_reminder.heartbeat_prompt(
        rec, has_session_tools=False, ledger=ledger, worker_handoff=False, board_read=board_read
    ) == goal_reminder.heartbeat_prompt(rec, has_session_tools=False, ledger=ledger)


def test_the_texts_every_other_thread_gets_keep_their_words() -> None:
    """The three hand-off texts a thread gets outside the no-hand-off path."""
    assert goal_reminder._HEARTBEAT_SMALL_STEPS == (
        "Long or heavy work goes in small steps, one piece per wake, so this thread "
        "stays free between them; note in your work ledger where you stopped, so the "
        "next wake picks it up from there. "
    )
    assert goal_reminder._HEARTBEAT_WORKERS_LEDGER.startswith(goal_reminder._HEARTBEAT_BOARD_READ)
    assert goal_reminder._heartbeat_handoff(True) == goal_reminder._HEARTBEAT_WORKERS_LEDGER
    assert goal_reminder._heartbeat_handoff(False) == goal_reminder._HEARTBEAT_WORKERS_V2
    # With a hand-off, what the chat can read chooses nothing.
    for ledger in (True, False):
        assert goal_reminder._heartbeat_handoff(
            ledger, True, False
        ) == goal_reminder._heartbeat_handoff(ledger)


@pytest.mark.parametrize(
    ("live", "configured", "answer", "handoff", "asked"),
    [
        (True, False, True, True, True),
        (True, False, False, False, True),
        (None, True, True, True, True),
        (None, True, False, False, True),
        # A thread without the tools is on small steps already: nothing is asked.
        (False, True, True, False, False),
        (None, False, True, False, False),
    ],
)
def test_a_wake_hands_off_only_where_the_answer_says_so(
    _floor_monkeypatch, live, configured: bool, answer: bool, handoff: bool, asked: bool
) -> None:
    from kiro_crew.dashboard import mate_thread_wakes

    state = FakeState()
    slug, _slot = _armed(state)
    sent: list[str] = []
    members: list[str] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda _s, _slot, prompt, **_k: sent.append(prompt)
    )
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: configured)
    _floor_monkeypatch.setattr(mate_thread_wakes, "dispatch_mounted", lambda _st, _sl: live)
    _floor_monkeypatch.setattr(
        goal_reminder, "member_worker_handoff", lambda m: members.append(m) or answer
    )
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert ("session_create" in sent[0]) is handoff
    assert ("one piece per wake" in sent[0]) is not handoff
    assert members == ([ORDINARY] if asked else [])


def test_a_wake_asks_for_the_bot_by_its_config_key_not_its_slug(_floor_monkeypatch) -> None:
    """The pin and the route are read under ``config.agents``, which the key names."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.dashboard import mate_thread_wakes

    _seed()
    cfg = KiroCrewConfig.load()
    cfg.agents[ORDINARY].member_id = "scout-7"
    cfg.save()
    slug = _slug(ORDINARY)
    assert slug == "scout-7" != ORDINARY
    state = FakeState()
    slot = _thread(state, ORDINARY, user_sent=False)
    slot.task = None
    member_goals.set_goal(slug, ORDINARY, "Keep docs current", by="user")
    member_goals.set_schedules(slug, ORDINARY, {"heartbeat": True, "interval": 60})
    asked: list[str] = []
    _floor_monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", lambda *_a, **_k: None)
    _floor_monkeypatch.setattr(mate_thread_wakes, "dispatch_mounted", lambda _st, _sl: True)
    _floor_monkeypatch.setattr(
        goal_reminder, "member_worker_handoff", lambda m: asked.append(m) or True
    )
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert asked == [ORDINARY]


#: Hosts by what a Strands Bot chat mounts there: the platform flag, whether the
#: gateway serves an agent socket, and the gateway's pid.
MOUNTING_HOSTS = {"linux": ("linux", True, 4242), "macos": ("macos", True, 2)}
PLAIN_HOSTS = {
    "windows": ("windows", False, 4242),
    "windows-with-a-socket": ("windows", True, 4242),
    "linux-no-socket": ("linux", False, 4242),
    "macos-no-socket": ("macos", False, 4242),
    "linux-gateway-is-pid-1": ("linux", True, 1),
    "linux-gateway-is-pid-0": ("linux", True, 0),
}
HOSTS = {**MOUNTING_HOSTS, **PLAIN_HOSTS}


def _host(patch, name: str) -> None:
    from kiro_crew import platform_compat
    from kiro_crew.dashboard import agent_ipc

    platform, socket, gateway_pid = HOSTS[name]
    for flag in ("windows", "macos", "linux"):
        patch.setattr(platform_compat, f"IS_{flag.upper()}", flag == platform)
    patch.setattr(agent_ipc, "agent_socket_bound", lambda: socket)
    patch.setattr(os, "getpid", lambda: gateway_pid)


def _routed(patch, stored: str):
    """The loaded config with every Bot's chat routed to *stored*, and the refusals asked."""
    from kiro_crew import mate_worker
    from kiro_crew.config.loader import KiroCrewConfig

    cfg = KiroCrewConfig.load()
    cfg.agent.member_acp_backend = stored
    patch.setattr(KiroCrewConfig, "load", staticmethod(lambda *_a, **_k: cfg))
    asked: list[tuple] = []
    real = mate_worker.worker_kit_backend_refusal

    def refusal(*args):
        asked.append(args)
        return real(*args)

    patch.setattr(mate_worker, "worker_kit_backend_refusal", refusal)
    return cfg, asked


@pytest.mark.parametrize("host", sorted(HOSTS))
def test_a_strands_bot_gets_no_handoff_where_its_chat_mounts_session_control(
    _floor_monkeypatch, host: str
) -> None:
    """Where the chat mounts, the Bot's own worker is asked for, and Strands refuses it.
    Where it does not mount, the hand-off is the one every backend has."""
    from kiro_crew import mate_worker
    from kiro_crew.agent_sdk.backends import member_dispatch_backends

    _seed()
    cfg, asked = _routed(_floor_monkeypatch, "strands")
    _host(_floor_monkeypatch, host)
    mounts = host in MOUNTING_HOSTS
    assert ("strands" in member_dispatch_backends()) is mounts
    assert mate_worker.crewmate_worker_backend(cfg, ORDINARY) == "strands"
    assert goal_reminder.member_worker_handoff(ORDINARY) is not mounts
    assert asked == ([("strands", cfg, ORDINARY)] if mounts else [])
    # A Bot pinned to a harness in the set hands off, whatever the others run on.
    cfg.agents[ORDINARY].acp_backend = "kas"
    assert goal_reminder.member_worker_handoff(ORDINARY) is True


@pytest.mark.parametrize("host", sorted(HOSTS))
@pytest.mark.parametrize(
    ("stored", "worker_refused"),
    [
        ("kas", False),
        ("claude", False),
        ("codex", False),
        ("pi", False),
        # In the set, with a worker session_create refuses.
        ("goose", True),
        ("opencode", True),
        ("mimocode", True),
        ("deepseek", True),
        # Outside the set, and no host mounts session control into their Bot chats.
        ("antigravity", True),
        ("copilot", True),
    ],
)
def test_every_other_backend_hands_off_and_is_not_asked(
    _floor_monkeypatch, host: str, stored: str, worker_refused: bool
) -> None:
    from kiro_crew import mate_worker

    _seed()
    cfg, asked = _routed(_floor_monkeypatch, stored)
    _host(_floor_monkeypatch, host)
    assert mate_worker.crewmate_worker_backend(cfg, ORDINARY) == stored
    assert goal_reminder.member_worker_handoff(ORDINARY) is True
    assert asked == []
    refusal = mate_worker.worker_kit_backend_refusal(stored, cfg, ORDINARY)
    assert (refusal is not None) is worker_refused


@pytest.mark.parametrize("refusal", [None, "a Bot's worker runs on its Bot's backend"])
def test_where_its_chat_mounts_a_strands_bot_hands_off_once_its_worker_can_start(
    _floor_monkeypatch, refusal
) -> None:
    from kiro_crew import mate_worker

    _seed()
    cfg, _asked = _routed(_floor_monkeypatch, "strands")
    _host(_floor_monkeypatch, "linux")
    asked: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_worker, "worker_kit_backend_refusal", lambda *a: asked.append(a) or refusal
    )
    assert goal_reminder.member_worker_handoff(ORDINARY) is (refusal is None)
    assert asked == [("strands", cfg, ORDINARY)]


@pytest.mark.parametrize(
    ("stored", "host", "record", "handoff"),
    [
        # Where the chat mounts, a Strands Bot is told of no worker, whatever the record.
        ("strands", "linux", True, False),
        ("strands", "macos", True, False),
        ("strands", "linux", None, False),
        ("strands", "linux", False, False),
        # Elsewhere a record that says "mounted" gets the hand-off every backend has.
        ("strands", "windows", True, True),
        ("strands", "windows-with-a-socket", True, True),
        ("strands", "linux-no-socket", True, True),
        ("strands", "linux-gateway-is-pid-1", True, True),
        ("antigravity", "linux", True, True),
        ("copilot", "linux", True, True),
        ("goose", "linux", True, True),
        ("goose", "linux", None, True),
        ("kas", "linux", None, True),
        # No record and no mount by the config: small steps, with nothing asked.
        ("strands", "linux-no-socket", None, False),
        ("antigravity", "linux", None, False),
    ],
)
def test_the_wake_of_a_bot_on_each_backend_and_host(
    _floor_monkeypatch, stored: str, host: str, record, handoff: bool
) -> None:
    """The real wake with the real answer: the config of now, the host, the record."""
    from kiro_crew.dashboard import mate_thread_wakes

    state = FakeState()
    slug, _slot = _armed(state)
    _routed(_floor_monkeypatch, stored)
    _host(_floor_monkeypatch, host)
    sent: list[str] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda _s, _slot, prompt, **_k: sent.append(prompt)
    )
    _floor_monkeypatch.setattr(mate_thread_wakes, "dispatch_mounted", lambda _st, _sl: record)
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert ("session_create" in sent[0]) is handoff
    assert ("one piece per wake" in sent[0]) is not handoff


@pytest.mark.parametrize(
    ("records", "reads", "note", "board"),
    [
        # A Bot whose own spec leaves the ledger out is not told to note anything there.
        (False, True, False, False),
        (False, False, False, False),
        # A Bot that records and cannot read the board is not told to read it.
        (True, False, True, False),
        (True, True, True, True),
    ],
)
def test_a_strands_bots_wake_asks_for_no_ledger_step_its_chat_lacks(
    _floor_monkeypatch, records: bool, reads: bool, note: bool, board: bool
) -> None:
    from kiro_crew import member_mate_tools
    from kiro_crew.dashboard import mate_thread_wakes

    state = FakeState()
    slug, _slot = _armed(state)
    _routed(_floor_monkeypatch, "strands")
    _host(_floor_monkeypatch, "linux")
    sent: list[str] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda _s, _slot, prompt, **_k: sent.append(prompt)
    )
    _floor_monkeypatch.setattr(mate_thread_wakes, "dispatch_mounted", lambda _st, _sl: True)
    _floor_monkeypatch.setattr(member_mate_tools, "member_has_ledger_tools", lambda _m: records)
    _floor_monkeypatch.setattr(member_mate_tools, "member_can_read_ledger", lambda _m: reads)
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert "session_create" not in sent[0]
    assert "one piece per wake" in sent[0]
    assert ("note in your work ledger where you stopped" in sent[0]) is note
    assert (goal_reminder._HEARTBEAT_BOARD_READ in sent[0]) is board


@pytest.mark.parametrize(
    ("stored", "host", "record", "records", "asked"),
    [
        # Asked only where it chooses a text: the tools, no hand-off, and the ledger.
        ("strands", "linux", True, True, True),
        ("strands", "linux", None, True, True),
        ("strands", "linux", True, False, False),
        ("strands", "linux", False, True, False),
        ("strands", "windows", True, True, False),
        ("goose", "linux", True, True, False),
        ("kas", "linux", None, True, False),
    ],
)
def test_the_board_read_answer_is_asked_only_on_the_no_handoff_path(
    _floor_monkeypatch, stored: str, host: str, record, records: bool, asked: bool
) -> None:
    from kiro_crew import member_mate_tools
    from kiro_crew.dashboard import mate_thread_wakes

    state = FakeState()
    slug, _slot = _armed(state)
    _routed(_floor_monkeypatch, stored)
    _host(_floor_monkeypatch, host)
    members: list[str] = []
    _floor_monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", lambda *_a, **_k: None)
    _floor_monkeypatch.setattr(mate_thread_wakes, "dispatch_mounted", lambda _st, _sl: record)
    _floor_monkeypatch.setattr(member_mate_tools, "member_has_ledger_tools", lambda _m: records)
    _floor_monkeypatch.setattr(
        member_mate_tools, "member_can_read_ledger", lambda m: members.append(m) or False
    )
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert members == ([ORDINARY] if asked else [])


def test_the_board_read_answer_reads_the_chats_own_spec(_floor_monkeypatch) -> None:
    from types import SimpleNamespace

    from kiro_crew import member_mate_tools
    from kiro_crew.config import loader

    spec: dict[str, Any] = {
        "mcpServers": {"kirocrew-work": {"command": "x"}},
        "tools": ["@kirocrew-work"],
    }
    cfg = SimpleNamespace(agents={"Atlas": SimpleNamespace(kiro_agent="", workspace="")})
    _floor_monkeypatch.setattr(loader.KiroCrewConfig, "load", staticmethod(lambda: cfg))
    _floor_monkeypatch.setattr(member_mate_tools, "_chat_spec", lambda _b: spec)
    assert member_mate_tools.member_can_read_ledger("Atlas") is True
    assert member_mate_tools.spec_has_ledger_tools(spec) is True
    # The chat records and cannot read: the state the board read is withheld for.
    spec["excludedTools"] = ["@kirocrew-work/work_ledger_read"]
    assert member_mate_tools.member_can_read_ledger("Atlas") is False
    assert member_mate_tools.spec_has_ledger_tools(spec) is True
    del spec["excludedTools"]
    spec["tools"] = ["@kirocrew-work/work_ledger_record"]
    assert member_mate_tools.member_can_read_ledger("Atlas") is False
    assert member_mate_tools.member_can_read_ledger("Nobody") is False

    def boom(_binding):
        raise OSError("unreadable")

    _floor_monkeypatch.setattr(member_mate_tools, "_chat_spec", boom)
    assert member_mate_tools.member_can_read_ledger("Atlas") is False


@pytest.mark.parametrize("error", [RuntimeError, OSError, TypeError, ValueError, KeyError])
def test_an_unreadable_worker_answer_keeps_the_handoff(_floor_monkeypatch, error) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    def boom(*_a: Any, **_k: Any) -> Any:
        raise error("no config")

    _floor_monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(boom))
    assert goal_reminder.member_worker_handoff(ORDINARY) is True


def test_a_wake_skips_like_the_other_check_ins(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, slot = _armed(state)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: True)
    slot.task = DashboardTurn()  # type: ignore[assignment]
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "skipped: the Bot is busy"
    slot.task = None
    member_goals.set_schedules(slug, ORDINARY, {"heartbeat": False})
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "skipped: switch off or no goal"
    assert sent == []


def test_a_wake_runs_the_pages_refresh_scripts_even_when_the_bot_is_busy(
    _floor_monkeypatch,
) -> None:
    from kiro_crew.dashboard import page_refresh

    state = FakeState()
    slug, slot = _armed(state)
    state.crons = object()  # type: ignore[attr-defined]
    ran: list[tuple] = []

    async def run(crons: Any, s: str, m: str) -> int:
        ran.append((crons, s, m))
        return 1

    _floor_monkeypatch.setattr(page_refresh, "run_page_refresh", run)
    _floor_monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", lambda *a, **k: None)
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: True)
    slot.task = DashboardTurn()  # type: ignore[assignment]
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "skipped: the Bot is busy"
    assert ran == [(state.crons, slug, ORDINARY)]  # type: ignore[attr-defined]
    # A switched-off heartbeat runs nothing.
    slot.task = None
    member_goals.set_schedules(slug, ORDINARY, {"heartbeat": False})
    asyncio.run(goal_reminder.fire(state, _Job(slug)))
    assert len(ran) == 1


def test_a_wakes_summaries_read_the_slot_the_page_reads(_floor_monkeypatch) -> None:
    from kiro_crew.dashboard import page_refresh, page_summaries
    from kiro_crew.dashboard.handlers import member_dashboard

    state = FakeState()
    slug, _slot = _armed(state)
    scheduled: list[str] = []

    async def run(*_a: Any) -> int:
        return 0

    _floor_monkeypatch.setattr(page_refresh, "run_page_refresh", run)
    _floor_monkeypatch.setattr(
        page_summaries, "schedule", lambda _st, _slug, _m, slot: scheduled.append(slot)
    )
    # The page's own derivation names another slot than the DM binding's key.
    _floor_monkeypatch.setattr(member_dashboard, "_dashboard_slot", lambda _m, _s: "page-slot")
    _floor_monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", lambda *a, **k: None)
    asyncio.run(goal_reminder.fire(state, _Job(slug)))
    assert scheduled == ["page-slot"]


def test_a_turn_that_starts_during_the_tools_check_skips_the_wake(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, slot = _armed(state)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )

    def busy_meanwhile(_member: str) -> bool:
        slot.task = DashboardTurn()  # type: ignore[assignment]
        return True

    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", busy_meanwhile)
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "skipped: the Bot is busy"
    assert sent == []


def test_the_session_tools_check_answers_false_when_it_cannot_tell(_floor_monkeypatch) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no config")

    # The class's own loader, not a name on the context facade: a facade rebind of an
    # owner-defined name would not reach the owner (test_context_composition_contract).
    _floor_monkeypatch.setattr(KiroCrewConfig, "load", staticmethod(boom))
    assert goal_reminder.member_has_session_tools(ORDINARY) is False


@pytest.mark.parametrize(
    ("can_dispatch", "disabled", "expected"),
    [(True, False, True), (True, True, False), (False, False, False)],
)
def test_the_session_tools_check_is_the_context_builders_member_backend_answer(
    _floor_monkeypatch, can_dispatch: bool, disabled: bool, expected: bool
) -> None:
    # The same answer the context builder gives a member turn without live
    # session evidence (the configured member backend mounts session control),
    # narrowed by the user switching kirocrew-dashboard off.
    import kiro_crew.acp.session_mcp as session_mcp
    import kiro_crew.context as context_mod

    _seed()
    _floor_monkeypatch.setattr(
        context_mod, "_member_backend_can_dispatch", lambda cfg=None, crew="": can_dispatch
    )
    _floor_monkeypatch.setattr(
        session_mcp, "session_mcp_server_is_disabled", lambda *_a, **_k: disabled
    )
    assert goal_reminder.member_has_session_tools(ORDINARY) is expected


# ── the quiet end ──


def test_a_hidden_turn_carries_no_person_so_nothing_to_do_ends_it(_floor_monkeypatch) -> None:
    """``dispatch_hidden_turn`` opens the turn as the gateway, which the quiet end admits."""
    import kiro_crew.dashboard.chat as chat_mod
    import kiro_crew.dashboard.chat_handlers as chat_handlers
    import kiro_crew.dashboard.turn_dispatch as turn_dispatch

    seen: dict[str, Any] = {}

    def fake_run_chat(_state: Any, _slot: Any, _prompt: str, **kwargs: Any) -> str:
        seen.update(kwargs)
        return "turn"

    _floor_monkeypatch.setattr(chat_mod, "_run_chat", fake_run_chat)
    _floor_monkeypatch.setattr(chat_handlers, "_sweep_stale_permissions", lambda _slot: None)
    _floor_monkeypatch.setattr(turn_dispatch, "spawn_guarded_turn", lambda _s, _slot, c: c)

    class State:
        def run_background_turn(self, _slot: Any, coro: Any) -> Any:
            return coro

        def push_slots_update(self) -> None:
            return None

    class Slot:
        key = "member-dm:scout"

    mate_welcome.dispatch_hidden_turn(State(), Slot(), "[Heartbeat] ...", human_seen=False)
    assert seen["_turn_actor"] == "gateway"
    # Any other hidden turn mirrors as before; the Heartbeat's stamp reaches the turn.
    assert seen["_mirror_reply_only"] is False
    assert seen["_sound_automation"] is None
    mate_welcome.dispatch_hidden_turn(
        State(),
        Slot(),
        "[Heartbeat] ...",
        human_seen=False,
        mirror_reply_only=True,
        sound_automation=True,
    )
    assert seen["_mirror_reply_only"] is True
    assert seen["_sound_automation"] is True
    flags = {
        "producer_is_user_facing": bool(seen.get("_directive_user_origin")),
        "producer_is_self_wake": bool(seen.get("_directive_self_wake")),
        "producer_is_channel": bool(seen.get("_directive_channel_origin")),
    }
    assert flags == dict.fromkeys(flags, False)
    outcome = directive_apply._nothing_to_do({"note": "heartbeat: nothing to move"}, **flags)
    assert outcome.ends_turn is True


# ── cost: the interval floor, the default and a stopping gateway ──


def test_the_ten_minute_floor_is_opt_in_and_the_default_stays_hourly() -> None:
    # Each wake pays for the crewmate's whole context with no warm prompt cache
    # (RFC "Crewmate heartbeat", Cost and cache), so the default stays hourly and
    # nothing wakes more often than every 10 minutes, and only for a user who
    # picks it: a record with no interval, or one off the list, reads as hourly.
    assert min(member_goals.HEARTBEAT_INTERVALS) == 10
    assert member_goals.is_heartbeat_interval(10)
    assert not member_goals.is_heartbeat_interval(5)
    assert member_goals.DEFAULT_HEARTBEAT_INTERVAL == 60
    assert member_goals.default_schedules()["interval"] == 60
    assert goal_reminder.heartbeat_interval({}) == 60
    assert goal_reminder.heartbeat_interval({"interval": 5}) == 60
    assert goal_reminder.heartbeat_interval({"interval": 10}) == 10


def test_a_wake_while_the_gateway_is_stopping_starts_no_turn(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, _slot = _armed(state)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    reads: list[str] = []
    _floor_monkeypatch.setattr(
        goal_reminder, "member_has_session_tools", lambda m: reads.append(m) or False
    )
    _floor_monkeypatch.setattr(goal_reminder, "gateway_stopping", lambda: True)
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == goal_reminder.STOPPING_SKIP
    # The cron timer already stops firing on shutdown, so the one check sits
    # after the wake's reads: they run, and no turn starts.
    assert sent == [] and reads == [ORDINARY]


def test_a_stop_that_begins_during_the_wakes_reads_skips_it(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, _slot = _armed(state)
    sent: list[tuple] = []
    stopping = [False]
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )

    def stop_meanwhile(_member: str) -> bool:
        stopping[0] = True
        return False

    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", stop_meanwhile)
    _floor_monkeypatch.setattr(goal_reminder, "gateway_stopping", lambda: stopping[0])
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == goal_reminder.STOPPING_SKIP
    assert sent == []


def test_a_wake_while_a_monitor_loop_drives_the_thread_starts_no_turn(_floor_monkeypatch) -> None:
    import kiro_crew.autonudge as autonudge
    from kiro_crew import ledger_wake

    state = FakeState()
    slug, slot = _armed(state)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: False)
    svc = object()
    _floor_monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    asked: list[tuple] = []
    looping = [True]

    def worker_loop_will_fire(service: Any, key: str) -> bool:
        asked.append((service, key))
        return looping[0]

    # The work ledger's own answer, asked about this thread with the live service.
    _floor_monkeypatch.setattr(ledger_wake, "worker_loop_will_fire", worker_loop_will_fire)
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == goal_reminder.LOOP_SKIP
    assert sent == [] and asked == [(svc, slot.key)]
    looping[0] = False
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert len(sent) == 1


def test_a_wake_while_the_patrol_waits_on_a_person_starts_a_turn(_floor_monkeypatch) -> None:
    import kiro_crew.autonudge as autonudge
    from kiro_crew import ledger_wake
    from kiro_crew.autonudge_service.model import NudgeLoop

    state = FakeState()
    slug, slot = _armed(state)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: False)
    # The thread's patrol: bound to the bare slot key, active, with budget left, held
    # because every open item waits on a person (``_holds_for_person_wait`` set
    # ``waiting_on_person`` after each item's ask record matched its fingerprint).
    patrol = NudgeLoop(
        id="loop-patrol",
        slot_key=slot.key,
        message="patrol",
        max_cycles=10,
        waiting_on_person=True,
    )

    class _Loops:
        def get_by_slot(self, key: str) -> NudgeLoop | None:
            return patrol if key == slot.key else None

    svc = _Loops()
    _floor_monkeypatch.setattr(autonudge, "get_instance", lambda: svc)
    # The ledger's liveness answer is unchanged: the held patrol still loops, so its
    # worker's stall wake stays suppressed and the crew row keeps reading it as work.
    assert ledger_wake.worker_looping(svc, slot.key) is True
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert len(sent) == 1
    patrol.waiting_on_person = False
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == goal_reminder.LOOP_SKIP
    assert len(sent) == 1


def test_a_running_gateway_is_not_stopping() -> None:
    # The real process-wide event, read inside a loop as the cron callback reads it.
    async def read() -> bool:
        return goal_reminder.gateway_stopping()

    assert asyncio.run(read()) is False


# ── the wake prompt ──


def _wake_prompt(state: FakeState, slug: str, _floor_monkeypatch) -> str:
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: False)
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    ((args, _kwargs),) = sent
    return args[2]


def test_a_wake_prompt_leaves_met_milestones_a_next_step(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, _slot = _armed(state)
    prompt = _wake_prompt(state, slug, _floor_monkeypatch)
    # Met milestones leave work that needs no one: proposing the next ones is
    # the crewmate's own tool, not a reason to idle.
    assert "set_key_results" in prompt
    assert "a push, a merge, a release" in prompt
    # On main the crewmate does its own work; nothing names a worker of its own.
    assert "your worker" not in prompt and "[Worker report]" not in prompt
    assert "a wake every 1 hr " in prompt


class _Cards:
    """A card store holding *cards* for every thread."""

    def __init__(self, cards: list[dict[str, Any]]) -> None:
        self.cards = cards

    async def warm(self) -> None:
        return None

    def pending(self, _slot_key: str) -> list[dict[str, Any]]:
        return self.cards


def test_a_waiting_milestones_card_keeps_the_wake_from_proposing_another(
    _floor_monkeypatch,
) -> None:
    from kiro_crew.dashboard import change_cards

    state = FakeState()
    slug, _slot = _armed(state)
    waiting = [{"kind": "crewmate.key_results", "status": "pending"}]
    applying = [{"kind": "crewmate.key_results", "status": "applying"}]
    for cards in (waiting, applying):
        _floor_monkeypatch.setattr(change_cards, "card_store_for", lambda _s, c=cards: _Cards(c))
        prompt = _wake_prompt(state, slug, _floor_monkeypatch)
        assert "set_key_results" not in prompt
        assert goal_reminder._HEARTBEAT_MILESTONES_WAITING in prompt
    # A finished card, another kind of card, or none: new milestones are a next step.
    finished = [{"kind": "crewmate.key_results", "status": "cancelled"}]
    other = [{"kind": "crewmate.goal", "status": "pending"}]
    for cards in (finished, other, []):
        _floor_monkeypatch.setattr(change_cards, "card_store_for", lambda _s, c=cards: _Cards(c))
        prompt = _wake_prompt(state, slug, _floor_monkeypatch)
        assert goal_reminder._HEARTBEAT_NEW_MILESTONES in prompt
        assert goal_reminder._HEARTBEAT_MILESTONES_WAITING not in prompt


def test_an_unreadable_card_store_counts_as_no_waiting_card(_floor_monkeypatch) -> None:
    from kiro_crew.dashboard import change_cards

    def boom(_s: Any) -> Any:
        raise RuntimeError("no store")

    _floor_monkeypatch.setattr(change_cards, "card_store_for", boom)
    assert asyncio.run(goal_reminder.milestones_card_waiting(FakeState(), "member-dm:x")) is False


def test_a_wake_that_cannot_move_anything_ends_at_once(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, _slot = _armed(state)
    prompt = _wake_prompt(state, slug, _floor_monkeypatch)
    # The turn's text shows in the chat like any reply, so the first ask after
    # the goals is the silent end, before the wake's own work.
    line = (
        "When nothing above can move forward, call nothing_to_do at once, with no text before it."
    )
    assert line in prompt
    assert prompt.index(line) < prompt.index("This is your heartbeat")


# ── a wake into an unloaded thread ──


def _unloaded(state: FakeState, _floor_monkeypatch, *, builds: bool) -> tuple[str, Any, list]:
    """An armed crewmate whose thread no slot holds, as after a restart."""
    from kiro_crew.dashboard import chat_persistence, slot_queue_repository

    slug, slot = _armed(state)
    state._slots.pop(slot.key)
    loads: list[tuple[str, bool]] = []

    async def rehydrate(st: Any, key: str, *, adopt_closed: bool = False, **_k: Any) -> Any:
        loads.append((key, adopt_closed))
        if not builds:
            return None
        st._slots[key] = slot
        return slot

    _floor_monkeypatch.setattr(chat_persistence, "rehydrate_slot_from_history_async", rehydrate)
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: False)

    async def drain(st: Any) -> None:
        loads.append(("drain", st is state))

    _floor_monkeypatch.setattr(slot_queue_repository, "drain_restored_parked_sends", drain)
    return slug, slot, loads


def test_a_wake_loads_an_unloaded_thread_and_starts_one_turn(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, slot, loads = _unloaded(state, _floor_monkeypatch, builds=True)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    # Loaded once, from its transcript, adopting a closed DM thread (the
    # heartbeat switch stops a wake, not the tab), then the parked-send pass runs.
    assert loads == [(slot.key, True), ("drain", True)]
    ((args, kwargs),) = sent
    assert args[1] is slot and kwargs == {
        "human_seen": False,
        "mirror_reply_only": True,
        "sound_automation": True,
        "goal_checkin": True,
    }
    assert args[2].startswith("[Heartbeat]")
    # The next wake finds the thread loaded and loads nothing.
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert len(loads) == 2 and len(sent) == 2


def test_a_wake_whose_thread_cannot_be_loaded_says_so(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, slot, loads = _unloaded(state, _floor_monkeypatch, builds=False)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == goal_reminder.UNLOADABLE_SKIP
    assert loads == [(slot.key, True)] and sent == []


def test_a_loaded_thread_that_is_busy_still_skips(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, slot, _loads = _unloaded(state, _floor_monkeypatch, builds=True)
    slot.task = DashboardTurn()  # type: ignore[assignment]
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "skipped: the Bot is busy"
    assert sent == []


@pytest.mark.parametrize("closer", ["user", "idle-sweep"])
def test_a_closed_mate_thread_is_reloaded_and_woken(_floor_monkeypatch, closer: str) -> None:
    """A mate's heartbeat always wakes the mate: a ✕ or an idle sweep does not stop it."""
    from kiro_crew.dashboard.channel_slots import note_slot_closed

    state = FakeState()
    slug, slot, loads = _unloaded(state, _floor_monkeypatch, builds=True)
    # Both closers go through the same close path, which records this tombstone.
    note_slot_closed(state, slot.key)  # type: ignore[arg-type]
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert loads[0] == (slot.key, True)
    ((args, _kwargs),) = sent
    assert args[1] is slot


def test_only_a_mate_dm_key_adopts_a_closed_thread(_floor_monkeypatch) -> None:
    """Any other thread keeps the restore's close-stays-closed rule."""
    from kiro_crew.dashboard import chat_persistence

    state = FakeState()
    seen: list[bool] = []

    async def rehydrate(_st: Any, _key: str, *, adopt_closed: bool = False, **_k: Any) -> Any:
        seen.append(adopt_closed)
        return None

    _floor_monkeypatch.setattr(chat_persistence, "rehydrate_slot_from_history_async", rehydrate)
    assert asyncio.run(goal_reminder._load_thread(state, "chat-1-1")) == (
        goal_reminder.UNLOADABLE_SKIP
    )
    assert seen == [False]


def test_a_stopping_gateway_loads_no_thread(_floor_monkeypatch) -> None:
    state = FakeState()
    slug, _slot, loads = _unloaded(state, _floor_monkeypatch, builds=True)
    _floor_monkeypatch.setattr(goal_reminder, "gateway_stopping", lambda: True)
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == goal_reminder.STOPPING_SKIP
    assert loads == []


def test_a_wake_while_the_bot_is_paused_skips_and_owes_nothing(
    _floor_monkeypatch, tmp_path
) -> None:
    from crew_pause_store import isolate_pause_store

    from kiro_crew import crew_pause

    isolate_pause_store(_floor_monkeypatch, tmp_path / "crew-pause.json")
    state = FakeState()
    slug, slot = _armed(state)
    sent: list[tuple] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k))
    )
    _floor_monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: True)
    crew_pause.pause(slot.key, [], [])
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "skipped: the Bot is paused"
    assert sent == []
    # Resume runs nothing that was skipped; the next wake starts its own turn.
    crew_pause.resume(slot.key)
    assert crew_pause.record(slot.key) is None and sent == []
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"


def test_a_heartbeat_waiting_for_sign_in_still_runs_the_page_refresh(monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace

    from kiro_crew.dashboard import goal_reminder, page_refresh

    ran: list[tuple[str, str]] = []

    async def target(_state, _job):
        return goal_reminder.member_goals.CADENCE_HEARTBEAT, "ada-bot", "ada", {}, {}

    async def refresh(_crons, slug, member):
        ran.append((slug, member))
        return 1

    monkeypatch.setattr(goal_reminder, "_check_in_target", target)
    monkeypatch.setattr(page_refresh, "run_page_refresh", refresh)
    asyncio.run(
        goal_reminder.refresh_without_wake(SimpleNamespace(crons=None), SimpleNamespace(id="hb"))
    )
    assert ran == [("ada-bot", "ada")]


# --- A queued message on an idle thread ---------------------------------------

_HELD = {"id": "held", "content": "restored card", "_restored_from_disk": True}
_SENDABLE = {"id": "q1", "content": "[Cron notification]"}


def _queue_wake(monkeypatch: Any, queue: list[dict[str, Any]]) -> tuple[FakeState, str, Any, list]:
    """An armed heartbeat whose thread holds *queue*; dispatches are recorded."""
    state = FakeState()
    slug, slot = _armed(state)
    slot._queue.extend(dict(item) for item in queue)
    sent: list[tuple] = []
    monkeypatch.setattr(mate_welcome, "dispatch_hidden_turn", lambda *a, **k: sent.append((a, k)))
    monkeypatch.setattr(goal_reminder, "member_has_session_tools", lambda _m: True)
    return state, slug, slot, sent


def test_a_held_restored_card_alone_does_not_make_the_bot_busy(_floor_monkeypatch) -> None:
    """A card that waits for a person is no work coming: the wake starts its turn."""
    state, slug, slot, sent = _queue_wake(_floor_monkeypatch, [_HELD])
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert len(sent) == 1
    assert [item["id"] for item in slot._queue] == ["held"]


@pytest.mark.parametrize(
    "queue", [[_SENDABLE], [_HELD, _SENDABLE]], ids=["sendable", "held-then-sendable"]
)
def test_a_sendable_entry_on_an_idle_thread_is_named_and_not_called_busy(
    _floor_monkeypatch, queue: list[dict[str, Any]]
) -> None:
    state, slug, _slot, sent = _queue_wake(_floor_monkeypatch, queue)
    outcome = asyncio.run(goal_reminder.fire(state, _Job(slug)))
    assert outcome == "skipped: the Bot's queued messages wait to run"
    assert sent == []


@pytest.mark.parametrize("busy", ["turn", "reserved"])
def test_a_running_or_reserved_thread_with_a_queue_still_skips_as_busy(
    _floor_monkeypatch, busy: str
) -> None:
    state, slug, slot, sent = _queue_wake(_floor_monkeypatch, [_HELD, _SENDABLE])
    if busy == "turn":
        slot.task = DashboardTurn()  # type: ignore[assignment]
    else:
        slot._turn_admission_reserved = True
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "skipped: the Bot is busy"
    assert sent == []


def test_a_thread_wake_waits_for_sendable_entries_and_not_for_held_cards() -> None:
    """Worker reports and the other thread wakes read the same queue rule."""
    from kiro_crew.dashboard import mate_thread_wakes

    state = FakeState()
    _slug, slot = _armed(state)
    assert mate_thread_wakes._idle(slot)
    slot._queue.append(dict(_HELD))
    assert mate_thread_wakes._idle(slot)
    slot._queue.append(dict(_SENDABLE))
    assert not mate_thread_wakes._idle(slot)


@pytest.mark.parametrize(
    "tools,mirrored,started,said",
    [
        (True, False, True, True),
        (True, False, False, True),
        (False, False, True, False),
        (True, True, True, False),
    ],
)
def test_a_wake_carries_the_upgrade_hint_and_notes_it_only_once_started(
    _floor_monkeypatch, tools: bool, mirrored: bool, started: bool, said: bool
) -> None:
    """The hint rides the Heartbeat (no wake or model call of its own), only for a Bot
    whose chat has the page tools and whose reply no Slack thread or DM mirrors (the
    question is the owner's), and is noted only for a wake that began."""
    from kiro_crew import member_mate_tools
    from kiro_crew.dashboard import mate_thread_wakes, page_upgrade

    _floor_monkeypatch.setattr(mate_thread_wakes, "_mirrored", lambda _s, _sl: mirrored)

    state = FakeState()
    slug, _slot = _armed(state)
    sent: list[str] = []
    noted: list[tuple[str, int]] = []
    _floor_monkeypatch.setattr(
        mate_welcome, "dispatch_hidden_turn", lambda *a, **_k: sent.append(a[2]) or started
    )
    _floor_monkeypatch.setattr(goal_reminder, "_page_tools_on", lambda: True)
    _floor_monkeypatch.setattr(member_mate_tools, "member_has_page_tools", lambda _m: tools)
    _floor_monkeypatch.setattr(page_upgrade, "note_for", lambda _s: ("[Dashboard upgrade] X", 7))
    _floor_monkeypatch.setattr(page_upgrade, "mark_noted", lambda s, v: noted.append((s, v)))
    assert asyncio.run(goal_reminder.fire(state, _Job(slug))) == "started"
    assert ("[Dashboard upgrade] X" in sent[0]) is said
    assert noted == ([(slug, 7)] if said and started else [])
