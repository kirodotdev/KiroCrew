"""Deleting a Bot removes the AutoNudge loops on its own chat.

A Bot's chat is the bare slot ``member-<slug>`` or ``member-<slug>.memory-<store>``,
which is where the conductor patrol is armed. The delete keeps the thread slot, so a
loop left there keeps firing against a Bot that is gone. Pinned beside the
removal: another Bot whose slug only shares a prefix, an unrelated chat, a slug
another live crew still derives, a structured monitor (a finished one keeps its
outcome, a running one is stopped and keeps its record), one removal that fails,
and the saved store swept when no service is live (AutoNudge off, and the startup
prune, which runs before AutoNudge starts).
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import pytest_asyncio
from aiohttp import web

from kiro_crew import crewmate_worktree
from kiro_crew.autonudge import AutoNudgeService
from kiro_crew.config.loader import KiroCrewAgentConfig, KiroCrewConfig
from kiro_crew.crewmate_prune_migration import PruneReport
from kiro_crew.dashboard.handlers import agents as agents_mod
from kiro_crew.dashboard.handlers.agents import api_kirocrew_agent_delete
from kiro_crew.monitoring.models import MonitorBudgets, MonitorOutcome
from kiro_crew.session_map import SessionMap

GONE_V2 = "member-mate.memory-member-mate-2b2eef2a151f4deba9af8ecae7da93e8"
GONE_V1 = "member-mate"
GONE_OLD_STORE = "member-mate.memory-member-mate-0b1d"
GONE_MONITOR = "member-mate.memory-member-mate-7c3e"
SIBLING = "member-mate-0a2620b15f41.memory-member-mate-0a2620b15f41-5805c68c"
UNRELATED = "chat-1-1790000000"
GONE = {GONE_V1, GONE_V2, GONE_OLD_STORE}
KEPT = {SIBLING, UNRELATED}


@pytest.fixture(autouse=True)
def _owner_caller(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")
    _floor_monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.source_providers.is_owner_dashboard_request",
        lambda request: True,
    )


class _Sessions:
    def __init__(self) -> None:
        self._session_map = SessionMap()

    async def destroy(self, key: str) -> None:
        self._session_map.delete(key)

    async def refresh_defaults(self) -> None:
        return None


def _seed() -> None:
    cfg = KiroCrewConfig()
    cfg.agents = {
        "kirocrew": KiroCrewAgentConfig(kiro_agent="kirocrew"),
        "mate": KiroCrewAgentConfig(
            kiro_agent="kirocrew",
            member_id="mate",
            memory_store="member-mate-2b2eef2a151f4deba9af8ecae7da93e8",
        ),
        "mate2": KiroCrewAgentConfig(kiro_agent="kirocrew", member_id="mate-0a2620b15f41"),
    }
    cfg.default_agent = "kirocrew"
    cfg.save()


@pytest_asyncio.fixture
async def svc(tmp_path, monkeypatch):
    service = AutoNudgeService(base_dir=tmp_path / "nudge")
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: service)
    yield service
    await service.shutdown()


async def _arm(service: AutoNudgeService) -> None:
    """The Bot's patrol, a loop on its V1 and earlier-store chats, and two others."""
    await service.add(
        slot_key=GONE_V2, message="patrol", gate=True, watch="work-ledger", default_patrol=True
    )
    for key in (GONE_V1, GONE_OLD_STORE, SIBLING, UNRELATED):
        await service.add(slot_key=key, message="go")


async def _monitor(service: AutoNudgeService, slot_key: str):
    return await service.add_monitor(
        slot_key=slot_key,
        kind="github_pull_request",
        target="owner/repo#1",
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(),
    )


def _delete_request(name: str, state: object):
    request = MagicMock(spec=web.Request)
    request.method = "DELETE"
    request.match_info = {"name": name}
    request.app = {"state": state}
    return request


def _stored_slots(base_dir) -> set[str]:
    path = base_dir / "autonudge.json"
    return {row["slot_key"] for row in json.loads(path.read_text(encoding="utf-8"))["loops"]}


async def _saved_slots() -> set[str]:
    """The slots of the default data home's store, as the next start loads it."""
    saved = await AutoNudgeService.load_for_maintenance()
    return {loop.slot_key for loop in saved.list_all()}


