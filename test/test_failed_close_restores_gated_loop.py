"""A close that fails gives the tab back its gated loop as it was, gate and watch included.

``_close_slot`` retires the tab's auto-nudge loop before it pops the slot, and every
arm that refuses the close puts the loop back (``_restore_slot_nudge_loop``): "a
restored session with no clock is an abandoned unattended worker". A GATED prompt
loop carries a monitor beside ``gate=True`` (``monitor_start``'s default), so the
removal took the legacy branch (``is_structured_monitor_loop`` is False), yet the
restore must not read it as a structured monitor and must not re-arm it as a plain
ungated timer either.

A loop a trust record vouches for (``self_armed``, a Bot's ``default_patrol``) or an
approval hold stops (``approval_stalled``) takes exactly the old path: a re-add cannot
carry either, so one with a monitor is not given back. Every other re-add is
create-only, so a loop the slot holds when the restore runs (a removal that rolled
back, a newer arm) is kept, not overwritten.
"""

from __future__ import annotations

import pytest
from chat_test_helpers import _make_state

from kiro_crew import autonudge
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.dashboard import chat_handlers as handlers
from kiro_crew.monitoring.models import MonitorCreationSurface

NAME = "chat-1-1785"
PR = "https://github.com/acme/widgets/pull/42"


class _Req:
    def __init__(self, state, slot: str) -> None:
        self.app = {"state": state}
        self.match_info = {"slot": slot}
        self.query = {"incarnation": state._slots[slot]._dashboard_card_identity}

    def get(self, key: str, default: str = "") -> str:
        del key
        return default


def _state_with_slot(tmp_path):
    state = _make_state(tmp_path)
    slot = state.get_or_create_slot(NAME)
    slot.append("user", "watch the PR")
    slot.append("assistant", "watching")
    slot.drain()
    return state


async def _fail_close(tmp_path, monkeypatch, arm: str, during=None):
    """Drive the real close route through a close that fails, *during* the save."""
    state = _state_with_slot(tmp_path)

    async def _save(*_a, **_kw):
        if during is not None:
            await during()
        if arm == "raised":
            raise RuntimeError("history write failed")
        return False  # a retryable refusal: not a deletion, not a takeover

    monkeypatch.setattr(handlers, "save_slot_off_loop", _save)
    monkeypatch.setattr(handlers, "session_deletion_confirmed", lambda *_a: False)
    resp = await handlers.api_chat_slot_delete(_Req(state, NAME))
    assert resp.status == 500
    assert NAME in state._slots, "the tab did not come back"


def _subject(loop):
    return loop.monitor and (loop.monitor.kind, loop.monitor.target)


_RESTORED = {
    # A person's monitor_start watch: gated, with a judge brief and an inferred monitor.
    "pr-watch": dict(
        message=f"check {PR} until it is ready",
        idle_secs=300,
        gate=True,
        judge={"wake_when": "a review lands"},
        creation_surface=MonitorCreationSurface.CHANNEL,
    ),
    # Gated, but the message names no single subject, so no monitor is inferred.
    "gated-no-subject": dict(message="keep going on the task", idle_secs=300, gate=True),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["raised", "refused"])
@pytest.mark.parametrize("kind", sorted(_RESTORED))
async def test_a_failed_close_gives_back_the_gated_loop(tmp_path, monkeypatch, kind, arm):
    svc = AutoNudgeService(base_dir=tmp_path)
    monkeypatch.setattr(autonudge, "_INSTANCE", svc)
    try:
        before = await svc.add(NAME, **_RESTORED[kind])
        assert before.gate is True
        assert (before.monitor is None) is (kind == "gated-no-subject")

        await _fail_close(tmp_path, monkeypatch, arm)

        after = svc.get_by_slot(NAME)
        assert after is not None, "the tab came back with no loop"
        assert after.active
        assert after.gate is True, "the loop came back ungated: it fires on every tick"
        assert after.judge == before.judge
        assert _subject(after) == _subject(before)
        if before.monitor is not None:
            assert after.monitor.creation_surface is before.monitor.creation_surface
        assert after.self_armed is False and after.default_patrol is False
        assert (after.message, after.idle_secs) == (before.message, before.idle_secs)
        assert len(svc.list_all()) == 1, "one loop, not two"
    finally:
        svc.stop()


