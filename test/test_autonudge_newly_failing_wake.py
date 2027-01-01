"""A judge's QUIET never silences a blocker the owner has not been shown.

A gated pull-request loop screens each tick through a wake judge. The judge reads
prose and typed tallies and answers whether the owner must act -- but a narrow custom
brief can answer QUIET on a tick where a check has just gone red, or the branch has
just started conflicting, because the brief's own words did not mention that lane. The
typed classifier already holds a failing check as ACTIONABLE, but on a gated loop the
fetcher raises no observation, so once a judge runs nothing else gets a say, and the
owner sleeps through the blocker until the quiet floor.

The gate now wakes on a blocker the LAST DELIVERED turn did not carry, whatever the
judge said. A red check the owner was already shown (the same failing set as the last
delivery) still stays quiet -- a PR under repair reports the same red lane every tick.

These tests drive ticks through the real gate and the real fire cycle and count the
turns delivered, and each pins that the wake is the override's doing by removing it.
"""

from __future__ import annotations

from typing import Any

import pytest
from test_gh_pr_fetch import _check, _core
from test_gh_pr_fetch import _Forge as _Gh
from test_gh_pr_fetch import _msg

from kiro_crew import autonudge as _an
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import gate as _gate
from kiro_crew.monitoring import gated_rules
from kiro_crew.monitoring.models import (
    MonitorState,
    monitor_state_from_dict,
    monitor_state_to_dict,
)
from kiro_crew.probes import gh_pr
from kiro_crew.testing.synthetic_credentials import github_classic

_LINT_RED = (gh_pr.CheckRow("CI / Lint", "Lint", "failing", "2026-09-25T01:00:00Z"),)
_TYPE_RED = (gh_pr.CheckRow("CI / Types", "Types", "failing", "2026-09-25T02:00:00Z"),)
_BOTH_RED = _LINT_RED + _TYPE_RED


def _reading(
    *,
    status: str = gh_pr.STATUS_OK,
    checks: tuple[Any, ...] = (),
    mergeability: str = "",
    merge_state: str = "",
    observed_at: float = 1_000.0,
) -> gh_pr.PrObservation:
    """One WHOLE pull-request reading, with whatever checks / mergeability it carries."""
    return gh_pr.PrObservation(
        repo="acme/widgets",
        pr=42,
        host="github.com",
        status=status,
        observed_at=observed_at,
        incomplete=(),
        state="OPEN",
        head="a" * 40,
        checks=checks,
        checks_complete=True,
        mergeability=mergeability,
        merge_state=merge_state,
        remarks=(),
        remarks_total=0,
    )


class _Forge:
    """The stubbed poll: one reading per tick, published on the probe, kernel QUIET."""

    def __init__(self, readings: list[gh_pr.PrObservation]) -> None:
        self.readings = list(readings)
        self.last: gh_pr.PrObservation | None = None

    def poll(self, _identity: str, _message: str, probe: Any) -> Any:
        if self.readings:
            self.last = self.readings.pop(0)
        probe.observation = self.last
        return _an.irq.Verdict(_an.irq.Outcome.QUIET, "fetched", ())


class _Harness:
    """One service, one gated pull-request loop, and a count of delivered turns."""

    def __init__(
        self,
        tmp_path: Any,
        monkeypatch: Any,
        readings: list[gh_pr.PrObservation],
        *,
        judge_answer: bool | None,
    ) -> None:
        self.delivered: list[str] = []
        self.judge_calls = 0
        self.notices: list[str] = []
        # The FIRST screen answers WAKE so the opening reading is delivered and becomes
        # the basis every later tick is measured against; every tick after it answers
        # *judge_answer* (QUIET or the judge-less ``None``). This models a watch armed
        # on a PR that then holds: the owner's first look lands, and the gap this
        # repairs is a blocker that appears AFTER it, which a quiet judge would sleep
        # through.
        self._first = True
        self.forge = _Forge(readings)
        monkeypatch.setattr(_an.irq, "poll", self.forge.poll)

        async def on_fire(loop: NudgeLoop) -> bool:
            self.delivered.append(loop.id)
            return True

        async def notice(loop: NudgeLoop, line: str) -> None:
            self.notices.append(line)

        self.service = AutoNudgeService(
            base_dir=tmp_path, on_fire=on_fire, emit_judge_notice=notice
        )

        async def screen(loop: NudgeLoop) -> bool | None:
            # ``True`` is the judge answering QUIET; ``None`` is the judge-less path;
            # ``False`` is the judge waking (used only for the opening delivery).
            self.judge_calls += 1
            if self._first:
                self._first = False
                return False
            return judge_answer

        self.service._judge_tick_is_quiet = screen  # type: ignore[method-assign]
        self.loop = NudgeLoop(
            id="newly-failing",
            slot_key="chat-1-123",
            message="watch https://github.com/acme/widgets/pull/42 until green",
            idle_secs=300,
            monitor=MonitorState(
                kind="gh-pr",
                target="acme/widgets#42",
                objective="review_ready",
                created_ts=1_000.0,
            ),
            gate=True,
        )
        self.service._loops[self.loop.id] = self.loop

    @property
    def monitor(self) -> MonitorState:
        assert self.loop.monitor is not None
        return self.loop.monitor

    async def tick(self) -> bool:
        quiet = await self.service._monitor_tick_is_quiet(self.loop)
        if not quiet:
            await self.service._run_fire_cycle(self.loop)
        return quiet

    def stop(self) -> None:
        self.service.stop()


