"""A work-ledger watch's quiet floor while no worker has reported.

A gated loop is delivered anyway after ``_MAX_QUIET_STREAK`` quiet ticks. For a
work-ledger watch that turn re-reads a long conductor chat to find the board as the
last delivered turn left it. These tests pin the rule: while the worker-report
revision is the one the last turn was delivered at, the floor is
``_IDLE_LEDGER_QUIET_FLOOR`` ticks (now equal to the shipped floor), and it delivers there. Every other path -- a
new report, a report or stall wake, a failed recent turn, another watch kind -- keeps
the shipped floor.
"""

from __future__ import annotations

import pytest

from kiro_crew import autonudge as _an
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import gate as _gate
from kiro_crew.monitoring.models import MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET, MonitorState
from kiro_crew.probes import gh_pr

_SLOT = "chat-1-123"
_FLOOR = _an._MAX_QUIET_STREAK
_IDLE_FLOOR = _gate._IDLE_LEDGER_QUIET_FLOOR
_REVIEW_FLOOR = _gate._REVIEW_WAIT_QUIET_FLOOR


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


class _Ledger:
    """What the stubbed poll reports: the revision the probe read, and the outcome."""

    def __init__(self, revision: str) -> None:
        self.revision = revision
        self.outcome = _an.irq.Outcome.QUIET

    def poll(self, _identity, _message, probe):
        # Faithful to the real work-ledger probe: it publishes the revision it read on
        # the probe object and sets no pull-request observation.
        probe.revision = self.revision
        if self.outcome is _an.irq.Outcome.WAKE:
            return _an.irq.Verdict(_an.irq.Outcome.WAKE, "item stalled", ("stall:it_1:none",))
        return _an.irq.Verdict(self.outcome, "nothing new", ())


def _service(tmp_path, monkeypatch, ledger: _Ledger, fired: list[str]) -> AutoNudgeService:
    async def on_fire(loop):
        fired.append(loop.id)
        return True

    monkeypatch.setattr(_an.irq, "poll", ledger.poll)
    return AutoNudgeService(base_dir=tmp_path, on_fire=on_fire)


def _loop(service: AutoNudgeService, *, kind: str = "work-ledger", **monitor_fields) -> NudgeLoop:
    if kind == "work-ledger":
        target, message = _SLOT, "wake the conductor from its work ledger"
    else:
        target, message = "acme/widgets#42", "watch https://github.com/acme/widgets/pull/42"
    monitor = MonitorState(
        kind=kind, target=target, objective="review_ready", created_ts=1_000.0, **monitor_fields
    )
    loop = NudgeLoop(
        id="monitor-floor",
        slot_key=_SLOT,
        message=message,
        idle_secs=30,
        monitor=monitor,
        gate=True,
    )
    service._loops[loop.id] = loop
    return loop


async def _ticks_until_floor(service: AutoNudgeService, loop: NudgeLoop, limit: int) -> int:
    """Quiet-tick until the floor asks for a turn; return how many ticks that took."""
    for count in range(1, limit + 1):
        if await service._monitor_tick_is_quiet(loop) is False:
            return count
    raise AssertionError(f"no floor within {limit} ticks")


def test_the_idle_floor_is_the_shipped_one():
    # An idle conductor is woken on the shipped floor (10 ticks, about hourly)
    # so its goal skill can check each open item.
    assert _IDLE_FLOOR == _FLOOR == 10


