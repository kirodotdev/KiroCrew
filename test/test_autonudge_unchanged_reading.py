"""An unchanged pull-request board asks no judge and starts no turn.

A gated pull-request loop reads its subject on every tick. When that reading is
WHOLE and byte-identical to the one the last verdict was reached on, and every
target the loop's judge would read is that pull request, nothing the judge could be
shown has moved, so no criterion about the subject can have become true. The gate
then asks no judge and fires no turn; the tick is quiet, and the quiet floor still
delivers every ``_MAX_QUIET_STREAK``th one. A judge that cannot answer -- a timeout
is a fallback, and a fallback fires -- therefore costs no turn on an unchanged board.

Nearby inputs keep their path: a changed board, a short reading, a reading that
never reached the subject, an owed judge wake, a brief that names anything beyond
the watched pull request, and a lowered ``decisions.nudge_wake.quiet_streak_floor``
all still go to the judge.

A fact GitHub is still computing (``UNKNOWN`` mergeability or merge state after the
base moves) is compared as the value it last settled on, so its recompute is no
change. A pending check and a pending review are states of the subject and still are.

These tests drive ticks through the real gate and the real fire cycle and count the
turns delivered and the judge calls made, so they pin the cost and not a label.
"""

from __future__ import annotations

from typing import Any

import pytest

from kiro_crew import autonudge as _an
from kiro_crew import validation
from kiro_crew.autonudge import AutoNudgeService, NudgeLoop
from kiro_crew.autonudge_service import gate as _gate
from kiro_crew.monitoring.models import MonitorState
from kiro_crew.probes import gh_pr

_FLOOR = _gate._MAX_QUIET_STREAK
_URL = "https://github.com/acme/widgets/pull/42"


def _reading(**fields: Any) -> gh_pr.PrObservation:
    """One whole reading of acme/widgets#42 unless *fields* say otherwise."""
    base: dict[str, Any] = {
        "repo": "acme/widgets",
        "pr": 42,
        "host": "github.com",
        "status": gh_pr.STATUS_OK,
        "observed_at": 1_000.0,
        "state": "OPEN",
        "head": "a" * 40,
    }
    base.update(fields)
    return gh_pr.PrObservation(**base)


def _short() -> gh_pr.PrObservation:
    return _reading(
        status=gh_pr.STATUS_PARTIAL,
        incomplete=("check runs page 2 unread",),
        checks_complete=False,
    )