@pytest.fixture(autouse=True)
def _enable(_floor_monkeypatch):
    _floor_monkeypatch.setenv("KIROCREW_AUTONUDGE", "1")


@pytest.mark.asyncio
@pytest.mark.parametrize("judge_answer", [True, None], ids=["judge-quiet", "no-judge"])
async def test_a_newly_failing_check_wakes_past_a_quiet_verdict(
    tmp_path, monkeypatch, judge_answer
):
    """ACCEPTANCE (4a): judge QUIET + a check not failing at the last delivery -> WAKE."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(), _reading(checks=_LINT_RED)],
        judge_answer=judge_answer,
    )
    try:
        assert await harness.tick() is False, "the first reading is delivered (first look)"
        assert await harness.tick() is False, "a check that just went red wakes the loop"
        assert len(harness.delivered) == 2
        assert harness.monitor.delivered_failed_checks == [_LINT_RED[0].name]
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("judge_answer", [True, None], ids=["judge-quiet", "no-judge"])
async def test_the_wake_is_the_overrides_doing(tmp_path, monkeypatch, judge_answer):
    """ACCEPTANCE (4a, fix removed): with the override stubbed off, the same tick is QUIET."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(), _reading(checks=_LINT_RED)],
        judge_answer=judge_answer,
    )
    # The fix removed: the gate finds nothing new to wake on, so the judge (or the
    # earned judge-less quiet on an unchanged board) decides alone.
    monkeypatch.setattr(_gate, "_newly_blocked", lambda _monitor: [])
    try:
        assert await harness.tick() is False, "the first reading is delivered"
        # A judge QUIET now suppresses; the judge-less path still delivers a CHANGED
        # reading (a red check is a change), so the no-judge arm is not a fair
        # fix-removed control -- only the judge-quiet arm proves suppression.
        quiet = await harness.tick()
        if judge_answer is True:
            assert quiet is True, "without the override a quiet judge sleeps through the red"
            assert len(harness.delivered) == 1
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("judge_answer", [True, None], ids=["judge-quiet", "no-judge"])
async def test_the_same_failing_set_as_the_last_delivery_stays_quiet(
    tmp_path, monkeypatch, judge_answer
):
    """ACCEPTANCE (4b): judge QUIET + the same failing set the owner saw -> QUIET."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(checks=_LINT_RED), _reading(checks=_LINT_RED), _reading(checks=_LINT_RED)],
        judge_answer=judge_answer,
    )
    try:
        assert await harness.tick() is False, "the first reading delivers and records the red"
        assert harness.monitor.delivered_failed_checks == [_LINT_RED[0].name]
        # The same red lane, tick after tick: a PR under repair, nothing new to show.
        assert await harness.tick() is True, "the same failing set the owner saw stays quiet"
        assert await harness.tick() is True, "and keeps staying quiet"
        assert len(harness.delivered) == 1
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_second_check_going_red_wakes_even_with_one_already_seen(tmp_path, monkeypatch):
    """A new red lane wakes even while an old red lane the owner saw is still red."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(checks=_LINT_RED), _reading(checks=_LINT_RED), _reading(checks=_BOTH_RED)],
        judge_answer=True,
    )
    try:
        assert await harness.tick() is False, "first delivery records lint red"
        assert await harness.tick() is True, "the same lint red is quiet"
        assert await harness.tick() is False, "a SECOND lane going red is a new blocker"
        assert len(harness.delivered) == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("judge_answer", [True, None], ids=["judge-quiet", "no-judge"])