@pytest.mark.asyncio
async def test_an_unchanged_revision_waits_out_the_idle_floor_then_delivers(tmp_path, monkeypatch):
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, ledger_revision="rev-1", ledger_delivered_revision="rev-1")
    try:
        assert await _ticks_until_floor(service, loop, 100) == _IDLE_FLOOR
        monitor = loop.monitor
        assert monitor is not None
        assert monitor.quiet_ticks == _IDLE_FLOOR and monitor.floor_fire_pending is True
        await service._run_fire_cycle(loop)
        assert fired == [loop.id] and monitor.floor_ticks == 1
        # And the spacing holds after the delivery: the board is still unchanged.
        assert await _ticks_until_floor(service, loop, 100) == _IDLE_FLOOR
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_changed_revision_keeps_the_shipped_floor(tmp_path, monkeypatch):
    fired: list[str] = []
    ledger = _Ledger("rev-2")
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, ledger_revision="rev-1", ledger_delivered_revision="rev-1")
    try:
        assert await _ticks_until_floor(service, loop, 100) == _FLOOR
        await service._run_fire_cycle(loop)
        assert fired == [loop.id]
        assert loop.monitor is not None
        assert loop.monitor.ledger_delivered_revision == "rev-2", "the delivered revision is kept"
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_report_mid_streak_brings_the_floor_back_at_once(tmp_path, monkeypatch):
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, ledger_revision="rev-1", ledger_delivered_revision="rev-1")
    try:
        for _ in range(_FLOOR - 1):
            assert await service._monitor_tick_is_quiet(loop) is True
        ledger.revision = "rev-2"
        assert await service._monitor_tick_is_quiet(loop) is False, "at the shipped floor"
    finally:
        service.stop()


@pytest.mark.parametrize(
    "failure_field", ["consecutive_start_failures", "consecutive_failed_cycles"]
)
@pytest.mark.asyncio
async def test_a_failed_recent_turn_keeps_the_shipped_floor(tmp_path, monkeypatch, failure_field):
    # "Delivered" means dispatched: a turn that then failed never read the board,
    # so an unchanged revision must not stretch the floor that retries it.
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, ledger_revision="rev-1", ledger_delivered_revision="rev-1")
    setattr(loop, failure_field, 1)
    try:
        assert await _ticks_until_floor(service, loop, 100) == _FLOOR
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_an_unknown_delivered_revision_keeps_the_shipped_floor(tmp_path, monkeypatch):
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service)
    try:
        assert await _ticks_until_floor(service, loop, 100) == _FLOOR
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_stall_wake_still_delivers(tmp_path, monkeypatch):
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    ledger.outcome = _an.irq.Outcome.WAKE
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, ledger_revision="rev-1", ledger_delivered_revision="rev-1")
    try:
        assert await service._monitor_tick_is_quiet(loop) is False, "a stall wake fires"
        await service._run_fire_cycle(loop)
        assert loop.monitor is not None
        assert fired == [loop.id]
        assert loop.monitor.wakes == 1
        assert loop.monitor.followup_ticks == 0, "a work-ledger wake buys no free tick"
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_pull_request_wake_keeps_its_follow_up_tick(tmp_path, monkeypatch):
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    ledger.outcome = _an.irq.Outcome.WAKE
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, kind="gh-pr")
    try:
        assert await service._monitor_tick_is_quiet(loop) is False, "the wake fires"
        await service._run_fire_cycle(loop)
        assert loop.monitor is not None and loop.monitor.wakes == 1
        assert loop.monitor.followup_ticks == _gate._WAKE_FOLLOWUP_TICKS
        ledger.outcome = _an.irq.Outcome.QUIET
        assert await service._monitor_tick_is_quiet(loop) is False, "the follow-up tick fires"
        assert await service._monitor_tick_is_quiet(loop) is True, "then the gate observes"
    finally:
        service.stop()


async def _deliver_a_wake(service, ledger, loop) -> None:
    ledger.outcome = _an.irq.Outcome.WAKE
    assert await service._monitor_tick_is_quiet(loop) is False, "a worker's news wakes"
    await service._run_fire_cycle(loop)
    assert loop.monitor is not None and loop.monitor.wakes >= 1
    ledger.outcome = _an.irq.Outcome.QUIET


