"""The owner's Perpetual switch: grant, revoke, and every path that must fail closed.

A crewmate's own loop runs with no cycle cap and no time cap only while an owner
grant, kept where the agent cannot write, agrees with the loop. The loop store is
agent-writable, so zero caps in it prove nothing. The accepted decision
(``rfc-perpetual-agent``, "Acceptance") names the cases pinned here: an active
capped loop converting, off, restart recovery, a failed commit, a failed read.

Each test uses the real :class:`AutoNudgeService`, so the update path, the self-arm
record and the fire-time guard are the shipped ones. ``sel`` is patched so nothing
reaches the real security event log.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew import (
    autonudge_authz,
    autonudge_perpetual,
    autonudge_perpetual_authz,
    autonudge_selfarm,
)
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.autonudge_authz import authorize_and_add_nudge
from kiro_crew.autonudge_perpetual_authz import (
    PERPETUAL_OFF_REASON,
    authorize_and_set_perpetual,
    perpetual_state,
    perpetual_states_for_slots,
)
from kiro_crew.autonudge_service.model import FINISHED_LOOP_REASONS
from kiro_crew.slack.gateway import GatewayOrchestrator

MATE = "member-greener"


class _Slot:
    mode = "member"
    memory_mode = "persistent"
    workspace = "default"
    running = False
    is_closing = False


@pytest.fixture(autouse=True)
def _home(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[dict[str, Any]]:
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _floor_monkeypatch.setattr(autonudge_selfarm, "data_home", lambda: tmp_path / "home")
    _floor_monkeypatch.setattr(autonudge_perpetual, "data_home", lambda: tmp_path / "home")
    events: list[dict[str, Any]] = []

    def fake_sel() -> SimpleNamespace:
        return SimpleNamespace(log_tool_invocation=lambda **kw: events.append(kw))

    _floor_monkeypatch.setattr(autonudge_authz, "sel", fake_sel)
    _floor_monkeypatch.setattr(autonudge_perpetual_authz, "sel", fake_sel)
    return events


@pytest.fixture
def svc(tmp_path: Path) -> Any:
    service = AutoNudgeService(base_dir=tmp_path / "an")
    yield service
    service.stop()


def _state() -> SimpleNamespace:
    return SimpleNamespace(_slots={MATE: _Slot()}, sessions=None, channel_transports={})


async def _self_armed_loop(svc: Any, *, max_cycles: int = 10, max_runtime_secs: int = 3600) -> Any:
    """A loop the crewmate armed itself, the shape ``monitor_start`` sends."""
    loop, error, status = await authorize_and_add_nudge(
        svc=svc,
        state=_state(),
        slot_key=MATE,
        message="keep the board moving",
        idle_secs=300,
        max_cycles=max_cycles,
        max_runtime_secs=max_runtime_secs,
        source="mcp-directive",
        caller="session-directive",
        initiator_slot_key=MATE,
    )
    assert (error, status) == (None, 200)
    return loop


async def _switch(svc: Any, loop: Any, enabled: bool) -> tuple[Any, str | None, int]:
    return await authorize_and_set_perpetual(
        svc=svc, loop_id=loop.id, enabled=enabled, source="dashboard"
    )


@pytest.mark.asyncio
async def test_on_removes_both_caps_from_an_active_capped_loop(svc: Any) -> None:
    loop = await _self_armed_loop(svc)
    assert perpetual_state(loop) == "off"

    done, error, status = await _switch(svc, loop, True)

    assert (error, status) == (None, 200)
    assert (done.max_cycles, done.max_runtime_secs, done.active) == (0, 0, True)
    assert perpetual_state(done) == "on"
    assert perpetual_states_for_slots({MATE: svc.get_by_slot(MATE), "chat-none": None}) == {
        MATE: "on",
        "chat-none": "none",
    }


@pytest.mark.asyncio
async def test_off_pauses_the_loop_and_drops_the_grant(svc: Any) -> None:
    loop = await _self_armed_loop(svc)
    await _switch(svc, loop, True)

    done, error, status = await _switch(svc, loop, False)

    assert (error, status) == (None, 200)
    assert done.active is False and done.stopped_reason == PERPETUAL_OFF_REASON
    assert autonudge_perpetual.state_of(loop.id, MATE) == "off"
    assert perpetual_state(done) == "off"


@pytest.mark.asyncio
async def test_the_grant_is_read_from_disk_so_a_restart_keeps_it(svc: Any, tmp_path: Path) -> None:
    loop = await _self_armed_loop(svc)
    await _switch(svc, loop, True)
    record = json.loads(autonudge_perpetual.perpetual_record_path().read_text(encoding="utf-8"))
    assert record["loops"][loop.id] == {
        "slot_key": MATE,
        "state": "on",
        "ts": record["loops"][loop.id]["ts"],
        "caps": {"max_cycles": 10, "max_runtime_secs": 3600},
    }
    assert autonudge_perpetual.state_of(loop.id, MATE) == "on"
    assert autonudge_perpetual.state_of(loop.id, "member-other") == "off"


@pytest.mark.asyncio
async def test_a_failed_commit_pauses_the_loop_and_the_pending_grant_blocks_wakes(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = await _self_armed_loop(svc)

    def _boom(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(autonudge_perpetual, "commit_grant", _boom)
    done, error, status = await _switch(svc, loop, True)

    assert done is None and status == 503 and error
    stored = svc.get_by_id(loop.id)
    assert stored.active is False
    assert autonudge_perpetual.state_of(loop.id, MATE) == "pending"
    assert perpetual_state(stored) == "off"
    assert autonudge_perpetual.blocks_wake(loop.id, MATE, uncapped=True) is True
    stored.active = True
    assert not await GatewayOrchestrator._dashboard_mode_admits(stored, _state()._slots[MATE])
    # A plain chat's own loop (a conductor's) is fenced the same way: the mode
    # check that admits every plain slot comes after the grant check.
    plain = SimpleNamespace(mode="", memory_mode="persistent", workspace="default")
    assert not await GatewayOrchestrator._dashboard_mode_admits(stored, plain)


@pytest.mark.asyncio
async def test_an_unreadable_record_does_not_stop_a_plain_chats_loop_that_never_self_armed(
    svc: Any,
) -> None:
    from kiro_crew.autonudge import NudgeLoop

    path = autonudge_perpetual.perpetual_record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    plain_loop = NudgeLoop(id="plain001", slot_key="chat-1-1", message="m", max_cycles=0)
    plain = SimpleNamespace(mode="", memory_mode="persistent", workspace="default")

    assert await GatewayOrchestrator._dashboard_mode_admits(plain_loop, plain)


@pytest.mark.asyncio
async def test_an_unreadable_record_refuses_the_switch_and_leaves_the_caps(svc: Any) -> None:
    loop = await _self_armed_loop(svc)
    path = autonudge_perpetual.perpetual_record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    done, error, status = await _switch(svc, loop, True)

    assert done is None and status == 503
    stored = svc.get_by_id(loop.id)
    assert (stored.max_cycles, stored.max_runtime_secs) == (10, 3600)
    assert path.read_text(encoding="utf-8") == "{not json"
    assert autonudge_perpetual.state_of(loop.id, MATE) == "unreadable"
    assert autonudge_perpetual.blocks_wake(loop.id, MATE, uncapped=True) is True
    assert autonudge_perpetual.blocks_wake(loop.id, MATE, uncapped=False) is False


@pytest.mark.asyncio
async def test_a_refused_update_drops_the_pending_grant_and_keeps_the_loop_as_it_was(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = await _self_armed_loop(svc)

    async def _refuse(**_kw: Any) -> tuple[None, str, int]:
        return None, "refused", 409

    monkeypatch.setattr(autonudge_perpetual_authz, "authorize_and_update_nudge", _refuse)
    done, error, status = await _switch(svc, loop, True)

    assert (done, error, status) == (None, "refused", 409)
    assert autonudge_perpetual.state_of(loop.id, MATE) == "off"
    stored = svc.get_by_id(loop.id)
    assert (stored.max_cycles, stored.max_runtime_secs, stored.active) == (10, 3600, True)


@pytest.mark.asyncio
async def test_zero_caps_written_into_the_loop_store_do_not_read_as_on(svc: Any) -> None:
    loop = await _self_armed_loop(svc)
    loop.max_cycles = 0
    loop.max_runtime_secs = 0

    assert perpetual_state(loop) == "off"


@pytest.mark.asyncio
async def test_a_loop_the_crewmate_did_not_arm_itself_is_refused(svc: Any) -> None:
    loop = await _self_armed_loop(svc)
    autonudge_selfarm.forget_self_arm(loop.id)

    done, error, status = await _switch(svc, loop, True)

    assert done is None and status == 409
    assert perpetual_state(loop) == "none"
    assert autonudge_perpetual.state_of(loop.id, MATE) == "off"


@pytest.mark.asyncio
async def test_an_unknown_loop_and_a_non_boolean_are_refused(svc: Any) -> None:
    _, _, status = await authorize_and_set_perpetual(
        svc=svc, loop_id="nope", enabled=True, source="dashboard"
    )
    assert status == 404
    loop = await _self_armed_loop(svc)
    _, _, status = await authorize_and_set_perpetual(
        svc=svc, loop_id=loop.id, enabled="yes", source="dashboard"  # type: ignore[arg-type]
    )
    assert status == 400


def test_removing_the_loop_revokes_the_grant(tmp_path: Path) -> None:
    from kiro_crew.autonudge import NudgeLoop

    svc = AutoNudgeService(base_dir=tmp_path / "an2")
    try:
        loop = NudgeLoop(id="perp0001", slot_key=MATE, message="m", self_armed=True)
        svc._loops[loop.id] = loop
        autonudge_perpetual.begin_grant(loop.id, MATE)
        autonudge_perpetual.commit_grant(loop.id, MATE)
        assert autonudge_perpetual.state_of(loop.id, MATE) == "on"

        # No running event loop here, so the sync fallback revokes inline.
        svc.remove_sync(loop.id, persist=True, emit=False)

        assert autonudge_perpetual.state_of(loop.id, MATE) == "off"
    finally:
        svc.stop()


class _Req(dict):  # type: ignore[type-arg]
    """The slice of ``web.Request`` the route reads."""

    remote = "127.0.0.1"

    def __init__(self, loop_id: str, body: Any, **items: Any) -> None:
        super().__init__(**items)
        self.match_info = {"loop_id": loop_id}
        self._body = body

    async def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


@pytest.mark.asyncio
async def test_the_route_turns_the_switch_on_and_answers_the_state(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers import autonudge_perpetual as route

    async def _owner(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(route, "_require_monitor_owner", _owner)
    monkeypatch.setattr(route, "_autonudge_get", lambda: svc)
    loop = await _self_armed_loop(svc)

    answer = await route.api_autonudge_perpetual(_Req(loop.id, {"enabled": True}))

    assert answer.status == 200
    assert json.loads(answer.body) == {"ok": True, "perpetual": "on"}


@pytest.mark.asyncio
async def test_the_route_refuses_an_app_token_a_bad_body_and_a_stranger(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers import autonudge_perpetual as route

    monkeypatch.setattr(route, "_autonudge_get", lambda: svc)
    loop = await _self_armed_loop(svc)

    app_call = await route.api_autonudge_perpetual(_Req(loop.id, {"enabled": True}, app="widget"))
    assert app_call.status == 403
    assert autonudge_perpetual.state_of(loop.id, MATE) == "off"

    async def _owner(*_a: Any, **_k: Any) -> None:
        return None

    monkeypatch.setattr(route, "_require_monitor_owner", _owner)
    for body in ({"enabled": "yes"}, {}, [], ValueError("not json")):
        bad = await route.api_autonudge_perpetual(_Req(loop.id, body))
        assert bad.status == 400, body
    missing = await route.api_autonudge_perpetual(_Req("no-such-loop", {"enabled": True}))
    assert missing.status == 404


@pytest.mark.asyncio
async def test_off_keeps_the_grant_when_the_pause_is_refused(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A loop still running uncapped must never lose the record that vouches for it."""
    loop = await _self_armed_loop(svc)
    await _switch(svc, loop, True)
    real_update = autonudge_perpetual_authz.authorize_and_update_nudge

    async def _refuse_pause(**kw: Any) -> Any:
        if kw.get("active") is False:
            return None, "audit log unavailable", 503
        return await real_update(**kw)

    monkeypatch.setattr(autonudge_perpetual_authz, "authorize_and_update_nudge", _refuse_pause)
    done, error, status = await _switch(svc, loop, False)

    assert done is None and status == 503 and error
    stored = svc.get_by_id(loop.id)
    assert stored.active is True
    assert autonudge_perpetual.state_of(loop.id, MATE) == "on"
    assert perpetual_state(stored) == "on"