class _Harness:
    """One service, one gated pull-request loop, a judge spy and a count of turns."""

    def __init__(
        self,
        tmp_path: Any,
        monkeypatch: Any,
        readings: list[gh_pr.PrObservation],
        *,
        judge_answer: bool | None = False,
        message: str = f"watch {_URL} until green",
    ) -> None:
        self.delivered: list[str] = []
        self.judge_calls = 0
        self._readings = list(readings)
        self._last: gh_pr.PrObservation | None = None
        monkeypatch.setattr(_an.irq, "poll", self._poll)

        async def on_fire(loop: NudgeLoop) -> bool:
            self.delivered.append(loop.id)
            return True

        self.service = AutoNudgeService(base_dir=tmp_path, on_fire=on_fire)

        async def screen(loop: NudgeLoop) -> bool | None:
            # ``False`` is what a judge that timed out answers (a fallback fires);
            # ``None`` is the judge-less path.
            self.judge_calls += 1
            return judge_answer

        self.service._judge_tick_is_quiet = screen  # type: ignore[method-assign]
        self.loop = NudgeLoop(
            id="unchanged-board",
            slot_key="chat-1-123",
            message=message,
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

    def _poll(self, _identity: str, _message: str, probe: Any) -> Any:
        # The fetcher publishes its reading on the probe and raises no observations,
        # so the kernel's own verdict is QUIET, the shape every live reading has.
        if self._readings:
            self._last = self._readings.pop(0)
        probe.observation = self._last
        return _an.irq.Verdict(_an.irq.Outcome.QUIET, "fetched", ())

    @property
    def monitor(self) -> MonitorState:
        assert self.loop.monitor is not None
        return self.loop.monitor

    async def tick(self) -> bool:
        """One interval: the gate decides, and a tick it does not keep quiet is fired."""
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
@pytest.mark.parametrize("judge_answer", [False, None], ids=["judge-cannot-answer", "no-judge"])
async def test_an_unchanged_board_asks_no_judge_and_starts_no_turn(
    tmp_path, monkeypatch, judge_answer
):
    harness = _Harness(
        tmp_path, monkeypatch, [_reading() for _ in range(3)], judge_answer=judge_answer
    )
    try:
        assert await harness.tick() is False, "the first reading has nothing to compare against"
        assert harness.judge_calls == 1
        assert await harness.tick() is True, "an unchanged board is a quiet tick"
        assert await harness.tick() is True
        assert harness.judge_calls == 1, "an unchanged board asks no judge"
        assert harness.delivered == [harness.loop.id], "and starts no turn"
        assert harness.monitor.quiet_ticks == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_the_quiet_floor_still_delivers_an_unchanged_board(tmp_path, monkeypatch):
    """Silence stays bounded: the floor's turn arrives without a judge call."""
    harness = _Harness(tmp_path, monkeypatch, [_reading() for _ in range(_FLOOR + 1)])
    try:
        assert await harness.tick() is False
        for held in range(1, _FLOOR):
            assert await harness.tick() is True, f"unchanged tick {held} is quiet"
        assert await harness.tick() is False, "the floor delivers anyway"
        assert harness.delivered == [harness.loop.id, harness.loop.id]
        assert harness.judge_calls == 1, "the floor's turn asks no judge either"
        assert harness.monitor.floor_ticks == 1
    finally:
        harness.stop()


_CHANGES = {
    "a-lane-turns-red": {
        "checks": (gh_pr.CheckRow("CI / Lint", "Lint", "failing", "2026-09-25T01:00:00Z"),),
    },
    "a-reviewer-comments": {
        "remarks": (
            gh_pr.Remark(
                kind="comment",
                ident="comment:C1",
                author="a-reviewer",
                at="2026-09-25T06:00:00Z",
                age_s=60.0,
                verdict="",
                body="please guard the windows branch",
            ),
        ),
        "remarks_total": 1,
    },
    "the-head-moves": {"head": "b" * 40},
    "the-base-conflicts": {"mergeability": "CONFLICTING"},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("judge_answer", [False, None], ids=["judge-cannot-answer", "no-judge"])
@pytest.mark.parametrize("change", sorted(_CHANGES))
async def test_a_changed_board_wakes_on_the_tick_that_sees_it(
    tmp_path, monkeypatch, change, judge_answer
):
    readings = [_reading(), _reading(), _reading(**_CHANGES[change])]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=judge_answer)
    try:
        await harness.tick()
        assert await harness.tick() is True
        assert await harness.tick() is False, "the tick that sees the change wakes the chat"
        assert harness.judge_calls == 2, "and the judge is asked about it"
        assert len(harness.delivered) == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_short_reading_after_an_unchanged_board_goes_to_the_judge(tmp_path, monkeypatch):
    harness = _Harness(tmp_path, monkeypatch, [_reading(), _reading(), _short()])
    try:
        await harness.tick()
        assert await harness.tick() is True
        assert await harness.tick() is False, "half a board is never an unchanged one"
        assert harness.judge_calls == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_short_reading_matching_the_judged_digest_still_goes_to_the_judge(
    tmp_path, monkeypatch
):
    """Two identical partial readings agree only about the half that was read."""
    short = _short()
    harness = _Harness(tmp_path, monkeypatch, [short])
    harness.loop.judge_pr_seen = {"digest": _an._pr_facts_digest(short.as_facts()), "remarks": []}
    try:
        assert await harness.tick() is False
        assert harness.judge_calls == 1
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_reading_that_never_reached_the_subject_goes_to_the_judge(tmp_path, monkeypatch):
    unread = _reading(status=gh_pr.STATUS_UNAVAILABLE, state="", head="")
    harness = _Harness(tmp_path, monkeypatch, [_reading(), _reading(), unread])
    try:
        await harness.tick()
        assert await harness.tick() is True
        assert await harness.tick() is False, "a failed read is no evidence of calm"
        assert harness.judge_calls == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_an_owed_judge_wake_is_delivered_on_an_unchanged_board(tmp_path, monkeypatch):
    harness = _Harness(tmp_path, monkeypatch, [_reading(), _reading()])
    try:
        await harness.tick()
        harness.loop.judge_wake_pending = True
        assert await harness.tick() is False, "a turn already owed is delivered"
        assert harness.judge_calls == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_lowered_judge_floor_keeps_every_tick_judged(tmp_path, monkeypatch):
    """``decisions.nudge_wake.quiet_streak_floor`` counts judge verdicts, so a skip would
    stretch an operator's shorter bound on silence to the probe's."""
    harness = _Harness(tmp_path, monkeypatch, [_reading() for _ in range(3)], judge_answer=True)
    harness.service._judge_quiet_streak_floor = lambda: 3  # type: ignore[method-assign]
    try:
        for _ in range(3):
            await harness.tick()
        assert harness.judge_calls == 3, "with the knob lowered, an unchanged board is judged"
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_loop_that_also_watches_a_session_is_still_judged(tmp_path, monkeypatch):
    """The session's transcript is evidence the board cannot show."""
    harness = _Harness(
        tmp_path,
        monkeypatch,
        [_reading() for _ in range(3)],
        message=f"watch {_URL} until green and wake on chat-7-1791000000",
    )
    try:
        for _ in range(3):
            await harness.tick()
        assert harness.judge_calls == 3
        assert len(harness.delivered) == 3
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "targets",
    [
        [_URL, "https://github.com/acme/widgets/pull/43"],
        ["https://github.com/acme/widgets/pull/43"],
        [],
    ],
    ids=["a-second-pull-request", "only-another-pull-request", "no-target"],
)
async def test_a_brief_naming_anything_but_the_watched_pull_request_spends_every_tick(
    tmp_path, monkeypatch, targets
):
    harness = _Harness(tmp_path, monkeypatch, [_reading() for _ in range(3)])
    harness.loop.judge = {"wake_when": "a review asks for a change", "targets": targets}
    try:
        for _ in range(3):
            await harness.tick()
        assert len(harness.delivered) == 3
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_brief_naming_only_the_watched_pull_request_skips_the_judge(tmp_path, monkeypatch):
    harness = _Harness(tmp_path, monkeypatch, [_reading(), _reading()])
    harness.loop.judge = {"wake_when": "a review asks for a change", "targets": [_URL]}
    try:
        await harness.tick()
        assert await harness.tick() is True
        assert harness.judge_calls == 1
    finally:
        harness.stop()