_KEPT_AS_BEFORE = {
    # A Bot's own monitor_start watch, vouched for by its self-arm record.
    "self-armed-pr-watch": dict(
        message=f"check {PR} until it is ready", idle_secs=300, gate=True, self_armed=True
    ),
    # A conductor's default work-ledger patrol, vouched for by its patrol record.
    "default-patrol": dict(
        message="Read your board.",
        idle_secs=300,
        gate=True,
        watch="work-ledger",
        default_patrol=True,
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["raised", "refused"])
@pytest.mark.parametrize("kind", sorted(_KEPT_AS_BEFORE))
async def test_a_failed_close_leaves_a_trust_record_loop_as_before(
    tmp_path, monkeypatch, kind, arm
):
    """Passes before and after the fix: no new restore path for these loops."""
    svc = AutoNudgeService(base_dir=tmp_path)
    monkeypatch.setattr(autonudge, "_INSTANCE", svc)
    try:
        before = await svc.add(NAME, **_KEPT_AS_BEFORE[kind])
        assert before.monitor is not None

        await _fail_close(tmp_path, monkeypatch, arm)

        assert svc.get_by_slot(NAME) is None
        assert svc.list_all() == []
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["raised", "refused"])
async def test_a_failed_close_does_not_lift_an_approval_hold(tmp_path, monkeypatch, arm):
    """Passes before and after the fix: a re-add would drop the hold, so none is made."""
    svc = AutoNudgeService(base_dir=tmp_path)
    monkeypatch.setattr(autonudge, "_INSTANCE", svc)
    try:
        before = await svc.add(NAME, **_RESTORED["pr-watch"])
        assert before.monitor is not None
        before.approval_stalled = True  # an approval went unanswered: every cycle is held

        await _fail_close(tmp_path, monkeypatch, arm)

        assert svc.get_by_slot(NAME) is None, "a held loop came back runnable"
        assert svc.list_all() == []
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("arm", ["raised", "refused"])
async def test_a_loop_armed_while_the_close_ran_is_not_overwritten(tmp_path, monkeypatch, arm):
    svc = AutoNudgeService(base_dir=tmp_path)
    monkeypatch.setattr(autonudge, "_INSTANCE", svc)
    try:
        await svc.add(NAME, "the old instruction", idle_secs=300)

        async def _newer_arm():
            await svc.add(NAME, "the newer instruction", idle_secs=120)

        await _fail_close(tmp_path, monkeypatch, arm, during=_newer_arm)

        after = svc.get_by_slot(NAME)
        assert after is not None
        assert after.message == "the newer instruction", "the restore overwrote a newer arm"
        assert len(svc.list_all()) == 1
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["plain", *sorted(_RESTORED)])
async def test_a_failed_retire_keeps_the_loop_it_rolled_back(tmp_path, monkeypatch, kind):
    """The rolled-back row stands; main swapped a monitor-less one for a fresh copy."""
    svc = AutoNudgeService(base_dir=tmp_path)
    monkeypatch.setattr(autonudge, "_INSTANCE", svc)
    try:
        spec = _RESTORED.get(kind, dict(message="keep going", idle_secs=300, max_cycles=5))
        before = await svc.add(NAME, **spec)

        async def _refuse(_slot_key):
            raise RuntimeError("autonudge.json write failed")

        monkeypatch.setattr(svc, "remove_by_slot", _refuse)
        state = _state_with_slot(tmp_path)
        resp = await handlers.api_chat_slot_delete(_Req(state, NAME))

        assert resp.status == 500
        after = svc.get_by_slot(NAME)
        assert after is not None and after.id == before.id, "the row was swapped for a copy"
        assert (after.gate, _subject(after)) == (before.gate, _subject(before))
        assert (after.max_cycles, after.max_runtime_secs) == (
            before.max_cycles,
            before.max_runtime_secs,
        )
    finally:
        svc.stop()
