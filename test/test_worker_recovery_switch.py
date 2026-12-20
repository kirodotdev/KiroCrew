"""``work_ledger.auto_resume``: the switch for the unattended resume of a worker turn.

On (the default) a dispatched worker's dead turn is carried on by
``dashboard/worker_recovery.py``. Off, it ends as it does for a person's chat: the
dead-turn bell rings and the turn waits for a person's Resume, which still works; and
the item gets one ``blocked`` report that names the death (a failed start is reported
``blocked`` by its setup report), so the conductor reads it from its ledger. A turn
that had not begun (the pre-token throttle retry) is re-sent either way. The switch is
read when the death is handled, so it needs no restart, and a resume already scheduled
when it goes off is announced at its next fire, never sent.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
import work_ledger_helpers
from test_worker_recovery import (
    _bound_item,
    _counting_harness,
    _parked,
    _patch_ring,
    _Slot,
    _turn,
)
from work_ledger_helpers import CONDUCTOR, WORKER

from kiro_crew import work_ledger as wl
from kiro_crew.dashboard import setup_failure_report as sfr
from kiro_crew.dashboard import worker_recovery as wr

#: The runtime fabric's own behaviour (``conftest_limits_on``).
pytestmark = pytest.mark.usefixtures("runtime_fabric_on")

_isolated_home = work_ledger_helpers._isolated_home


@pytest.fixture
def switch(monkeypatch) -> dict[str, bool]:
    """The switch, flipped by the test; read through ``auto_resume_on`` each time."""
    state = {"on": True}
    monkeypatch.setattr(wr, "auto_resume_on", lambda: state["on"])
    return state


def _dead(monkeypatch, turn: Any, note: str) -> list[asyncio.Task[Any]]:
    from kiro_crew.dashboard.chat_turn import turn_reply_seams as seams

    tracked: list[asyncio.Task[Any]] = []
    monkeypatch.setattr(wr, "_track", lambda _s, task: tracked.append(task))
    seams._notify_turn_died(turn, note)
    return tracked


def _why_on(path: Any, live: Any, config: Any) -> str:
    """Everything the read could have seen, named once at the failure (no second try)."""
    import threading

    def read(fn: Any) -> str:
        try:
            return repr(fn())
        except Exception as exc:  # noqa: BLE001 - shown, not raised
            return f"raised {exc!r}"

    return (
        f"config.json={read(lambda: path.read_text(encoding='utf-8'))} "
        f"stat={read(path.stat)} "
        f"fresh load={read(lambda: config.load().work_ledger.auto_resume)} "
        f"adopted={read(lambda: live.adopted().work_ledger.auto_resume)} "
        f"snapshot={read(live.snapshot)} "
        f"threads={sorted(t.name for t in threading.enumerate())}"
    )


def test_an_unreadable_switch_keeps_resume_on_and_says_so(monkeypatch, caplog) -> None:
    import logging

    from kiro_crew.config import live

    def broken() -> Any:
        raise OSError("config unreadable")

    monkeypatch.setattr(live, "adopted", broken)
    with caplog.at_level(logging.WARNING, logger=wr.logger.name):
        assert wr.auto_resume_on() is True
    warned = [r for r in caplog.records if r.name == wr.logger.name]
    assert len(warned) == 1 and warned[0].exc_info and "config unreadable" in caplog.text


def test_the_setting_is_read_from_config_each_time(monkeypatch) -> None:
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig, config_dir

    monkeypatch.setattr(live, "snapshot", lambda: None)
    assert wr.auto_resume_on() is True  # the default
    path = config_dir() / "config.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"work_ledger": {"auto_resume": False}}), encoding="utf-8")
    assert KiroCrewConfig.load().work_ledger.auto_resume is False
    answer = wr.auto_resume_on()
    assert answer is False, _why_on(path, live, KiroCrewConfig)
    path.write_text(json.dumps({"work_ledger": {"auto_resume": True}}), encoding="utf-8")
    assert wr.auto_resume_on() is True  # no restart


def _off_death(monkeypatch, note: str) -> tuple[list[str], list[str], Any]:
    """A begun worker turn dies live with the switch off: (bells, reports, recovery)."""
    rec, _resumed, filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    turn = _turn(WORKER, state=rec.state)

    async def main() -> None:
        for task in _dead(monkeypatch, turn, note):
            await task

    asyncio.run(main())
    return rung, filed, wr.recovery(rec.state)


def test_off_a_begun_turn_rings_reports_and_nothing_is_scheduled(monkeypatch, switch) -> None:
    item_id = _bound_item()
    switch["on"] = False
    rung, filed, rec = _off_death(monkeypatch, "chat_stopped_connection_dropped")
    assert rung == ["chat_stopped_connection_dropped"] and not (rec.due or _parked(rec))
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert filed == [item.summary] and item.status == "blocked" and item.reason is None
    assert item.summary.startswith(wr.STOPPED_PREFIX) and wr.WHY["runtime_died"] in item.summary


def test_off_a_signed_out_worker_rings_as_a_persons_chat(monkeypatch, switch) -> None:
    item_id = _bound_item()
    switch["on"] = False
    rung, filed, rec = _off_death(monkeypatch, "chat_stopped_signed_out")
    assert rung == ["chat_stopped_signed_out"] and not _parked(rec)
    assert filed and wr.WHY["signed_out"] in wl.read_work_item(CONDUCTOR, item_id).summary


def test_off_a_failed_start_is_reported_blocked_at_once(monkeypatch, switch) -> None:
    _bound_item()
    switch["on"] = False
    seen: list[str] = []

    async def fake_record(state: Any, key: str, text: str) -> str:
        seen.append(text)
        return ""

    monkeypatch.setattr(sfr, "record_setup_failure", fake_record)

    async def main() -> None:
        sfr.note_turn_failure(
            _turn(WORKER, client=None, died_notice="chat_stopped_error"), "MCP timeout"
        )
        await asyncio.gather(*list(sfr._IN_FLIGHT))

    asyncio.run(main())
    assert seen == ["MCP timeout"]


class _ChatSlot(_Slot):
    """A worker's chat that takes the sign-in arm's error row."""

    __slots__ = ()

    def append(self, role: str, content: str, *_a: Any, meta: Any = None, **_kw: Any) -> None:
        self.messages.append({"role": role, "content": content, "meta": meta or {}})


def stub_sign_in_arm_helpers(monkeypatch) -> None:
    """Everything the sign-in arm does besides deciding the death: queue, row, Slack.

    The turn owners run on ``chat_runner``'s globals (``chat_turn.compose``), so the
    names are replaced there.
    """
    from kiro_crew.dashboard import chat_runner

    async def nothing(*_a: Any, **_kw: Any) -> None:
        return None

    # Each name literal: the composition contract scans these patches by name.
    monkeypatch.setattr(chat_runner, "_requeue_auth_retry", nothing)
    monkeypatch.setattr(chat_runner, "_persist_partial_reply", nothing)
    monkeypatch.setattr(chat_runner, "_deliver_linked_slack_message", nothing)
    monkeypatch.setattr(chat_runner, "mark_signout_retained", lambda *_a, **_k: None)
    monkeypatch.setattr(chat_runner, "_mark_kiro_signed_out", lambda *_a, **_k: None)
    monkeypatch.setattr(chat_runner, "_prompt_hooks_ran", lambda *_a, **_k: False)
    monkeypatch.setattr(chat_runner, "_terminal_error_meta", lambda *_a, **_k: {})


def cold_start_turn(state: Any) -> SimpleNamespace:
    """A bound worker's turn whose session claim raised: it never got a ``client``."""
    return _turn(
        WORKER,
        state=state,
        slot=_ChatSlot("chat-w"),
        client=None,
        sessions=None,
        died_notice=None,
        _current_message="do the task",
        _synthetic_payload=None,
        _synthetic_recovery_turn=False,
        _turn_actor=None,
        _message_without_merge_cards="do the task",
        _queued_entries=[],
        _consumed_reported=False,
        _current_recovery_provenance=None,
        _current_replay_message=None,
        _incoming_message=None,
        _directive_user_origin=None,
        _mirror_echo_posted=False,
        _prompt_on_channel=False,
        _attachment_meta=None,
        _prompt_depth=0,
        _message_is_typed=False,
    )