#: The facts GitHub computes in the background, each with the placeholder it reports
#: until it has. Spelled out here rather than read from the gate, so each one is pinned.
_STILL_COMPUTING = {"mergeability": "UNKNOWN", "merge_state": "UNKNOWN"}
#: What each of them reads once GitHub has finished, on a branch that merges cleanly,
#: and what it settles on when a base move changes it.
_SETTLED = {"mergeability": "MERGEABLE", "merge_state": "BLOCKED"}
_SETTLES_ELSEWHERE = {"mergeability": "CONFLICTING", "merge_state": "CLEAN"}


def _settled(**fields: Any) -> gh_pr.PrObservation:
    """A whole reading whose background facts have all settled, unless *fields* say otherwise."""
    return _reading(**{**_SETTLED, **fields})


def _still_computing(fact: str) -> gh_pr.PrObservation:
    """A whole reading on which GitHub is recomputing *fact*."""
    return _settled(**{fact: _STILL_COMPUTING[fact]})


def test_every_fact_the_gate_carries_has_its_own_tests_here():
    """A fact added to the gate's set without the tests below would go unpinned."""
    from kiro_crew.autonudge_service.subject import _PR_FACTS_STILL_COMPUTING

    assert _PR_FACTS_STILL_COMPUTING == _STILL_COMPUTING


