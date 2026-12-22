"""The ``on`` siblings of the tests ``watches_part.watches_part_off`` pins to today.

Per-watch identity (``routing.core`` part ``watches``) is the owner-approved change: a
create-only arm of a DIFFERENT watch (another pull request, a prompt loop beside a structured watch,
the patrol beside either) arms beside the slot's existing row instead of being refused
or displacing it. Every rule those pinned tests assert still holds for the SAME watch,
and the existing row is never touched by a sibling's arm, so no evidence is lost.

An explicit replace (``replace_existing=True``: the dashboard create, a person's own
replace) is NOT part of that change: it ends the watch it stands for exactly as today and
leaves only unrelated watches (the patrol) beside it.

Each test here names the pinned tests it stands beside.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from autonudge_helpers import _enable  # noqa: F401

from kiro_crew import autonudge, autonudge_authz, autonudge_watches, conductor_patrol, routing_core
from kiro_crew.autonudge import AutoNudgeService, MonitorUpdateConflict
from kiro_crew.config.service_sections import RoutingConfig
from kiro_crew.dashboard.session_directive_apply import apply_session_directive
from kiro_crew.monitoring.models import (
    MONITOR_STATE_VERSION,
    MONITOR_STOP_AGENT,
    MONITOR_STOP_USER,
    MonitorBudgets,
    MonitorOutcome,
)

SLOT = "chat-1-123"
PR_A = "https://github.com/acme/widgets/pull/123"
PR_B = "https://github.com/acme/widgets/pull/456"


@pytest.fixture(autouse=True)
def _watches_on(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    routing = RoutingConfig(core="on", fallback=[])
    _floor_monkeypatch.setattr(routing_core, "routing_of", lambda _cfg: routing)


@pytest.fixture
def svc(tmp_path, monkeypatch):
    service = AutoNudgeService(base_dir=tmp_path)
    monkeypatch.setattr(autonudge, "get_instance", lambda: service)
    monkeypatch.setattr(
        autonudge_authz, "sel", lambda: SimpleNamespace(log_tool_invocation=lambda **kw: None)
    )
    yield service
    service.stop()


async def _watch(svc: AutoNudgeService, target: str, **kw: Any) -> Any:
    kw.setdefault("replace_existing", False)
    kw.setdefault("replace_stopped", True)
    return await svc.add_monitor(
        slot_key=SLOT,
        kind="github_pull_request",
        target=target,
        objective="review_ready",
        cadence_secs=60,
        budgets=MonitorBudgets(),
        **kw,
    )


async def _prompt(svc: AutoNudgeService, **kw: Any) -> Any:
    kw.setdefault("replace_existing", False)
    kw.setdefault("replace_stopped", True)
    return await svc.add(slot_key=SLOT, message="my own loop", idle_secs=300, **kw)


async def _patrol(svc: AutoNudgeService) -> Any:
    return await svc.add(
        slot_key=SLOT,
        message=conductor_patrol.PATROL_MESSAGE,
        idle_secs=600,
        max_cycles=300,
        watch="work-ledger",
        replace_existing=False,
        default_patrol=True,
    )


def _user_stop(row: Any) -> None:
    row.active = False
    row.monitor.outcome = MonitorOutcome.USER_STOP
    row.monitor.stopped_reason = MONITOR_STOP_USER


def _agent_stop(row: Any) -> None:
    row.active = False
    row.monitor.outcome = MonitorOutcome.USER_STOP
    row.monitor.stopped_reason = MONITOR_STOP_AGENT


def _in_flight(row: Any) -> None:
    row.monitor.wake_in_flight = True
    row.monitor.last_wake_fingerprint = "fp-1"


def _terminal(row: Any) -> None:
    row.active = False
    row.monitor.outcome = MonitorOutcome.SUCCESS


def _future(row: Any) -> None:
    row.active = False
    row.monitor.version = MONITOR_STATE_VERSION + 1


#: The states of the slot's first watch the pinned tests refuse or displace over.
STATES = {
    "active": lambda row: None,
    "wake-in-flight": _in_flight,
    "user-stopped": _user_stop,
    "agent-stopped": _agent_stop,
    "terminal": _terminal,
    "future-version": _future,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("state", sorted(STATES))
@pytest.mark.parametrize("second", ["other-pr", "prompt"])
async def test_a_different_watch_arms_beside_and_leaves_the_first_untouched(
    svc, state, second
) -> None:
    """Beside: test_autonudge_add_replace (inflight wake, occupied slot, terminal record,
    merged / target-unavailable / user-stopped / quarantined / future-version monitor,
    legacy loop over a monitor), test_monitor_agent_stop_rearm (TestTheServiceRule, TestWhoStoppedIsRecorded,
    TestARestartKeepsTheRule, TestTheStopRecordIsKept), test_monitor_retained_stop_false_ack,
    test_monitor_clear_retained. Every arm here is create-only (``monitor_watch`` /
    ``monitor_start``); an explicit replace keeps today's behaviour (below)."""
    await svc.start()
    first = await _watch(svc, PR_A)
    STATES[state](first)
    before = (first.active, first.monitor.outcome, first.monitor.version)
    beside = await (_watch(svc, PR_B) if second == "other-pr" else _prompt(svc))
    assert svc.get_by_id(first.id) is first
    assert svc.get_by_slot(SLOT) is first
    assert (first.active, first.monitor.outcome, first.monitor.version) == before
    assert beside.active and beside.watch_id
    assert {lp.id for lp in svc.list_all()} == {first.id, beside.id}


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["active", "wake-in-flight", "user-stopped", "future-version"])
async def test_the_same_watch_keeps_every_refusal(svc, state) -> None:
    """The pinned rules, for the same watch, under on (incl. the same-target case of
    test_user_stop_then_any_target_is_refused)."""
    await svc.start()
    first = await _watch(svc, PR_A)
    STATES[state](first)
    with pytest.raises(MonitorUpdateConflict):
        await _watch(svc, PR_A)
    assert svc.list_all() == [first]