async def test_a_newly_conflicting_branch_wakes(tmp_path, monkeypatch, judge_answer):
    """ACCEPTANCE (4c): the PR going CONFLICTING since the last delivery -> WAKE."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(mergeability="MERGEABLE"), _reading(merge_state="DIRTY")],
        judge_answer=judge_answer,
    )
    try:
        assert await harness.tick() is False, "the first reading (mergeable) is delivered"
        assert harness.monitor.delivered_conflicting is False
        assert await harness.tick() is False, "a branch that just started conflicting wakes"
        assert harness.monitor.delivered_conflicting is True
        assert len(harness.delivered) == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_newly_conflicting_wake_is_the_overrides_doing(tmp_path, monkeypatch):
    """ACCEPTANCE (4c, fix removed): with the override stubbed off, a judge QUIET suppresses."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(mergeability="MERGEABLE"), _reading(merge_state="DIRTY")],
        judge_answer=True,
    )
    monkeypatch.setattr(_gate, "_newly_blocked", lambda _monitor: [])
    try:
        assert await harness.tick() is False, "the first reading is delivered"
        assert await harness.tick() is True, "without the override a quiet judge sleeps through it"
        assert len(harness.delivered) == 1
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_still_conflicting_branch_stays_quiet(tmp_path, monkeypatch):
    """A conflict the owner was already shown is not re-woken every tick."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [
            _reading(merge_state="DIRTY"),
            _reading(merge_state="DIRTY"),
            _reading(merge_state="DIRTY"),
        ],
        judge_answer=True,
    )
    try:
        assert await harness.tick() is False, "the first conflicting reading delivers"
        assert harness.monitor.delivered_conflicting is True
        assert await harness.tick() is True, "the same conflict is quiet"
        assert await harness.tick() is True, "and keeps staying quiet"
        assert len(harness.delivered) == 1
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"message": "watch https://github.com/acme/widgets/pull/42 until green, then summarize"},
        {"judge": {"wake_when": "a review asks for a change", "quiet_when": "nothing did"}},
    ],
    ids=["reworded-instruction", "replaced-brief"],
)
async def test_a_same_pr_re_aim_keeps_the_delivered_basis(tmp_path, monkeypatch, change):
    """Re-aiming a loop that keeps the SAME pull request must not re-wake on an old red.

    The blockers the owner was already shown belong to the pull request, not to the
    brief, so a reworded instruction or a replaced brief on the same PR keeps them. A
    still-red check is then not new, and the new brief's QUIET stands -- the regression
    the Opus review caught, where clearing the basis fired a false "not present at the
    last delivery" wake.
    """
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(checks=_LINT_RED), _reading(checks=_LINT_RED), _reading(checks=_LINT_RED)],
        judge_answer=True,
    )
    try:
        assert await harness.tick() is False, "first delivery records lint red"
        assert harness.monitor.delivered_failed_checks == [_LINT_RED[0].name]
        monitor = harness.monitor
        await harness.service.update(harness.loop.id, **change)
        assert harness.loop.monitor is monitor, "the same subject keeps its monitor"
        assert harness.monitor.delivered_failed_checks == [
            _LINT_RED[0].name
        ], "a same-PR re-aim keeps the delivered-blocker basis"
        assert await harness.tick() is True, "so the same lint red is not a new blocker"
        assert len(harness.delivered) == 1
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_retarget_to_a_different_pr_starts_from_an_empty_basis(tmp_path, monkeypatch):
    """A true retarget replaces the monitor, whose basis starts empty -- a first look."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(checks=_LINT_RED)],
        judge_answer=True,
    )
    try:
        assert await harness.tick() is False, "first delivery records lint red on PR 42"
        old_monitor = harness.monitor
        await harness.service.update(
            harness.loop.id,
            message="watch https://github.com/acme/widgets/pull/99 until green",
        )
        # A different PR gets a fresh MonitorState, so the basis is empty, not carried.
        assert harness.loop.monitor is not old_monitor, "a new subject gets a new monitor"
        assert harness.monitor.delivered_failed_checks == []
        assert harness.monitor.delivered_conflicting is False
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_judge_wake_is_left_alone(tmp_path, monkeypatch):
    """The override only ever TURNS a quiet into a wake; it never touches a judge WAKE."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(), _reading(checks=_LINT_RED)],
        judge_answer=False,  # the judge itself wakes
    )
    try:
        assert await harness.tick() is False
        assert await harness.tick() is False
        assert len(harness.delivered) == 2
    finally:
        harness.stop()


def test_a_same_pr_re_aim_mid_flight_still_records_the_blocker_basis():
    """A reword that lands between basis capture and the record must not strand the basis.

    The delivered-blocker basis is subject-dependent, so it is recorded whenever the
    monitor identity still matches -- even if the instruction or brief was reworded on
    the same PR while the turn was in flight. The short-reading hold is
    question-dependent and is NOT recorded in that case. Pins the GPT 6.1 finding:
    guarding the basis on message/spec left it stale after a same-PR mid-flight reword.
    """
    monitor = MonitorState(
        kind="gh-pr",
        target="acme/widgets#42",
        objective="review_ready",
        created_ts=1_000.0,
    )
    loop = NudgeLoop(
        id="mid-flight",
        slot_key="chat-1-123",
        message="watch https://github.com/acme/widgets/pull/42, reworded",
        idle_secs=300,
        monitor=monitor,
        gate=True,
    )
    # The basis was captured before dispatch under the OLD message; the loop's message
    # changed while the turn was in flight (a same-PR reword), monitor unchanged.
    basis = (
        monitor,
        "watch https://github.com/acme/widgets/pull/42",  # the pre-reword message
        {},
        "deadbeefdeadbeef",  # a short-reading digest that must NOT be recorded
        [_LINT_RED[0].name],
        True,
    )
    _gate._record_delivered_reading(loop, basis)
    assert monitor.delivered_failed_checks == [_LINT_RED[0].name], "the basis is recorded"
    assert monitor.delivered_conflicting is True
    assert monitor.short_reading_digest == "", "the question-dependent hold is NOT recorded"


@pytest.mark.parametrize("delivered", [True, False], ids=["was-conflicting", "was-clear"])
def test_a_delivery_on_a_recomputing_reading_keeps_the_delivered_conflict(delivered):
    """A turn delivered while GitHub recomputes mergeability does not reset the conflict.

    After the base moves, GitHub answers ``UNKNOWN`` for a while. Recording that as "not
    conflicting" made the next settled ``CONFLICTING`` reading re-announce a conflict the
    owner was already shown, on an unchanged head.
    """
    monitor = MonitorState(
        kind="gh-pr",
        target="acme/widgets#42",
        objective="review_ready",
        created_ts=1_000.0,
        delivered_conflicting=delivered,
    )
    monitor.last_observation = _reading(mergeability="UNKNOWN", merge_state="UNKNOWN").as_facts()
    loop = NudgeLoop(
        id="recompute",
        slot_key="chat-1-123",
        message="watch https://github.com/acme/widgets/pull/42",
        idle_secs=300,
        monitor=monitor,
        gate=True,
    )
    _gate._record_delivered_reading(loop, _gate._delivery_basis(loop))
    assert monitor.delivered_conflicting is delivered
    monitor.last_observation = _reading(mergeability="CONFLICTING", merge_state="DIRTY").as_facts()
    expected = [] if delivered else ["the branch now conflicts with its target"]
    assert _gate._newly_blocked(monitor) == expected


def test_conflict_still_computing_needs_every_fact_unsettled():
    assert _gate._conflict_still_computing(
        _reading(mergeability="UNKNOWN", merge_state="UNKNOWN").as_facts()
    )
    assert not _gate._conflict_still_computing(
        _reading(mergeability="UNKNOWN", merge_state="DIRTY").as_facts()
    )
    assert not _gate._conflict_still_computing(_reading(mergeability="MERGEABLE").as_facts())
    assert not _gate._conflict_still_computing(None)


def test_a_true_retarget_mid_flight_records_nothing_to_the_old_monitor():
    """When the monitor itself was replaced, nothing is written to the old record."""
    old = MonitorState(
        kind="gh-pr", target="acme/widgets#42", objective="review_ready", created_ts=1_000.0
    )
    new = MonitorState(
        kind="gh-pr", target="acme/widgets#99", objective="review_ready", created_ts=1_000.0
    )
    loop = NudgeLoop(
        id="retargeted",
        slot_key="chat-1-123",
        message="watch https://github.com/acme/widgets/pull/99",
        idle_secs=300,
        monitor=new,
        gate=True,
    )
    basis = (old, loop.message, {}, "", [_LINT_RED[0].name], True)
    _gate._record_delivered_reading(loop, basis)
    assert old.delivered_failed_checks == [], "the old subject's record is untouched"
    assert new.delivered_failed_checks == [], "and nothing leaks onto the new monitor"


@pytest.mark.asyncio
async def test_the_wake_notice_names_the_new_blocker(tmp_path, monkeypatch):
    """A woken owner is told which check appeared, not merely that they were woken."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(), _reading(checks=_LINT_RED)],
        judge_answer=True,
    )
    try:
        await harness.tick()
        await harness.tick()
        assert any(_LINT_RED[0].name in line for line in harness.notices)
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_the_conflict_wake_notice_does_not_claim_a_check(tmp_path, monkeypatch):
    """When the only new blocker is a conflict, the notice must not say a check failed.

    The notice lead-in is neutral and each blocker names its own kind, so a conflict
    wake reads as a conflict, not a (non-existent) failing check.
    """
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(mergeability="MERGEABLE"), _reading(merge_state="DIRTY")],
        judge_answer=True,
    )
    try:
        await harness.tick()
        await harness.tick()
        conflict_notices = [n for n in harness.notices if "conflict" in n.lower()]
        assert conflict_notices, "the conflict wake emits a notice naming the conflict"
        assert all(
            "check" not in n.lower() for n in conflict_notices
        ), "a conflict-only wake must not claim a check was failing"
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_the_basis_is_anchored_to_deliveries_not_every_reading(tmp_path, monkeypatch):
    """A blocker is "new" against what the owner was DELIVERED, not against the last tick.

    A lint failure the owner saw at delivery, a held-quiet green tick, then the same
    lint failure again: the owner never received a turn saying it cleared, so the
    return is not news. The basis moves only when a turn lands, which is exactly what
    keeps a PR under repair from re-waking every time a lane flaps.
    """
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading(checks=_LINT_RED), _reading(), _reading(checks=_LINT_RED)],
        judge_answer=True,
    )
    try:
        assert await harness.tick() is False, "first delivery: lint red recorded"
        assert harness.monitor.delivered_failed_checks == [_LINT_RED[0].name]
        assert await harness.tick() is True, "a green tick the judge holds delivers nothing"
        assert harness.monitor.delivered_failed_checks == [
            _LINT_RED[0].name
        ], "so the basis still names lint -- the owner was never told it cleared"
        assert await harness.tick() is True, "the same lint red is not new against that basis"
        assert len(harness.delivered) == 1
    finally:
        harness.stop()