@pytest.mark.asyncio
@pytest.mark.parametrize("judge_answer", [False, None], ids=["judge-cannot-answer", "no-judge"])
@pytest.mark.parametrize("fact", sorted(_STILL_COMPUTING))
async def test_a_fact_github_is_still_computing_reads_as_its_last_settled_value(
    tmp_path, monkeypatch, fact, judge_answer
):
    """GitHub recomputing a fact after the base moves is not a change to the subject."""
    readings = [_settled(), _settled(), _still_computing(fact), _still_computing(fact), _settled()]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=judge_answer)
    try:
        assert await harness.tick() is False, "the first reading has nothing to compare against"
        assert await harness.tick() is True
        assert await harness.tick() is True, "a recompute in progress is no change"
        assert (
            harness.monitor.last_observation[fact] == _STILL_COMPUTING[fact]
        ), "the published reading still says what GitHub reported"
        assert await harness.tick() is True
        assert await harness.tick() is True, "and settling where it was is no change either"
        assert harness.judge_calls == 1, "no tick of it asks the judge"
        assert harness.delivered == [harness.loop.id], "or starts a turn"
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("fact", sorted(_STILL_COMPUTING))
async def test_a_recompute_that_settles_somewhere_new_wakes_on_the_tick_that_reads_it(
    tmp_path, monkeypatch, fact
):
    moved = _settled(**{fact: _SETTLES_ELSEWHERE[fact]})
    harness = _Harness(
        tmp_path, monkeypatch, [_settled(), _still_computing(fact), moved], judge_answer=None
    )
    try:
        await harness.tick()
        assert await harness.tick() is True, "the recompute in progress is no change"
        assert await harness.tick() is False, "the value it settles on is"
        assert len(harness.delivered) == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("fact", sorted(_STILL_COMPUTING))
async def test_with_nothing_settled_yet_a_still_computing_fact_is_compared_as_read(
    tmp_path, monkeypatch, fact
):
    """No settled value to carry is a doubt, and a doubt spends the turn."""
    readings = [_still_computing(fact), _still_computing(fact), _settled()]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=None)
    try:
        assert await harness.tick() is False
        assert await harness.tick() is True, "the same placeholder twice is unchanged"
        assert await harness.tick() is False, "the first settled value is news"
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_rerun_check_is_a_change_while_it_runs_and_when_it_fails_again(
    tmp_path, monkeypatch
):
    """A pending check is a run in progress, not a value GitHub is still computing.

    Carried as its last settled bucket, a re-run that fails again would read as the
    board its owner saw before the re-run, and the owner waiting on it would not hear.
    """
    failed = gh_pr.CheckRow("CI / Lint", "Lint", "failing", "2026-09-25T01:00:00Z")
    rerun = gh_pr.CheckRow("CI / Lint", "Lint", "pending", "2026-09-25T02:00:00Z")
    failed_again = gh_pr.CheckRow("CI / Lint", "Lint", "failing", "2026-09-25T02:00:00Z")
    readings = [
        _settled(checks=(failed,)),
        _settled(checks=(failed,)),
        _settled(checks=(rerun,)),
        _settled(checks=(failed_again,)),
    ]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=None)
    try:
        await harness.tick()
        assert await harness.tick() is True
        assert await harness.tick() is False, "the re-run starting is a change"
        assert await harness.tick() is False, "and so is its result, the same red as before"
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_a_draft_review_being_submitted_is_a_change(tmp_path, monkeypatch):
    """A ``PENDING`` review is its author's unsubmitted draft, a state of the subject."""

    def review(verdict: str) -> gh_pr.Remark:
        return gh_pr.Remark(
            kind="review",
            ident="review:R1",
            author="a-reviewer",
            at="2026-09-25T06:00:00Z",
            age_s=60.0,
            verdict=verdict,
        )

    draft = _settled(remarks=(review("PENDING"),), remarks_total=1)
    submitted = _settled(remarks=(review("COMMENTED"),), remarks_total=1)
    harness = _Harness(tmp_path, monkeypatch, [draft, draft, submitted], judge_answer=None)
    try:
        await harness.tick()
        assert await harness.tick() is True
        assert await harness.tick() is False, "the submitted review wakes"
    finally:
        harness.stop()


