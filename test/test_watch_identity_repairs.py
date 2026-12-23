"""Named operations and preflight readings must address the same watch."""

import asyncio
import json
from copy import deepcopy

import pytest
from aiohttp.test_utils import make_mocked_request
from autonudge_helpers import _enable  # noqa: F401

from kiro_crew import autonudge
from kiro_crew import autonudge_watches as watches
from kiro_crew import mcp_core, routing_core
from kiro_crew.autonudge import AutoNudgeService, MonitorUpdateConflict
from kiro_crew.config.service_sections import RoutingConfig
from kiro_crew.dashboard import session_directive_apply_monitor as apply_monitor
from kiro_crew.dashboard.handlers import autonudge as handlers
from kiro_crew.dashboard.handlers.autonudge import _watch_reading
from kiro_crew.mcp_tools.control_parts import monitor
from kiro_crew.monitoring.models import MONITOR_STOP_USER, MonitorBudgets
from kiro_crew.watch_queries import AutoNudgeLoopDrives

SLOT = "chat-1-123"
PR_A = "https://github.com/acme/widgets/pull/1"
PR_B = "https://github.com/acme/widgets/pull/2"


def _mode(monkeypatch, core, fallback=()):
    config = RoutingConfig(core=core, fallback=list(fallback))
    monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: config)


@pytest.fixture
def svc(tmp_path, monkeypatch):
    service = AutoNudgeService(base_dir=tmp_path)
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)
    yield service
    service.stop()


async def _arm(svc, target):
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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "core,fallback", [("off", ()), ("shadow", ()), ("on", ("watches",)), ("on", ())]
)
@pytest.mark.parametrize("action", ["_monitor_stop", "_autonudge_stop", "_monitor_update"])
async def test_named_directive_never_mutates_a_different_watch(
    svc, monkeypatch, core, fallback, action
):
    _mode(monkeypatch, core, fallback)
    await svc.start()
    row = await _arm(svc, PR_A)
    before = deepcopy(row)
    with pytest.raises(apply_monitor._DirectiveDenied, match="No watch"):
        await getattr(apply_monitor, action)(
            None, f"dashboard:{SLOT}", {"watch_id": f"pr:{PR_B}", "patch": {"cadence_secs": 120}}
        )
    assert row == before
    assert watches.resolve_target(svc, SLOT) == (row, "")
    assert watches.resolve_target(svc, SLOT, f"pr:{PR_A}") == (row, "")
    assert watches.resolve_target(svc, SLOT, row.id) == (row, "")


@pytest.mark.asyncio
@pytest.mark.parametrize("retained", [False, True])
async def test_retarget_cannot_take_a_siblings_identity(svc, monkeypatch, retained):
    _mode(monkeypatch, "on")
    await svc.start()
    first = await _arm(svc, PR_A)
    second = await _arm(svc, PR_B)
    if retained:
        await svc.stop_monitor(first.id)
    before = deepcopy(svc.list_all())
    with pytest.raises(MonitorUpdateConflict, match="watch"):
        await svc.update_monitor(second.id, target=PR_A)
    assert svc.list_all() == before
    changed = await svc.update_monitor(second.id, target=PR_B + "0")
    assert watches.watch_identity(changed) == f"pr:{PR_B}0"


@pytest.mark.asyncio
async def test_stopped_records_do_not_consume_active_watch_capacity(svc, monkeypatch):
    _mode(monkeypatch, "on")
    await svc.start()
    retained = []
    for n in range(watches.MAX_WATCHES_PER_SLOT):
        row = await _arm(svc, f"{PR_A}{n}")
        await svc.stop_monitor(row.id, by_agent=True)
        retained.append(row)
    before = deepcopy(retained)
    for n in range(watches.MAX_WATCHES_PER_SLOT):
        assert (await _arm(svc, f"{PR_B}{n}")).active
    with pytest.raises(MonitorUpdateConflict, match="limit"):
        await _arm(svc, PR_B + "99")
    with pytest.raises(MonitorUpdateConflict, match="limit"):
        await _arm(svc, retained[0].monitor.target)
    assert retained == before
    assert all(svc.get_by_id(row.id) is row for row in retained)