@pytest.mark.asyncio
async def test_delete_removes_the_bots_loops_and_keeps_the_others(svc):
    _seed()
    await _arm(svc)
    state = SimpleNamespace(sessions=_Sessions(), crons=None)

    resp = await api_kirocrew_agent_delete(_delete_request("mate", state))

    assert resp.status == 200
    assert {loop.slot_key for loop in svc.list_all()} == KEPT
    assert _stored_slots(svc._base_dir) == KEPT
    assert all(loop.active for loop in svc.list_all())


@pytest.mark.asyncio
async def test_a_slug_another_live_crew_still_derives_keeps_its_loops(svc, monkeypatch):
    _seed()
    await _arm(svc)
    monkeypatch.setattr(agents_mod, "_member_slug_is_claimed", lambda slug: True)
    state = SimpleNamespace(sessions=_Sessions(), crons=None)

    resp = await api_kirocrew_agent_delete(_delete_request("mate", state))

    assert resp.status == 200
    assert {loop.slot_key for loop in svc.list_all()} == GONE | KEPT


@pytest.mark.asyncio
async def test_a_finished_monitor_keeps_its_outcome_and_a_running_one_is_stopped(svc):
    _seed()
    await svc.add(slot_key=GONE_V2, message="patrol", gate=True, watch="work-ledger")
    finished = await _monitor(svc, GONE_V1)
    await svc.stop_monitor(finished.id)
    running = await _monitor(svc, GONE_OLD_STORE)
    state = SimpleNamespace(sessions=_Sessions(), crons=None)

    resp = await api_kirocrew_agent_delete(_delete_request("mate", state))

    assert resp.status == 200
    assert svc.get_by_slot(GONE_V2) is None
    kept = svc.get_by_id(finished.id)
    assert kept is not None and kept.monitor is not None
    assert kept.monitor.outcome is MonitorOutcome.USER_STOP
    stopped = svc.get_by_id(running.id)
    assert stopped is not None and stopped.monitor is not None
    assert not stopped.active
    assert stopped.monitor.outcome is MonitorOutcome.SESSION_CLOSE


@pytest.mark.asyncio
async def test_one_failed_removal_still_removes_the_bots_other_loops(svc, monkeypatch):
    _seed()
    await _arm(svc)
    cfg = KiroCrewConfig.load()
    on_disk = KiroCrewConfig.load()
    del on_disk.agents["mate"]
    on_disk.save()
    real_remove = svc.remove
    attempted: list[str] = []

    async def flaky_remove(loop_id, **kwargs):
        attempted.append(loop_id)
        if len(attempted) == 1:
            raise OSError("store write failed")
        return await real_remove(loop_id, **kwargs)

    monkeypatch.setattr(svc, "remove", flaky_remove)

    report = await agents_mod._remove_member_leftovers("mate", cfg, "", None, "test", _Sessions())

    loop_rows = [row for row in report if row[1] == "loop"]
    assert len(attempted) == len(GONE)
    assert loop_rows.count(("failed", "loop", "")) == 1
    assert len([row for row in loop_rows if row[0] == "removed"]) == len(GONE) - 1
    first = svc.get_by_id(attempted[0])
    assert first is not None
    assert {loop.slot_key for loop in svc.list_all()} == KEPT | {first.slot_key}


@pytest.mark.asyncio
async def test_a_refused_removal_is_reported_as_failed(svc, monkeypatch):
    _seed()
    await _arm(svc)
    cfg = KiroCrewConfig.load()
    on_disk = KiroCrewConfig.load()
    del on_disk.agents["mate"]
    on_disk.save()

    async def refused_remove(loop_id, **kwargs):
        return False

    monkeypatch.setattr(svc, "remove", refused_remove)

    report = await agents_mod._remove_member_leftovers("mate", cfg, "", None, "test", _Sessions())

    assert [row for row in report if row[1] == "loop"] == [("failed", "loop", "")] * len(GONE)


