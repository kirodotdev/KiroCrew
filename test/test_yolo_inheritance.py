"""A chat's own YOLO keeps the sessions it created on Trust for as long as it lives."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from dashboard_approval_helpers import _make_slot, _make_state, _set_stream
from session_control_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _agent_resolves,
    _enabled_fixture,
    _fresh_create_budget,
    _fresh_stop_windows,
    _key,
    _slot,
)
from test_approval_inheritance import _create, _set_mode
from test_approval_inheritance import state as plain_state  # noqa: F401 -- a fixture
from test_chat_yolo import home  # noqa: F401 -- a fixture
from test_grant_answers import _run_owner_turn, _scripted_gate, _stream
from test_kas_background_jobs_grant_end import _move_to_background

from kiro_crew import platform_compat
from kiro_crew.agent_sdk import background_tasks as bt
from kiro_crew.dashboard import background_tasks as dash_bt
from kiro_crew.dashboard import chat_trust_restart, chat_yolo
from kiro_crew.dashboard import server as srv
from kiro_crew.dashboard import session_control as sc
from kiro_crew.dashboard import yolo_inheritance
from kiro_crew.dashboard.approval_posture import lend_trust, trust_carries
from kiro_crew.dashboard.card_send import card_turn
from kiro_crew.dashboard.chat_handlers import sync_session_policies
from kiro_crew.dashboard.chat_turn.tool_approval import _slot_is_trusted
from kiro_crew.dashboard.deny_override import note_turn_opener
from kiro_crew.shared_crew import preview
from kiro_crew.testing.wait import async_wait_until


@pytest.fixture
def state(home, plain_state):  # noqa: F811 -- the imported fixtures
    chat_yolo.restore_at_boot()
    assert chat_yolo.set_available(True)
    return plain_state


def _policy_of(state, slot) -> str:
    writes = state.sessions.set_approval_policy.call_args_list
    return [c.args[1] for c in writes if c.args[0] == _key(slot)][-1]


def test_yolo_on_a_conductor_answers_its_workers_and_stops_their_cards(state):
    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    grandchild = _create(state, worker)
    stranger = _slot(state, "chat-other")
    waking = _create(state, conductor)  # on a job's wake, after another chat wrote in it
    waking._turn_kas_wake_sid, waking._wake_foreign_wrote = "sid", True
    loop = asyncio.new_event_loop()
    fut, held = loop.create_future(), loop.create_future()
    for slot, card in ((worker, fut), (waking, held)):
        row = slot.append("permission", "Shell", '{"request_id": "r"}')
        slot.register_approval("r", card, row)
    _set_mode(state, conductor.key, "yolo")
    loop.close()
    assert fut.result() == "approved" and not held.done()
    assert dash_bt._swept_chat(state, (worker.key, "r")) == _key(worker)  # its job is YOLO's
    assert _slot_is_trusted(worker) and _slot_is_trusted(grandchild)
    assert not _slot_is_trusted(stranger)
    assert _policy_of(state, worker) == "auto"  # its own sub-agents follow
    # Trust, not YOLO and not the owner's own: a deny-rule override card still asks.
    assert not chat_yolo.live(_key(worker))
    assert worker._trust_owner_set is False


@pytest.mark.parametrize("how", ["create", "fork"])
def test_a_session_made_while_yolo_is_on_is_born_on_trust(state, how):
    conductor = _slot(state, "chat-root")
    conductor.append("user", "hello", "msg")
    _set_mode(state, conductor.key, "yolo")
    if how == "create":
        child = _create(state, conductor)
    else:
        fork = sc.fork_session(state, caller_session_key=_key(conductor), source=conductor.key)
        child = state.get_slot(asyncio.run(fork)["target"])
    below = _create(state, child)
    assert _slot_is_trusted(child) and _slot_is_trusted(below)
    # A workflow or remote worker it starts gets no lasting copy.
    assert not trust_carries(child)
    chat_yolo.end(_key(conductor))
    assert not _slot_is_trusted(child) and not _slot_is_trusted(below)


def test_the_workers_trust_ends_with_a_lapsed_yolo(state, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(platform_compat, "deadline_now", lambda: now[0])
    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    worker._trust_reads = True
    _set_mode(state, conductor.key, "yolo")
    assert _slot_is_trusted(worker) and not chat_yolo.refuses_auto(_key(worker))
    now[0] += 3601  # the grant's hour is over
    assert chat_yolo.refuses_auto(_key(worker))  # its stored "auto" starts no spawn meanwhile
    assert not _slot_is_trusted(worker)
    assert worker._trust_reads is True  # back on what it held
    yolo_inheritance.drop_ended(state)
    sync_session_policies(state)
    assert worker._trust_held is False and _policy_of(state, worker) == ""


@pytest.mark.asyncio
async def test_a_job_lent_trust_approved_stops_when_the_last_yolo_ends(
    state, tmp_path, monkeypatch
):
    gateway, client = _make_state(tmp_path, context_builder=_scripted_gate([]))
    worker = _make_slot()
    for session in ("dashboard:near", "dashboard:far"):
        assert chat_yolo.arm(session, session)
        lend_trust(worker, session)
    events = _stream("make")
    events[0].tool_call_id = "c"
    _set_stream(client, events)
    await _run_owner_turn(gateway, worker)
    stopped: list[str] = []
    monkeypatch.setattr(dash_bt, "crew_stop", lambda _s, _i, job, *_: stopped.append(job.id))
    bt.STORE.add_global_listener(dash_bt._on_any_change(gateway))
    _move_to_background("job", "c", _key(worker))
    chat_yolo.end("dashboard:near")
    dash_bt._on_chat_yolo_change(gateway)
    assert stopped == []
    chat_yolo.end("dashboard:far")
    dash_bt._on_chat_yolo_change(gateway)
    assert stopped == ["job"]


@pytest.mark.parametrize("mode", ["normal", "trust_reads"])
def test_a_workers_own_mode_and_an_unproven_child_are_left_alone(state, mode):
    conductor = _slot(state, "chat-root")
    chosen = _create(state, conductor)
    below = _create(state, chosen)
    _set_mode(state, conductor.key, "yolo")
    _set_mode(state, chosen.key, mode)  # the person's own choice for it, and what is below it
    assert chat_yolo.live(_key(conductor)) and not _slot_is_trusted(below)
    assert below._trust_reads is (mode == "trust_reads")
    claimer = _slot(state, "chat-claimer")
    claimer._created_by = conductor.key  # as an editable metadata line would set it
    claimer._posture_inherited = True
    _set_mode(state, conductor.key, "yolo")
    assert not _slot_is_trusted(chosen) and not _slot_is_trusted(claimer)
    chosen._posture_inherited = True  # as a restart's metadata restore sets it
    kept = chat_trust_restart.HeldMode(chosen.key, mode, _key(chosen), True, own_pick=True)
    state._chat_trust_picks = set()
    assert chat_trust_restart._restore_kept(state, chosen, kept)
    _set_mode(state, conductor.key, "yolo")
    assert not _slot_is_trusted(chosen)


@pytest.mark.parametrize("before", ["normal", "trust", "yolo"])
@pytest.mark.parametrize("above", ["normal", "trust_reads", "trust", "yolo"])
def test_a_pick_further_up_keeps_what_a_workers_own_yolo_lent(state, before, above):
    conductor = _slot(state, "chat-root")
    worker = _create(state, conductor)
    grandchild = _create(state, worker)
    _set_mode(state, conductor.key, before)
    _set_mode(state, worker.key, "yolo")
    born = _create(state, worker)
    _set_mode(state, conductor.key, above)
    if above == "yolo":
        chat_yolo.end(_key(conductor))
        yolo_inheritance.drop_ended(state)
    assert _slot_is_trusted(grandchild) and _slot_is_trusted(born)
    chat_yolo.end(_key(worker))  # then each holds what the conductor's pick left it
    stands = above == "trust" or (above == "yolo" and before == "trust")
    for slot in (worker, grandchild, born):
        assert _slot_is_trusted(slot) is stands
        assert slot._trust_reads is (above == "trust_reads")


def test_a_turn_yolo_does_not_reach_creates_an_asking_session(state, monkeypatch):
    conductor = _slot(state, "chat-root")
    _set_mode(state, conductor.key, "yolo")
    worker = _create(state, conductor)
    worker._turn_admission_reserved = True  # running
    note_turn_opener(worker, "user", False, creator_sent=True)  # the conductor's own send
    assert _slot_is_trusted(_create(state, worker))
    with monkeypatch.context() as shared:  # a teammate can arm the loop that opens a turn
        shared.setattr(preview, "preview_enabled", lambda: True)
        note_turn_opener(worker, "autonudge", False)
        assert not _slot_is_trusted(_create(state, worker))
    with card_turn(_key(worker)), card_turn(_key(conductor)):  # words a page chose
        assert not _slot_is_trusted(_create(state, worker))
        assert not _slot_is_trusted(_create(state, conductor))
    worker._turn_channel_origin = conductor._turn_channel_origin = True
    assert not _slot_is_trusted(_create(state, worker))
    assert not _slot_is_trusted(_create(state, conductor))
    worker._turn_channel_origin = False
    note_turn_opener(worker, "cron", False)
    assert _slot_is_trusted(worker) and not _slot_is_trusted(_create(state, worker))


@pytest.mark.asyncio
async def test_the_boot_raises_no_worker_and_clears_a_lent_trust_when_it_ends(state, monkeypatch):
    monkeypatch.setattr(srv.cautious_boot, "pause_before", AsyncMock(return_value=None))
    monkeypatch.setattr(srv.chat, "restore_open_slots_async", AsyncMock(return_value=0))
    monkeypatch.setattr(srv.chat, "restore_recent_sessions_async", AsyncMock(return_value=0))
    monkeypatch.setattr(srv.slot_retention, "idle_slot_sweep_loop", AsyncMock())
    conductor = _slot(state, "chat-root")
    created = await sc.create_session(state, caller_session_key=_key(conductor))
    worker = state.get_slot(created["target"])
    assert chat_yolo.arm(_key(conductor), conductor.key)
    dashboard = SimpleNamespace(restore_window_minutes=30, restore_sessions=True)
    dashboard.idle_slot_sweep_days, dashboard.surface_channel_sessions = 0, False
    await srv._restore_dashboard_sessions(state, SimpleNamespace(dashboard=dashboard))
    assert not _slot_is_trusted(worker)  # a cron's turn may have made it
    monkeypatch.setattr(yolo_inheritance, "sel", MagicMock(side_effect=OSError))
    assert yolo_inheritance.hand_down(state, conductor, str) == [worker]  # audit or not
    chat_yolo.end(_key(conductor))
    await async_wait_until(lambda: worker._trust_held is False)
    assert _policy_of(state, worker) == ""
