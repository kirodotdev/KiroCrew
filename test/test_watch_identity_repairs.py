"""Named operations and preflight readings must address the same watch."""

import asyncio
from copy import deepcopy

import pytest
from autonudge_helpers import _enable  # noqa: F401

from kiro_crew import autonudge
from kiro_crew import autonudge_watches as watches
from kiro_crew import mcp_core, routing_core
from kiro_crew.autonudge import AutoNudgeService, MonitorUpdateConflict
from kiro_crew.config.service_sections import RoutingConfig
from kiro_crew.dashboard import session_directive_apply_monitor as apply_monitor
from kiro_crew.dashboard.handlers.autonudge import _watch_reading
from kiro_crew.mcp_tools.control_parts import monitor
from kiro_crew.monitoring.models import MONITOR_STOP_USER, MonitorBudgets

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
    reading = {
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
    _mode(monkeypatch, core)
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
    _mode(monkeypatch, core)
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
    _mode(monkeypatch, "on")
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