def _check(name: str, bucket: str) -> gh_pr.CheckRow:
    return gh_pr.CheckRow(f"CI / {name}", name, bucket, "2026-09-25T01:00:00Z")


def _running(**buckets: str) -> gh_pr.PrObservation:
    """A whole settled reading whose checks sit in the given buckets."""
    return _settled(checks=tuple(_check(name, bucket) for name, bucket in buckets.items()))


@pytest.mark.asyncio
async def test_checks_finishing_while_another_is_pending_start_no_turn_without_a_judge(
    tmp_path, monkeypatch
):
    """A CI run finishing lane by lane has nothing to act on until the last one lands."""
    readings = [
        _running(Lint="pending", Unit="pending"),
        _running(Lint="passing", Unit="pending"),
        _running(Lint="passing", Unit="pending", Docs="pending"),
        _running(Lint="passing", Unit="pending", Docs="noise"),
        _running(Lint="passing", Unit="passing", Docs="noise"),
    ]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=None)
    harness.loop.judge = {validation.JUDGE_OFF_KEY: True}
    try:
        assert await harness.tick() is False, "the first reading has nothing to compare against"
        assert await harness.tick() is True, "a check passing is progress"
        assert await harness.tick() is True, "a check starting is progress"
        assert await harness.tick() is True, "a check superseded is progress"
        assert await harness.tick() is False, "the last pending check finishing wakes"
        assert len(harness.delivered) == 2
        assert harness.monitor.quiet_ticks == 3, "the quiet floor counts the progress ticks"
    finally:
        harness.stop()


_DURING_A_RUN = {
    "a-lane-turns-red": {"checks": (_check("Lint", "failing"), _check("Unit", "pending"))},
    "a-reviewer-comments": {
        "remarks": _CHANGES["a-reviewer-comments"]["remarks"],
        "remarks_total": 1,
    },
    "the-head-moves": {"head": "b" * 40},
    "the-base-conflicts": {"mergeability": "CONFLICTING"},
    "the-board-reads-short": {"checks_complete": False},
}