def _signed_out_start(monkeypatch) -> tuple[list[str], list[str], Any]:
    """The real sign-in arm, then the real dead-turn bell: (bells, reports, recovery)."""
    from kiro_crew.acp.transport_errors import AcpAuthRequired
    from kiro_crew.dashboard import chat_runner

    rec, _resumed, filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    stub_sign_in_arm_helpers(monkeypatch)
    turn = cold_start_turn(rec.state)

    async def main() -> None:
        await chat_runner._on_auth_required(turn, AcpAuthRequired("Not signed in."))
        assert turn.died_notice == "chat_stopped_signed_out"
        # The dead turn's own task, not the schedule's loop it may start.
        for task in list(_dead(monkeypatch, turn, turn.died_notice)):
            await task
        await asyncio.gather(*list(sfr._IN_FLIGHT))
        if (loop := wr.recovery(rec.state).task) is not None:
            loop.cancel()

    asyncio.run(main())
    return rung, filed, wr.recovery(rec.state)


def test_off_a_start_that_meets_a_sign_out_is_reported_blocked_at_once(monkeypatch, switch) -> None:
    item_id = _bound_item()
    switch["on"] = False
    rung, filed, rec = _signed_out_start(monkeypatch)
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item.status == "blocked", f"item left {item.status!r}; reports filed: {filed}"
    assert filed == [item.summary] and item.summary.startswith(sfr._PREFIX)
    assert "Not signed in." in item.summary
    assert rung == ["chat_stopped_signed_out"] and not _parked(rec)