@pytest.fixture
def preflight(monkeypatch):
    monkeypatch.setattr(mcp_core, "directive_capture_active", lambda: False)
    monkeypatch.setattr(
        mcp_core, "_resolve_session_key_strict", lambda *a, **kw: f"dashboard:{SLOT}"
    )
    monkeypatch.setattr(monitor, "_emit_directive", lambda *a, **kw: "requested")
    # An MCP subprocess has no gateway config. Only its HTTP reading carries mode.
    _mode(monkeypatch, "off")
    reading = {
        "watches_on": True,
        "enabled": True,
        "active": False,
        "monitor_id": "first",
        "monitor": {
            "kind": "github_pull_request",
            "target": PR_A,
            "outcome": "user_stop",
            "stopped_reason": MONITOR_STOP_USER,
        },
        "autonudge_loop": None,
    }
    monkeypatch.setattr(mcp_core, "_get", lambda *a, **kw: reading)
    return reading


@pytest.mark.parametrize("core", ["off", "on"])
@pytest.mark.parametrize("same_target", [False, True])
def test_arm_preflight_checks_only_its_own_retained_record(
    monkeypatch, preflight, core, same_target
):
    _mode(monkeypatch, "off" if core == "on" else "on")
    preflight["watches_on"] = core == "on"
    result = monitor.monitor_watch(
        "monitor_watch",
        {
            "kind": "github_pull_request",
            "target": PR_A if same_target else PR_B,
            "objective": "review_ready",
        },
    )
    assert ("NOT applied" in result) is (core == "off" or same_target)


@pytest.mark.parametrize("core", ["off", "on"])
@pytest.mark.parametrize("matched", [False, True])
def test_named_update_preflight_does_not_judge_a_sibling_kind(
    monkeypatch, preflight, core, matched
):
    _mode(monkeypatch, "off" if core == "on" else "on")
    preflight["watches_on"] = core == "on"
    preflight.update(monitor=None, autonudge_loop={"id": "first", "active": True})
    preflight["watches"] = [dict(preflight, watch_id="prompt")]
    if matched:
        preflight["watches"].append(
            {
                "watch_id": f"pr:{PR_B}",
                "monitor_id": "second",
                "active": True,
                "monitor": {"kind": "github_pull_request", "target": PR_B},
                "autonudge_loop": None,
            }
        )
    result = monitor.monitor_update(
        "monitor_update", {"watch_id": f"pr:{PR_B}", "also_wake_on": [PR_A]}
    )
    assert ("NOT applied" in result) is (core == "off")


@pytest.mark.parametrize("named", [False, True])
def test_matched_secondary_retained_stop_is_still_refused(monkeypatch, preflight, named):
    _mode(monkeypatch, "off")
    stopped = dict(preflight, watch_id=f"pr:{PR_A}")
    preflight.update(active=True, monitor=None, autonudge_loop={"id": "primary", "active": True})
    preflight["watches"] = [dict(preflight, watch_id="prompt"), stopped]
    if named:
        result = monitor.monitor_update(
            "monitor_update", {"watch_id": f"pr:{PR_A}", "interval_secs": 120}
        )
    else:
        result = monitor.monitor_watch(
            "monitor_watch",
            {"kind": "github_pull_request", "target": PR_A, "objective": "review_ready"},
        )
    assert "NOT applied" in result


@pytest.mark.asyncio
async def test_compact_inspection_keeps_watch_status_without_owner_fields(svc, monkeypatch):
    _mode(monkeypatch, "on")
    await svc.start()
    first = await _arm(svc, PR_A)
    second = await _arm(svc, PR_B)
    await svc.stop_monitor(first.id)
    reading = _watch_reading(first)
    single = monitor._compact_monitor_inspection(reading)
    assert "watches" not in single
    reading["watches"] = [_watch_reading(row) for row in (first, second)]
    reading["watches"][1]["monitor"]["owner_only"] = "withheld"
    compact = monitor._compact_monitor_inspection(reading)
    assert compact["watches"] == [
        {
            "watch_id": f"pr:{row.monitor.target}",
            "monitor_id": row.id,
            "kind": "github_pull_request",
            "target": row.monitor.target,
            "active": row.active,
            "stopped_reason": row.monitor.stopped_reason,
            "next_check": row.monitor.next_probe_at,
        }
        for row in (first, second)
    ]
    assert {key: value for key, value in compact.items() if key != "watches"} == single


@pytest.mark.asyncio
async def test_concurrent_retargets_cannot_claim_the_same_identity(svc, monkeypatch):
    _mode(monkeypatch, "on")
    await svc.start()
    first = await _arm(svc, PR_A)
    second = await _arm(svc, PR_B)
    results = await asyncio.gather(
        svc.update_monitor(first.id, target=PR_A + "0"),
        svc.update_monitor(second.id, target=PR_A + "0"),
        return_exceptions=True,
    )
    assert sum(isinstance(result, MonitorUpdateConflict) for result in results) == 1
    assert len({watches.watch_identity(row) for row in svc.list_all()}) == 2


