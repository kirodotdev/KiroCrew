"""A ``pending`` acceptance names when to look again, and the patrol wakes then.

``rfc-conductor-pending-recheck.md``: a conductor's ``pending`` verdict may carry
``pending_wake_at`` (``wake_at``'s time rules), every verdict replaces it and
``accept`` clears it, and the work-ledger probe raises one wake at the first tick at
or after it while the item is still ``done`` and ``pending``. Pinned here: the store
write and its refusals, the record schema's pairing, the route and its crew-log entry,
the probe's one wake through the kernel, and the fold a rebuild reads.
"""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from test_work_ledger_tools import (  # noqa: F401 - the autouse fixtures ride along
    CONDUCTOR_A,
    WORKER_A,
    _clean_slots,
    _dispatch,
    _isolated_home,
    _open_route,
    _read,
    _record,
)

from kiro_crew import irq, ledger_wake, mcp_work, validation
from kiro_crew import work_ledger as wl
from kiro_crew.crew_log import entry_types, projection, schema
from kiro_crew.dashboard.handlers import work_ledger as routes

CONDUCTOR = "chat-recheck-conductor"
PR_BAR = {"kind": "pr_checks", "pr": 7, "repo": "owner/name"}


def _ahead(minutes: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def _done_item() -> str:
    """An item whose worker reported ``done`` on a pull request still checking."""
    wl.ensure_conductor(CONDUCTOR, goal="land the fix")
    item_id = wl.apply_conductor_action(CONDUCTOR, "create", title="fix", acceptance=PR_BAR)[
        "item"
    ].item_id
    wl.apply_worker_report(CONDUCTOR, item_id, status="done", summary="opened the PR")
    return item_id


def _verdict(item_id: str, verdict: str, **fields: Any) -> wl.WorkItem:
    wl.apply_conductor_action(CONDUCTOR, "verdict", item_id=item_id, verdict=verdict, **fields)
    item = wl.read_work_item(CONDUCTOR, item_id)
    assert item is not None
    return item


# ── the store: written on a pending verdict, replaced by every verdict ────────


def test_a_pending_verdict_stores_its_time_in_utc_and_accept_clears_it():
    item_id = _done_item()
    local = (datetime.now(timezone(timedelta(hours=9))) + timedelta(minutes=5)).replace(
        microsecond=0
    )
    item = _verdict(item_id, "pending", pending_wake_at=local.isoformat())
    assert item.pending_wake_at == local.astimezone(timezone.utc).isoformat()
    assert item.to_dict()["pending_wake_at"] == item.pending_wake_at
    wl.apply_acceptance_update(CONDUCTOR, item_id, acceptance={**PR_BAR, "pr": 8})
    promoted = wl.read_work_item(CONDUCTOR, item_id)
    assert promoted is not None and promoted.pending_wake_at is None
    assert "pending_wake_at" not in promoted.to_dict(), "an unset field is not stored"


@pytest.mark.parametrize("other", sorted(wl.VERDICTS))
def test_every_verdict_replaces_the_recheck_time(other):
    """A ``pending`` without the field clears it; any other verdict holds none, even one
    a direct store caller passes it with."""
    item_id = _done_item()
    _verdict(item_id, "pending", pending_wake_at=_ahead(5))
    assert _verdict(item_id, other).pending_wake_at is None
    if other != "pending":
        assert _verdict(item_id, other, pending_wake_at=_ahead(5)).pending_wake_at is None


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("2026-12-02T09:00:00", wl.CODE_WAKE_AT_INVALID),
        ("not a time", wl.CODE_WAKE_AT_INVALID),
        ("2001-01-01T00:00:00+00:00", wl.CODE_WAKE_AT_IN_PAST),
        (None, wl.CODE_WAKE_AT_TOO_FAR),
    ],
)
def test_each_time_rule_refuses_with_wake_ats_code_and_writes_nothing(value, code):
    item_id = _done_item()
    value = value or _ahead(25 * 60)
    before = (
        wl.item_path(CONDUCTOR, item_id).read_bytes(),
        wl.item_events_path(CONDUCTOR, item_id).read_bytes(),
    )
    with pytest.raises(wl.WorkLedgerError) as refused:
        wl.apply_conductor_action(
            CONDUCTOR, "verdict", item_id=item_id, verdict="pending", pending_wake_at=value
        )
    assert (refused.value.code, refused.value.field) == (code, "pending_wake_at")
    after = (
        wl.item_path(CONDUCTOR, item_id).read_bytes(),
        wl.item_events_path(CONDUCTOR, item_id).read_bytes(),
    )
    assert after == before