# ---- The basis survives the record, and an unreadable one fails safe. ----


def test_the_delivered_basis_survives_a_round_trip():
    state = MonitorState(
        kind="gh-pr",
        target="acme/widgets#42",
        objective="review_ready",
        created_ts=1_000.0,
        delivered_failed_checks=("CI / Lint", "CI / Types"),
        delivered_conflicting=True,
    )
    loaded = monitor_state_from_dict(monitor_state_to_dict(state))
    assert loaded.delivered_failed_checks == ["CI / Lint", "CI / Types"]
    assert loaded.delivered_conflicting is True


@pytest.mark.parametrize(
    "fields",
    [
        {"delivered_failed_checks": "CI / Lint"},
        {"delivered_failed_checks": [1, 2]},
        {"delivered_failed_checks": 7},
        {"delivered_conflicting": "yes"},
        {"delivered_conflicting": 1},
    ],
)
def test_an_unreadable_basis_loads_as_the_empty_basis(fields):
    """An unreadable basis is empty, so every live blocker reads as new -- the safe way."""
    raw = monitor_state_to_dict(
        MonitorState(
            kind="gh-pr", target="acme/widgets#42", objective="review_ready", created_ts=1.0
        )
    )
    raw.update(fields)
    loaded = monitor_state_from_dict(raw)
    assert loaded.delivered_failed_checks == []
    assert loaded.delivered_conflicting is False