@pytest.mark.parametrize("tool", ["monitor_start", "monitor_watch"])
def test_unknown_new_arm_keeps_session_hosting_refusal(monkeypatch, preflight, tool):
    _mode(monkeypatch, "on")
    preflight["hosting_refusal"] = "temporary sessions cannot host loops"
    result = monitor._arming_preflight_refusal(tool, f"dashboard:{SLOT}", watch_id="missing")
    assert "NOT applied" in result and "temporary sessions" in result


def test_unknown_named_update_defers_to_gateway(monkeypatch, preflight):
    _mode(monkeypatch, "on")
    preflight["hosting_refusal"] = "temporary sessions cannot host loops"
    assert (
        monitor._arming_preflight_refusal(
            "monitor_update", f"dashboard:{SLOT}", watch_id="missing", also_wake_on=True
        )
        == ""
    )


@pytest.mark.parametrize("watch_id", ["prompt", "work-ledger"])
def test_prompt_preflight_selects_its_own_stopped_row(monkeypatch, preflight, watch_id):
    _mode(monkeypatch, "on")
    row = {
        "watch_id": watch_id,
        "monitor": None,
        "autonudge_loop": {
            "id": "prompt-row",
            "active": False,
            "stopped_reason": autonudge.UNVERIFIED_ROW_REASON,
        },
    }
    preflight["watches"] = [dict(preflight, watch_id=f"pr:{PR_A}"), row]
    result = monitor._arming_preflight_refusal(
        "monitor_start", f"dashboard:{SLOT}", watch_id=watch_id
    )
    assert "held stopped" in result


def test_compact_plain_watch_has_status_but_not_prompt_text():
    reading = {
        "monitor": None,
        "watches": [
            {
                "watch_id": "prompt",
                "monitor_id": "plain",
                "active": False,
                "monitor": None,
                "autonudge_loop": {
                    "active": False,
                    "stopped_reason": "manual",
                    "next_due_ts": 0,
                    "message": "private prompt",
                    "stop_sentinel_path": "private path",
                },
            }
        ],
    }
    assert monitor._compact_monitor_inspection(reading)["watches"] == [
        {
            "watch_id": "prompt",
            "monitor_id": "plain",
            "active": False,
            "kind": "prompt",
            "stopped_reason": "manual",
            "next_check": 0,
        }
    ]


@pytest.mark.parametrize(
    ("stored", "asked"),
    [
        ("pr:https://github.com/o/r/pull/12", "pr:o/r#12"),
        ("pr:o/r#12", "pr:https://github.com/o/r/pull/12/"),
        ("pr:o/r#12", "pr:o/r#12"),
    ],
)
def test_a_pr_watch_is_named_by_either_spelling(stored: str, asked: str) -> None:
    from kiro_crew.autonudge_watches import same_watch

    assert same_watch(stored, asked)
    assert not same_watch(stored, "pr:o/r#13")


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["_monitor_stop", "_autonudge_stop", "_monitor_update"])
@pytest.mark.parametrize("by_loop_id", [False, True])
async def test_automated_wake_cannot_name_a_sibling(svc, monkeypatch, action, by_loop_id):
    _mode(monkeypatch, "on")
    await svc.start()
    own = await _arm(svc, PR_A)
    sibling = await _arm(svc, PR_B)
    before = deepcopy(svc.list_all())
    with pytest.raises(apply_monitor._DirectiveDenied, match="only its own watch"):
        await getattr(apply_monitor, action)(
            None,
            f"dashboard:{SLOT}",
            {
                "watch_id": sibling.id if by_loop_id else f"pr:{PR_B}",
                "patch": {"cadence_secs": 120},
            },
            wake_loop_id=own.id,
        )
    assert svc.list_all() == before
    # Human requests keep named lookup; a wake can name its own row either way.
    assert watches.resolve_target(svc, SLOT, sibling.id) == (sibling, "")
    for name in ("", own.id, "pr:acme/widgets#1", f"pr:{PR_A}"):
        assert watches.resolve_target(svc, SLOT, name, wake_loop_id=own.id) == (own, "")
    for name in ("", sibling.id):
        row, refusal = watches.resolve_target(svc, SLOT, name, wake_loop_id="removed")
        assert row is None and "no longer" in refusal


