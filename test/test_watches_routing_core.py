"""Per-watch identity (``routing.core`` part ``watches``): several watches on one slot.

Every test pins its mode with :func:`_set_mode`. ``on`` is the owner-approved behaviour
change; ``off`` must stay today's one-loop-per-slot behaviour, which the existing suites
pin, and the store round-trip tests below pin the off side of the new ``"watches"`` list.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from autonudge_helpers import _enable  # noqa: F401

from kiro_crew import (
    autonudge,
    autonudge_authz,
    autonudge_watches,
    conductor_patrol,
    conductor_wake,
    ledger_wake,
    routing_core,
)
from kiro_crew.autonudge import (
    AutoNudgeService,
    MonitorUpdateConflict,
    is_structured_monitor_loop,
)
from kiro_crew.autonudge_service.model import UNVERIFIED_ROW_REASON
from kiro_crew.config.service_sections import RoutingConfig
from kiro_crew.dashboard import session_directive_apply_monitor as apply_monitor
from kiro_crew.event_core.ports import LoopDrivesQuery
from kiro_crew.monitoring.models import MonitorBudgets
from kiro_crew.runtime_port import Runtime
from kiro_crew.watch_queries import AutoNudgeLoopDrives

SLOT = "chat-1-123"
SESSION = f"dashboard:{SLOT}"
PR = "owner/repo#12"


def _set_mode(monkeypatch: pytest.MonkeyPatch, core: str, fallback: tuple[str, ...] = ()) -> None:
    routing = RoutingConfig(core=core, fallback=list(fallback))
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)


@pytest.fixture
def on(monkeypatch: pytest.MonkeyPatch) -> None:
    _set_mode(monkeypatch, "on")


@pytest.fixture
def svc(tmp_path, monkeypatch):
    service = AutoNudgeService(base_dir=tmp_path)
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)
    yield service
    service.stop()


async def _pr_watch(svc: AutoNudgeService, target: str = PR) -> Any:
    """The create-only structured arm ``monitor_watch`` sends."""
    return await svc.add_monitor(
        slot_key=SLOT,
        kind="github_pull_request",
        target=target,
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(),
        replace_existing=False,
        replace_stopped=True,
    )


async def _patrol(svc: AutoNudgeService) -> Any:
    """The default patrol ``conductor_patrol.ensure_patrol`` arms."""
    return await svc.add(
        slot_key=SLOT,
        message=conductor_patrol.PATROL_MESSAGE,
        idle_secs=conductor_patrol.PATROL_INTERVAL_SECS,
        max_cycles=conductor_patrol.PATROL_MAX_CYCLES or 300,
        watch="work-ledger",
        gate=True,
        replace_existing=False,
        default_patrol=True,
    )


async def _prompt(svc: AutoNudgeService, idle_secs: int = 1800) -> Any:
    """The create-only prompt arm ``monitor_start`` sends."""
    return await svc.add(
        slot_key=SLOT,
        message="every half hour, summarise the channel",
        idle_secs=idle_secs,
        max_cycles=48,
        replace_existing=False,
        replace_stopped=True,
    )


async def _reload(tmp_path) -> AutoNudgeService:
    service = AutoNudgeService(base_dir=tmp_path)
    await service.start()
    return service


def _timed(svc: AutoNudgeService, *loops: Any) -> bool:
    """Each watch is scheduled: a prompt loop holds a live timer; a structured monitor
    (driven by the monitor controller's tick, never by a service timer) a next probe."""

    def scheduled(lp: Any) -> bool:
        if is_structured_monitor_loop(lp):
            return lp.active and lp.monitor.next_probe_at > 0
        return lp.id in svc._timers and not svc._timers[lp.id].done()

    return all(scheduled(lp) for lp in loops)


def _ids(svc: AutoNudgeService) -> set[str]:
    return {autonudge_watches.watch_identity(lp) for lp in autonudge_watches.find_all(svc, SLOT)}


# ── the owner's four interaction cases ──


@pytest.mark.asyncio
async def test_a_pr_watch_then_a_bind_arms_the_patrol_beside_it(svc, on, monkeypatch) -> None:
    await svc.start()
    monkeypatch.setattr(
        autonudge_authz, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: None)
    )
    pr = await _pr_watch(svc)
    slot = SimpleNamespace(
        mode="", memory_mode="persistent", workspace="default", running=False, is_closing=False
    )
    state = SimpleNamespace(_slots={SLOT: slot}, get_slot=lambda key: slot if key == SLOT else None)
    outcome, reason = await conductor_patrol.ensure_patrol(state, SLOT)
    assert (outcome, reason) == (conductor_patrol.ARMED, conductor_patrol.REASON_NO_LOOP)
    patrol = autonudge_watches.find_watch(svc, SLOT, "work-ledger")
    assert patrol is not None and patrol.watch_id == "work-ledger"
    assert pr.active and patrol.active and _timed(svc, pr, patrol)
    assert conductor_patrol.has_active_patrol(state, SLOT) is True
    # A second bind meets its own watch, never stacks a third.
    assert (await conductor_patrol.ensure_patrol(state, SLOT))[0] == conductor_patrol.EXISTING