def test_a_record_written_before_the_basis_loads_empty():
    raw = monitor_state_to_dict(
        MonitorState(
            kind="gh-pr", target="acme/widgets#42", objective="review_ready", created_ts=1.0
        )
    )
    raw.pop("delivered_failed_checks", None)
    raw.pop("delivered_conflicting", None)
    loaded = monitor_state_from_dict(raw)
    assert loaded.delivered_failed_checks == []
    assert loaded.delivered_conflicting is False


def test_reading_blockers_reads_the_published_facts():
    """The helper the gate measures with reads the same typed facts the classifier does."""
    facts = _reading(checks=_BOTH_RED, merge_state="DIRTY").as_facts()
    failed, conflicting = _gate._reading_blockers(facts)
    assert set(failed) == {_LINT_RED[0].name, _TYPE_RED[0].name}
    assert conflicting is True
    # A mergeable, green reading carries no blocker.
    failed, conflicting = _gate._reading_blockers(_reading().as_facts())
    assert failed == []
    assert conflicting is False
    # An unreadable reading is no evidence of a blocker.
    assert _gate._reading_blockers(None) == ([], False)
    assert _gate._reading_blockers("not a mapping") == ([], False)


def _run(name: str) -> dict[str, Any]:
    return {"name": name, "status": "COMPLETED", "conclusion": ""}