@pytest.mark.asyncio
async def test_a_delete_with_autonudge_off_sweeps_the_saved_loops(monkeypatch):
    _seed()
    seed = AutoNudgeService()
    await _arm(seed)
    running = await _monitor(seed, GONE_MONITOR)
    await seed.shutdown()
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    state = SimpleNamespace(sessions=_Sessions(), crons=None)

    resp = await api_kirocrew_agent_delete(_delete_request("mate", state))

    assert resp.status == 200
    saved = await AutoNudgeService.load_for_maintenance()
    assert {loop.slot_key for loop in saved.list_all()} == KEPT | {GONE_MONITOR}
    stopped = saved.get_by_id(running.id)
    assert stopped is not None and not stopped.active
    assert stopped.monitor is not None and stopped.monitor.outcome is MonitorOutcome.SESSION_CLOSE


@pytest.mark.asyncio
@pytest.mark.parametrize("failing_step", ["store_write", "credential_revoke"])
async def test_an_offline_failed_removal_restores_its_loop_without_a_timer(
    monkeypatch, failing_step
):
    _seed()
    seed = AutoNudgeService()
    await _arm(seed)
    await seed.shutdown()
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    offline: list[AutoNudgeService] = []
    real_load = AutoNudgeService.load_for_maintenance.__func__

    async def recording_load(cls, base_dir=None):
        service = await real_load(cls, base_dir)
        # An unset deadline is what makes a re-arm queue a deadline persist.
        for loop in service.list_all():
            loop.next_due_ts = 0
        offline.append(service)
        return service

    monkeypatch.setattr(AutoNudgeService, "load_for_maintenance", classmethod(recording_load))
    real_start = AutoNudgeService._start_persistence
    real_revoke = AutoNudgeService._revoke_provider_credentials_before_removal
    calls: list[int] = []

    def failing_first_write(self, payload, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("store write failed")
        return real_start(self, payload, **kwargs)

    async def failing_first_revoke(loop_id):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("credential revoke failed")
        await real_revoke(loop_id)

    if failing_step == "store_write":
        monkeypatch.setattr(AutoNudgeService, "_start_persistence", failing_first_write)
    else:
        monkeypatch.setattr(
            AutoNudgeService,
            "_revoke_provider_credentials_before_removal",
            staticmethod(failing_first_revoke),
        )
    state = SimpleNamespace(sessions=_Sessions(), crons=None)

    resp = await api_kirocrew_agent_delete(_delete_request("mate", state))

    assert resp.status == 200
    [service] = offline
    kept = [loop for loop in service.list_all() if loop.slot_key in GONE]
    assert len(kept) == 1 and kept[0].active
    assert service._timers == {}
    assert kept[0].next_due_ts == 0
    monkeypatch.setattr(AutoNudgeService, "_start_persistence", real_start)
    monkeypatch.setattr(
        AutoNudgeService, "_revoke_provider_credentials_before_removal", staticmethod(real_revoke)
    )
    assert await _saved_slots() == KEPT | {kept[0].slot_key}


@pytest.mark.asyncio
async def test_the_startup_prune_sweeps_a_removed_crewmates_saved_loops(monkeypatch):
    from kiro_crew.dashboard import server

    cfg = KiroCrewConfig.load()
    cfg.agents["omni-live"] = KiroCrewAgentConfig(kiro_agent="omni-live", source="package")
    cfg.save()
    saved = AutoNudgeService()
    await saved.add(slot_key="member-omni-old", message="patrol", gate=True, watch="work-ledger")
    await saved.add(slot_key="member-omni-live", message="go")
    await saved.shutdown()
    monkeypatch.setattr("kiro_crew.autonudge.get_instance", lambda: None)
    monkeypatch.setattr(crewmate_worktree, "remove_for_member", lambda *_a, **_k: ([], []))
    monkeypatch.setattr(
        server, "prune_synced_crewmates", lambda *_a, **_k: PruneReport(removed=["omni-old"])
    )
    state = SimpleNamespace(
        conversation_log=None,
        crewmate_prune_abandon=threading.Event(),
        crewmate_prune_settled=asyncio.Event(),
        _background_tasks=set(),
        crons=None,
        sessions=_Sessions(),
    )

    server._kick_crewmate_prune(state)
    await asyncio.wait_for(state.crewmate_prune_settled.wait(), timeout=30)

    assert await _saved_slots() == {"member-omni-live"}