@pytest.mark.asyncio
async def test_a_patrol_then_monitor_watch_both_run(svc, on) -> None:
    await svc.start()
    patrol = await _patrol(svc)
    pr = await _pr_watch(svc)
    assert svc.get_by_id(patrol.id) is patrol
    assert _ids(svc) == {"work-ledger", f"pr:{PR}"}
    assert patrol.active and pr.active and _timed(svc, patrol, pr)
    # The patrol is what a worker's report pulls forward, PR watch beside or not.
    assert conductor_wake.work_ledger_loop_id(svc, SLOT) == patrol.id


@pytest.mark.asyncio
async def test_a_prompt_loop_and_the_heartbeat_both_run(svc, on) -> None:
    await svc.start()
    loop = await _prompt(svc)
    assert loop.active and _timed(svc, loop)
    # The heartbeat reads the loop as driving the session (``LOOP_SKIP``) through the
    # controller's ``LoopDrivesQuery`` and the plural reader alike.
    assert svc._watches.drives(SLOT) is True
    assert ledger_wake.worker_loop_will_fire(svc, SLOT) is True


@pytest.mark.asyncio
@pytest.mark.parametrize("core", ["off", "on"])
async def test_the_runtime_loop_drives_query_is_per_watch_aware_under_on(
    svc, monkeypatch, core
) -> None:
    """``watch_queries.AutoNudgeLoopDrives`` (what ``routing_boot`` hands the Runtime)
    and the controller itself both satisfy ``LoopDrivesQuery``. Under ``on`` a held
    patrol does not hide the prompt loop beside it; off the slot holds one loop."""
    await svc.start()
    _set_mode(monkeypatch, core)
    patrol = await _patrol(svc)
    patrol.waiting_on_person = True
    query = AutoNudgeLoopDrives(lambda: svc, mode=lambda: routing_core.mode("watches"))
    runtime = Runtime(loop_drives=query, admission_open=lambda: True)
    assert isinstance(query, LoopDrivesQuery) and isinstance(svc._watches, LoopDrivesQuery)
    assert runtime.loop_drives(SLOT) is False
    if core == "on":
        await _prompt(svc)
        assert runtime.loop_drives(SLOT) is True
        assert svc._watches.drives(SLOT) is True
    else:
        # Today: the agent's own arm displaces the default patrol (one loop per slot).
        await _prompt(svc)
        assert svc.get_by_id(patrol.id) is None and len(svc.list_all()) == 1


@pytest.mark.asyncio
async def test_a_person_wait_patrol_and_the_heartbeat_both_run(svc, on) -> None:
    await svc.start()
    patrol = await _patrol(svc)
    patrol.waiting_on_person = True
    # A held patrol fires nothing, so the heartbeat starts its own turn.
    assert svc._watches.drives(SLOT) is False
    assert ledger_wake.worker_loop_will_fire(svc, SLOT) is False
    assert patrol.active and _timed(svc, patrol)
    # A second watch that will fire beside the held patrol drives the session again.
    loop = await _prompt(svc)
    assert ledger_wake.worker_loop_will_fire(svc, SLOT) is True
    assert _timed(svc, patrol, loop)
    # Held only when every active watch is held.
    patrol.approval_stalled = True
    assert ledger_wake.worker_loop_held(svc, SLOT) is False
    loop.approval_stalled = True
    assert ledger_wake.worker_loop_held(svc, SLOT) is True


# ── same watch still replaces / refuses; limit ──


@pytest.mark.asyncio
async def test_the_same_watch_keeps_todays_create_only_rules(svc, on) -> None:
    await svc.start()
    await _pr_watch(svc)
    with pytest.raises(MonitorUpdateConflict, match="already has an automation"):
        await _pr_watch(svc)
    first = await svc.add(slot_key=SLOT, message="first", idle_secs=60, replace_existing=False)
    # An explicit replace of a prompt loop ends that prompt loop, not the PR watch.
    second = await svc.add(slot_key=SLOT, message="second", idle_secs=60)
    assert svc.get_by_id(first.id) is None and svc.get_by_id(second.id) is second
    assert _ids(svc) == {f"pr:{PR}", "prompt"}