def _status(name: str) -> dict[str, str]:
    return {"context": name, "state": ""}


def _board(*rows: dict[str, Any], red: dict[str, Any] | None) -> Any:
    read = []
    for row in rows:
        field = "state" if "context" in row else "conclusion"
        read.append({**row, field: "FAILURE" if row is red else "SUCCESS"})
    return _reading(checks=gh_pr._collapse(read)[0])


_SHARED_LABEL = {
    "folded-character": (_run("lint <a>"), _run("lint {a}")),
    "credential": (
        _run(f"deploy {github_classic(seed=1)}"),
        _run(f"deploy {github_classic(seed=2)}"),
    ),
    "check-and-status": (_run("build"), _status("build")),
    "name-spelled-like-a-mark": (_status("build"), _run("build |status")),
    "job-named-like-app-and-check": (
        {**_run("lint"), "app": {"slug": "ci"}},
        _run("ci / lint"),
    ),
    "check-named-like-its-app": ({**_run("scan"), "app": {"slug": "scan"}}, _run("scan")),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("together", [True, False], ids=["one-board", "one-per-head"])
@pytest.mark.parametrize("pair", _SHARED_LABEL.values(), ids=_SHARED_LABEL)
async def test_the_second_of_two_checks_sharing_a_label_wakes_too(
    tmp_path, monkeypatch, pair, together
):
    """One fails, recovers, then the other fails: both failures are announced."""
    first, second = pair
    readings = [
        _board(*(pair if together else (first,)), red=first),
        _board(*(pair if together else (first,)), red=None),
        _board(*(pair if together else (second,)), red=second),
    ]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=True)
    try:
        assert await harness.tick() is False, "the first failure is delivered"
        await harness.tick()
        assert await harness.tick() is False, "the other check going red wakes the watch again"
        assert len(harness.delivered) == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("pair", _SHARED_LABEL.values(), ids=_SHARED_LABEL)
async def test_a_namesake_appearing_later_does_not_announce_the_same_failure_twice(
    tmp_path, monkeypatch, pair
):
    first, second = pair
    readings = [_board(first, red=first), _board(first, second, red=first)]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=True)
    try:
        assert await harness.tick() is False
        assert await harness.tick() is True, "the failure the owner saw stays quiet"
    finally:
        harness.stop()


def test_a_plainly_named_check_is_remembered_by_its_name_alone():
    for name in ("lint", "lint (3.12, linux/x64)"):
        red = _run(name)
        assert "failed_identities" not in _board(red, red=red).as_facts()


def _marks(*rows: dict[str, Any]) -> list[str]:
    return [row.mark for row in gh_pr._collapse(rows)[0]]


@pytest.mark.parametrize(
    "row",
    [_run("lint & test"), _run("lint \u2713"), _run("x" * 400)],
    ids=["folded-ampersand", "folded-non-ascii", "clipped"],
)
def test_a_folded_credential_free_name_keeps_its_mark_across_a_restart(monkeypatch, row):
    before = _marks(row)
    monkeypatch.setattr(gh_pr, "_MARK_KEY", b"\x01" * 32)
    assert before[0].startswith("|")
    assert _marks(row) == before, "a restart does not re-announce a still-red check"