@pytest.mark.asyncio
async def test_a_woken_turn_that_fails_is_retried_once(tmp_path, monkeypatch):
    # While the woken turn runs nothing has failed, so a tick then buys nothing; a turn
    # whose end is never reported cannot make the loop fire on every tick either.
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, ledger_revision="rev-1", ledger_delivered_revision="rev-1")
    try:
        await _deliver_a_wake(service, ledger, loop)
        assert await service._monitor_tick_is_quiet(loop) is True, "the turn is still running"
        loop.consecutive_failed_cycles = 1
        assert await service._monitor_tick_is_quiet(loop) is False, "the dead wake is retried"
        for _ in range(3):
            assert await service._monitor_tick_is_quiet(loop) is True, "once"
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_wake_inside_a_failure_streak_is_retried_when_its_own_turn_fails(
    tmp_path, monkeypatch
):
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, ledger_revision="rev-1", ledger_delivered_revision="rev-1")
    loop.consecutive_failed_cycles = 2
    try:
        await _deliver_a_wake(service, ledger, loop)
        assert await service._monitor_tick_is_quiet(loop) is True, "the old streak buys nothing"
        loop.consecutive_failed_cycles = 3
        assert await service._monitor_tick_is_quiet(loop) is False, "this wake's turn failed"
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_wake_whose_turn_fails_before_its_delivery_returns_is_retried(
    tmp_path, monkeypatch
):
    # A steered wake can be consumed, and its carrying turn die, while the steer is
    # still awaiting its drain: the fault is charged before the fire settles.
    ledger = _Ledger("rev-1")
    service = _service(tmp_path, monkeypatch, ledger, [])
    loop = _loop(service, ledger_revision="rev-1", ledger_delivered_revision="rev-1")

    async def on_fire(fired_loop):
        await service.notify_cycle_failed(
            _SLOT, loop_id=fired_loop.id, expected_generation=fired_loop.config_generation
        )
        return True

    service._on_fire = on_fire
    try:
        await _deliver_a_wake(service, ledger, loop)
        assert loop.consecutive_failed_cycles == 1
        assert await service._monitor_tick_is_quiet(loop) is False, "the dead wake is retried"
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_a_landed_wake_owes_no_retry_to_a_later_failed_turn(tmp_path, monkeypatch):
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, ledger_revision="rev-1", ledger_delivered_revision="rev-1")
    try:
        await _deliver_a_wake(service, ledger, loop)
        service.notify_cycle_landed(_SLOT)
        loop.consecutive_failed_cycles = 1
        assert await service._monitor_tick_is_quiet(loop) is True, "a floor turn's failure"
    finally:
        service.stop()


@pytest.mark.asyncio
async def test_other_watch_kinds_keep_the_shipped_floor(tmp_path, monkeypatch):
    fired: list[str] = []
    ledger = _Ledger("rev-1")
    service = _service(tmp_path, monkeypatch, ledger, fired)
    loop = _loop(service, kind="gh-pr", ledger_revision="rev-1", ledger_delivered_revision="rev-1")
    try:
        assert await _ticks_until_floor(service, loop, 100) == _FLOOR
    finally:
        service.stop()


def test_unreadable_stored_revisions_resolve_toward_delivering():
    monitor = MonitorState(
        kind="work-ledger",
        target=_SLOT,
        objective="review_ready",
        created_ts=1_000.0,
        ledger_revision=7,  # type: ignore[arg-type]
        ledger_delivered_revision=None,  # type: ignore[arg-type]
    )
    assert monitor.ledger_revision == ""
    assert monitor.ledger_delivered_revision == ""


def _review_wait_facts(**overrides) -> dict:
    """A whole pull-request reading that only waits on a reviewer."""
    facts = {
        "kind": "gh-pr",
        "target": "acme/widgets#42",
        "observation_status": "ok",
        "state": "OPEN",
        "draft": False,
        "mergeability": "MERGEABLE",
        "review_decision": "REVIEW_REQUIRED",
        "checks": {"passed": ["lint", "tests"], "failed": [], "pending": [], "unknown": []},
        "checks_complete": True,
    }
    facts.update(overrides)
    return facts


def _pr_monitor(facts: dict) -> MonitorState:
    return MonitorState(
        kind="gh-pr",
        target="acme/widgets#42",
        objective="review_ready",
        created_ts=1_000.0,
        last_observation=facts,
    )


def _plain_loop() -> NudgeLoop:
    return NudgeLoop(id="monitor-pr", slot_key=_SLOT, message="watch", idle_secs=30, gate=True)


def test_a_pull_request_waiting_only_on_review_gets_the_review_wait_floor():
    assert _REVIEW_FLOOR == 4 * _FLOOR
    assert _gate._quiet_floor(_plain_loop(), _pr_monitor(_review_wait_facts())) == _REVIEW_FLOOR


