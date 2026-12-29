"""A conductor's bind arms a default work-ledger patrol when it has no loop.

Pins the four behaviours ``conductor_patrol`` exists for:

* the first bind on a loop-less conductor arms ONE ``watch="work-ledger"`` loop
  through the real authorizer, as an outside arm, so a crew/member slot refuses
  it and no self-arm trust record is written;
* a slot that already holds an active loop, or one a person stopped, is left
  alone, so a second bind never stacks a second loop;
* a refused arm is logged at WARNING and the bind still succeeds;
* ``work_ledger_read`` flags each OPEN item ``unpatrolled`` while the conductor
  holds no active loop;
* the conductor's own create-only arm REPLACES an active default patrol instead
  of answering 409, and the tag round-trips through the store.
"""

from __future__ import annotations

import json
import logging
from hashlib import sha256
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from kiro_crew import autonudge, autonudge_authz, conductor_patrol
from kiro_crew import work_ledger as wl
from kiro_crew.autonudge import (
    SERVICE_SHUTTING_DOWN_MESSAGE,
    AutoNudgeService,
    MonitorUpdateConflict,
)
from kiro_crew.dashboard.handlers import work_ledger as routes
from kiro_crew.monitoring.models import MonitorActionCompletion, MonitorActionDisposition

CONDUCTOR = "chat-p-conductor"
WORKER = "chat-p-worker"

#: The kept-stop note spelled out rather than read off ``conductor_patrol``: a
#: parametrize list is built at collection, so a name the module lacks would fail
#: there, before any assertion could say the reply carried the wrong note.
KEPT_STOP_NOTE = (
    "No patrol runs on your session: its loop was stopped and is kept. Arm none and "
    "do not wait on this round. If the user wants watching again, ask them to resume "
    "or clear it in the goal popover."
)
WORKER_2 = "chat-p-worker-2"


class _Svc:
    """A loop store holding at most one loop per slot, as the real one does."""

    def __init__(self) -> None:
        self.loops: dict[str, Any] = {}
        self.added: list[dict[str, Any]] = []

    def get_by_slot(self, slot_key: str) -> Any:
        return self.loops.get(slot_key)

    def get_by_id(self, loop_id: str) -> Any:
        return next((lp for lp in self.loops.values() if lp.id == loop_id), None)

    def _observes_work_ledger(self, loop: Any) -> bool:
        return getattr(loop, "watch", "") == "work-ledger"

    async def add(self, **kw: Any) -> Any:
        existing = self.loops.get(kw["slot_key"])
        if (
            existing is not None
            and kw.get("replace_existing") is False
            and (existing.active or not kw.get("replace_stopped"))
        ):
            raise autonudge.MonitorUpdateConflict("session already has an automation")
        self.added.append(kw)
        loop = SimpleNamespace(
            id=kw.get("loop_id") or f"loop-{len(self.added)}",
            slot_key=kw["slot_key"],
            idle_secs=kw["idle_secs"],
            max_cycles=kw["max_cycles"],
            monitor=None,
            gate=kw.get("gate", False),
            watch=kw.get("watch", ""),
            active=True,
        )
        self.loops[kw["slot_key"]] = loop
        return loop


class _Slot:
    def __init__(self, *, mode: str = "", memory_mode: str = "persistent", created_by: str = ""):
        self.mode = mode
        self.memory_mode = memory_mode
        self.workspace = "default"
        self._created_by = created_by
        self.running = False
        self.is_closing = False


_SLOTS: dict[str, _Slot] = {}