@pytest.mark.parametrize(
    "row",
    [
        _run(f"deploy {github_classic(seed=3)}"),
        {**_run("deploy"), "workflowName": f"release {github_classic(seed=4)}"},
    ],
    ids=["in-the-name", "in-the-workflow"],
)
def test_a_mark_near_a_credential_is_keyed_per_process(monkeypatch, row):
    before = _marks(row)
    monkeypatch.setattr(gh_pr, "_MARK_KEY", b"\x01" * 32)
    assert before[0].startswith("|")
    assert _marks(row) != before, "no published mark can be checked against a guess"


def test_new_blocker_notice_uses_the_name_but_compares_the_marked_identity():
    red = _status("build")
    monitor = MonitorState(
        kind="gh-pr",
        target="acme/widgets#42",
        objective="review_ready",
        created_ts=1_000.0,
        last_observation=_board(red, red=red).as_facts(),
        delivered_failed_checks=["build"],
    )
    assert _gate._newly_blocked(monitor) == ["check failed: build"]
    monitor.delivered_failed_checks = ["build|status"]
    assert _gate._newly_blocked(monitor) == []


def _heads(monkeypatch, *heads: tuple[list[dict[str, Any]], dict[str, str]]) -> list[Any]:
    """What the fetcher reads for each ``(check runs, run id -> workflow)``, one commit each."""
    readings = []
    for index, (rows, workflows) in enumerate(heads):
        forge = _Gh(_core(headRefOid=f"{index:040x}")).install(monkeypatch)
        forge.runs = workflows
        forge.paginate(rows)
        readings.append(gh_pr.fetch(_msg()))
    return readings


_ALL_RUNS = {"1": "backend", "2": "frontend", "3": "backend"}


@pytest.mark.asyncio
async def test_one_job_name_in_two_workflows_wakes_once_for_each(tmp_path, monkeypatch):
    """Path-filtered workflows: each commit runs one of them, and both define ``lint``."""
    readings = _heads(
        monkeypatch,
        ([_check("lint", "FAILURE", run="1")], _ALL_RUNS),
        ([_check("lint", "FAILURE", run="2")], _ALL_RUNS),
        ([_check("lint", "FAILURE", run="2"), _check("lint", run="3")], _ALL_RUNS),
    )
    assert [r.bucket("failing") for r in readings[:2]] == [("lint",), ("lint",)]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=True)
    try:
        assert await harness.tick() is False, "the first workflow's red is delivered"
        assert await harness.tick() is False, "the second workflow's red is another failure"
        assert harness.notices and "check failed: lint" in harness.notices[-1]
        assert await harness.tick() is True, "a passing namesake is no new failure"
        assert len(harness.delivered) == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_one_workflows_job_red_on_the_next_commit_stays_quiet(tmp_path, monkeypatch):
    readings = _heads(
        monkeypatch,
        ([_check("lint", "FAILURE", run="1")], _ALL_RUNS),
        ([_check("lint", "FAILURE", run="3")], _ALL_RUNS),
    )
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=True)
    try:
        assert await harness.tick() is False
        assert await harness.tick() is True, "another run of the same workflow is the same job"
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_workflow_github_cannot_name_for_a_tick_wakes_nobody(tmp_path, monkeypatch):
    red = [_check("lint", "FAILURE", run="1")]
    known = _heads(monkeypatch, (red, _ALL_RUNS))[0]
    gh_pr._RUN_WORKFLOWS.clear()
    unknown = _heads(monkeypatch, (red, {}))[0]
    assert unknown.status == gh_pr.STATUS_OK, "every row was read"
    harness = _Harness(tmp_path, monkeypatch, [known, unknown, known, unknown], judge_answer=True)
    try:
        assert await harness.tick() is False
        assert [await harness.tick() for _ in range(3)] == [True, True, True]
        assert gated_rules._pr_facts_digest(known.as_facts()) == gated_rules._pr_facts_digest(
            unknown.as_facts()
        ), "the digest a judge-less watch compares reads no change either"
    finally:
        harness.stop()