def test_an_empty_review_decision_on_a_blocked_merge_gets_the_review_wait_floor():
    # A branch rule requiring no approving review count reports no review decision
    # while the merge is blocked on a maintainer.
    facts = _review_wait_facts(review_decision="", merge_state="BLOCKED")
    assert _gate._quiet_floor(_plain_loop(), _pr_monitor(facts)) == _REVIEW_FLOOR


def test_a_whole_board_with_more_passed_checks_than_it_keeps_gets_the_review_wait_floor():
    # A pull request with over a hundred passed check runs: the probe keeps the first
    # hundred and says so with its marker in ``unknown``, though every row was read.
    rows = tuple(
        gh_pr.CheckRow(f"CI / lane{i:04d}", f"lane{i:04d}", "passing", "")
        for i in range(MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET + 1)
    )
    observation = gh_pr.PrObservation(
        repo="acme/widgets",
        pr=42,
        host="github.com",
        status=gh_pr.STATUS_OK,
        observed_at=1_000.0,
        state="OPEN",
        draft=False,
        mergeability="MERGEABLE",
        merge_state="BLOCKED",
        checks=rows,
        checks_declared=len(rows),
        checks_read=len(rows),
    )
    facts = observation.as_facts()
    assert facts["checks"]["unknown"] == [_gate._CLIPPED_CHECKS_MARK]
    assert _gate._quiet_floor(_plain_loop(), _pr_monitor(facts)) == _REVIEW_FLOOR


@pytest.mark.parametrize(
    "overrides",
    [
        {"checks": {"passed": ["lint"], "failed": ["tests"]}},
        {"checks": {"passed": ["lint"], "pending": ["tests"]}},
        {"checks": {"passed": []}},
        {"checks_complete": False},
        {"review_decision": "APPROVED"},
        {"review_decision": "CHANGES_REQUESTED"},
        {"mergeability": "CONFLICTING"},
        {"draft": True},
        {"observation_status": "partial"},
        {"review_decision": ""},
        {"review_decision": "", "merge_state": "CLEAN"},
        {
            "review_decision": "",
            "merge_state": "BLOCKED",
            "checks": {"passed": ["lint"], "failed": ["tests"]},
        },
        {"review_decision": "APPROVED", "merge_state": "BLOCKED"},
        {"checks": {"passed": ["lint"], "unknown": ["mystery", "checks:incomplete"]}},
    ],
)
def test_a_pull_request_with_anything_else_to_do_keeps_the_shipped_floor(overrides):
    monitor = _pr_monitor(_review_wait_facts(**overrides))
    assert _gate._quiet_floor(_plain_loop(), monitor) == _FLOOR


def test_a_mergeability_github_is_still_computing_keeps_the_review_wait_floor():
    """GitHub recomputing mergeability after the base moves must not cut the wait short."""
    computing = _pr_monitor(_review_wait_facts(mergeability="UNKNOWN"))
    settled_mergeable = _plain_loop()
    settled_mergeable.judge_pr_seen = {"digest": "d" * 16, "settled": {"mergeability": "MERGEABLE"}}
    assert _gate._quiet_floor(settled_mergeable, computing) == _REVIEW_FLOOR
    settled_conflicting = _plain_loop()
    settled_conflicting.judge_pr_seen = {
        "digest": "d" * 16,
        "settled": {"mergeability": "CONFLICTING"},
    }
    assert _gate._quiet_floor(settled_conflicting, computing) == _FLOOR, "it settled conflicting"
    assert _gate._quiet_floor(_plain_loop(), computing) == _FLOOR, "nothing settled reads as read"


def test_an_unchanged_review_wait_still_skips_the_judge(monkeypatch):
    # The review-wait floor must not turn every unchanged tick into a judge call that
    # then delivers at the judge's own ten-tick floor.
    service = AutoNudgeService.__new__(AutoNudgeService)
    monkeypatch.setattr(service, "_judge_quiet_streak_floor", lambda: _FLOOR, raising=False)
    monkeypatch.setattr(_gate, "_judge_reads_only_the_watched_pr", lambda _l, _m: True)
    loop = _plain_loop()
    monitor = _pr_monitor(_review_wait_facts())
    assert _gate._unchanged_reading_skips_judge(service, loop, monitor, True) is True