@pytest.mark.parametrize(
    "body",
    [
        {"action": "verdict", "verdict": "pass"},
        {"action": "verdict"},
        {"action": "decide", "decision": "wait"},
        {"action": "close", "state": "abandoned", "verdict": "pending"},
    ],
)
def test_the_record_schema_takes_it_only_on_a_pending_verdict(body):
    schema_ = validation.WORK_LEDGER_RECORD_SCHEMA
    ok = {"action": "verdict", "verdict": "pending", "pending_wake_at": _ahead(5)}
    assert validation.validate_tool_args(ok, schema_)["pending_wake_at"] == ok["pending_wake_at"]
    with pytest.raises(validation.ValidationError) as refused:
        validation.validate_tool_args({**body, "pending_wake_at": _ahead(5)}, schema_)
    assert "pending_wake_at" in str(refused.value)


# ── the record route: stored, logged, read back; a misplaced one is refused ───


@pytest.mark.asyncio
async def test_the_record_route_stores_logs_and_reads_back_the_recheck_time(monkeypatch):
    entries: list[dict[str, Any]] = []
    probes: list[dict[str, Any]] = []
    monkeypatch.setattr(
        routes.crew_log_emit, "on_work_recorded", lambda unit, data: entries.append(data) or True
    )
    monkeypatch.setattr(
        routes.crew_log_emit, "work_entry_fits", lambda entry: probes.append(entry) or True
    )
    item_id = await _dispatch(CONDUCTOR_A, WORKER_A, "item A", PR_BAR)
    due = _ahead(10)
    status, body = await _record(
        CONDUCTOR_A,
        {"action": "verdict", "item_id": item_id, "verdict": "pending", "pending_wake_at": due},
    )
    assert status == 200, body
    assert entries[-1]["pending_wake_at"] == due
    assert "pending_wake_at" in probes[-1], "the fit probe sizes the field"
    _, body = await _read(CONDUCTOR_A)
    row = next(r for r in body["items"] if r["item_id"] == item_id)
    assert row["pending_wake_at"] == due

    stored = wl.item_path(CONDUCTOR_A, item_id).read_bytes()
    status, body = await _record(
        CONDUCTOR_A,
        {"action": "verdict", "item_id": item_id, "verdict": "pass", "pending_wake_at": due},
    )
    assert status == 400 and body["code"] == wl.CODE_INVALID_VALUE, body
    assert "pending_wake_at" in body["error"]
    assert wl.item_path(CONDUCTOR_A, item_id).read_bytes() == stored

    status, body = await _record(
        CONDUCTOR_A, {"action": "verdict", "item_id": item_id, "verdict": "pending"}
    )
    assert status == 200, body
    assert "pending_wake_at" not in entries[-1]
    _, body = await _read(CONDUCTOR_A)
    assert "pending_wake_at" not in next(r for r in body["items"] if r["item_id"] == item_id)


def test_the_tool_advertises_and_forwards_the_field():
    tool = next(t for t in mcp_work._tool_definitions() if t["name"] == "work_ledger_record")
    described = tool["inputSchema"]["properties"]["pending_wake_at"]["description"]
    assert "verdict=pending" in described and "24 hours" in described
    assert "pending_wake_at" in mcp_work._RECORD_FIELDS


# ── the probe: one wake at the first tick at or after the time ────────────────


class _Job:
    id = "loop-1"


class _Ctx:
    """The two attributes the kernel reads off a ctx."""

    def __init__(self) -> None:
        self.message = json.dumps({"conductor": CONDUCTOR})
        self.job = _Job()


def _rules_clock(monkeypatch):
    """The clock the time rules and the due check read."""
    from kiro_crew import work_ledger_rules
    from kiro_crew.testing.clock import ManualClock

    clock = ManualClock()
    clock.install(monkeypatch, work_ledger_rules, time=False, datetime=True)
    return clock


def _rechecks(item_id: str) -> list[str]:
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    probe = WorkLedgerProbe()
    ctx = _Ctx()
    probe.identity(ctx)
    tick = probe.observe(ctx)
    return [o.brief for o in tick.observations if f"item={item_id} reason=recheck_due" in o.brief]