@pytest.mark.asyncio
async def test_an_agent_stopped_watch_is_re_armed_in_place_for_the_same_target(svc) -> None:
    """Beside the stop-record tests of TestTheStopRecordIsKept: only a re-arm of the SAME
    watch replaces the agent-stopped row (and so writes its stop record first); another
    target leaves it, so nothing is replaced and no record is owed."""
    await svc.start()
    first = await _watch(svc, PR_A)
    _loop, error, _status = await autonudge_authz.authorize_and_stop_monitor(
        svc=svc,
        loop_id=first.id,
        session_key=SLOT,
        source="mcp-directive",
        caller="session-directive",
        user_reason="merged",
        by_agent=True,
    )
    assert error is None
    beside = await _watch(svc, PR_B)
    assert svc.get_by_id(first.id) is first
    await svc.remove(beside.id)
    again = await _watch(svc, PR_A)
    assert svc.get_by_id(first.id) is None and svc.list_all() == [again]


@pytest.mark.asyncio
@pytest.mark.parametrize("own", ["monitor_start", "monitor_watch"])
@pytest.mark.parametrize("mid_wake", [False, True])
async def test_an_own_arm_runs_beside_an_active_default_patrol(svc, own, mid_wake) -> None:
    """Beside: test_conductor_patrol (own arm replaces the default, mid wake, a firing
    default, no fired frame after a displaced wake, monitor_watch replaces / 409s,
    a person-stopped default stays evidence), test_autonudge_shutdown_ledger_patrol
    (displaced default patrol wakes). Both own arms are create-only; an explicit
    replace is :func:`test_an_explicit_replace_behaves_as_today_and_leaves_the_patrol`."""
    await svc.start()
    default = await _patrol(svc)
    timer = svc._timers[default.id]
    if mid_wake:
        default.monitor.wake_in_flight = True
    mine = await (_prompt(svc) if own == "monitor_start" else _watch(svc, PR_A))
    assert svc.get_by_id(default.id) is default and default.active
    assert svc._timers[default.id] is timer and not timer.cancelled()
    assert mine.active and svc.get_by_id(mine.id) is mine