@pytest.mark.asyncio
async def test_a_slot_holds_at_most_the_watch_limit(svc, on) -> None:
    await svc.start()
    for n in range(autonudge_watches.MAX_WATCHES_PER_SLOT):
        await _pr_watch(svc, f"owner/repo#{n}")
    with pytest.raises(MonitorUpdateConflict, match="limit"):
        await _pr_watch(svc, "owner/repo#99")


# ── stop one, stale wake, admission ──


@pytest.mark.asyncio
async def test_stopping_one_watch_leaves_its_siblings_timers(svc, on) -> None:
    await svc.start()
    patrol = await _patrol(svc)
    pr = await _pr_watch(svc)
    loop = await _prompt(svc)
    patrol_timer, loop_timer = svc._timers[patrol.id], svc._timers[loop.id]
    assert await svc.remove(loop.id)
    assert svc._timers[patrol.id] is patrol_timer and pr.active
    loop = await _prompt(svc)
    loop_timer = svc._timers[loop.id]
    assert await svc.remove(pr.id)
    assert svc.get_by_id(pr.id) is None and pr.id not in svc._timers
    assert svc._timers[patrol.id] is patrol_timer and svc._timers[loop.id] is loop_timer
    assert _ids(svc) == {"work-ledger", "prompt"}


@pytest.mark.asyncio
async def test_a_stop_without_watch_id_on_several_watches_is_refused_by_name(svc, on) -> None:
    await svc.start()
    patrol = await _patrol(svc)
    pr = await _pr_watch(svc)
    with pytest.raises(apply_monitor._DirectiveDenied, match="several watches"):
        await apply_monitor._monitor_stop(None, SESSION, {})
    assert svc.get_by_id(patrol.id) is patrol and svc.get_by_id(pr.id) is pr
    target, refusal = autonudge_watches.resolve_target(svc, SLOT, f"pr:{PR}")
    assert (target, refusal) == (pr, "")
    target, refusal = autonudge_watches.resolve_target(svc, SLOT, "nope")
    assert target is None and "work-ledger" in refusal
    # A wake addresses its own watch.
    assert autonudge_watches.resolve_target(svc, SLOT, wake_loop_id=pr.id) == (pr, "")


@pytest.mark.asyncio
async def test_a_stale_wake_of_a_stopped_watch_cannot_revive_it(svc, on) -> None:
    await svc.start()
    patrol = await _patrol(svc)
    loop = await _prompt(svc)
    assert await svc.remove(loop.id)
    with pytest.raises(apply_monitor._DirectiveDenied, match="NOT armed"):
        apply_monitor._refuse_stale_wake_arm(SESSION, loop.id)
    with pytest.raises(apply_monitor._DirectiveDenied, match="NOT changed"):
        apply_monitor._refuse_stale_wake_arm(SESSION, loop.id, require_current=True)
    with pytest.raises(apply_monitor._DirectiveDenied, match="NOT stopped"):
        apply_monitor._refuse_stale_wake_stop(SESSION, loop.id)
    # The sibling's own wake is still current: judged against its watch, not the slot.
    apply_monitor._refuse_stale_wake_arm(SESSION, patrol.id, require_current=True)
    apply_monitor._refuse_stale_wake_stop(SESSION, patrol.id)


@pytest.mark.asyncio
async def test_two_watches_due_at_once_start_exactly_one_turn(tmp_path, on) -> None:
    release = asyncio.Event()
    fired: list[str] = []

    async def on_fire(loop: Any) -> bool:
        fired.append(loop.id)
        await release.wait()
        return True

    svc = AutoNudgeService(base_dir=tmp_path, on_fire=on_fire)
    try:
        patrol = await _patrol(svc)
        pr = await _pr_watch(svc)
        first = asyncio.ensure_future(svc._run_fire_cycle(patrol))
        while not fired:
            await asyncio.sleep(0)
        await svc._run_fire_cycle(pr)
        assert fired == [patrol.id]
        release.set()
        await first
        assert fired == [patrol.id]
        assert autonudge_watches.controller_of(svc).admitting == set()
    finally:
        svc.stop()


# ── the store ──