# Autouse, so it patches through the isolation floor's own MonkeyPatch
# (testing-conventions D11): a test's monkeypatch.undo() never strips it.
@pytest.fixture(autouse=True)
def _env(tmp_path, _floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    _SLOTS.clear()

    async def _recognized(*a: Any, **k: Any) -> None:
        return None

    _floor_monkeypatch.setattr(routes, "_recognize_session", _recognized)
    _floor_monkeypatch.setattr(routes, "_is_restricted_session", lambda *a: False)
    _floor_monkeypatch.setattr(routes, "reaches_a_channel", lambda state, sk: False)
    _floor_monkeypatch.setattr(routes.crew_log_emit, "enabled", lambda: True)
    _floor_monkeypatch.setattr(routes, "unit_for_session_key", lambda sessions, key: f"unit:{key}")
    _floor_monkeypatch.setattr(routes.crew_log_emit, "on_work_recorded", lambda unit, data: True)
    yield
    _SLOTS.clear()


@pytest.fixture
def svc(monkeypatch) -> _Svc:
    store = _Svc()
    monkeypatch.setattr(autonudge, "get_instance", lambda: store)
    return store


@pytest.fixture
def audits(monkeypatch) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    monkeypatch.setattr(
        autonudge_authz,
        "sel",
        lambda: SimpleNamespace(log_tool_invocation=lambda **kw: events.append(kw)),
    )
    return events


@pytest.fixture
def trust_record(monkeypatch) -> list[tuple[str, str]]:
    writes: list[tuple[str, str]] = []
    monkeypatch.setattr(
        autonudge_authz, "record_self_arm", lambda loop_id, slot: writes.append((loop_id, slot))
    )
    return writes


def _state() -> SimpleNamespace:
    return SimpleNamespace(
        _slots=_SLOTS,
        get_slot=lambda key: _SLOTS.get(key),
        sessions=MagicMock(),
        channel_transports={},
    )


def _req(method: str, path: str, *, body: Any = ..., sk: str) -> web.Request:
    app = web.Application()
    app["state"] = _state()
    req = make_mocked_request(method, path, app=app, headers={"X-Session-Key": sk})
    req["internal_auth"] = True
    if body is not ...:
        req.json = AsyncMock(return_value=body)  # type: ignore[method-assign]
    return req


async def _record(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    resp = await routes.api_work_ledger_record(
        _req("POST", "/api/work-ledger/record", body=body, sk=CONDUCTOR)
    )
    return resp.status, json.loads(resp.text)


async def _read() -> dict[str, Any]:
    resp = await routes.api_work_ledger_get(
        _req("GET", "/api/work-ledger?compact=true", sk=CONDUCTOR)
    )
    assert resp.status == 200, resp.text
    return json.loads(resp.text)


async def _create(title: str) -> str:
    status, body = await _record(
        {"action": "create", "title": title, "acceptance": {"kind": "human_approval"}}
    )
    assert status == 200, body
    return body["item"]["item_id"]


async def _bind(item_id: str, worker: str) -> dict[str, Any]:
    _SLOTS[worker] = _Slot(created_by=CONDUCTOR)
    status, body = await _record(
        {"action": "bind", "item_id": item_id, "worker_session_key": worker}
    )
    assert status == 200, body
    return body


async def _setup(mode: str = "", memory_mode: str = "persistent") -> str:
    _SLOTS[CONDUCTOR] = _Slot(mode=mode, memory_mode=memory_mode)
    status, body = await _record({"action": "goal", "goal": "drive the fleet", "round": 1})
    assert status == 200, body
    return await _create("item one")


# ── arm on first bind ─────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_first_bind_arms_one_work_ledger_patrol(svc, audits):
    item_id = await _setup()
    body = await _bind(item_id, WORKER)

    assert body["patrol"] == conductor_patrol.ARMED
    assert "patrol_note" not in body
    assert len(svc.added) == 1
    armed = svc.added[0]
    assert armed["slot_key"] == CONDUCTOR
    assert armed["watch"] == "work-ledger"
    assert armed["gate"] is True
    assert armed["idle_secs"] == 300
    assert armed["max_cycles"] == 0
    assert armed["max_runtime_secs"] == conductor_patrol.patrol_max_runtime_secs()
    assert armed["replace_existing"] is False
    assert "replace_stopped" not in armed  # the authorizer forwards it only when True
    assert armed["message"] == conductor_patrol.PATROL_MESSAGE
    assert armed["default_patrol"] is True
    assert any(e.get("outcome") == "success" for e in audits)


@pytest.mark.asyncio
async def test_member_conductor_is_refused_and_no_trust_record_is_written(
    svc, audits, trust_record
):
    """The bind route cannot prove the turn is the session's own, so a
    member-mode conductor refuses the arm like any outside arm."""
    item_id = await _setup(mode="member")
    body = await _bind(item_id, WORKER)

    assert body["patrol"] == conductor_patrol.REFUSED
    assert body["patrol_note"] == conductor_patrol.ARM_YOURSELF_NOTE
    assert svc.added == []
    assert trust_record == []
    assert not any(e.get("outcome") == "self_armed" for e in audits)


# ── never stack ───────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_second_bind_does_not_arm_a_second_loop(svc, audits):
    item_one = await _setup()
    await _bind(item_one, WORKER)
    item_two = await _create("item two")
    body = await _bind(item_two, WORKER_2)

    assert body["patrol"] == conductor_patrol.EXISTING
    assert len(svc.added) == 1


@pytest.mark.asyncio
async def test_a_stopped_retained_loop_is_left_alone(svc, audits):
    """A person's stop must not be revived by a later bind."""
    item_id = await _setup()
    stopped = SimpleNamespace(
        id="kept", slot_key=CONDUCTOR, active=False, stopped_reason="", monitor=None
    )
    svc.loops[CONDUCTOR] = stopped
    body = await _bind(item_id, WORKER)

    assert body["patrol"] == conductor_patrol.REFUSED
    assert body["patrol_reason"] == conductor_patrol.REASON_USER_STOPPED
    assert body["patrol_note"] == KEPT_STOP_NOTE
    assert svc.added == []
    assert svc.loops[CONDUCTOR] is stopped


@pytest.mark.asyncio
async def test_a_person_stopped_default_patrol_is_left_alone(svc, audits):
    item_id = await _setup()
    stopped = SimpleNamespace(
        id="kept",
        slot_key=CONDUCTOR,
        active=False,
        default_patrol=True,
        stopped_reason="",
        monitor=None,
    )
    svc.loops[CONDUCTOR] = stopped
    body = await _bind(item_id, WORKER)

    assert body["patrol"] == conductor_patrol.REFUSED
    assert body["patrol_reason"] == conductor_patrol.REASON_USER_STOPPED
    assert body["patrol_note"] == KEPT_STOP_NOTE
    assert svc.loops[CONDUCTOR] is stopped


@pytest.mark.asyncio
async def test_a_system_stopped_default_patrol_is_rearmed_on_bind(svc, audits):
    """Our own default ran out its runtime budget; a new bind is new work."""
    item_id = await _setup()
    svc.loops[CONDUCTOR] = SimpleNamespace(
        id="spent",
        slot_key=CONDUCTOR,
        active=False,
        default_patrol=True,
        stopped_reason="runtime_budget",
        monitor=None,
    )
    body = await _bind(item_id, WORKER)

    assert body["patrol"] == conductor_patrol.ARMED
    assert "patrol_note" not in body
    assert svc.added[0]["replace_stopped"] is True
    assert svc.loops[CONDUCTOR].active is True


@pytest.mark.asyncio
async def test_an_active_loop_that_watches_something_else_gets_the_note(svc, audits):
    item_id = await _setup()
    svc.loops[CONDUCTOR] = SimpleNamespace(id="pr", slot_key=CONDUCTOR, active=True, watch="")
    body = await _bind(item_id, WORKER)

    assert body["patrol"] == conductor_patrol.EXISTING
    assert body["patrol_note"] == conductor_patrol.ARM_YOURSELF_NOTE


# ── a refused arm does not fail the bind ──────────────────────────────────


@pytest.mark.asyncio
async def test_refused_arm_logs_warning_and_bind_still_succeeds(svc, audits, caplog):
    item_id = await _setup(memory_mode="temporary")
    with caplog.at_level(logging.WARNING, logger="kiro_crew.conductor_patrol"):
        body = await _bind(item_id, WORKER)

    assert body["patrol"] == conductor_patrol.REFUSED
    assert body["item"]["worker_session_key"] == WORKER
    assert wl.read_binding(WORKER) is not None
    assert svc.added == []
    assert any("conductor patrol arm refused" in r.getMessage() for r in caplog.records)


@pytest.mark.asyncio
async def test_an_authorizer_crash_does_not_fail_the_bind(svc, monkeypatch, caplog):
    async def _boom(**kw: Any) -> Any:
        raise RuntimeError("store wedged")

    monkeypatch.setattr(autonudge_authz, "authorize_and_add_nudge", _boom)
    item_id = await _setup()
    with caplog.at_level(logging.WARNING, logger="kiro_crew.conductor_patrol"):
        body = await _bind(item_id, WORKER)

    assert body["patrol"] == conductor_patrol.REFUSED
    assert wl.read_binding(WORKER) is not None


@pytest.mark.asyncio
async def test_disabled_autonudge_reports_unsupported(monkeypatch):
    monkeypatch.setattr(autonudge, "get_instance", lambda: None)
    item_id = await _setup()
    body = await _bind(item_id, WORKER)
    assert body["patrol"] == conductor_patrol.UNSUPPORTED
    assert body["patrol_note"] == conductor_patrol.ARM_YOURSELF_NOTE


# ── the unpatrolled backstop ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_open_item_is_unpatrolled_until_an_active_work_ledger_watch(svc):
    item_id = await _setup()

    async def _flag() -> bool:
        return {r["item_id"]: r for r in (await _read())["items"]}[item_id]["unpatrolled"]

    assert await _flag() is True
    # A stopped watch patrols nothing.
    svc.loops[CONDUCTOR] = SimpleNamespace(
        id="x", slot_key=CONDUCTOR, active=False, watch="work-ledger"
    )
    assert await _flag() is True
    # An active loop that watches something else (a pull request) reads no ledger.
    svc.loops[CONDUCTOR] = SimpleNamespace(id="x", slot_key=CONDUCTOR, active=True, watch="")
    assert await _flag() is True
    svc.loops[CONDUCTOR].watch = "work-ledger"
    assert await _flag() is False


@pytest.mark.asyncio
async def test_closed_item_is_never_unpatrolled(svc):
    item_id = await _setup()
    status, body = await _record({"action": "close", "item_id": item_id, "state": "abandoned"})
    assert status == 200, body
    rows = {r["item_id"]: r for r in (await _read())["items"]}
    assert rows[item_id]["unpatrolled"] is False


# ── the default patrol is permanent ───────────────────────────────────────


def test_the_default_patrol_has_no_cycle_cap_and_the_ceiling_as_its_runtime():
    """No cycle cap; the operator's runtime ceiling (7 days as shipped) is the one
    runaway backstop (rfc-permanent-patrol.md)."""
    from kiro_crew.monitoring.limits import DEFAULT_RUNTIME_CEILING_SECS, runtime_ceiling_secs

    assert conductor_patrol.PATROL_MAX_CYCLES == 0
    assert conductor_patrol.patrol_max_runtime_secs() == runtime_ceiling_secs()
    assert DEFAULT_RUNTIME_CEILING_SECS == 7 * 86400
    assert conductor_patrol.PATROL_INTERVAL_SECS == 300
    message = conductor_patrol.PATROL_MESSAGE
    assert message.index("one final report") < message.index("call autonudge_stop")


# ── the conductor's own monitor_start replaces the default ────────────────

SLOT = "chat-p-conductor"


async def _default(svc: AutoNudgeService) -> Any:
    return await svc.add(
        slot_key=SLOT,
        message=conductor_patrol.PATROL_MESSAGE,
        idle_secs=600,
        max_cycles=300,
        watch="work-ledger",
        replace_existing=False,
        default_patrol=True,
    )


async def _directive_arm(svc: AutoNudgeService) -> Any:
    """The create-only shape ``session_directive_apply._monitor_start`` sends."""
    return await svc.add(
        slot_key=SLOT,
        message="my own patrol with my exit condition",
        idle_secs=300,
        max_cycles=50,
        replace_existing=False,
        replace_stopped=True,
    )


@pytest.mark.asyncio
async def test_own_arm_replaces_an_active_default_patrol(tmp_path):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        default = await _default(svc)
        assert default.default_patrol is True
        assert svc._observes_work_ledger(default) is True
        own = await _directive_arm(svc)
        assert own.default_patrol is False
        assert svc.get_by_slot(SLOT) is own
        assert svc.get_by_id(default.id) is None
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_own_arm_replaces_a_default_patrol_mid_wake(tmp_path):
    """The wake that tells the conductor to arm is the default's own."""
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        default = await _default(svc)
        assert default.monitor is not None
        default.monitor.wake_in_flight = True
        default.monitor.last_wake_fingerprint = "fp-default"
        own = await _directive_arm(svc)
        assert svc.get_by_slot(SLOT) is own
        # The displaced wake's completion is DROPPED: it names a record that is
        # gone, so nothing is charged to the replacement and nothing re-arms.
        await svc.record_monitor_turn_completion(
            MonitorActionCompletion(
                monitor_id=default.id,
                fingerprint="fp-default",
                disposition=MonitorActionDisposition.SUCCESS,
                completed_ts=own.created_ts + 1,
            )
        )
        assert svc.get_by_id(default.id) is None
        assert svc.get_by_slot(SLOT) is own
        assert own.cycle_count == 0 and own.active is True
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_own_arm_still_409s_over_an_ordinary_loop(tmp_path):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await svc.add(slot_key=SLOT, message="someone else's loop", idle_secs=300)
        with pytest.raises(MonitorUpdateConflict):
            await _directive_arm(svc)
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_default_never_displaces_a_default(tmp_path):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await _default(svc)
        with pytest.raises(MonitorUpdateConflict):
            await _default(svc)
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_person_stopped_default_patrol_stays_evidence(tmp_path):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        default = await _default(svc)
        default.active = False
        default.stopped_reason = ""
        with pytest.raises(MonitorUpdateConflict):
            await _directive_arm(svc)
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_default_patrol_tag_round_trips_and_a_non_bool_decodes_false(tmp_path):
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await _default(svc)
    finally:
        svc.stop()
    reloaded = AutoNudgeService(base_dir=tmp_path)
    try:
        reloaded._load()
        stored = reloaded.get_by_slot(SLOT)
        assert stored is not None and stored.default_patrol is True
    finally:
        reloaded.stop()

    store = tmp_path / "autonudge.json"
    doc = json.loads(store.read_text(encoding="utf-8"))
    doc["loops"][0]["default_patrol"] = "true"
    store.write_text(json.dumps(doc), encoding="utf-8")
    # No digest record: the store an older build left, which the next start adopts.
    # With the record, the gateway's own copy of the row would replace the edit.
    (tmp_path / ".vault" / "autonudge-row-digests.json").unlink()
    forged = AutoNudgeService(base_dir=tmp_path)
    try:
        forged._load()
        stored = forged.get_by_slot(SLOT)
        assert stored is not None and stored.default_patrol is False
    finally:
        forged.stop()


@pytest.mark.asyncio
async def test_real_store_rearms_a_system_stopped_default(tmp_path):
    """The shape ``ensure_patrol`` sends for a spent default: a default over a
    default, admitted only because the system stopped the old one."""
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        old = await _default(svc)
        old.active = False
        old.stopped_reason = "runtime_budget"
        new = await svc.add(
            slot_key=SLOT,
            message=conductor_patrol.PATROL_MESSAGE,
            idle_secs=600,
            max_cycles=300,
            watch="work-ledger",
            replace_existing=False,
            replace_stopped=True,
            default_patrol=True,
        )
        assert svc.get_by_slot(SLOT) is new and new.active is True
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_monitor_watch_replaces_an_active_default_patrol_mid_wake(tmp_path):
    """The structured create-only arm (``monitor_watch``) never 409s on the default."""
    from kiro_crew.monitoring.models import MonitorBudgets

    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        default = await _default(svc)
        assert default.monitor is not None
        default.monitor.wake_in_flight = True
        own = await svc.add_monitor(
            slot_key=SLOT,
            kind="github_pull_request",
            target="owner/repo#123",
            objective="review_ready",
            cadence_secs=60,
            budgets=MonitorBudgets(),
            replace_existing=False,
            replace_stopped=True,
        )
        assert svc.get_by_slot(SLOT) is own
        assert svc.get_by_id(default.id) is None
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_monitor_watch_still_409s_over_an_ordinary_loop(tmp_path):
    from kiro_crew.monitoring.models import MonitorBudgets

    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await svc.add(slot_key=SLOT, message="someone else's loop", idle_secs=300)
        with pytest.raises(MonitorUpdateConflict):
            await svc.add_monitor(
                slot_key=SLOT,
                kind="github_pull_request",
                target="owner/repo#123",
                objective="review_ready",
                cadence_secs=60,
                budgets=MonitorBudgets(),
                replace_existing=False,
                replace_stopped=True,
            )
    finally:
        svc.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("structured", [False, True])
async def test_replacing_a_firing_default_does_not_cancel_its_running_wake(tmp_path, structured):
    """A channel wake's timer task awaits the whole turn that issues the arm.

    Displacing the default must leave that task running, not cancel it."""
    import asyncio

    from kiro_crew.monitoring.models import MonitorBudgets

    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        default = await _default(svc)
        release = asyncio.Event()

        async def _turn() -> str:
            await release.wait()
            return "turn finished"

        wake = asyncio.ensure_future(_turn())
        svc._cancel_timer(default.id)
        svc._timers[default.id] = wake
        svc._firing.add(default.id)
        if structured:
            own = await svc.add_monitor(
                slot_key=SLOT,
                kind="github_pull_request",
                target="owner/repo#123",
                objective="review_ready",
                cadence_secs=60,
                budgets=MonitorBudgets(),
                replace_existing=False,
                replace_stopped=True,
            )
        else:
            own = await _directive_arm(svc)
        assert svc.get_by_slot(SLOT) is own
        assert not wake.cancelled()
        release.set()
        assert await wake == "turn finished"
        svc._firing.discard(default.id)
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_displaced_default_emits_no_fired_frame_after_its_wake(tmp_path):
    """The displaced default's wake still delivers; it must not announce the
    removed row as fired."""
    svc = AutoNudgeService(base_dir=tmp_path)
    events: list[tuple[str, str]] = []
    try:
        default = await _default(svc)
        svc.subscribe(lambda kind, lp: events.append((kind, getattr(lp, "id", ""))))

        async def _fire(loop: Any) -> bool:
            # The turn issues the conductor's own arm, displacing the default.
            await _directive_arm(svc)
            return True

        svc._on_fire = _fire
        await svc._run_fire_cycle(default)
        assert svc.get_by_id(default.id) is None
        assert ("fired", default.id) not in events
    finally:
        svc.stop()


@pytest.mark.asyncio
async def test_a_bind_after_shutdown_closed_admission_is_refused_before_add_and_still_commits(
    tmp_path, monkeypatch, audits, caplog
):
    """The authorizer refuses a closed service before the ordinary admitted ``add``.

    The bind still commits: the reply says ``refused`` and carries the arm-yourself
    note. The service stays published through dashboard teardown, so a late bind can
    still reach it. The expected shutdown refusal is logged at DEBUG rather than
    WARNING.
    """
    real = AutoNudgeService(base_dir=tmp_path / "nudge")
    monkeypatch.setattr(autonudge, "get_instance", lambda: real)
    add = AsyncMock(side_effect=AssertionError("closed admission reached svc.add"))
    monkeypatch.setattr(real, "add", add)
    await real.shutdown()
    item = await _setup()
    caplog.set_level(logging.DEBUG, logger="kiro_crew.conductor_patrol")

    body = await _bind(item, WORKER)

    assert body["patrol"] == conductor_patrol.REFUSED
    assert body["patrol_note"] == conductor_patrol.ARM_YOURSELF_NOTE
    add.assert_not_awaited()
    assert real.get_by_slot(CONDUCTOR) is None
    patrol_logs = [r for r in caplog.records if r.name == "kiro_crew.conductor_patrol"]
    assert [(r.levelno, r.getMessage()) for r in patrol_logs] == [
        (logging.DEBUG, f"conductor patrol not armed for {CONDUCTOR}: auto-nudge is shutting down")
    ]
    assert [event["outcome"] for event in audits] == ["denied"]
    assert audits[-1]["error"] == SERVICE_SHUTTING_DOWN_MESSAGE


@pytest.mark.asyncio
async def test_closed_admission_outranks_audit_unavailable_for_conductor_bind(
    tmp_path, monkeypatch, caplog
):
    """The closed-service refusal wins before the critical invoked audit runs."""
    real = AutoNudgeService(base_dir=tmp_path / "nudge")
    monkeypatch.setattr(autonudge, "get_instance", lambda: real)
    await real.shutdown()
    assert real.accepting_mutations is False

    def _unavailable_sel() -> Any:
        raise OSError("SEL unavailable")

    monkeypatch.setattr(autonudge_authz, "sel", _unavailable_sel)
    item = await _setup()
    caplog.set_level(logging.DEBUG, logger="kiro_crew.conductor_patrol")

    body = await _bind(item, WORKER)

    assert body["patrol"] == conductor_patrol.REFUSED
    assert body["patrol_note"] == conductor_patrol.ARM_YOURSELF_NOTE
    assert real.get_by_slot(CONDUCTOR) is None
    patrol_logs = [r for r in caplog.records if r.name == "kiro_crew.conductor_patrol"]
    assert [(r.levelno, r.getMessage()) for r in patrol_logs] == [
        (logging.DEBUG, f"conductor patrol not armed for {CONDUCTOR}: auto-nudge is shutting down")
    ]


@pytest.mark.asyncio
async def test_an_audit_outage_that_races_closure_still_logs_its_refusal_at_warning(
    tmp_path, monkeypatch, caplog
):
    """Only the canonical shutdown refusal drops to DEBUG. Admission that closes while
    the critical invoked audit fails leaves the bind with the audit's own 503, which is
    a fault and stays a WARNING."""
    real = AutoNudgeService(base_dir=tmp_path / "nudge")
    monkeypatch.setattr(autonudge, "get_instance", lambda: real)

    def _closing_then_unavailable() -> Any:
        # The gateway's stop closes admission while the audit is being written.
        real._accepting_mutations = False
        raise OSError("SEL unavailable")

    monkeypatch.setattr(autonudge_authz, "sel", _closing_then_unavailable)
    item = await _setup()
    caplog.set_level(logging.DEBUG, logger="kiro_crew.conductor_patrol")

    body = await _bind(item, WORKER)

    assert body["patrol"] == conductor_patrol.REFUSED
    assert real.accepting_mutations is False
    assert real.get_by_slot(CONDUCTOR) is None
    patrol_logs = [r for r in caplog.records if r.name == "kiro_crew.conductor_patrol"]
    assert [r.levelno for r in patrol_logs] == [logging.WARNING]
    assert "audit log unavailable" in patrol_logs[0].getMessage()
    assert SERVICE_SHUTTING_DOWN_MESSAGE not in patrol_logs[0].getMessage()


def test_the_patrol_stays_open_while_work_is_queued_and_old_loops_still_pass():
    """Queued work lives outside the ledger, so the patrol's stop names it; the text
    from before that change stays a shipped one for loops armed with it."""
    queued = next(
        message
        for message in conductor_patrol.SHIPPED_PATROL_MESSAGES
        if sha256(message.encode("utf-8")).hexdigest()
        == "4e646a98e7e0110a2ce2b34d3320984fcae6fbf547e5416383b816bcb2d1054a"
    )
    assert "every item is terminal and nothing is queued" in queued
    old = next(
        message
        for message in conductor_patrol.SHIPPED_PATROL_MESSAGES
        if sha256(message.encode("utf-8")).hexdigest()
        == "8ec9f75e8a8168f0409c2a7257b3eaba0b0d72240bd0d5c854100cb5de7964a5"
    )
    assert old != conductor_patrol.PATROL_MESSAGE
    assert "every item is terminal or the user says stop" in old
    assert old in conductor_patrol.SHIPPED_PATROL_MESSAGES


def test_the_patrol_passes_a_check_only_on_its_verdict_line():
    """A check item's ``file`` bar passes once the file exists, so the patrol's
    one-write settle names the exception the conductor's check-item rule sets."""
    message = conductor_patrol.PATROL_MESSAGE
    assert (
        "except that a check item and the item it checks pass only once the check "
        "file's first line reads verdict: pass"
    ) in message


def test_the_patrol_says_the_gateway_ends_it_and_keeps_stop_for_open_items():
    """The final report goes out in the closing turn; no separate stop step for it."""
    message = conductor_patrol.PATROL_MESSAGE
    assert "the gateway ends this loop" in message
    assert "open the next item in that same turn" in message
    # autonudge_stop is left only for a user's stop while items are still open.
    assert message.count("autonudge_stop") == 1
    assert "says stop while items are open" in message


def test_the_patrol_leaves_person_wait_items_to_the_user_and_old_loops_still_pass():
    """An approval or needs_human item waits on a person: the patrol asks the user and
    records the ask; the text from before that change stays a shipped one."""
    message = conductor_patrol.PATROL_MESSAGE
    assert "An item whose reason is approval waits on a person" in message
    assert "needs_human unless your own rules let you decide it." in message
    assert "Do not answer such an item yourself: load and call work_ask_record" in message
    assert "put the question to the user in your reply, not with ask_question" in message
    old = next(
        text
        for text in conductor_patrol.SHIPPED_PATROL_MESSAGES
        if sha256(text.encode("utf-8")).hexdigest()
        == "10329ba8f67d0a90a669a6d8eb10281220495297b90700b3831b828b06fd84e5"
    )
    assert "work_ask_record" not in old


# Exact persisted text is the fire-time grant; fingerprints keep this expectation
# independent of edits to PATROL_MESSAGE and its compatibility literals.
SHIPPED_PATROL_FINGERPRINTS = (
    "dd2f2e5a2581e881a44b1798ebf8e0ad35e81ca5841ebafa07d23368e19374c0",
    "8ec9f75e8a8168f0409c2a7257b3eaba0b0d72240bd0d5c854100cb5de7964a5",
    "679df9b84bcaf4a572d073b2464770c22e2a0fcba4374c96c3c236a87ff568f4",
    "53f137d75b5cd6efd277b5e5e7f604745609909b911b11398364435b4b82d98b",
    "8f43cc5a34af73ebbb070ed4fd95e8098b05f8cdd136abbb7bd3b2ba126bf599",
    "e7defe601f98ada0d43c9891bb6ee3bfe4a5c09851b95963e8f47e6c89b99963",
    "4e646a98e7e0110a2ce2b34d3320984fcae6fbf547e5416383b816bcb2d1054a",
    "10329ba8f67d0a90a669a6d8eb10281220495297b90700b3831b828b06fd84e5",
    "0f3ef4bc582e521c6754c13a77664d49a4196fc146c0734eca404136b28b1546",
    "a1ed3519fc118e39c3329f633691a9d424e912083f76a282d4b0ba7199eb47e1",
    "bcd1933abe1c684ad4d46451ea29b001fdfb2ed5ffdf788913f9c774a8096d3c",
)


def test_shipped_patrol_texts_are_byte_exact_and_include_the_current_default():
    fingerprints = {
        sha256(message.encode("utf-8")).hexdigest()
        for message in conductor_patrol.SHIPPED_PATROL_MESSAGES
    }
    assert fingerprints == set(SHIPPED_PATROL_FINGERPRINTS) | {
        sha256(conductor_patrol.PATROL_MESSAGE.encode("utf-8")).hexdigest()
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("fingerprint", SHIPPED_PATROL_FINGERPRINTS)
async def test_each_shipped_patrol_survives_reload_and_passes_the_fixed_payload_guard(
    tmp_path, fingerprint
):
    message = next(
        text
        for text in conductor_patrol.SHIPPED_PATROL_MESSAGES
        if sha256(text.encode("utf-8")).hexdigest() == fingerprint
    )
    svc = AutoNudgeService(base_dir=tmp_path)
    try:
        await svc.add(
            slot_key=SLOT,
            message=message,
            idle_secs=conductor_patrol.PATROL_INTERVAL_SECS,
            max_cycles=conductor_patrol.PATROL_MAX_CYCLES,
            watch=conductor_patrol.PATROL_WATCH,
            gate=True,
            default_patrol=True,
        )
    finally:
        svc.stop()

    reloaded = AutoNudgeService(base_dir=tmp_path)
    try:
        reloaded._load()
        stored = reloaded.get_by_slot(SLOT)
        assert stored is not None
        assert stored.message == message
        assert conductor_patrol.is_fixed_patrol_payload(stored)
        stored.message += " Extra instruction."
        assert not conductor_patrol.is_fixed_patrol_payload(stored)
    finally:
        reloaded.stop()


@pytest.mark.parametrize(
    ("reason", "active", "note"),
    [
        (conductor_patrol.REASON_USER_STOPPED, False, KEPT_STOP_NOTE),
        (conductor_patrol.REASON_USER_STOPPED, True, None),
        (conductor_patrol.REASON_OUTSIDE_ARM, False, conductor_patrol.ARM_YOURSELF_NOTE),
        (conductor_patrol.REASON_ACTIVE_OTHER, False, conductor_patrol.ARM_YOURSELF_NOTE),
        (conductor_patrol.REASON_ARM_FAILED, False, conductor_patrol.ARM_YOURSELF_NOTE),
        (conductor_patrol.REASON_DISABLED, False, conductor_patrol.ARM_YOURSELF_NOTE),
    ],
)
def test_only_a_kept_stop_swaps_the_arm_yourself_note(monkeypatch, reason, active, note):
    """An active watch still wins; every other unpatrolled reason is told to arm."""
    monkeypatch.setattr(conductor_patrol, "has_active_patrol", lambda _state, _key: active)
    assert conductor_patrol.patrol_note(None, CONDUCTOR, reason) == note


# Runtime fabric on (``conductor_patrol_fabric``): the gateway arms the fabric's text,
# and the fire-time set also holds the four texts on runs armed.
ON_RUN_PATROL_FINGERPRINTS = (
    "a2d44d14fae34daf6ec08899a1a9ddeabb173943707ff370235228afc8f26373",
    "d5fe1660d11d98618dfac8971f31f746b3621ae7f9e1e6216289c53733a57753",
    "3b4c890273571fab4cefbdd87083d354b9864a71b285a017f79dd3d1c9bbfa8f",
    "46e56c74c9ad5351c27fb86b329a0d722105fb89122803e7e7038553fe00ad28",
)


@pytest.mark.asyncio
async def test_a_gateway_with_the_fabric_on_arms_the_fabrics_patrol_text(
    svc, audits, runtime_fabric_on
):
    """On, the row stores main's text, as main arms it, and the fire sends the fabric's
    (``conductor_patrol_fabric.fire_text_on``): a restart with the switch off finds a
    row main would have written."""
    from kiro_crew import fabric_texts

    item_id = await _setup()
    await _bind(item_id, WORKER)

    on_text = fabric_texts.text("patrol_message", conductor_patrol.PATROL_MESSAGE)
    assert on_text != conductor_patrol.PATROL_MESSAGE
    assert svc.added[0]["message"] == conductor_patrol.PATROL_MESSAGE
    armed = SimpleNamespace(
        message=svc.added[0]["message"],
        default_patrol=True,
        gate=True,
        banner="",
        judge=None,
        monitor=SimpleNamespace(kind=conductor_patrol.PATROL_WATCH, wake_instructions=""),
    )
    assert conductor_patrol.fire_text(armed) == on_text


def test_on_the_fire_time_set_adds_only_the_on_run_texts(runtime_fabric_on):
    from kiro_crew.conductor_patrol_fabric import on_run_messages

    shipped = {
        sha256(t.encode("utf-8")).hexdigest() for t in conductor_patrol.SHIPPED_PATROL_MESSAGES
    }
    on_run = {sha256(t.encode("utf-8")).hexdigest() for t in on_run_messages()}
    assert on_run == set(ON_RUN_PATROL_FINGERPRINTS) and not on_run & shipped
    for text in on_run_messages():
        armed = SimpleNamespace(
            message=text,
            default_patrol=True,
            gate=True,
            banner="",
            judge=None,
            monitor=SimpleNamespace(kind=conductor_patrol.PATROL_WATCH, wake_instructions=""),
        )
        assert conductor_patrol.is_fixed_patrol_payload(armed)


def test_the_patrol_names_the_summary_read_and_settle_and_old_loops_still_pass(
    runtime_fabric_on,
):
    """A large board's read and a batch of done items are named in the patrol text the
    fabric arms; a loop armed with main's text still passes the fire-time check."""
    from kiro_crew import fabric_texts

    message = fabric_texts.text("patrol_message", conductor_patrol.PATROL_MESSAGE)
    assert "or with summary=true past about 30 items" in message
    assert "once a compact read comes back truncated" in message
    assert "With more than a few done items, call accept_eval with settle=true" in message
    assert "settle records that as a fail, so check it with item_id" in message
    old = next(
        text
        for text in conductor_patrol.SHIPPED_PATROL_MESSAGES
        if sha256(text.encode("utf-8")).hexdigest()
        == "0f3ef4bc582e521c6754c13a77664d49a4196fc146c0734eca404136b28b1546"
    )
    assert "summary=true" not in old
    armed = SimpleNamespace(
        message=old,
        default_patrol=True,
        gate=True,
        banner="",
        judge=None,
        monitor=SimpleNamespace(kind=conductor_patrol.PATROL_WATCH, wake_instructions=""),
    )
    assert conductor_patrol.is_fixed_patrol_payload(armed)