def test_on_a_start_that_meets_a_sign_out_is_parked_not_reported(monkeypatch, switch) -> None:
    item_id = _bound_item()
    rung, filed, rec = _signed_out_start(monkeypatch)
    assert filed == [] and wl.read_work_item(CONDUCTOR, item_id).status != "blocked"
    assert "chat-w" in _parked(rec) and len(rung) == 1


@pytest.mark.parametrize("reason", ["restart", "runtime_died", "signed_out"])
def test_a_resume_due_when_the_switch_goes_off_is_announced_not_sent(
    monkeypatch, switch, reason
) -> None:
    """The replay after a restart, a scheduled retry and a parked signed-out worker all
    fire ``_resume``; with the switch off by then, none runs, the bell rings and the
    item gets one ``blocked`` report naming the death."""
    item_id = _bound_item()
    rec, resumed, filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    worker = rec.state._slots["w"]
    if reason == "signed_out":
        worker = SimpleNamespace(
            key=worker.key, running=False, messages=[], _queue=[{"kind": "", "content": "x"}]
        )
        worker._last_turn_auth_required = True
        rec.state._slots["w"] = worker
    switch["on"] = False
    asyncio.run(rec._resume("w", reason, ""))
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert resumed == [] and filed == [item.summary] and len(rung) == 1
    assert item.status == "blocked" and wr.WHY[reason] in item.summary
    assert "w" not in rec.due and "w" not in _parked(rec)
    if reason == "signed_out":
        assert worker._queue and worker._last_turn_auth_required is True


def test_flipped_between_two_deaths_without_a_restart(monkeypatch, switch) -> None:
    _bound_item()
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    conductor = _Slot(CONDUCTOR.split(":")[-1])
    state = SimpleNamespace(_slots={"c": conductor})

    async def die() -> None:
        tracked = _dead(monkeypatch, _turn(WORKER, state=state), "chat_stopped_error")
        if tracked:
            await tracked[0]  # the dead turn's own task, not the schedule's loop

    asyncio.run(die())
    rec = wr.recovery(state)
    if rec.task:
        rec.task.cancel()
    assert "chat-w" in rec.due and rung == []
    rec.due.clear()
    switch["on"] = False
    asyncio.run(die())
    assert "chat-w" not in rec.due and rung == ["chat_stopped_error"]


def test_off_a_turn_that_had_not_begun_is_still_resent(monkeypatch, switch) -> None:
    """The pre-token throttle retry is held and then started, as with the switch on."""
    from kiro_crew.dashboard import chat_handlers as ch

    _bound_item()
    switch["on"] = False
    monkeypatch.setattr(wr, "_track", lambda *_a: None)
    started: list[str] = []

    async def start_next(_state: Any, slot: Any) -> None:
        started.append(slot.key)

    monkeypatch.setattr(ch, "_start_next_queued_turn", start_next)
    turn = _turn(WORKER)
    turn.slot._queue.append({"kind": "synthetic_recovery", "content": "retry"})
    turn.state._slots = {turn.slot.key: turn.slot}
    turn.state.push_slots_update = lambda: None

    async def main() -> bool:
        held = await wr.hold_instead_of_sleep(turn, 0.0)
        rec = wr.recovery(turn.state)
        if rec.task:
            rec.task.cancel()
        await rec._release_hold(turn.slot.key)
        return held

    assert asyncio.run(main()) is True and started == [turn.slot.key]