@pytest.mark.asyncio
@pytest.mark.parametrize("change", sorted(_DURING_A_RUN))
async def test_anything_but_check_progress_during_a_run_still_wakes(tmp_path, monkeypatch, change):
    running = {"checks": (_check("Lint", "pending"), _check("Unit", "pending"))}
    readings = [_settled(**running), _settled(**{**running, **_DURING_A_RUN[change]})]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=None)
    harness.loop.judge = {validation.JUDGE_OFF_KEY: True}
    try:
        await harness.tick()
        assert await harness.tick() is False, "the tick that sees the change wakes the chat"
        assert len(harness.delivered) == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("full", "lands", "held"),
    [
        ("failing", "failing", False),
        ("unknown", "unknown", False),
        ("passing", "passing", True),
        ("passing", "failing", False),
    ],
)
async def test_a_clipped_board_holds_progress_only_when_no_failure_can_be_cut(
    tmp_path, monkeypatch, full, lands, held
):
    """A check landing past a full bucket's cap is not listed; only a passed one may be missed."""
    count = gh_pr.MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET + 1
    matrix = tuple(_check(f"Shard {i:03}", full) for i in range(count))
    readings = [
        _settled(checks=(*matrix, _check("Unit", "pending"), _check("Zed", bucket)))
        for bucket in ("pending", lands)
    ]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=None)
    harness.loop.judge = {validation.JUDGE_OFF_KEY: True}
    try:
        await harness.tick()
        assert await harness.tick() is held
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("full", "before", "after", "held"),
    [
        ("passing", "pending", "passing", True),
        ("pending", "pending", "passing", True),
        ("pending", "passing", "pending", True),
        ("pending", "pending", "failing", False),
        ("pending", "pending", "unknown", False),
    ],
)
async def test_a_list_crossing_its_cap_is_still_only_progress(
    tmp_path, monkeypatch, full, before, after, held
):
    """The marker a clipped passed or pending list leaves in ``unknown`` is no unknown check."""
    cap = gh_pr.MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET
    matrix = tuple(_check(f"Shard {i:03}", full) for i in range(cap))
    unit = () if full == "pending" else (_check("Unit", "pending"),)
    readings = [_settled(checks=(*matrix, *unit, _check("Zed", b))) for b in (before, after)]
    marked = ["checks:incomplete" in r.as_facts()["checks"]["unknown"] for r in readings]
    assert marked[0] != marked[1], "exactly one of the two readings is clipped"
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=None)
    harness.loop.judge = {validation.JUDGE_OFF_KEY: True}
    try:
        await harness.tick()
        assert await harness.tick() is held
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("passing", [1, gh_pr.MAX_MONITOR_CHECK_IDENTITIES_PER_BUCKET])
@pytest.mark.parametrize("bucket", ["unknown", "failing"])
async def test_a_real_check_named_like_the_clip_marker_still_wakes(
    tmp_path, monkeypatch, passing, bucket
):
    """Recovering wakes, also when the recovery itself pushes the passed list past its cap."""
    shards = [_check(f"Shard {i:03}", "passing") for i in range(passing)]
    rest = (*shards, _check("Unit", "pending"))
    named = [gh_pr.CheckRow("checks:incomplete", "", b, "") for b in (bucket, "passing")]
    readings = [_settled(checks=(*rest, row)) for row in named]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=None)
    harness.loop.judge = {validation.JUDGE_OFF_KEY: True}
    try:
        await harness.tick()
        assert await harness.tick() is False
    finally:
        harness.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("brief", [{}, {"wake_when": "Lint passes"}], ids=["none", "named-check"])
async def test_check_progress_wakes_a_loop_whose_judge_could_not_run(tmp_path, monkeypatch, brief):
    """Only ``judge: false`` opts out; any other loop may be waiting on that one check."""
    readings = [_running(Lint="pending", Unit="pending"), _running(Lint="passing", Unit="pending")]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=None)
    harness.loop.judge = brief
    try:
        await harness.tick()
        assert await harness.tick() is False
        assert len(harness.delivered) == 2
    finally:
        harness.stop()


@pytest.mark.asyncio
async def test_check_progress_still_goes_to_a_judge(tmp_path, monkeypatch):
    """A judge's criterion may name a check, so only a judge-less loop holds progress quiet."""
    readings = [_running(Lint="pending", Unit="pending"), _running(Lint="passing", Unit="pending")]
    harness = _Harness(tmp_path, monkeypatch, readings, judge_answer=False)
    try:
        await harness.tick()
        assert await harness.tick() is False
        assert harness.judge_calls == 2
    finally:
        harness.stop()


def test_the_stored_progress_digest_is_bounded_on_load():
    seen = _an._bounded_judge_pr_seen({"progress": " " + "p" * 100})
    assert seen["progress"] == "p" * _an._JUDGE_PR_SEEN_DIGEST_CHARS
    assert "progress" not in _an._bounded_judge_pr_seen({"progress": 7})