@pytest.mark.asyncio
async def test_a_person_stopped_default_patrol_stays_beside_an_own_arm(svc) -> None:
    await svc.start()
    default = await _patrol(svc)
    default.active, default.stopped_reason = False, ""
    mine = await _prompt(svc)
    assert svc.get_by_id(default.id) is default and not default.active
    assert mine.active
    with pytest.raises(MonitorUpdateConflict):
        await _patrol(svc)


def _bind_state() -> SimpleNamespace:
    slot = SimpleNamespace(
        mode="", memory_mode="persistent", workspace="default", running=False, is_closing=False
    )
    return SimpleNamespace(_slots={SLOT: slot}, get_slot=lambda key: slot if key == SLOT else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("other", ["finished-pr", "person-stopped-prompt", "active-pr"])
async def test_a_bind_arms_the_patrol_beside_another_watch(svc, other) -> None:
    """Beside: test_bind_patrol_rearm::test_a_finished_pr_watch_is_replaced_on_bind and
    test_conductor_patrol (a stopped retained loop is left alone, an active loop that
    watches something else gets the note)."""
    await svc.start()
    if other == "person-stopped-prompt":
        row = await _prompt(svc)
        row.active, row.stopped_reason = False, ""
    else:
        row = await _watch(svc, PR_A)
        if other == "finished-pr":
            _terminal(row)
    outcome, reason = await conductor_patrol.ensure_patrol(_bind_state(), SLOT)
    assert (outcome, reason) == (conductor_patrol.ARMED, conductor_patrol.REASON_NO_LOOP)
    assert svc.get_by_id(row.id) is row
    patrol = autonudge_watches.find_watch(svc, SLOT, "work-ledger")
    assert patrol is not None and patrol.active
    assert conductor_patrol.has_active_patrol(_bind_state(), SLOT) is True
    assert conductor_patrol.patrol_note(_bind_state(), SLOT, reason) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("first_kind", ["prompt", "structured"])
async def test_the_directive_arms_beside_the_other_shape(tmp_path, first_kind) -> None:
    """Beside: test_monitor_directive_apply (monitor_watch does not replace a legacy
    loop; monitor_start does not replace a structured monitor)."""
    service = AutoNudgeService(base_dir=tmp_path)
    await service.start()
    try:
        if first_kind == "prompt":
            first = await service.add("chat-1", "legacy prompt", idle_secs=60)
            kind, args = "monitor_watch", {
                "kind": "github_pull_request",
                "target": "https://github.com/acme/widgets/pull/7",
                "objective": "review_ready",
                "cadence_secs": 300,
                "max_runtime_secs": 14_400,
                "max_agent_turns": 8,
                "max_tokens": 250_000,
                "max_provider_errors": 3,
                "wake_instructions": "Inspect the blocker.",
            }
        else:
            first = await service.add_monitor(
                slot_key="chat-1",
                kind="github_pull_request",
                target="https://github.com/acme/widgets/pull/7",
                objective="review_ready",
                cadence_secs=60,
                budgets=MonitorBudgets(),
            )
            kind, args = "monitor_start", {"message": "legacy prompt", "idle_secs": 60}
        slot = SimpleNamespace(key="chat-1", workspace="default", _app="", is_closing=False)
        state = SimpleNamespace(_slots={"chat-1": slot}, sessions=None, channel_transports={})
        with patch("kiro_crew.autonudge.get_instance", return_value=service):
            result = await apply_session_directive(state, slot, "dashboard:chat-1", kind, args)
        assert not str(result).startswith("Failed"), result
        assert service.get_by_slot("chat-1") is first
        assert len(service.list_all()) == 2
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_the_slot_route_lists_several_watches_withholding_what_loop_withholds(
    svc, monkeypatch
) -> None:
    """Beside test_autonudge_handlers_cov80's legacy-read guards: a one-watch slot keeps
    its exact shape (no ``watches`` key); several watches are listed with the same
    un-gated projection ``loop`` gets, and a structured watch's id (which names its
    target) is withheld."""
    import json

    from aiohttp.test_utils import make_mocked_request

    from kiro_crew.dashboard.handlers import autonudge as h

    await svc.start()
    monkeypatch.setattr(h, "_autonudge_get", lambda: svc)

    async def read() -> dict:
        req = make_mocked_request(
            "GET", f"/api/autonudge/slot/{SLOT}", match_info={"slot_key": SLOT}
        )
        return json.loads((await h.api_autonudge_get(req)).body.decode())

    first = await _watch(svc, PR_A)
    assert set(await read()) == {"enabled", "loop"}
    beside = await _prompt(svc)
    body = await read()
    assert [w["id"] for w in body["watches"]] == [first.id, beside.id]
    assert "acme/widgets" not in json.dumps(body)
    assert "watch_id" not in body["watches"][0] and body["watches"][1]["watch_id"] == "prompt"
    assert body["watches"][0] == body["loop"]


def _stop_lines(base) -> list[dict]:
    import json

    lines: list[dict] = []
    for path in sorted(base.rglob("autonudge_stops.jsonl")):
        lines += [json.loads(line) for line in path.read_text().splitlines() if line]
    return lines


def _fate(svc: AutoNudgeService, row: Any) -> tuple:
    kept = svc.get_by_id(row.id)
    return (
        kept is not None,
        getattr(kept, "active", None),
        getattr(kept, "stopped_reason", None),
        getattr(getattr(kept, "monitor", None), "outcome", None),
    )


async def _replace(svc: AutoNudgeService, first_kind: str, target: str) -> tuple[Any, Any]:
    if first_kind == "structured":
        first = await svc.add_monitor(
            slot_key=SLOT,
            kind="github_pull_request",
            target=PR_A,
            objective="review_ready",
            cadence_secs=60,
            budgets=MonitorBudgets(),
        )
    else:
        first = await svc.add(slot_key=SLOT, message="first", idle_secs=300)
    if target == "prompt":
        new = await svc.add(slot_key=SLOT, message="replacement", idle_secs=300)
    else:
        new = await svc.add_monitor(
            slot_key=SLOT,
            kind="github_pull_request",
            target=target,
            objective="review_ready",
            cadence_secs=60,
            budgets=MonitorBudgets(),
            replace_existing=True,
        )
    return first, new


@pytest.mark.asyncio
@pytest.mark.parametrize("first_kind", ["structured", "prompt"])
@pytest.mark.parametrize("target", [PR_B, "prompt"])
async def test_an_explicit_replace_behaves_as_today_and_leaves_the_patrol(
    tmp_path, monkeypatch, first_kind, target
) -> None:
    """A replace to a different target ends the old watch exactly as with the part off
    (same row fate, same stop-log record and reason), the new one is live, the slot holds
    exactly one live watch from that replace, and the patrol beside it stays live."""
    outcomes = {}
    for core in ("off", "on"):
        routing = RoutingConfig(core="on", fallback=[] if core == "on" else ["watches"])
        monkeypatch.setattr(routing_core, "routing_of", lambda _cfg, r=routing: r)
        base = tmp_path / core
        service = AutoNudgeService(base_dir=base)
        await service.start()
        try:
            patrol = await _patrol(service) if core == "on" else None
            first, new = await _replace(service, first_kind, target)
            stops = [
                (line.get("loop_id"), line.get("reason"))
                for line in _stop_lines(base)
                if line.get("loop_id") == first.id
            ]
            outcomes[core] = (_fate(service, first), [reason for _id, reason in stops])
            assert new.active and service.get_by_id(new.id) is new
            live_non_patrol = [
                lp
                for lp in service.list_all()
                if lp.active and autonudge_watches.watch_identity(lp) != "work-ledger"
            ]
            assert live_non_patrol == [new]
            if patrol is not None:
                assert service.get_by_id(patrol.id) is patrol and patrol.active
                assert not patrol.watch_id or patrol.watch_id == "work-ledger"
        finally:
            service.stop()
    assert outcomes["on"] == outcomes["off"]