@pytest.mark.asyncio
async def test_a_repeated_on_keeps_the_committed_grant_even_when_updates_are_refused(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = await _self_armed_loop(svc)
    await _switch(svc, loop, True)

    async def _refuse(**_kw: Any) -> tuple[None, str, int]:
        return None, "refused", 409

    monkeypatch.setattr(autonudge_perpetual_authz, "authorize_and_update_nudge", _refuse)
    done, error, status = await _switch(svc, loop, True)

    assert (error, status) == (None, 200) and done is not None
    assert autonudge_perpetual.state_of(loop.id, MATE) == "on"


@pytest.mark.asyncio
async def test_a_refused_on_puts_back_a_pending_entry_left_by_an_earlier_failure(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = await _self_armed_loop(svc)
    autonudge_perpetual.begin_grant(loop.id, MATE)

    async def _refuse(**_kw: Any) -> tuple[None, str, int]:
        return None, "refused", 409

    monkeypatch.setattr(autonudge_perpetual_authz, "authorize_and_update_nudge", _refuse)
    await _switch(svc, loop, True)

    assert autonudge_perpetual.state_of(loop.id, MATE) == "pending"


@pytest.mark.parametrize("bad", ["abc", [], float("nan"), float("inf"), 10**400, True])
def test_a_malformed_stored_cap_reads_as_no_cap_and_never_raises(bad: Any) -> None:
    loop = SimpleNamespace(max_cycles=bad, max_runtime_secs=0)
    assert autonudge_perpetual.is_uncapped(loop) is True
    assert (
        autonudge_perpetual.is_uncapped(SimpleNamespace(max_cycles=bad, max_runtime_secs=60))
        is False
    )


@pytest.mark.asyncio
async def test_one_unreadable_loop_does_not_fail_the_roster(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _self_armed_loop(svc)

    def _boom(_loop: Any) -> str:
        raise RuntimeError("bad row")

    monkeypatch.setattr(autonudge_perpetual_authz, "perpetual_state", _boom)
    assert perpetual_states_for_slots({MATE: svc.get_by_slot(MATE)}) == {MATE: "off"}


async def _resume(svc: Any, loop: Any) -> Any:
    """The goal popover's Resume: the owner's ``PATCH active=true`` with a fresh run."""
    resumed, error, status = await autonudge_authz.authorize_and_update_nudge(
        svc=svc, loop_id=loop.id, active=True, fresh_run=True, source="dashboard"
    )
    assert (error, status) == (None, 200)
    return resumed


@pytest.mark.asyncio
async def test_off_puts_back_the_caps_so_a_later_resume_runs_capped(svc: Any) -> None:
    loop = await _self_armed_loop(svc, max_cycles=10, max_runtime_secs=3600)
    await _switch(svc, loop, True)

    done, _, status = await _switch(svc, loop, False)
    assert status == 200
    assert (done.max_cycles, done.max_runtime_secs) == (10, 3600)

    resumed = await _resume(svc, loop)
    assert resumed.active is True
    assert (resumed.max_cycles, resumed.max_runtime_secs) == (10, 3600)
    assert not autonudge_perpetual.is_uncapped(resumed)
    assert perpetual_state(resumed) == "off"


@pytest.mark.asyncio
async def test_off_with_no_saved_caps_gives_the_runtime_ceiling(svc: Any) -> None:
    """A grant with no saved caps (or one the record lost) still leaves a bound."""
    from kiro_crew.monitoring.limits import runtime_ceiling_secs

    loop = await _self_armed_loop(svc)
    await _switch(svc, loop, True)
    entry = autonudge_perpetual.entry_of(loop.id)
    entry.pop("caps")
    autonudge_perpetual.restore_entry(loop.id, entry)

    done, _, status = await _switch(svc, loop, False)

    assert status == 200
    assert (done.max_cycles, done.max_runtime_secs) == (0, runtime_ceiling_secs())
    resumed = await _resume(svc, loop)
    assert not autonudge_perpetual.is_uncapped(resumed)


def test_caps_to_restore_never_answers_no_cap() -> None:
    from kiro_crew.monitoring.limits import runtime_ceiling_secs

    ceiling = {"max_cycles": 0, "max_runtime_secs": runtime_ceiling_secs()}
    assert autonudge_perpetual.caps_to_restore(None) == ceiling
    assert (
        autonudge_perpetual.caps_to_restore({"caps": {"max_cycles": 0, "max_runtime_secs": 0}})
        == ceiling
    )
    assert (
        autonudge_perpetual.caps_to_restore({"caps": {"max_cycles": "x", "max_runtime_secs": []}})
        == ceiling
    )
    assert autonudge_perpetual.caps_to_restore(
        {"caps": {"max_cycles": 5, "max_runtime_secs": 0}}
    ) == {
        "max_cycles": 5,
        "max_runtime_secs": 0,
    }


@pytest.mark.asyncio
async def test_a_failed_commit_also_puts_the_caps_back(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = await _self_armed_loop(svc, max_cycles=7, max_runtime_secs=600)

    def _boom(*_a: Any, **_k: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(autonudge_perpetual, "commit_grant", _boom)
    await _switch(svc, loop, True)

    stored = svc.get_by_id(loop.id)
    assert (stored.active, stored.max_cycles, stored.max_runtime_secs) == (False, 7, 600)


@pytest.mark.asyncio
async def test_off_on_a_loop_not_in_perpetual_mode_leaves_it_running_with_its_caps(
    svc: Any,
) -> None:
    loop = await _self_armed_loop(svc, max_cycles=5, max_runtime_secs=900)

    done, error, status = await _switch(svc, loop, False)

    assert (error, status) == (None, 200)
    stored = svc.get_by_id(loop.id)
    assert (stored.active, stored.max_cycles, stored.max_runtime_secs) == (True, 5, 900)


@pytest.mark.asyncio
async def test_on_again_after_a_pause_keeps_the_caps_the_first_on_saved(svc: Any) -> None:
    loop = await _self_armed_loop(svc, max_cycles=8, max_runtime_secs=1200)
    await _switch(svc, loop, True)
    # The loop is paused another way (the popover's Pause) with the grant still on.
    paused, _, _ = await autonudge_authz.authorize_and_update_nudge(
        svc=svc, loop_id=loop.id, active=False, source="dashboard"
    )
    assert paused.active is False

    await _switch(svc, loop, True)
    done, _, status = await _switch(svc, loop, False)

    assert status == 200
    assert (done.max_cycles, done.max_runtime_secs) == (8, 1200)


def test_a_restored_budget_never_passes_the_runtime_ceiling() -> None:
    from kiro_crew.monitoring.limits import runtime_ceiling_secs

    ceiling = runtime_ceiling_secs()
    restored = autonudge_perpetual.caps_to_restore(
        {"caps": {"max_cycles": 3, "max_runtime_secs": ceiling * 10}}
    )
    assert restored == {"max_cycles": 3, "max_runtime_secs": ceiling}


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", sorted(FINISHED_LOOP_REASONS))
async def test_on_refuses_a_finished_loop_and_changes_nothing(svc: Any, reason: str) -> None:
    loop = await _self_armed_loop(svc, max_cycles=4, max_runtime_secs=600)
    stored = svc.get_by_id(loop.id)
    stored.active = False
    stored.stopped_reason = reason

    done, error, status = await _switch(svc, loop, True)

    assert done is None and status == 409 and error
    after = svc.get_by_id(loop.id)
    assert (after.active, after.stopped_reason) == (False, reason)
    assert (after.max_cycles, after.max_runtime_secs) == (4, 600)
    assert autonudge_perpetual.state_of(loop.id, MATE) == "off"


@pytest.mark.asyncio
async def test_off_on_a_stopped_loop_restores_caps_and_keeps_its_stop_reason(svc: Any) -> None:
    loop = await _self_armed_loop(svc, max_cycles=6, max_runtime_secs=700)
    await _switch(svc, loop, True)
    stored = svc.get_by_id(loop.id)
    stored.active = False
    stored.stopped_reason = "consecutive_failures"

    done, _, status = await _switch(svc, loop, False)

    assert status == 200
    after = svc.get_by_id(loop.id)
    assert after.stopped_reason == "consecutive_failures"
    assert (after.max_cycles, after.max_runtime_secs) == (6, 700)


@pytest.mark.asyncio
async def test_an_on_and_an_off_pressed_together_do_not_interleave(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The OFF waits for the whole ON; the loop ends paused, capped, with no grant."""
    import asyncio

    loop = await _self_armed_loop(svc, max_cycles=9, max_runtime_secs=900)
    real_commit = autonudge_perpetual.commit_grant
    on_committing = asyncio.Event()
    release = asyncio.Event()

    def _slow_commit(*a: Any, **k: Any) -> None:
        on_committing.set()
        asyncio.run_coroutine_threadsafe(release.wait(), main_loop).result(timeout=60)
        real_commit(*a, **k)

    main_loop = asyncio.get_running_loop()
    monkeypatch.setattr(autonudge_perpetual, "commit_grant", _slow_commit)
    on_task = asyncio.create_task(_switch(svc, loop, True))
    await asyncio.wait_for(on_committing.wait(), timeout=60)
    off_task = asyncio.create_task(_switch(svc, loop, False))
    release.set()
    on_result, off_result = await asyncio.wait_for(asyncio.gather(on_task, off_task), timeout=60)

    assert on_result[2] == 200 and off_result[2] == 200
    after = svc.get_by_id(loop.id)
    assert (after.active, after.max_cycles, after.max_runtime_secs) == (False, 9, 900)
    assert autonudge_perpetual.state_of(loop.id, MATE) == "off"


def test_the_grant_record_is_sealed_from_the_sandbox_and_the_file_tools() -> None:
    import os

    from kiro_crew import sandbox, sandbox_precreate, security

    leaf = autonudge_perpetual.PERPETUAL_DIR_LEAF
    assert leaf in sandbox._CREW_READONLY_LEAVES
    assert leaf not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES
    assert leaf not in sandbox._CREW_HIDDEN_LEAVES
    assert leaf in sandbox_precreate._CREW_PRECREATE_READONLY_DIR_LEAVES
    assert leaf in sandbox_precreate._CREW_NOFOLLOW_READONLY_DIR_LEAVES
    target = os.path.join(os.path.expanduser("~"), ".kiro/crew", leaf, "grants.json")
    assert security.is_sensitive_write_path(target)
    assert not security.is_sensitive_path(target)


@pytest.mark.asyncio
async def test_an_unreadable_record_fences_a_plain_chats_recorded_self_arm(svc: Any) -> None:
    """A plain conductor's self-arm is recorded without the crew/member bit; the fire
    fence uses the same eligibility as the switch, so the bit alone is not the test."""
    from kiro_crew.autonudge import NudgeLoop

    autonudge_selfarm.record_self_arm("cond0001", "chat-1-1")
    loop = NudgeLoop(id="cond0001", slot_key="chat-1-1", message="m", self_armed=False)
    path = autonudge_perpetual.perpetual_record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    plain = SimpleNamespace(mode="", memory_mode="persistent", workspace="default")

    assert not await GatewayOrchestrator._dashboard_mode_admits(loop, plain)


@pytest.mark.asyncio
async def test_off_keeps_the_grant_when_a_resume_lands_before_its_pause(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    loop = await _self_armed_loop(svc)
    await _switch(svc, loop, True)
    paused, _, _ = await autonudge_authz.authorize_and_update_nudge(
        svc=svc, loop_id=loop.id, active=False, source="dashboard"
    )
    assert paused.active is False
    real_update = autonudge_perpetual_authz.authorize_and_update_nudge

    async def _resume_first(**kw: Any) -> Any:
        # The owner's Resume lands between OFF's read and its write.
        svc.get_by_id(loop.id).active = True
        return await real_update(**kw)

    monkeypatch.setattr(autonudge_perpetual_authz, "authorize_and_update_nudge", _resume_first)
    done, _, status = await _switch(svc, loop, False)

    assert done is None and status == 503
    assert autonudge_perpetual.state_of(loop.id, MATE) == "on"


@pytest.mark.asyncio
async def test_the_route_audits_an_app_token_refusal(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.dashboard.handlers import autonudge_perpetual as route

    seen: list[tuple[str, str, str]] = []

    async def _audit(_request: Any, operation: str, outcome: str, *, error: str = "") -> None:
        seen.append((operation, outcome, error))

    monkeypatch.setattr(route, "_audit_monitor_access", _audit)
    monkeypatch.setattr(route, "_autonudge_get", lambda: svc)
    loop = await _self_armed_loop(svc)

    answer = await route.api_autonudge_perpetual(_Req(loop.id, {"enabled": True}, app="widget"))

    assert answer.status == 403
    assert seen == [("autonudge_perpetual", "denied", "app:widget perpetual switch is owner-only")]


@pytest.mark.asyncio
async def test_a_grant_fenced_wake_is_audited_as_the_grant_fence_not_as_a_self_arm_refusal(
    svc: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.autonudge import NudgeLoop

    autonudge_selfarm.record_self_arm("cond0002", "chat-2-2")
    fenced = NudgeLoop(id="cond0002", slot_key="chat-2-2", message="m", self_armed=False)
    path = autonudge_perpetual.perpetual_record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")
    plain = SimpleNamespace(mode="", memory_mode="persistent", workspace="default")
    logged: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "kiro_crew.slack.gateway.sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **kw: logged.append(kw)),
    )

    await GatewayOrchestrator._audit_fire_refused(fenced, plain)
    # A loop the fence does not cover keeps the crew/member boundary's own cause.
    other = NudgeLoop(id="other001", slot_key="chat-3-3", message="m", self_armed=False)
    member = SimpleNamespace(mode="member", memory_mode="persistent", workspace="default")
    await GatewayOrchestrator._audit_fire_refused(other, member)

    assert "Perpetual mode grant fence" in logged[0]["error"]
    assert logged[1]["error"] == "member-mode session refuses a wake it did not arm itself"