def _store(tmp_path) -> dict:
    return json.loads((tmp_path / "autonudge.json").read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_an_extra_watch_is_stored_in_watches_and_the_legacy_row_is_unchanged(
    svc, on, tmp_path
) -> None:
    pr = await _pr_watch(svc)
    patrol = await _patrol(svc)
    data = _store(tmp_path)
    assert [row["id"] for row in data["loops"]] == [pr.id]
    assert "watch_id" not in data["loops"][0]
    assert [(row["id"], row["watch_id"]) for row in data["watches"]] == [(patrol.id, "work-ledger")]


@pytest.mark.asyncio
async def test_a_restart_keeps_every_watch(svc, on, tmp_path) -> None:
    await svc.start()
    pr = await _pr_watch(svc)
    patrol = await _patrol(svc)
    loop = await _prompt(svc)
    svc.stop()
    reloaded = await _reload(tmp_path)
    try:
        assert {lp.id for lp in reloaded.list_all()} == {pr.id, patrol.id, loop.id}
        assert reloaded.get_by_slot(SLOT).id == pr.id
        assert {lp.id: lp.watch_id for lp in reloaded.list_all()} == {
            pr.id: "",
            patrol.id: "work-ledger",
            loop.id: "prompt",
        }
        assert all(lp.active for lp in reloaded.list_all())
    finally:
        reloaded.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("held_by", [("off", ()), ("shadow", ()), ("on", ("watches",))])
async def test_with_the_part_not_on_watches_are_held_and_re_emitted_verbatim(
    tmp_path, monkeypatch, held_by
) -> None:
    _set_mode(monkeypatch, "on")
    first = AutoNudgeService(base_dir=tmp_path)
    pr = await _pr_watch(first)
    patrol = await _patrol(first)
    first.stop()
    held_rows = _store(tmp_path)["watches"]

    _set_mode(monkeypatch, *held_by)
    second = await _reload(tmp_path)
    try:
        # Not armed: today's one loop per slot.
        assert [lp.id for lp in second.list_all()] == [pr.id]
        assert second._store.held_watches == held_rows
        # Any write carries them verbatim, so a flip back on resumes them.
        await second.update(pr.id, idle_secs=120)
        assert _store(tmp_path)["watches"] == held_rows
    finally:
        second.stop()

    _set_mode(monkeypatch, "on")
    third = await _reload(tmp_path)
    try:
        assert {lp.id for lp in third.list_all()} == {pr.id, patrol.id}
    finally:
        third.stop()


@pytest.mark.asyncio
async def test_a_row_planted_while_watches_are_held_is_not_trusted_by_a_save(
    tmp_path, monkeypatch
) -> None:
    """A held row is re-emitted, never vouched for: a save under off must not record a
    planted row's digest, so turning on loads it stopped while the gateway's own watch,
    committed under on, still arms after the off/on round trip."""
    _set_mode(monkeypatch, "on")
    first = AutoNudgeService(base_dir=tmp_path)
    await _pr_watch(first)
    patrol = await _patrol(first)
    first.stop()
    data = _store(tmp_path)
    planted = {**data["watches"][0], "id": "planted-1", "watch_id": "planted"}
    data["watches"].append(planted)
    (tmp_path / "autonudge.json").write_text(json.dumps(data), encoding="utf-8")

    _set_mode(monkeypatch, "off")
    second = await _reload(tmp_path)
    try:
        assert planted in second._store.held_watches
        before = (tmp_path / "autonudge.json").read_text(encoding="utf-8")
        # An ordinary save: an unrelated loop on another slot.
        await second.add(slot_key="chat-2-456", message="unrelated", idle_secs=1800, max_cycles=4)
        assert (tmp_path / "autonudge.json").read_text(encoding="utf-8") != before
        assert _store(tmp_path)["watches"][-1] == planted
    finally:
        second.stop()

    _set_mode(monkeypatch, "on")
    third = await _reload(tmp_path)
    try:
        loops = {lp.id: lp for lp in third.list_all()}
        assert loops[patrol.id].active
        assert not loops["planted-1"].active
        assert loops["planted-1"].stopped_reason == UNVERIFIED_ROW_REASON
    finally:
        third.stop()


@pytest.mark.asyncio
async def test_off_keeps_one_loop_per_slot_and_writes_no_watches_list(
    svc, monkeypatch, tmp_path
) -> None:
    _set_mode(monkeypatch, "off")
    await _patrol(svc)
    pr = await _pr_watch(svc)
    assert [lp.id for lp in svc.list_all()] == [pr.id]
    assert "watches" not in _store(tmp_path)


@pytest.mark.asyncio
async def test_shadow_acts_like_off_and_counts_the_arm_beside(svc, monkeypatch) -> None:
    await svc.start()
    _set_mode(monkeypatch, "shadow")
    await _pr_watch(svc)
    with pytest.raises(MonitorUpdateConflict):
        await _prompt(svc)
    assert len(svc.list_all()) == 1
    assert autonudge_watches.shadow_stats(svc) == {"new->new": 1, "refused->arm-beside": 1}


# ── the owner's section-6 shape ──


@pytest.mark.asyncio
async def test_section_six_one_slot_many_watches_stop_the_pr_watch(svc, on, monkeypatch) -> None:
    """One slot: a 9 AM goal check (the heartbeat, cron path -- not a watch), a PR watch,
    the patrol two worker reports pull forward, and a 30-minute prompt loop. Stopping the
    PR watch leaves every other timer as it was."""
    await svc.start()
    pr = await _pr_watch(svc)
    patrol = await _patrol(svc)
    loop = await _prompt(svc, idle_secs=1800)
    assert len(svc.list_all()) == 3 and _timed(svc, pr, patrol, loop)
    # The 9 AM goal check reads the session as driven and stays on its cron path.
    assert ledger_wake.worker_loop_will_fire(svc, SLOT) is True

    pulled: list[str] = []

    async def fire_now(loop_id: str, **_kw: Any) -> bool:
        pulled.append(loop_id)
        return True

    monkeypatch.setattr(svc, "fire_now", fire_now)
    for _report in ("worker-a done", "worker-b done"):
        loop_id = conductor_wake.work_ledger_loop_id(svc, SLOT)
        await svc.fire_now(loop_id)
    assert pulled == [patrol.id, patrol.id]

    timers = {lp.id: svc._timers[lp.id] for lp in (patrol, loop)}
    with pytest.raises(apply_monitor._DirectiveDenied, match="several watches"):
        await apply_monitor._monitor_stop(None, SESSION, {})
    target, refusal = autonudge_watches.resolve_target(svc, SLOT, f"pr:{PR}")
    assert target is pr and not refusal
    assert await svc.remove(pr.id)
    assert {lp.id for lp in svc.list_all()} == {patrol.id, loop.id}
    assert {lp.id: svc._timers[lp.id] for lp in (patrol, loop)} == timers
    assert loop.idle_secs == 1800 and patrol.active and loop.active


# ── rollback visibility ──


@pytest.mark.asyncio
@pytest.mark.parametrize("held_by", [("off", ()), ("shadow", ()), ("on", ("watches",))])
async def test_a_rollback_runs_the_primary_holds_the_extras_and_warns_once_each(
    tmp_path, monkeypatch, caplog, held_by
) -> None:
    """Written with the part on (a legacy primary watch plus two extras), reloaded with
    it not on: the primary ("loops" row) is armed and running as on main, the extras stay
    in the store byte-identical and unarmed, and each held watch logs one warning."""
    _set_mode(monkeypatch, "on")
    first = AutoNudgeService(base_dir=tmp_path)
    await first.start()
    primary = await _prompt(first)
    patrol = await _patrol(first)
    pr = await _pr_watch(first)
    first.stop()
    stored = _store(tmp_path)
    assert [row["id"] for row in stored["loops"]] == [primary.id]
    extras_bytes = json.dumps(stored["watches"], sort_keys=True)

    _set_mode(monkeypatch, *held_by)
    caplog.clear()
    with caplog.at_level("WARNING", logger="kiro_crew.autonudge"):
        second = await _reload(tmp_path)
    try:
        assert [lp.id for lp in second.list_all()] == [primary.id]
        assert primary.id in second._timers and not second._timers[primary.id].done()
        assert patrol.id not in second._timers and pr.id not in second._timers
        held = [
            r
            for r in caplog.records
            if r.name.startswith("kiro_crew.autonudge")
            and "is held: the routing core is off" in r.getMessage()
        ]
        assert len(held) == 2
        text = "\n".join(r.getMessage() for r in held)
        for loop, wid in ((patrol, "work-ledger"), (pr, f"pr:{PR}")):
            assert loop.id in text and wid in text and SLOT in text
        assert "PATROL" not in text and conductor_patrol.PATROL_MESSAGE[:20] not in text
        await second.update(primary.id, idle_secs=120)
        assert json.dumps(_store(tmp_path)["watches"], sort_keys=True) == extras_bytes
    finally:
        second.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("core", ["off", "on"])
async def test_no_held_warning_when_nothing_is_held(tmp_path, monkeypatch, caplog, core) -> None:
    _set_mode(monkeypatch, "on")
    first = AutoNudgeService(base_dir=tmp_path)
    await first.start()
    await _prompt(first)
    if core == "on":
        await _patrol(first)
    first.stop()
    _set_mode(monkeypatch, core)
    with caplog.at_level("WARNING", logger="kiro_crew.autonudge"):
        second = await _reload(tmp_path)
    second.stop()
    assert not [r for r in caplog.records if "is held" in r.getMessage()]