def test_off_a_persons_resume_still_works(tmp_path, monkeypatch, switch) -> None:
    from unittest.mock import MagicMock

    from compaction_stop_declined_helpers import _dashboard_state

    from kiro_crew.dashboard import chat_handlers as ch
    from kiro_crew.dashboard.chat_api import continue_turn as ct

    _bound_item()
    switch["on"] = False
    state = _dashboard_state(tmp_path)
    slot = state.get_or_create_slot(WORKER)
    slot.append("user", "do the thing")
    started: list[str] = []

    async def start_next(_state: Any, s: Any) -> bool:
        started.append(s.key)
        return True

    for mod in (ch, ct):
        monkeypatch.setattr(mod, "_start_next_queued_turn", start_next, raising=False)
    monkeypatch.setattr("kiro_crew.dashboard.chat_handlers.sel", lambda: MagicMock())
    turn = SimpleNamespace(state=state, session_key=WORKER, slot=slot, client=object())
    monkeypatch.setattr(wr, "_track", lambda *_a: None)

    async def main() -> bool:
        taken = wr.takes_dead_turn(turn, "chat_stopped_connection_dropped")
        await ch.continue_slot_turn(state, slot, directive_user_origin=True)
        return taken

    assert asyncio.run(main()) is True  # taken: the recovery rings its bell and reports
    assert started == [slot.key]
    assert [e.get("kind") for e in slot._queue] == ["synthetic_recovery"]


def test_a_start_retry_fired_while_off_leaves_no_stale_hand_over(monkeypatch, switch) -> None:
    """On: a failed start is taken. Off when it fires: bell. On again: the next
    client-less death that nothing took rings its bell, never silence."""
    _bound_item()
    rec, resumed, _filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    setattr(rec.state, wr._ATTR, rec)  # the gateway's one recovery
    rec.starts_taken.add("w")
    switch["on"] = False
    asyncio.run(rec._resume("w", "start_failed", ""))
    assert resumed == [] and len(rung) == 1
    switch["on"] = True
    slot = SimpleNamespace(key="w")
    turn = SimpleNamespace(state=rec.state, session_key=WORKER, slot=slot, client=None)
    assert wr.takes_dead_turn(turn, "chat_stopped_connection_dropped") is False


def test_off_two_restarts_file_one_report_and_the_item_comes_back(monkeypatch, switch) -> None:
    """Row A2: off, each restart's replay rings the bell and sends nothing; only the
    first files the report. It is no recovery trace, spends no try and holds no
    ``wake_at``; on again, the next restart resumes at try 1; the worker's own report
    replaces it."""
    from datetime import timedelta

    from kiro_crew import work_ledger_rules as rules
    from kiro_crew.dashboard.worker_recovery import is_recovery_trace

    item_id = _bound_item()
    rec, resumed, filed = _counting_harness(monkeypatch)
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    switch["on"] = False
    asyncio.run(rec._resume("w", "restart", ""))
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))  # a second restart
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert resumed == [] and len(rung) == 2 and filed == [item.summary]
    assert not is_recovery_trace(item.summary) and item.wake_at is None
    assert wr.tries_spent(item.summary, blocked=True) == 0
    assert rules.quiet_since(item) == item.last_report_at
    said = wl.parse_stamp(item.last_report_at or "")  # the store's own clock
    assert said is not None
    later = said + timedelta(days=1)
    assert rules.is_stale(item, worker_running=False, now=later) is False  # the conductor's move
    switch["on"] = True
    asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    assert resumed == [WORKER.split(":")[-1]]
    assert wr.tries_spent(wl.read_work_item(CONDUCTOR, item_id).summary) == 1
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="finished")
    assert wl.read_work_item(CONDUCTOR, item_id).summary == "finished"


def test_off_a_gone_conductors_worker_gets_the_gone_report_once(monkeypatch, switch) -> None:
    item_id = _bound_item()
    rec, resumed, filed = _counting_harness(monkeypatch)
    del rec.state._slots["c"]
    rung: list[str] = []
    _patch_ring(monkeypatch, rung)
    switch["on"] = False
    for _restart in range(2):
        asyncio.run(wr._Recovery(rec.state)._resume("w", "restart", ""))
    assert resumed == [] and len(rung) == 2 and filed == [wr.GONE_CONDUCTOR_SUMMARY]
    assert wl.read_work_item(CONDUCTOR, item_id).summary == wr.GONE_CONDUCTOR_SUMMARY