@pytest.mark.parametrize(
    ("identity", "seen", "same"),
    [
        ("lint|wJ-A", "ci.yml / lint|wJ-A", True),
        ("lint|wJ-A", "lint|wJ-B", False),
        ("lint|wJ-", "ci.yml / lint|wJ-A", True),
        ("ci.yml / lint|wJ-A", "lint|wJ-", True),
        ("build / lint|wK-", "lint|wJ-A", False),
        ("lint|wJ-A", "lint", True),
        ("build / lint|wK-A|12", "build / lint|12", True),
        ("lint_x|wJ-A|0badc0de", "lint_x|0badc0de", True),
        ("lint_x|wJ-A|0badc0de", "lint_x|5ca1ab1e", False),
        ("lint_x|wJ-A|0badc0de", "lint_x|wJ-A|5ca1ab1e", True),
        ("ci / lint|wK-A|9", "ci / lint", False),
        ("scan|wJ-A", "scan|0", False),
        ("lint|wJ-A", "lint|status", False),
        ("lint|wJ-A", "app / lint", False),
        ("lint|status", "lint", False),
    ],
)
def test_when_a_failing_job_is_one_already_delivered(identity, seen, same):
    assert gated_rules._was_delivered(identity, [seen]) is same


def test_the_rules_and_the_probe_spell_one_lane_mark():
    assert gated_rules._LANE_MARK == gh_pr._LANE_MARK


@pytest.mark.parametrize("name", ["lint", "build / lint", "lint & test", "x" * 400])
def test_a_job_delivered_before_the_digests_is_not_announced_again(monkeypatch, name):
    row = _heads(monkeypatch, ([_check(name, "FAILURE", run="1")], _ALL_RUNS))[0].checks[0]
    shown = gh_pr._bounded_check_identity(row.name)
    before = shown + gh_pr._mark_of(("check", "", name), row.name)
    assert gated_rules._was_delivered(shown + row.mark, [before])


def test_a_status_that_links_to_a_run_is_not_that_runs_job(monkeypatch):
    job = _check("lint", "FAILURE", run="1")
    status = {"context": "lint", "state": "failure", "target_url": job["details_url"]}
    marks = {row.mark for row in gh_pr._collapse([job, status], {"1": gh_pr._lane_of("ci.yml")})[0]}
    assert len(marks) == 2 and "|status" in marks


def test_a_run_github_does_not_name_is_not_asked_about_on_every_tick(monkeypatch, manual_clock):
    forge = _Gh().install(monkeypatch)
    forge.runs = {}
    forge.paginate([_check("lint", "FAILURE", run="1")])
    manual_clock.install(monkeypatch, gh_pr)
    gh_pr.fetch(_msg())
    first = len([argv for argv in forge.argv if "/actions/runs/" in argv[-1]])
    gh_pr.fetch(_msg())
    assert len([argv for argv in forge.argv if "/actions/runs/" in argv[-1]]) == first
    manual_clock.advance(gh_pr._RUN_ASK_AGAIN_SECS)
    forge.runs = {"1": "ci"}
    marks = [row.mark for row in gh_pr.fetch(_msg()).checks]
    asked = [argv for argv in forge.argv if "/actions/runs/" in argv[-1]]
    assert len(asked) == first + 1
    assert not marks[0].endswith("-"), "its workflow is known now"


def test_a_run_the_tick_had_no_time_to_ask_about_is_asked_about_on_the_next(monkeypatch):
    forge = _Gh().install(monkeypatch)
    forge.runs = {"1": "ci"}
    spent = gh_pr._Transport()
    spent.deadline = 0.0
    assert gh_pr._workflows_for_marks(spent, "o/r", {"1"}) == {}
    assert list(gh_pr._workflows_for_marks(gh_pr._Transport(), "o/r", {"1"})) == ["1"]


def test_a_run_another_watch_got_named_is_known_during_this_ones_pause(monkeypatch):
    forge = _Gh().install(monkeypatch)
    forge.runs = {}
    assert gh_pr._workflows_for_marks(gh_pr._Transport(), "o/r", {"1"}) == {}
    gh_pr._RUN_WORKFLOWS[("", "o/r", "1")] = gh_pr._lane_of("ci.yml")
    assert list(gh_pr._workflows_for_marks(gh_pr._Transport(), "o/r", {"1"})) == ["1"]