def _due_in(clock, seconds: float) -> str:
    return (clock.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(timespec="seconds")


def test_the_patrol_wakes_once_at_the_first_tick_at_or_after_the_time(monkeypatch):
    from kiro_crew.cron_script import Report, Skip
    from kiro_crew.probes.work_ledger import WorkLedgerProbe

    clock = _rules_clock(monkeypatch)
    item_id = _done_item()
    with pytest.raises(Report):  # the worker's done report, delivered first
        irq.run(_Ctx(), WorkLedgerProbe())
    _verdict(item_id, "pending", pending_wake_at=_due_in(clock, 600))

    with pytest.raises(Skip):
        irq.run(_Ctx(), WorkLedgerProbe())
    clock.advance(599)
    assert _rechecks(item_id) == [], "no wake before the time"
    clock.advance(1)
    with pytest.raises(Report) as woke:
        irq.run(_Ctx(), WorkLedgerProbe())
    assert f"item={item_id} reason=recheck_due status=done" in str(woke.value)
    clock.advance(300)
    with pytest.raises(Skip):
        irq.run(_Ctx(), WorkLedgerProbe())
    assert _rechecks(item_id) == [], "a re-read never wakes twice"


def test_a_new_time_wakes_again_and_a_cleared_or_closed_item_never_does(monkeypatch):
    clock = _rules_clock(monkeypatch)
    item_id = _done_item()
    first = _verdict(item_id, "pending", pending_wake_at=_due_in(clock, 60)).pending_wake_at
    clock.advance(60)
    assert len(_rechecks(item_id)) == 1
    _verdict(item_id, "pending", pending_wake_at=_due_in(clock, 120))
    clock.advance(120)
    assert len(_rechecks(item_id)) == 1, "a later pending verdict with a new time wakes again"
    seen = ledger_wake.already_woke(CONDUCTOR, item_id, f"recheck:{first}", watcher=_Job.id)
    assert seen is False, "the newer recheck token replaced the older one"

    _verdict(item_id, "pending", pending_wake_at=_due_in(clock, 60))
    _verdict(item_id, "pending")
    clock.advance(60)
    assert _rechecks(item_id) == [], "a pending verdict without the field cleared it"

    _verdict(item_id, "pending", pending_wake_at=_due_in(clock, 60))
    wl.apply_conductor_action(CONDUCTOR, "close", item_id=item_id, state="abandoned")
    clock.advance(60)
    closed = wl.read_work_item(CONDUCTOR, item_id)
    assert closed is not None and wl.is_recheck_due(closed) is False
    assert _rechecks(item_id) == []


def test_only_a_done_item_still_pending_is_due():
    later = datetime.now(timezone.utc) + timedelta(days=2)
    due = wl.WorkItem(status="done", verdict="pending", pending_wake_at="2026-01-01T00:00:00+00:00")
    assert wl.is_recheck_due(due, now=later) is True
    for changed in (
        {"status": "progress"},
        {"verdict": "fail"},
        {"pending_wake_at": None},
        {"pending_wake_at": "not a time"},
        {"state": "accepted"},
    ):
        assert wl.is_recheck_due(dataclasses.replace(due, **changed), now=later) is False
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert wl.is_recheck_due(due, now=at) is True
    assert wl.is_recheck_due(due, now=at - timedelta(seconds=1)) is False


# ── the crew-log fold: a rebuild restores it, an old entry folds to none ───────

ITEM = "it_0000abcd"
DUE = "2026-10-01T09:05:00+00:00"


def _entry(seq: int, action: str, **fields: Any) -> schema.Entry:
    data = {"slot": "board", "actor": "conductor", "by": "board", "action": action}
    data.update(item_id=ITEM, **fields)
    return schema.Entry(
        type=entry_types.WORK_ENTRY_TYPE,
        seq=seq,
        time=1_790_000_000_000 + seq * 60_000,
        src="test",
        data=data,
    )


def _rebuilt(state: dict[str, Any]) -> wl.WorkItem:
    (item,) = projection._work_render(state)["items"]
    return wl.WorkItem.from_dict(dict(item))


def test_the_fold_carries_the_recheck_time_and_every_verdict_replaces_it():
    state = projection._work_start()
    projection._work_step(state, _entry(1, "create", title="t"))
    projection._work_step(state, _entry(2, "verdict", verdict="pending", pending_wake_at=DUE))
    assert _rebuilt(state).pending_wake_at == DUE
    projection._work_step(state, _entry(3, "verdict", verdict="pending"))
    assert _rebuilt(state).pending_wake_at is None, "an old pending entry folds to none"
    projection._work_step(state, _entry(4, "verdict", verdict="pending", pending_wake_at=DUE))
    projection._work_step(state, _entry(5, "verdict", verdict="pass", pending_wake_at=DUE))
    assert "pending_wake_at" not in state["items"][ITEM], "only a pending verdict holds it"
    projection._work_step(state, _entry(6, "verdict", verdict="pending", pending_wake_at=DUE))
    projection._work_step(state, _entry(7, "accept", acceptance=PR_BAR))
    assert _rebuilt(state).pending_wake_at is None

    baseline = projection._work_start()
    projection._work_step(
        baseline,
        _entry(1, "decide", baseline=True, title="t", verdict="pending", pending_wake_at=DUE),
    )
    assert _rebuilt(baseline).pending_wake_at == DUE


def test_the_crew_log_accepts_a_verdict_entry_carrying_it():
    data = dict(_entry(1, "verdict", verdict="pending", pending_wake_at=DUE).data)
    declared = entry_types.declaration_for(schema.KIND_SESSION, entry_types.WORK_ENTRY_TYPE)
    assert declared is not None
    assert "pending_wake_at" in {field.name for field in declared.fields}
    entry_types.validate_data(schema.KIND_SESSION, entry_types.WORK_ENTRY_TYPE, data)