@pytest.mark.parametrize("flag", [False, None])
def test_preflight_without_gateway_on_flag_keeps_legacy_answers(monkeypatch, preflight, flag):
    _mode(monkeypatch, "on")
    if flag is None:
        preflight.pop("watches_on")
    else:
        preflight["watches_on"] = flag
    result = monitor._arming_preflight_refusal(
        "monitor_watch", f"dashboard:{SLOT}", watch_id=f"pr:{PR_B}"
    )
    assert "NOT applied" in result and "STOPPED monitor" in result


async def _session_reading(monkeypatch, service):
    monkeypatch.setattr(handlers, "_autonudge_get", lambda: service)
    request = make_mocked_request(
        "GET", "/api/autonudge/session-monitor", headers={"X-Session-Key": f"dashboard:{SLOT}"}
    )
    request["internal_auth"] = True
    response = await handlers.api_session_monitor_get(request)
    assert response.status == 200
    return json.loads(response.body)


@pytest.mark.asyncio
@pytest.mark.parametrize("core", ["off", "on"])
@pytest.mark.parametrize("armed", [False, True])
async def test_session_reading_carries_gateway_mode_only_when_on(svc, monkeypatch, core, armed):
    _mode(monkeypatch, core)
    await svc.start()
    if armed:
        await _arm(svc, PR_A)
    reading = await _session_reading(monkeypatch, svc)
    assert reading.get("watches_on") is (True if core == "on" else None)
    assert "watches" not in reading
    assert "watches_on" not in await _session_reading(monkeypatch, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("core,fallback", [("off", ()), ("shadow", ()), ("on", ("watches",))])
async def test_live_watch_rollback_waits_for_restart(svc, monkeypatch, tmp_path, core, fallback):
    _mode(monkeypatch, "on")
    await svc.start()
    primary = await _arm(svc, PR_A)
    secondary = await svc.add(
        slot_key=SLOT, message="check", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    query = AutoNudgeLoopDrives(lambda: svc, mode=lambda: routing_core.mode("watches"))
    primary.waiting_on_person = True
    _mode(monkeypatch, core, fallback)
    assert watches.watches_on(svc)
    assert watches.slot_rows(svc, SLOT) == [primary, secondary]
    assert watches.resolve_target(svc, SLOT, "prompt") == (secondary, "")
    assert secondary.id in svc._timers
    assert query.drives(SLOT)
    reading = await _session_reading(monkeypatch, svc)
    assert reading["watches_on"] is True
    assert {row["monitor_id"] for row in reading["watches"]} == {primary.id, secondary.id}
    # Arming and lifecycle hooks still operate on the same set as the timers.
    with pytest.raises(MonitorUpdateConflict):
        await svc.add(slot_key=SLOT, message="same", idle_secs=1800, replace_existing=False)
    svc.notify_approval_stalled(SLOT)
    await asyncio.wait_for(asyncio.gather(*svc._inflight_adds), timeout=30)
    assert primary.approval_stalled and secondary.approval_stalled
    svc.stop()
    restarted = AutoNudgeService(base_dir=tmp_path)
    try:
        await restarted.start()
        assert not watches.watches_on(restarted)
        assert [row.id for row in watches.slot_rows(restarted, SLOT)] == [primary.id]
        assert restarted.get_by_id(secondary.id) is None
        assert secondary.id not in restarted._timers
        assert [row["id"] for row in restarted._store.held_watches] == [secondary.id]
        reading = await _session_reading(monkeypatch, restarted)
        assert "watches_on" not in reading and "watches" not in reading
    finally:
        restarted.stop()


@pytest.mark.asyncio
async def test_live_enable_does_not_change_running_off_service(svc, monkeypatch):
    _mode(monkeypatch, "off")
    await svc.start()
    primary = await _arm(svc, PR_A)
    _mode(monkeypatch, "on")
    assert not watches.watches_on(svc)
    with pytest.raises(MonitorUpdateConflict):
        await _arm(svc, PR_B)
    assert watches.slot_rows(svc, SLOT) == [primary]


@pytest.mark.parametrize(
    "core,fallback,advertised",
    [("off", (), False), ("shadow", (), False), ("on", ("watches",), False), ("on", (), True)],
)
def test_watch_id_is_advertised_only_while_watches_is_on(monkeypatch, core, fallback, advertised):
    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mcp_tools.control_parts.schemas import schemas

    _mode(monkeypatch, core, fallback)
    # The schema builder reads the config's own routing section (a stdio server has
    # no watcher and loads the file), so the config it reads carries the mode.
    cfg = KiroCrewConfig()
    cfg.routing = RoutingConfig(core=core, fallback=list(fallback))
    monkeypatch.setattr(live, "snapshot", lambda: cfg)
    by_name = {tool["name"]: tool for tool in schemas()}
    for name in ("autonudge_stop", "monitor_stop", "monitor_update"):
        properties = by_name[name]["inputSchema"]["properties"]
        assert ("watch_id" in properties) is advertised, name


@pytest.mark.asyncio
async def test_resuming_a_paused_watch_meets_the_slot_capacity(svc, monkeypatch):
    _mode(monkeypatch, "on")
    await svc.start()
    prompt = await svc.add(
        slot_key=SLOT, message="check", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    await svc.update(prompt.id, active=False, stopped_reason="manual")
    for n in range(watches.MAX_WATCHES_PER_SLOT):
        await _arm(svc, f"https://github.com/acme/widgets/pull/{n + 10}")
    with pytest.raises(MonitorUpdateConflict):
        await svc.update(prompt.id, active=True)
    assert svc.get_by_id(prompt.id).active is False
    assert sum(lp.active for lp in watches.find_all(svc, SLOT)) == watches.MAX_WATCHES_PER_SLOT


def test_a_process_with_no_config_watcher_reads_the_mode_from_disk(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.config import live
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.mcp_tools.control_parts.schemas import schemas

    monkeypatch.setattr(live, "snapshot", lambda: None)
    disk = SimpleNamespace(routing=RoutingConfig(core="on", fallback=[]))
    monkeypatch.setattr(KiroCrewConfig, "load", classmethod(lambda cls, *a, **k: disk))
    monkeypatch.setattr(routing_core, "routing_of", lambda cfg: cfg.routing)
    from kiro_crew import automation_writes

    # The shared helper never reads the file (a gateway caller must not block on
    # disk); the stdio readers pass the config they read themselves.
    assert routing_core.mode("watches") == "off"
    by_name = {tool["name"]: tool for tool in schemas()}
    assert "watch_id" in by_name["monitor_stop"]["inputSchema"]["properties"]
    assert automation_writes._mode() == "on"


@pytest.mark.asyncio
async def test_a_session_close_answers_every_watch_it_retired(svc, monkeypatch):
    _mode(monkeypatch, "on")
    await svc.start()
    primary = await _arm(svc, PR_A)
    sibling = await svc.add(
        slot_key=SLOT, message="check", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    retired = await svc.retire_slot(SLOT)
    assert [row.id for row in retired] == [primary.id, sibling.id]


async def _held_restart(svc, monkeypatch, tmp_path):
    """A primary PR watch plus a sibling prompt watch, then a restart with watches off."""
    _mode(monkeypatch, "on")
    await svc.start()
    primary = await _arm(svc, PR_A)
    await svc.add(
        slot_key=SLOT, message="check", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    svc.stop()
    _mode(monkeypatch, "off")
    held = AutoNudgeService(base_dir=tmp_path)
    await held.start()
    return held, primary


def test_both_retire_passes_are_restored_each_once():
    from types import SimpleNamespace

    from kiro_crew.dashboard.chat_api.slot_nudge_retire import _union_retired

    monitor, prompt = SimpleNamespace(id="m"), SimpleNamespace(id="p")
    late_monitor = SimpleNamespace(id="m")
    merged = _union_retired([monitor, prompt, {"id": "h"}], [late_monitor])
    assert merged == [monitor, prompt, {"id": "h"}]
    assert _union_retired(None, [late_monitor]) == [late_monitor]


@pytest.mark.asyncio
async def test_a_paused_first_watch_does_not_hide_an_active_sibling(svc, monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_utils
    from kiro_crew.dashboard import chat_utils_completion as completion
    from kiro_crew.dashboard import stop_report_hold

    _mode(monkeypatch, "on")
    await svc.start()
    first = await svc.add(
        slot_key=SLOT, message="first", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    await _arm(svc, PR_A)
    await svc.update(first.id, active=False, stopped_reason="manual")
    monkeypatch.setattr(stop_report_hold, "holds", lambda slot: True)
    # Through the facade: more than one owner binds the name.
    monkeypatch.setattr(chat_utils, "effective_session_key", lambda slot: SLOT)
    slot = SimpleNamespace(key=SLOT, _pending_synthesis=False)
    state = SimpleNamespace(workflow_service=None)
    assert await completion.background_wake_pending(state, slot, "test") is True


@pytest.mark.asyncio
async def test_a_close_leaves_held_watches_until_it_commits(svc, monkeypatch, tmp_path):
    held, primary = await _held_restart(svc, monkeypatch, tmp_path)
    try:
        await held.retire_monitor_for_session_close(primary.id)
        retired = await held.retire_slot(SLOT)
        assert len(held._store.held_watches) == 1, "a close that may still fail keeps them"
        assert all(not isinstance(row, dict) for row in retired)
        assert await held.forget_held(SLOT) is True
        assert held._store.held_watches == []
    finally:
        held.stop()
    reread = AutoNudgeService(base_dir=tmp_path)
    try:
        await reread.start()
        assert reread._store.held_watches == []
    finally:
        reread.stop()
    _mode(monkeypatch, "on")
    reopened = AutoNudgeService(base_dir=tmp_path)
    try:
        await reopened.start()
        assert not any(row.active for row in watches.find_all(reopened, SLOT))
    finally:
        reopened.stop()


@pytest.mark.asyncio
async def test_a_retirement_that_fails_part_way_names_every_watch_for_rollback(svc, monkeypatch):
    from kiro_crew.dashboard.chat_handlers import _NudgeRetireFailed, _retire_slot_nudge_loop

    _mode(monkeypatch, "on")
    await svc.start()
    first = await svc.add(
        slot_key=SLOT, message="first", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    second = await _arm(svc, PR_A)

    async def fail_after_first(slot_key):
        await svc._remove_unserialized(first.id, stop_reason="session_closed")
        raise OSError("disk full")

    monkeypatch.setattr(svc, "retire_slot", fail_after_first)
    with pytest.raises(_NudgeRetireFailed) as caught:
        await _retire_slot_nudge_loop(SLOT)
    assert {row.id for row in caught.value.loop} == {first.id, second.id}


def test_preflight_matches_a_short_pr_id_to_its_url_form():
    reading = {
        "watches": [
            {"monitor_id": "m-1", "monitor": {"kind": "github_pull_request", "target": PR_A}},
            {"monitor_id": "m-2", "monitor": {"kind": "github_pull_request", "target": PR_B}},
        ]
    }
    row = monitor._preflight_watch_reading(reading, "pr:acme/widgets#1")
    assert row is not None and row["monitor_id"] == "m-1"
    assert monitor._preflight_watch_reading(reading, "m-2")["monitor_id"] == "m-2"
    assert monitor._preflight_watch_reading(reading, "pr:acme/widgets#9") is None


@pytest.mark.asyncio
async def test_an_update_cannot_give_a_watch_a_siblings_identity(svc, monkeypatch):
    _mode(monkeypatch, "on")
    await svc.start()
    prompt = await svc.add(
        slot_key=SLOT, message="check", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    ledger = await svc.add(
        slot_key=SLOT,
        message="patrol",
        idle_secs=1800,
        max_cycles=48,
        watch="work-ledger",
        replace_existing=False,
    )
    assert watches.watch_identity(ledger) == watches.WORK_LEDGER_WATCH
    with pytest.raises(MonitorUpdateConflict):
        await svc.update(prompt.id, watch="work-ledger")
    assert watches.watch_identity(svc.get_by_id(prompt.id)) == watches.PROMPT_WATCH


@pytest.mark.asyncio
async def test_a_sibling_re_pointed_at_the_ledger_answers_to_its_new_name(svc, monkeypatch):
    _mode(monkeypatch, "on")
    await svc.start()
    await _arm(svc, PR_A)
    prompt = await svc.add(
        slot_key=SLOT, message="check", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    assert prompt.watch_id == watches.PROMPT_WATCH
    await svc.update(prompt.id, watch="work-ledger")
    moved = svc.get_by_id(prompt.id)
    assert watches.watch_identity(moved) == watches.WORK_LEDGER_WATCH
    assert watches.resolve_target(svc, SLOT, "work-ledger") == (moved, "")


@pytest.mark.parametrize(
    "a,b",
    [
        ("pr:https://github.com/Acme/Widgets/pull/1", "pr:acme/widgets#1"),
        ("pr:Acme/Widgets#1", "pr:https://github.com/acme/WIDGETS/pull/1/"),
    ],
)
def test_a_pr_watch_id_ignores_owner_and_repo_case(a, b):
    assert watches.same_watch(a, b)
    assert not watches.same_watch(a, "pr:acme/widgets#2")


@pytest.mark.asyncio
async def test_a_stopped_pr_watch_is_met_again_under_another_capitalization(svc, monkeypatch):
    _mode(monkeypatch, "on")
    await svc.start()
    await _arm(svc, "https://github.com/acme/widgets/pull/9")
    mixed = await _arm(svc, "https://github.com/Acme/Widgets/pull/1")
    existing, _placement = watches.arm_existing(
        svc, SLOT, watches.monitor_watch_id("github_pull_request", PR_A)
    )
    assert existing is mixed
    assert mixed.monitor.target == "https://github.com/Acme/Widgets/pull/1"


async def _armed_then_held(svc, monkeypatch, tmp_path):
    """A primary PR watch plus a sibling prompt watch, held by a restart with watches
    off; answers the sibling's id."""
    _mode(monkeypatch, "on")
    await svc.start()
    await _arm(svc, PR_A)
    sibling = await svc.add(
        slot_key=SLOT, message="check", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    svc.stop()
    return sibling.id


async def _restart_on(monkeypatch, tmp_path, closed):
    _mode(monkeypatch, "on")
    service = AutoNudgeService(base_dir=tmp_path, session_closed=closed)
    await service.start()
    return service


@pytest.mark.asyncio
async def test_a_failed_held_drop_cannot_reopen_a_closed_session(svc, monkeypatch, tmp_path):
    sibling = await _armed_then_held(svc, monkeypatch, tmp_path)
    _mode(monkeypatch, "off")
    held = AutoNudgeService(base_dir=tmp_path)
    try:
        await held.start()

        async def refuse(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(held, "_persist_locked", refuse)
        with pytest.raises(OSError):
            await held.forget_held(SLOT)
        assert len(held._store.held_watches) == 1  # still on disk, as the close left it
    finally:
        held.stop()
    reopened = await _restart_on(monkeypatch, tmp_path, lambda slot: True)
    try:
        assert reopened.get_by_id(sibling) is None
        assert reopened._store.held_watches == []
    finally:
        reopened.stop()
    reread = await _restart_on(monkeypatch, tmp_path, lambda slot: True)
    try:
        assert reread.get_by_id(sibling) is None  # dropped from disk, not just skipped
    finally:
        reread.stop()


@pytest.mark.asyncio
async def test_a_crash_between_close_and_drop_leaves_no_live_row(svc, monkeypatch, tmp_path):
    sibling = await _armed_then_held(svc, monkeypatch, tmp_path)
    # The close committed and the process died before forget_held ran.
    reopened = await _restart_on(monkeypatch, tmp_path, lambda slot: slot == SLOT)
    try:
        assert reopened.get_by_id(sibling) is None
    finally:
        reopened.stop()


@pytest.mark.asyncio
async def test_a_reopened_or_unloaded_session_still_arms_its_watch(svc, monkeypatch, tmp_path):
    sibling = await _armed_then_held(svc, monkeypatch, tmp_path)
    reopened = await _restart_on(monkeypatch, tmp_path, lambda slot: False)
    try:
        assert reopened.get_by_id(sibling).active is True
    finally:
        reopened.stop()


@pytest.mark.asyncio
async def test_an_unreadable_closed_marker_holds_the_watch_unarmed(
    svc, monkeypatch, tmp_path, caplog
):
    sibling = await _armed_then_held(svc, monkeypatch, tmp_path)

    def unreadable(slot):
        raise OSError("transcript locked")

    for closed in (lambda slot: None, unreadable):
        reopened = await _restart_on(monkeypatch, tmp_path, closed)
        try:
            assert reopened.get_by_id(sibling) is None
            assert [row["id"] for row in reopened._store.held_watches] == [sibling]
        finally:
            reopened.stop()
    assert "closed state could not be read" in caplog.text
    reopened = await _restart_on(monkeypatch, tmp_path, lambda slot: False)
    try:
        assert reopened.get_by_id(sibling).active is True  # never deleted on unknown
    finally:
        reopened.stop()


@pytest.mark.asyncio
async def test_a_closed_sessions_terminal_watch_keeps_its_outcome(svc, monkeypatch, tmp_path):
    from kiro_crew.monitoring.models import MonitorOutcome

    _mode(monkeypatch, "on")
    await svc.start()
    await _arm(svc, PR_A)
    secondary = await _arm(svc, PR_B)
    await svc.retire_monitor_for_session_close(secondary.id)
    svc.stop()
    for _ in range(2):  # the first load writes its store; the second reads that write
        reopened = await _restart_on(monkeypatch, tmp_path, lambda slot: True)
        try:
            kept = reopened.get_by_id(secondary.id)
            assert kept is not None, "a closed session's outcome is history, not a live watch"
            assert kept.active is False
            assert kept.monitor.outcome is MonitorOutcome.SESSION_CLOSE
        finally:
            reopened.stop()


@pytest.mark.asyncio
async def test_a_close_keeps_a_held_watch_that_already_stopped(svc, monkeypatch, tmp_path):
    _mode(monkeypatch, "on")
    await svc.start()
    await _arm(svc, PR_A)
    stopped = await svc.add(
        slot_key=SLOT, message="check", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    await svc.update(stopped.id, active=False, stopped_reason="manual")
    svc.stop()
    _mode(monkeypatch, "off")
    held = AutoNudgeService(base_dir=tmp_path)
    try:
        await held.start()
        await held.forget_held(SLOT)
        assert [row["id"] for row in held._store.held_watches] == [stopped.id]
    finally:
        held.stop()
    reopened = await _restart_on(monkeypatch, tmp_path, lambda slot: True)
    try:
        assert reopened.get_by_id(stopped.id).active is False
    finally:
        reopened.stop()


def test_the_gateway_reads_the_closed_marker_the_close_commits(tmp_path):
    from kiro_crew.history import ConversationLog
    from kiro_crew.session_closed_marker import persisted_session_closed

    log = ConversationLog(base_dir=tmp_path)
    assert persisted_session_closed(None, SLOT, {}) is None
    assert persisted_session_closed(log, SLOT, {}) is None  # no transcript yet
    log.append("dashboard:" + SLOT, "user", "hi")
    log.update_metadata("dashboard:" + SLOT, {"closed": True})
    assert persisted_session_closed(log, SLOT, {}) is True
    log.update_metadata("dashboard:" + SLOT, {"closed": False})
    assert persisted_session_closed(log, SLOT, {}) is False


# Every kind of slot that can hold a watch, by (slot name, the transcript its close
# writes, the open-tab snapshot's entry for it while open). The marker is read the
# way the restore reads the tab, so each one's own transcript answers.
_SLOT_KINDS = {
    "dashboard": ("chat-7-123", "dashboard:chat-7-123", None),
    "cron": ("cron-0123abcd", "cron:0123abcd", None),
    "cron_run": ("cron-0123abcd-r1", "cron:0123abcd:r1", None),
    "channel_origin": ("slack_1785370133.085469", "slack_1785370133.085469", None),
    "slack_linked": ("chat-9-456", "slack:1785370133.000001", "slack:1785370133.000001"),
    "bot_chat": ("member-bob", "dashboard:member-bob", None),
    "worker": ("member-ab12-0f0f0f0f", "dashboard:member-ab12-0f0f0f0f", None),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", sorted(_SLOT_KINDS))
@pytest.mark.parametrize("state", ["open", "closed", "unreadable"])
async def test_every_slot_kind_reads_the_closed_marker_its_close_writes(
    svc, monkeypatch, tmp_path, kind, state
):
    from kiro_crew.history import ConversationLog
    from kiro_crew.session_closed_marker import persisted_session_closed

    slot, transcript, recorded = _SLOT_KINDS[kind]
    _mode(monkeypatch, "on")
    await svc.start()
    await svc.add_monitor(
        slot_key=slot,
        kind="github_pull_request",
        target=PR_A,
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(),
        replace_existing=False,
        replace_stopped=True,
    )
    sibling = await svc.add(
        slot_key=slot, message="check", idle_secs=1800, max_cycles=48, replace_existing=False
    )
    svc.stop()
    log = ConversationLog(base_dir=tmp_path / "history")
    await asyncio.to_thread(log.append, transcript, "user", "hi")
    await asyncio.to_thread(log.update_metadata, transcript, {"closed": state == "closed"})
    # A close drops the tab from the open-tab snapshot; an open tab is in it.
    transcripts = {slot: recorded} if recorded and state != "closed" else {}
    if state == "unreadable":
        monkeypatch.setattr(log, "get_metadata_status", lambda key: ({}, False))
    reopened = await _restart_on(
        monkeypatch, tmp_path, lambda key: persisted_session_closed(log, key, transcripts)
    )
    try:
        row = reopened.get_by_id(sibling.id)
        held = [r["id"] for r in reopened._store.held_watches]
        if state == "open":
            assert row is not None and row.active is True
        elif state == "closed" and recorded is None:
            assert row is None and held == []
        else:
            # Unreadable, or a closed linked tab, which the snapshot does not
            # name: never armed, never deleted.
            assert row is None and held == [sibling.id]
    finally:
        reopened.stop()
