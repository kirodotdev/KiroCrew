"""The probe gate: whether one tick of a gated loop is worth a model turn.

:func:`_monitor_tick_is_quiet` observes the subject cheaply and answers True only when
nothing happened; every uncertain path spends the turn. It owns the owed-turn debts
(``floor_fire_pending``, ``poll_in_flight``, ``terminal_pending``), the quiet-streak
floor, the typed terminal settlement that retires a finished watch, the publication of
each reading before the judge is asked about it, and the skip that asks no judge about
an unchanged board.

Its functions are :class:`~kiro_crew.autonudge.AutoNudgeService` methods: each is bound
on the class by name and runs against the service's state through ``self``, and a call
to any other service method goes through ``self`` too, so a patch on the instance
reaches it.
"""

from __future__ import annotations

import asyncio
import logging
import time
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Literal, Mapping

from kiro_crew import irq, probes
from kiro_crew.autonudge_service.maintenance import _release_mutation_lock
from kiro_crew.autonudge_service.model import (
    MONITOR_TERMINAL_REASON,
    NudgeLoop,
    is_channel_key,
)
from kiro_crew.autonudge_service.patrol_floor import (
    _PATROL_BACKSTOP_SECS,
    _floor_check_is_quiet,
    _patrol_backstop,
)
from kiro_crew.autonudge_service.subject import (
    _CLIPPED_CHECKS_MARK,
    _JUDGE_PR_SEEN_REMARKS,
    _PR_FACTS_STILL_COMPUTING,
    _pr_checks_only_progressed,
    _pr_facts_as_last_settled,
    _pr_facts_digest,
    _pr_observation_of,
    _pr_progress_digest,
    loop_subject,
)
from kiro_crew.autonudge_service.timers import _drain_registered_section
from kiro_crew.monitoring.models import MonitorOutcome, MonitorState
from kiro_crew.probes.targets import same_subject

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


#: Ticks the gate is bypassed for after each wake, so a woken agent gets a
#: second turn to finish. One, because the cost is paid per wake and a second
#: free turn buys progress the probe cannot observe; raising it multiplies the
#: cost of every wake, and lowering it to zero reintroduces the stall.
#:
#: A work-ledger wake gets none: its next news is a worker's report, which pulls
#: the loop forward by itself.
_WAKE_FOLLOWUP_TICKS = 1


#: Indeterminate settlement-only re-probes before a delivered terminal's tick goes
#: back to ordinary observation. Three permits two later cadence retries (ten
#: minutes at the default five-minute interval). Ordinary observation keeps the
#: delivered marker, so a terminal it reads under the same classification settles
#: without a second turn, while the IRQ kernel's six-failure blind backstop and a
#: reopened subject reach the user as they would on any watch. A smaller bound is
#: not cheaper: an ordinary tick that cannot read the subject reaches no verdict and
#: spends a turn, so at one, an outage that outlasts the first re-probe costs a turn
#: on a watch whose final turn has already landed.
_DELIVERED_REPROBE_UNKNOWN_LIMIT = 3


_TerminalReprobeResult = Literal["holds", "gone", "unknown"]


#: Consecutive quiet observations after which a gated loop is delivered anyway.
#:
#: This is what makes "gating slows an act-on-quiet loop" true instead of
#: "gating silences it". Ten keeps the great majority of the saving (nine ticks
#: in ten cost nothing) while bounding how long any loop can go undelivered to
#: ten intervals -- under an hour on the 300s interval agents actually use.
#: Lower wastes the saving on loops that had nothing to do; higher starts to
#: look like silence to whoever armed the watch.
_MAX_QUIET_STREAK = 10


#: Consecutive judge QUIET verdicts before a tick fires anyway, and the default for
#: ``decisions.nudge_wake.quiet_streak_floor``. Bound to the probe's own floor rather
#: than spelled as a second number: both answer the same question -- how long may a
#: watch go undelivered -- so two literals would be two things to keep in step, and
#: the one that drifted would be the one nobody reads.
_JUDGE_QUIET_STREAK_FLOOR_DEFAULT = _MAX_QUIET_STREAK

#: Quiet ticks before a work-ledger watch's floor turn when no worker has reported
#: since the last delivered turn. Equal to the shipped floor (10 ticks, about
#: hourly): the conductor's goal skill treats that turn as an active check of each
#: open item, so it is worth having on the shipped cadence. A worker's report and a
#: stalled worker are still WAKEs the probe raises on its own. At the floor the code
#: check (:mod:`kiro_crew.probes.ledger_floor_check`) runs first and the turn is spent
#: only when it finds something, or when :data:`_PATROL_BACKSTOP_SECS` has passed.
_IDLE_LEDGER_QUIET_FLOOR = _MAX_QUIET_STREAK

#: Quiet ticks before the floor turn of a pull-request watch that only waits on a
#: reviewer (:func:`_pr_waits_only_on_review`): four times the shipped floor, since
#: a floor turn there only re-reads the same page.
_REVIEW_WAIT_QUIET_FLOOR = 4 * _MAX_QUIET_STREAK


def _quiet_floor(loop: NudgeLoop, monitor: MonitorState) -> int:
    """Quiet ticks before this monitor's floor turn.

    The shipped floor, except for a work-ledger watch whose ledger is idle (see
    :func:`_ledger_is_idle`), which waits :data:`_IDLE_LEDGER_QUIET_FLOOR`, and a
    pull request that only waits on a reviewer (see :func:`_pr_waits_only_on_review`),
    which waits :data:`_REVIEW_WAIT_QUIET_FLOOR`.
    Re-read every tick, so a worker report landing mid-streak, or a lane going
    red, puts the floor back to the shipped length at once.
    """
    if _pr_waits_only_on_review(monitor, loop.judge_pr_seen):
        return _REVIEW_WAIT_QUIET_FLOOR
    if _ledger_is_idle(loop, monitor):
        return _IDLE_LEDGER_QUIET_FLOOR
    return _MAX_QUIET_STREAK


def _pr_waits_only_on_review(monitor: MonitorState, baseline: object = None) -> bool:
    """Whether a watched pull request has nothing left but a reviewer's approval.

    Read whole, open, not a draft, mergeable, every check finished with none failed,
    and ``REVIEW_REQUIRED``, or no review decision with the merge ``BLOCKED``: a
    branch rule that requires no approving review count reports an empty decision
    while the merge still waits on a maintainer. That reading cannot tell a
    reviewer wait from a ``BLOCKED`` the owner could clear, and the longer floor is
    accepted for both. A floor turn every :data:`_MAX_QUIET_STREAK` ticks would only
    re-read the same page. A review or a comment changes the reading, which the
    judge and the typed probe still wake on at once; :data:`_REVIEW_WAIT_QUIET_FLOOR`
    bounds only the silence. A mergeability GitHub is still computing reads as the
    value the judged *baseline* last settled it on, so a recompute does not cut the
    wait's floor short. :data:`_CLIPPED_CHECKS_MARK` alone in ``unknown`` on a board
    read whole means only that the passed list was longer than it keeps, as on a
    repository whose pull requests carry over a hundred check runs.
    """
    from kiro_crew import autonudge_judge as judge

    facts = monitor.last_observation
    if monitor.kind != probes.GH_PR or judge.pr_target_is_unread(facts):
        return False
    facts = _pr_facts_as_last_settled(facts, baseline)[0]
    checks = facts.get("checks")
    return (
        facts.get("state") == "OPEN"
        and facts.get("draft") is not True
        and facts.get("mergeability") == "MERGEABLE"
        and _waits_on_a_reviewer(facts)
        and facts.get("checks_complete") is True
        and isinstance(checks, Mapping)
        and bool(checks.get("passed"))
        and not any(
            checks.get(bucket)
            for bucket in judge.NAMED_CHECK_BUCKETS
            if not (bucket == "unknown" and checks.get(bucket) == [_CLIPPED_CHECKS_MARK])
        )
    )


def _waits_on_a_reviewer(facts: Mapping[str, object]) -> bool:
    """Whether the review decision leaves the merge to a reviewer."""
    decision = facts.get("review_decision")
    if decision == "REVIEW_REQUIRED":
        return True
    return not decision and facts.get("merge_state") == "BLOCKED"


def _note_ledger_revision(monitor: MonitorState, probe: object) -> None:
    """Keep the revision a work-ledger probe just read.

    A probe that read nothing leaves ``revision`` as ``None``, and that keeps the
    stored value: no reading is no evidence that the ledger moved or stayed still.
    """
    revision = getattr(probe, "revision", None)
    if isinstance(revision, str):
        monitor.ledger_revision = revision


def _ledger_is_idle(loop: NudgeLoop, monitor: MonitorState) -> bool:
    """Whether no worker has reported since this work-ledger watch's last delivered turn.

    True only when a turn was delivered at a KNOWN revision and the newest reading
    is that same revision. An empty value is "not known", which is never idle.

    Never while the loop's own recent turns failed. "Delivered" means dispatched,
    and a dispatched turn can still fail to start or die mid-run; then the
    conductor never read the board that revision names, and the shipped floor is
    the retry that brings it back.
    """
    return (
        monitor.kind == probes.WORK_LEDGER
        and loop.consecutive_start_failures == 0
        and loop.consecutive_failed_cycles == 0
        and bool(monitor.ledger_delivered_revision)
        and monitor.ledger_revision == monitor.ledger_delivered_revision
    )


def _failure_streak(loop: NudgeLoop) -> int:
    """How many of the loop's own turns have failed since one last landed."""
    return loop.consecutive_start_failures + loop.consecutive_failed_cycles


def _note_ledger_wake(svc: AutoNudgeService, loop: NudgeLoop, sent_streak: int) -> None:
    """A work-ledger wake was delivered: remember the failure streak it went out at.

    *sent_streak* is read before the delivery is awaited, because the turn that
    carries the wake can fail, and grow the streak, before the delivery returns.
    """
    svc._ledger_wake_streak[loop.id] = sent_streak


def _spend_ledger_wake_retry(svc: AutoNudgeService, loop: NudgeLoop) -> bool:
    """Whether the last delivered work-ledger wake's own turn failed; spends the retry.

    The streak has to GROW past the value the wake went out at, so a turn still running,
    or one that never reports its end, buys nothing, and a failed floor turn is left to
    the floor. A landed turn ends the wake's claim (``notify_cycle_landed``). In memory
    only: after a restart the floor delivers instead.
    """
    sent_at = svc._ledger_wake_streak.get(loop.id)
    if sent_at is None or _failure_streak(loop) <= sent_at:
        return False
    del svc._ledger_wake_streak[loop.id]
    return True


def _record_delivered_revision(monitor: MonitorState) -> None:
    """A turn landed: remember the work-ledger revision it was delivered at."""
    if monitor.kind == probes.WORK_LEDGER:
        monitor.ledger_delivered_revision = monitor.ledger_revision


#: Ticks one repeated short reading may cost at most one turn across: the turn that
#: delivered it, then this many minus one held repeats, then a turn again.
#:
#: A degraded forge returns the SAME short reading tick after tick; holding a repeat
#: saves a turn that carries nothing new, and a notice says so on every held tick. The
#: ceiling bounds how long the unread half goes without a turn, which is the question
#: the quiet floor already answers, so it is the same number.
_SHORT_READING_HOLD_CEILING = _MAX_QUIET_STREAK


def _short_reading_digest(monitor: MonitorState, baseline: object = None) -> str:
    """The digest of *monitor*'s published reading when that reading is SHORT, else ``""``.

    Short means a pull-request reading that reached its subject and is not whole, as
    decided by the one function that owns wholeness. ``""`` for a whole reading, for no
    reading, and for any other kind of watch, so nothing that is not a short pull-request
    reading can ever be held. A fact GitHub is still computing is digested as the value
    the judged *baseline* last settled it on, as the whole-reading comparison does, so a
    repeat that differs only in such a fact is still a repeat.
    """
    from kiro_crew import autonudge_judge as judge

    if monitor.kind != probes.GH_PR:
        return ""
    facts = monitor.last_observation
    if not judge.pr_observation_has_facts(facts) or not judge.pr_target_is_unread(facts):
        return ""
    return _pr_facts_digest(_pr_facts_as_last_settled(facts, baseline)[0])


def _reading_blockers(facts: Any) -> tuple[list[str], bool]:
    """The failing-check set and conflict flag of one published pull-request reading.

    ``((sorted failed-check identities), is_conflicting)``, read from the same typed
    facts the reading digest and the structured classifier read, so the delivered
    basis and the live comparison cannot drift apart. A reading with no facts, or one
    whose shape is not the expected mapping, answers the EMPTY basis: an unreadable
    reading is no evidence of a blocker, which resolves toward not inventing a wake.

    Conflict is normalised the way :meth:`gh_pr.Observation.is_conflicting` normalises
    it -- ``CONFLICTING`` mergeability or a ``DIRTY`` merge state -- spelled inline
    rather than imported, because that import pulls the apps and cron graphs the
    autonudge facade must not load on every tick. ``BEHIND`` is deliberately not a
    conflict, matching the classifier: a behind branch still builds and a wake on it
    would re-fire on every base commit.
    """
    if not isinstance(facts, Mapping):
        return [], False
    failed: list[str] = []
    checks = facts.get("checks")
    if isinstance(checks, Mapping):
        raw = checks.get("failed")
        if isinstance(raw, (list, tuple)):
            failed = sorted(item for item in raw if isinstance(item, str) and item)
    mergeability = str(facts.get("mergeability") or "").upper()
    merge_state = str(facts.get("merge_state") or "").upper()
    conflicting = mergeability == "CONFLICTING" or merge_state == "DIRTY"
    return failed, conflicting


def _conflict_still_computing(facts: Any) -> bool:
    """Whether every conflict fact of *facts* still reads GitHub's recompute placeholder.

    After the base moves, GitHub answers ``UNKNOWN`` mergeability and merge state for a
    while; such a reading is no evidence either way about a conflict.
    """
    if not isinstance(facts, Mapping):
        return False
    return all(
        str(facts.get(name) or "").upper() == placeholder
        for name, placeholder in _PR_FACTS_STILL_COMPUTING.items()
    )


def _newly_blocked(monitor: MonitorState) -> list[str]:
    """Blockers in the published reading that the last DELIVERED turn did not carry.

    A list of short human labels, empty when nothing is new. A failing check whose
    identity is not in ``delivered_failed_checks`` is new; a conflict is new when the
    reading conflicts and the delivered basis did not. A red check the owner was
    already shown (same identity in the basis) is NOT new -- a PR under repair reports
    the same failing lane every tick, and waking on it each time is exactly what the
    judge's quiet verdict is for.

    Read only from the durable published reading and the durable delivered basis, so
    the answer survives a restart: both are on the monitor record.
    """
    facts = monitor.last_observation
    failed, conflicting = _reading_blockers(facts)
    seen = set(monitor.delivered_failed_checks)
    new = [identity for identity in failed if identity not in seen]
    labels = [f"check failed: {identity}" for identity in new]
    if conflicting and not monitor.delivered_conflicting:
        labels.append("the branch now conflicts with its target")
    return labels


#: What a turn about to be dispatched carries, as :func:`_delivery_basis` reads it:
#: the monitor, the instruction, the brief, the short-reading digest of the published
#: reading (``""`` when it is whole), and the blockers that reading carried (the
#: failing-check set and the conflict flag) so a later tick can tell a NEW blocker
#: from one already delivered.
_DeliveryBasis = tuple[MonitorState, str, dict[str, Any], str, list[str], bool]


def _delivery_basis(loop: NudgeLoop) -> _DeliveryBasis | None:
    """Read what this turn is delivered on, BEFORE it is dispatched.

    Taken ahead of the fire because a fire is a long await -- a channel turn runs
    inline -- and an owner can re-aim the loop inside it. The baseline has to describe
    the reading the owner was actually handed, under the question they were handed it
    with, not whatever the loop holds once the turn comes back.
    """
    from kiro_crew import autonudge_judge as judge

    monitor = loop.monitor
    if monitor is None:
        return None
    facts = monitor.last_observation
    failed, conflicting = _reading_blockers(facts)
    if _conflict_still_computing(facts):
        # GitHub has not settled mergeability yet, so the reading says nothing about a
        # conflict: keep the flag already delivered, as the digest keeps the settled value.
        conflicting = monitor.delivered_conflicting
    return (
        monitor,
        loop.message,
        judge.spec_of(loop),
        _short_reading_digest(monitor, loop.judge_pr_seen),
        failed,
        conflicting,
    )


def _record_delivered_reading(loop: NudgeLoop, basis: _DeliveryBasis | None) -> None:
    """A turn landed: remember the short reading it was delivered on, or that there was none.

    Here and nowhere earlier, because this is the one point a turn is known to have
    landed. A refused fire and a process that stops before delivery record nothing, so
    the next short reading still delivers -- holding is only ever earned by a turn the
    owner actually received.

    The two baselines recorded here are guarded differently, because they answer
    different questions:

    * The SHORT-READING hold is question-dependent -- it exists to hold a repeat of
      the reading the owner was handed a turn ON, under the instruction and brief it
      was handed WITH. A re-aim while the turn was in flight (a replaced monitor, a
      reworded instruction, a replaced brief) cleared it on purpose, and writing it
      back here would put a hold the owner's new question never earned straight back.
      So it is written only when the whole identity -- monitor, message, spec -- still
      matches.

    * The DELIVERED-BLOCKER basis is subject-dependent -- it records which blockers of
      the PULL REQUEST the owner has now been shown, and that fact does not change when
      the instruction or brief is reworded on the SAME pull request. Guarding it on the
      message/spec too would leave it stale after a same-PR re-aim mid-flight (a Slack
      wake that rewords the instruction before this records), so the next tick would
      announce the already-delivered blocker as new. So it is written whenever the
      MONITOR identity still matches, regardless of the question. A true retarget
      replaces the monitor, so ``loop.monitor is monitor`` is false and nothing is
      written to the old subject's record.
    """
    from kiro_crew import autonudge_judge as judge

    if basis is None:
        return
    monitor, message, spec, digest, failed, conflicting = basis
    if loop.monitor is not monitor:
        return
    # Subject-dependent: recorded on any confirmed delivery of this monitor's reading.
    monitor.delivered_failed_checks = failed
    monitor.delivered_conflicting = conflicting
    # Question-dependent: only when the instruction and brief are still the ones the
    # held reading was delivered under.
    if loop.message != message or judge.spec_of(loop) != spec:
        return
    monitor.short_reading_digest = digest
    monitor.short_reading_held = 0


def _clear_short_reading_hold(loop: NudgeLoop) -> None:
    """An owner re-aimed this loop: the next short reading delivers, whatever it repeats.

    For the reason a re-aim clears the judged baseline: the turn the hold is keyed on
    was delivered under the instruction or brief being replaced, so a repeat of its
    reading still has news for the owner -- the new question has not been put to them.
    """
    monitor = loop.monitor
    if monitor is not None:
        monitor.short_reading_digest = ""
        monitor.short_reading_held = 0
        # The delivered-blocker basis is deliberately NOT cleared here. A re-aim that
        # keeps the same pull request (a reworded instruction, a replaced brief) keeps
        # its monitor, and the blockers the owner was already shown about that PR are
        # still the same ones -- clearing them would make a still-red check read as new
        # against an empty basis and fire a false "blocker not present at the last
        # delivery" wake. A re-aim to a DIFFERENT subject replaces the monitor with a
        # fresh MonitorState whose basis already starts empty, so the first reading of
        # the new subject is a first look, not a spurious wake.


def _holds_short_reading(loop: NudgeLoop, monitor: MonitorState, digest: str) -> bool:
    """Whether this tick's short reading is a repeat the gate may hold without a turn.

    Every condition is a reason the repeat carries nothing new for the owner:

    * the reading is the one the last delivered turn was decided on, byte for byte
      after the clock fields are stripped -- so a new remark, a lane that turned red
      in the half that WAS read, or a different reason for coming back short (a
      truncated page against an exhausted retry budget, say) is a different reading
      and delivers at once;
    * the hold has not reached its ceiling, so the unread half still gets a turn at
      the same bound the quiet floor gives every loop;
    * no turn is already owed -- a judge wake an earlier verdict decided is delivered,
      never folded into a hold;
    * every target the loop's judge would read IS the watched pull request
      (:func:`_judge_reads_only_the_watched_pr`).
    """
    if not digest or digest != monitor.short_reading_digest:
        return False
    if monitor.short_reading_held + 1 >= _SHORT_READING_HOLD_CEILING:
        return False
    if loop.judge_wake_pending or monitor.terminal_pending:
        return False
    return _judge_reads_only_the_watched_pr(loop, monitor)


def _judge_reads_only_the_watched_pr(loop: NudgeLoop, monitor: MonitorState) -> bool:
    """Whether every target the loop's judge would read IS the watched pull request.

    Then the published reading is the whole of the judge's evidence, so a tick that
    skips the judge withholds nothing the reading does not show. A brief that also
    names a session or a second pull request makes the judge count that target as
    unread or read it on the tick it is asked, and skipping the tick would skip that
    target's news -- or the notice that it could not be read -- too. A loop naming no
    target at all answers ``False`` as well: under an owner's brief its judge fires
    every tick, and under the default brief no judge applies.
    """
    from kiro_crew import autonudge_judge as judge

    targets = judge.parse_targets(
        judge.spec_of(loop), loop.message, watched=judge.watched_pr_subject(loop)
    )
    return bool(targets) and all(
        judge.pr_observation_is_about(
            target,
            monitor_kind=monitor.kind,
            monitor_target=monitor.target,
            observation=monitor.last_observation,
        )
        for target in targets
    )


def _unchanged_reading_skips_judge(
    svc: AutoNudgeService, loop: NudgeLoop, monitor: MonitorState, reading_unchanged: bool
) -> bool:
    """Whether this quiet tick needs no judge because nothing the judge reads has moved.

    A WHOLE pull-request reading byte-identical to the one the last verdict was reached
    on, on a loop whose judge reads only that pull request, asks no judge: no criterion
    can have become true while the subject did not change, and a judge that times out
    falls back to firing a full turn. The quiet floor still delivers for elapsed time.

    *reading_unchanged* is the publish step's answer, so wholeness is decided in one
    place. An owed judge wake or terminal turn is delivered, never skipped.

    Nothing is skipped while ``decisions.nudge_wake.quiet_streak_floor`` is below the
    shipped floor: only a judged tick advances that knob's streak, so skipping would
    stretch the operator's shorter bound. Measured against the shipped floor, not this
    loop's, so a longer floor (:func:`_quiet_floor`) is not cut back to the judge's.
    """
    if not reading_unchanged:
        return False
    if loop.judge_wake_pending or monitor.terminal_pending:
        return False
    if not _judge_reads_only_the_watched_pr(loop, monitor):
        return False
    return svc._judge_quiet_streak_floor() >= _MAX_QUIET_STREAK


def _short_reading_notice(monitor: MonitorState) -> str:
    """One transcript line for a held tick: the reading is short, why, and when a turn is due."""
    raw = monitor.last_observation.get("incomplete")
    named = (
        [reason for reason in raw if isinstance(reason, str) and reason]
        if isinstance(raw, list)
        else []
    )
    why = "; ".join(named[:2]) or "part of the pull request was not read"
    remaining = _SHORT_READING_HOLD_CEILING - monitor.short_reading_held
    return (
        f"Watch reading came back short again ({why}) \u00b7 no turn for a repeat \u00b7 "
        f"next turn in {remaining} tick(s), or as soon as what was read changes"
    )


async def _commit_short_reading_hold(
    svc: AutoNudgeService,
    loop: NudgeLoop,
    monitor: MonitorState,
    *,
    staged_for_spec: Any,
    staged_for_message: str,
) -> bool:
    """Count one held repeat DURABLY, before the turn it withholds is skipped.

    ``True`` once the write carrying the new count has landed. ``False`` when the loop
    was re-aimed or the write was refused, with the count left as it was, so the
    caller delivers instead: a hold the record does not carry would let a restart
    reopen the window and keep the unread half waiting past the ceiling.

    Re-aimed means what it means for the judged baseline: the monitor was replaced,
    or the instruction or brief changed since this tick read them. An update that
    re-aims a loop clears the hold on purpose, and one landing while this call waits
    for the lock must not have a hold earned before it committed after it.

    Counted under ``_lock`` and written with the non-releasing writer, the way every
    other durable tick transition here is, so no other writer can snapshot the count
    half-committed. A write that lands and is then cancelled has already put the count
    on disk, so memory keeps it and the cancellation goes on.
    """
    from kiro_crew import autonudge_judge as judge

    async with svc._lock:
        if (
            svc._loops.get(loop.id) is not loop
            or loop.monitor is not monitor
            or judge.spec_of(loop) != staged_for_spec
            or loop.message != staged_for_message
        ):
            return False
        restore = (monitor.short_reading_held, monitor.last_observed_at)
        monitor.short_reading_held += 1
        monitor.last_observed_at = time.time()
        try:
            await svc._write_monitor_snapshot_locked()
        except asyncio.CancelledError:
            raise
        except Exception:
            monitor.short_reading_held, monitor.last_observed_at = restore
            logger.warning(
                "AutoNudge: could not persist the short-reading hold for loop %s -- "
                "delivering instead of holding",
                loop.id,
                exc_info=True,
            )
            return False
    return True


async def _commit_judge_pr_seen(
    self: AutoNudgeService,
    loop: NudgeLoop,
    staged_pr_seen: dict,
    *,
    staged_for_spec: Any,
    staged_for_message: str,
) -> bool | None:
    """Make *staged_pr_seen* this loop's pull-request baseline, disk first.

    ``True`` once the baseline is durable and published, ``False`` when the record
    refused it, ``None`` when the loop was re-aimed and there is nothing to commit.

    PERSISTED FIRST: the record is the baseline's authority, so the new one is written
    on a staged copy and copied to the live loop only once the write lands. A refused
    write publishes nothing; the next tick re-reads the remarks, costing a turn and
    withholding nothing.

    AWAITED under ``_lock``: the write must land before the tick's scheduled write, or
    a restart in between makes every remark passed on read as new; and no update may
    land between the copy and the write, or a stale row reaches disk.

    ONLY THE BASELINE is published, never the whole staged copy: ``notify_cycle_landed``
    clears the start-failure streak lock-free and can land inside the write, and a
    full copy-back would restore that streak.

    A write that lands and is then cancelled still publishes, since disk already holds
    the new baseline. The re-aim check runs under the lock because an ``update`` that
    clears the baseline can land while this call waits for it.
    """
    from kiro_crew import autonudge_judge as judge

    async with self._lock:
        if (
            self._loops.get(loop.id) is not loop
            or judge.spec_of(loop) != staged_for_spec
            or loop.message != staged_for_message
        ):
            return None
        staged = deepcopy(loop)
        staged.judge_pr_seen = staged_pr_seen
        payload = self._monitor_snapshot_with_replacement(loop, staged)
        try:
            await self._write_monitor_snapshot_locked(payload)
        except asyncio.CancelledError:
            loop.judge_pr_seen = staged_pr_seen
            raise
        except Exception:
            logger.warning(
                "AutoNudge: could not persist the pull-request baseline for loop %s",
                loop.id,
                exc_info=True,
            )
            return False
        loop.judge_pr_seen = staged_pr_seen
    return True


async def _publish_pr_observation(
    self: AutoNudgeService, loop: NudgeLoop, monitor: MonitorState, observation: Any
) -> tuple[bool, dict] | None:
    """Make this tick's reading the loop's current pull-request observation.

    PERSISTED FIRST: the durable record is what a restart restores and what the
    dashboard and Slack read, so the write is awaited on a STAGED copy and published
    only once it lands; otherwise a kill could leave readers ahead of the record.

    Returns ``(unchanged, staged_baseline)``. ``unchanged`` says whether this
    reading matches the last one a VERDICT was reached on -- ``False`` whenever the
    comparison could not be made, so an unanswerable one resolves toward spending
    the turn. ``staged_baseline`` is what ``judge_pr_seen`` should become, and the
    caller stores it only once a verdict exists. ``None`` says the reading could
    not be kept -- nothing was published and the caller must FIRE without asking
    the judge, because screening against a reading the record refused would report
    a quiet on state that does not exist.

    Typed facts and remark metadata go on the durable monitor record (read by the judge
    collector and the goal popover); remark BODIES go in a process-local stash the
    collector reads this same tick and are written nowhere.

    A reading the record refuses does not fail the tick: the collector counts the
    target as unread and the tick fires.
    """
    from kiro_crew import autonudge_judge as judge

    try:
        facts = observation.as_facts()
    except Exception:
        logger.debug("AutoNudge: could not render a pull-request reading", exc_info=True)
        # No reading to keep, so none to screen against: the tick fires.
        return None
    # Both comparisons are against the last reading this loop reached a VERDICT on,
    # never against the last one it merely published. An empty digest means the
    # comparison could not be made, and an unanswerable comparison is not a match.
    # A match also requires the reading to be WHOLE, decided by the one function
    # that already owns that question: two byte-identical PARTIAL readings agree
    # only about the half that was read, so treating them as an unchanged subject
    # would withhold a red lane sitting in the half that was not. A fact GitHub is
    # still computing is compared as the value it last settled on, so its recompute
    # is a change only once it settles somewhere new.
    judged = loop.judge_pr_seen if isinstance(loop.judge_pr_seen, dict) else {}
    comparable, settled = _pr_facts_as_last_settled(facts, judged)
    this_digest = _pr_facts_digest(comparable)
    prior_digest = str(judged.get("digest") or "")
    unchanged = (
        bool(this_digest) and this_digest == prior_digest and not judge.pr_target_is_unread(facts)
    )
    judged_remarks = judged.get("remarks")
    seen = {str(ident) for ident in (judged_remarks if isinstance(judged_remarks, list) else [])}
    judged_bodies = judged.get("bodies")
    seen_bodies = judged_bodies if isinstance(judged_bodies, dict) else {}
    # Recorded as DATA on the reading, never acted on here: WHICH remarks are new
    # is a fact the judge weighs against the owner's criterion, and a core that
    # decided on it would be the comparator this design removes.
    #
    # An EDITED remark is new too: the judge never saw its current body, and a scrub
    # that refuses the edit must count as a fresh loss or a quiet verdict on the rest
    # holds the wake. A remark with no stored digest (a baseline written before
    # digests were kept) can show no edit, so it falls back to the id alone.
    ids: list[str] = []
    bodies: dict[str, str] = {}
    for row in facts.get("remarks") or []:
        if isinstance(row, dict):
            ident = str(row.get("id", ""))
            body_digest = str(row.get("body_digest", "") or "")
            ids.append(ident)
            # Kept even when empty: a blank review that later gains text is an edit.
            bodies[ident] = body_digest
            prior_body = seen_bodies.get(ident)
            edited = isinstance(prior_body, str) and prior_body != body_digest
            row["first_seen_this_tick"] = ident not in seen or edited
    observed_at = float(getattr(observation, "observed_at", 0.0) or time.time())
    binding = (monitor.kind, monitor.target)
    try:
        async with self._lock:
            # Re-read under the lock. Every check above was made while an update
            # could still land, and this one decides whether the reading belongs to
            # this loop at all: a retarget makes it a reading of a subject the loop
            # does not watch, and publishing it would screen the new subject against
            # the old one's board.
            if (
                loop.monitor is not monitor
                or loop.id not in self._loops
                or (monitor.kind, monitor.target) != binding
            ):
                logger.info(
                    "AutoNudge: loop %s changed before its reading was kept -- firing",
                    loop.id,
                )
                return None
            # STAGED UNDER THE LOCK: ``_apply_staged_monitor`` copies EVERY field back
            # over the live loop, so a copy taken before the lock would revert any
            # update accepted in between, in memory and on disk.
            staged = deepcopy(loop)
            staged_state = staged.monitor
            if staged_state is None:
                return None
            staged_state.last_observation = facts
            staged_state.last_observed_at = observed_at
            if not _short_reading_digest(staged_state):
                # A whole reading ends any run of short ones, so a short reading after
                # it delivers. Cleared on the staged copy, so the reset lands in the
                # same write as the reading that earned it: a restart can never find
                # this reading on disk beside a baseline from before it.
                staged_state.short_reading_digest = ""
                staged_state.short_reading_held = 0
            await self._persist_staged_monitor_locked(loop, staged)
    except asyncio.CancelledError:
        raise
    except Exception:
        # Could not keep the reading, so do not act on it: nothing is published and
        # the tick fires, the same answer this method's siblings give when a durable
        # write they depend on will not land.
        logger.warning(
            "AutoNudge: could not persist the pull-request reading for loop %s -- "
            "firing instead of screening",
            loop.id,
            exc_info=True,
        )
        return None
    try:
        judge.publish_pr_bodies(loop.id, observation.bodies())
    except Exception:
        logger.debug("AutoNudge: could not stash remark bodies", exc_info=True)
    # STAGED, not stored: the caller commits it once a verdict exists. Returned
    # rather than assigned for the same reason the evidence collector returns its
    # cursors -- every path that leaves before the commit has to leave the baseline
    # exactly as it was.
    kept_ids = ids[:_JUDGE_PR_SEEN_REMARKS]
    staged_baseline: dict = {"digest": this_digest, "remarks": kept_ids}
    if kept_ids:
        staged_baseline["bodies"] = {ident: bodies[ident] for ident in kept_ids}
    if settled:
        staged_baseline["settled"] = settled
    progress = _pr_progress_digest(comparable)
    if progress:
        staged_baseline["progress"] = progress
    return unchanged, staged_baseline


def _ledger_moved_since_read(probe: Any) -> bool:
    """Whether the ledger the probe read was written since, in this process.

    True when the probe cannot say: doubt keeps the watch for another tick.
    """
    moved = getattr(probe, "board_moved_since_read", None)
    return True if moved is None else bool(moved())


def _terminal_note(observation: Any, merged: bool) -> str:
    """The one-line result the owed final turn opens with, from the typed reading.

    ``""`` when nothing was read (a kernel TERMINAL on an unusable target); the
    fire then falls back to the monitor's own target and outcome.
    """
    if observation is None:
        return ""
    head = str(getattr(observation, "head", "") or "")[:12] or "unknown"
    if merged:
        when = str(getattr(observation, "merged_at", "") or "") or "an unknown time"
        return f"PR {observation.subject} merged at {when}, head {head}."
    return f"PR {observation.subject} closed without merging, head {head}."


async def _monitor_tick_is_quiet(self: AutoNudgeService, loop: NudgeLoop) -> bool:
    """Observe this loop's subject cheaply; say whether to skip the turn.

    Returns True only when the tick is DEFINITELY not worth a model turn.
    Every other case -- no monitor, no probe for that subject kind, an
    un-inferable target, a probe defect, a kernel that reached no verdict --
    returns False so the caller fires exactly as it does today.

    A wrongly-QUIET tick is silent stalled work; a wrongly-spent tick costs one turn.
    So every uncertain path resolves toward spending.

    The kernel call runs in a thread because one reading runs several ``gh``
    subprocesses for up to ``gh_pr._TICK_BUDGET_SECS``, which on the event loop would
    freeze chat, the channel transports and the liveness probes.
    """
    from kiro_crew import autonudge_judge as judge

    monitor = loop.monitor
    # Whether the typed probe below will actually observe this tick -- and so
    # whether a TERMINAL can still be detected for it. Only a loop whose probe
    # runs defers its judge to the quiet return at the end of this method. The
    # probe is the only thing that notices a merged or closed subject and
    # DEACTIVATES the watch; a judge answering ahead of it returns before that
    # runs and never emits a terminal itself, so a judged pull-request loop would
    # keep watching a finished subject until its cycle cap ran out. A loop
    # watching sibling sessions carries no monitor at all, so for that one the
    # judge is the only screen there is and it has to run here or nowhere.
    if (
        monitor is not None
        and monitor.outcome is None
        and monitor.terminal_delivered
        and self._terminal_reprobe_unknowns.get(loop.id, 0) < _DELIVERED_REPROBE_UNKNOWN_LIMIT
    ):
        # The terminal turn already landed. Re-firing it would duplicate both the
        # channel notification and its model turn, so this tick performs only the
        # still-owed settlement -- even if a later edit flipped ``gate`` off. Once
        # the re-probe has stayed indeterminate for the bounded count, the tick
        # observes the subject normally with the marker kept, and the terminal
        # branch below settles a matching reading without firing.
        await self._settle_delivered_terminal(loop)
        return True
    probe_will_run = monitor is not None and monitor.outcome is None and loop.gate
    if not probe_will_run:
        judged = await self._judge_tick_is_quiet(loop)
        if judged is not None:
            return judged
    if monitor is None or monitor.outcome is not None:
        return False
    if not loop.gate:
        # A record with a monitor but no ``gate`` key decodes to ``gate=False`` with
        # its monitor intact. The stored decision wins over the monitor's presence:
        # polling anyway would let a terminal verdict DEACTIVATE an opted-out loop.
        return False
    if monitor.floor_fire_pending:
        # An owed floor delivery fires WITHOUT observing: the streak that earned it
        # is already reset on disk, so a fresh probe would answer quiet and
        # suppress the owed turn.
        #
        # AHEAD of the follow-up allowance: a refused floor fire leaves the
        # allowance and this debt standing for ONE owed turn, so the debt consumes
        # one allowance credit (decremented, not zeroed, to keep credits it did not
        # create). The claim is re-taken because a restart empties the claim set
        # while this flag survives; it is a set, so re-taking is idempotent.
        if monitor.followup_ticks > 0:
            monitor.followup_ticks -= 1
        self._pending_floor_tick.add(loop.id)
        self._persist_soon()
        logger.info(
            "AutoNudge: loop %s owes a floor delivery -- firing it rather than "
            "re-observing a subject its own reset reads as calm",
            loop.id,
        )
        return False
    # A wake buys the agent one more turn BEFORE any observation: a woken turn that
    # has not pushed yet leaves the subject unchanged, and observing would starve it.
    # One tick per wake, because an unbounded allowance disables gating where the
    # completion signal never arrives. A work-ledger wake is granted none; its only
    # allowance is the one a refused fire grants to retry its delivery.
    pushed = loop.id in (getattr(self, "_pushed_running", None) or ())
    if (
        monitor.followup_ticks > 0
        and not monitor.terminal_pending
        and not monitor.terminal_delivered
        and not pushed
    ):
        # NOT while a delivered terminal is unsettled: a credit a refused final fire
        # left standing would fire a second final turn for a terminal that landed.
        #
        # NOT while a terminal turn is owed: the subject is finished, so there is no
        # work to protect, and skipping the poll would jump over the clearing that
        # drops the debt of a REOPENED pull request.
        #
        # NOT on a tick a worker's push brought forward: the allowance is owed on the
        # loop's cadence, and a push right after a wake (a close after ``done``) would
        # buy a turn without the ledger being read. It stays for the next tick.
        monitor.followup_ticks -= 1
        self._persist_soon()
        logger.debug("AutoNudge: loop %s spending a post-wake follow-up tick", loop.id)
        return False
    if monitor.kind == probes.WORK_LEDGER and _spend_ledger_wake_retry(self, loop):
        # A work-ledger wake carries no follow-up allowance, so this is what brings
        # the news back when the woken turn read nothing: it never got a session, or
        # it died. The kernel already counts the wake's observation as reported, so a
        # probe here reads an unchanged ledger as quiet. One retry per wake, as the
        # allowance gives a pull-request watch one turn per wake; a retry that fails
        # too leaves the loop on its quiet floor.
        logger.info(
            "AutoNudge: loop %s's woken turn failed -- delivering again rather than "
            "observing a ledger that turn never read",
            loop.id,
        )
        return False
    probe = probes.build(
        monitor.kind,
        worker_running=self._worker_running,
        worker_closed=self._worker_closed,
        worker_looping=self._worker_looping,
        worker_loop_held=self._worker_loop_held,
        worker_background=self._worker_background,
    )
    if probe is None:
        return False
    # Derive the probe's config from the LOOP'S OWN STRINGS (judge brief targets,
    # else instruction), not from ``monitor.target``: that canonical shorthand
    # ("owner/name#123") carries no host, so on an enterprise-configured machine a
    # same-numbered enterprise PR could falsely terminate a public watch. The result
    # must name the monitor's subject; a mismatch fires. Arm and tick both go
    # through ``infer_subject`` so the two rules cannot drift.
    target = loop_subject(loop)
    if target is None or not same_subject(
        target.kind, target.subject, monitor.kind, monitor.target
    ):
        if target is not None:
            logger.info(
                "AutoNudge: loop %s names %s but its monitor is bound to "
                "%s -- firing instead of observing",
                loop.id,
                target.subject,
                monitor.target,
            )
        return False
    # Captured BEFORE the awaiting poll and re-checked after. The derived config is
    # part of it because an edit from an enterprise shorthand to the same public URL
    # keeps kind and target but changes which SERVER is observed.
    binding = (monitor.kind, monitor.target, target.message)
    # The dedupe memory is keyed on the host too, so a retargeted watch does not
    # inherit another server's observations. The cron path keeps its own identity.
    identity = f"{loop.id}:{target.host_key}"
    if monitor.poll_in_flight:
        # A previous poll was interrupted after the kernel may already have
        # committed "reported" for what it saw. That observation reached
        # nobody, and re-observing now would read the same state as unchanged,
        # so this tick must not trust a quiet verdict -- it fires. The flag is
        # cleared first so the doubt is consumed once rather than latching.
        monitor.poll_in_flight = False
        monitor.gate_fallbacks += 1
        self._persist_soon()
        logger.info(
            "AutoNudge: loop %s had a poll interrupted -- firing rather than "
            "trusting a fresh observation of the same state",
            loop.id,
        )
        return False
    # Durable BEFORE the probe runs, because the case it protects against is
    # this coroutine never resuming. ``_persist_soon`` would not do: a
    # scheduled write does not survive the shutdown that causes the problem.
    monitor.poll_in_flight = True
    try:
        # ``_write_monitor_snapshot_locked``, NOT ``_persist_locked``: that one
        # releases ``_lock`` on cancellation mid-write, so a pause or retarget could
        # be overwritten by this stale snapshot.
        async with self._lock:
            await self._write_monitor_snapshot_locked()
    except Exception:
        # Could not record the doubt, so do not incur it: fire this tick
        # rather than run a probe whose interruption would be invisible.
        monitor.poll_in_flight = False
        logger.warning(
            "AutoNudge: could not record the in-flight marker for loop %s -- "
            "firing instead of polling",
            loop.id,
            exc_info=True,
        )
        return False
    try:
        verdict = await asyncio.get_running_loop().run_in_executor(
            None, lambda: irq.poll(identity, target.message, probe)
        )
    except Exception:
        monitor.poll_in_flight = False
        logger.warning(
            "AutoNudge: probe gate raised for loop %s — firing as usual",
            loop.id,
            exc_info=True,
        )
        return False
    if verdict.outcome is not irq.Outcome.WAKE:
        # For a WAKE the doubt lasts until DELIVERY: the kernel already committed
        # "reported", so a death before the turn lands would lose the signal. The
        # fire cycle clears it then. The SET is durable; a CLEAR may ride the
        # debounced write, since losing one costs only an extra fire.
        monitor.poll_in_flight = False

    # The poll can last ``gh_pr._TICK_BUDGET_SECS``, so the loop may be RETARGETED
    # meanwhile; acting on an old subject's verdict could deactivate a watch just
    # pointed at a live PR. Compare the binding, not the object: a retarget mutates
    # the same MonitorState.
    fresh = loop_subject(loop)
    current_binding = (monitor.kind, monitor.target, fresh.message) if fresh is not None else None
    if loop.monitor is not monitor or current_binding != binding:
        # The verdict is thrown away, so no wake is owed and the doubt has
        # nothing left to protect. Clear it, or the next tick would fire a
        # second time on a discharged suspicion and count a phantom fallback.
        monitor.poll_in_flight = False
        logger.info(
            "AutoNudge: loop %s was retargeted while its probe was in flight -- "
            "discarding the stale verdict and firing as usual",
            loop.id,
        )
        return False

    if monitor.kind == probes.WORK_LEDGER:
        # Read only after the binding check above, so a reading of an old subject
        # is never kept for a new one.
        _note_ledger_revision(monitor, probe)

    # THE one deterministic mapping, and it lives here rather than in the reader
    # or the judge. The reader fetches and judges nothing; the judge reads prose
    # a third party wrote, so it must never be able to end a watch. Ending one is
    # the single decision an owner cannot recover by waiting, so it is taken from
    # a typed fact, by the layer that can act on it.
    observation = _pr_observation_of(probe)
    # Two channels reach terminal: the gh-pr fetcher through ``probe.observation``,
    # and the kernel's own ``Outcome.TERMINAL`` verdict (a subject that cannot be
    # named, or a board whose every item is closed once its conductor's turn is over).
    terminal = (
        observation is not None and observation.is_terminal
    ) or verdict.outcome is irq.Outcome.TERMINAL
    #: Whether the reading published this tick says the same thing as the previous
    #: one. Only the publish below can answer it, and only while the previous
    #: reading is still stored, so it is carried from there rather than recomputed.
    reading_unchanged = False
    #: Whether a whole reading differs only by check progress, with one still pending.
    checks_only_progressed = False
    #: What ``judge_pr_seen`` becomes, but only once a verdict exists.
    staged_pr_seen: dict = {}
    #: The question that baseline answers, captured BEFORE publishing and re-checked
    #: before committing: an ``update`` landing in between clears the baseline on
    #: purpose, and committing anyway would screen the re-aimed watch quiet.
    staged_for_spec = judge.spec_of(loop)
    staged_for_message = loop.message
    #: The record refused this tick's reading. Carried rather than returned on the
    #: spot, because a terminal debt a live reading DISPROVES has to be cleared on
    #: the way past -- returning here would leave that debt standing and let the
    #: next delivered turn settle a watch whose subject is alive.
    publish_failed = False
    #: This tick's reading as a short-reading digest, or ``""`` when it is whole or
    #: was not published. Only a short one can be held.
    short_digest = ""
    if observation is not None and observation.reached and not terminal:
        # Published BEFORE the judge is asked, because this is the channel the
        # judge reads its pull-request evidence through: the record carries who
        # said what and when, and the bodies ride alongside in memory for this
        # tick only. Written even when the reading is partial -- the collector
        # reads the status and counts a partial reading as a target nobody read
        # whole, which fires -- so a short board is visible rather than absent.
        published = await self._publish_pr_observation(loop, monitor, observation)
        if published is None:
            publish_failed = True
        else:
            reading_unchanged, staged_pr_seen = published
            short_digest = _short_reading_digest(monitor, loop.judge_pr_seen)
            facts = monitor.last_observation
            whole = not judge.pr_target_is_unread(facts)
            checks_only_progressed = whole and _pr_checks_only_progressed(facts, loop)

    if terminal:
        # The subject is finished (a merged or closed pull request). The session
        # that armed the watch is owed ONE final turn carrying that news, on every
        # surface: a dashboard worker or conductor waiting on the merge has nothing
        # else to wake it, since the bell notice reaches only the user. So the turn
        # is marked OWED durably, the loop fires, and settlement (outcome, stop,
        # bell) runs once delivery is confirmed. No outcome is recorded meanwhile,
        # so a restart finds a plain live loop, and a refused fire (a busy session)
        # leaves the debt for the next tick, which observes the same terminal state.
        #
        # Only MERGED is a success; CLOSED WITHOUT MERGING needs the user. Read as
        # typed facts, never prose.
        merged = observation is not None and observation.merged
        # The gh-pr probe is a FETCHER, so ``verdict.keys`` is always empty for it and
        # ``merged`` is its success signal; ``merged`` is never true for a work ledger.
        # No key at all (an unusable target) is not a success.
        succeeded = merged or probes.terminal_succeeded(verdict.keys)
        if merged:
            subject_state = "merged"
        elif observation:
            subject_state = observation.state.lower()
        else:
            subject_state = "unknown"
        logger.info(
            "AutoNudge: loop %s subject reached a terminal state (%s)",
            loop.id,
            subject_state,
        )
        # A subject with no pull-request reading (a kernel TERMINAL on a target
        # that cannot be named, e.g. a work ledger with no conductor) has no result
        # to report, so a dashboard loop on one settles now with the bell alone. A
        # finished ledger reaches here from a dashboard conductor only: a channel
        # conductor's probe answers a closed board with a wake instead.
        ledger_finished = bool(probes.LEDGER_FINISHED_KEYS & set(verdict.keys))
        if observation is not None or is_channel_key(loop.slot_key):
            classification = "success" if succeeded else "blocked"
            if monitor.terminal_delivered == classification:
                # Reached only once the settlement-only re-probes stayed
                # indeterminate: this reading is the confirmation they could not
                # get, and the turn it would owe has already landed.
                return await _settle_observed_delivered_terminal(
                    self, loop, monitor, binding, classification
                )
            # A debt owed for a DIFFERENT ending (closed, then reopened and merged
            # while the session was busy) is replaced, so the turn reports this one.
            if monitor.terminal_pending != classification:
                owed_before = (monitor.terminal_pending, monitor.terminal_note)
                monitor.terminal_pending = classification
                monitor.terminal_note = _terminal_note(observation, merged)
                try:
                    # Same writer as the settlements, for the same reason: a
                    # cancelled ``_persist_locked`` releases ``_lock`` mid-write.
                    async with self._lock:
                        await self._write_monitor_snapshot_locked()
                except Exception:
                    monitor.terminal_pending, monitor.terminal_note = owed_before
                    logger.exception(
                        "AutoNudge: could not record the owed terminal turn for %s",
                        loop.id,
                    )
            return False
        # EVERY field this transition writes, including the loop's own
        # ``stopped_reason``, or a rollback leaves a live loop tagged as terminated.
        restore = (
            monitor.outcome,
            monitor.stopped_reason,
            monitor.stopped_at,
            loop.active,
            loop.stopped_reason,
        )
        # SERIALIZED against ``update`` with the MAINTENANCE lock it holds, not
        # ``_lock``: otherwise a retarget could bind a NEW subject onto the loop this
        # branch just deactivated, a watch that never ticks. Lock ORDER matches
        # ``update``'s (maintenance, then ``_lock``) so they cannot deadlock.
        settle_lock = await self._acquire_mutation_lock(loop.id)
        if settle_lock is None:
            # Maintenance has claimed this loop. Not ours to settle: fire, and
            # the next tick will observe the same terminal state.
            return False
        try:
            # Re-read under the lock. The checks before it were made while a
            # retarget could still land.
            fresh_under_lock = loop_subject(loop)
            if (
                loop.monitor is not monitor
                or loop.id not in self._loops
                or (
                    (monitor.kind, monitor.target, fresh_under_lock.message)
                    if fresh_under_lock is not None
                    else None
                )
                != binding
            ):
                logger.info(
                    "AutoNudge: loop %s changed before its terminal settlement -- firing",
                    loop.id,
                )
                return False
            if ledger_finished and (
                self._worker_running(loop.slot_key) or _ledger_moved_since_read(probe)
            ):
                # The board or the conductor moved after the probe read the closed
                # board: a turn may be creating and binding the next item, whose bind
                # would see this loop still active and arm nothing. Both reads are in
                # memory with no await before the deactivation below, so a bind cannot
                # land in between: keep the watch, and the next tick reads it again.
                logger.info(
                    "AutoNudge: loop %s's ledger or conductor moved before its finished "
                    "ledger settled -- keeping the watch",
                    loop.id,
                )
                return True
            monitor.outcome = MonitorOutcome.SUCCESS if succeeded else MonitorOutcome.BLOCKED
            monitor.stopped_reason = MONITOR_TERMINAL_REASON
            monitor.stopped_at = time.time()
            loop.stopped_reason = MONITOR_TERMINAL_REASON
            loop.active = False
            try:
                async with self._lock:
                    await self._write_monitor_snapshot_locked()
            except asyncio.CancelledError:
                # The writer drains its executor write before propagating
                # cancellation, so by HERE the settlement is already committed
                # -- and on restart the loop reads as settled, so nothing would
                # ever notify. Tell the user now, then preserve the
                # cancellation. Same shape as ``_apply_staged_monitor``'s.
                self._emit("expired", loop)
                raise
            except Exception:
                # A failed write must not take the watch down with it. Undo the
                # marks and fire: the loop stays watchable, the user gets a
                # turn, and the next tick observes the same terminal state and
                # tries again. Letting this raise would kill the timer task
                # with the loop still active in memory and on disk -- a dead
                # watch that looks exactly like a calm one, which is the
                # failure mode this whole change exists to remove.
                (
                    monitor.outcome,
                    monitor.stopped_reason,
                    monitor.stopped_at,
                    loop.active,
                    loop.stopped_reason,
                ) = restore
                logger.exception(
                    "AutoNudge: could not persist the terminal transition for %s -- "
                    "keeping the watch alive and firing instead",
                    loop.id,
                )
                return False
        finally:
            _release_mutation_lock(settle_lock)
        self._emit("expired", loop)
        return True

    still_open = (
        observation is not None
        and observation.reached
        and verdict.outcome is not irq.Outcome.FALLBACK
    )
    if monitor.terminal_delivered and (
        still_open or (observation is None and verdict.outcome is irq.Outcome.QUIET)
    ):
        # A kept delivered marker reaches ordinary observation only after its
        # settlement-only re-probes stayed indeterminate. A definite still-open
        # reading is that re-probe's ``gone``: the delivered terminal ended, so the
        # marker must not settle a later terminal without its turn. Cleared the way
        # the ``gone`` settlement clears it: staged and written under ``_lock``, and
        # published only once that write landed, so a snapshot another writer takes
        # meanwhile still stores the marker. A failed write leaves it as stored, and
        # the next tick that reads the subject open retries.
        cleared = False
        try:
            async with self._lock:
                if loop.id in self._loops and loop.monitor is monitor:
                    staged = deepcopy(loop)
                    staged_monitor = staged.monitor
                    assert staged_monitor is not None
                    staged_monitor.terminal_delivered = ""
                    try:
                        await self._write_monitor_snapshot_locked(
                            self._monitor_snapshot_with_replacement(loop, staged)
                        )
                    except asyncio.CancelledError:
                        # The writer re-raises only after the write settled, so
                        # the store holds the staged state and memory takes it.
                        monitor.terminal_delivered = ""
                        raise
                    monitor.terminal_delivered = ""
                    cleared = True
        except Exception:
            logger.exception(
                "AutoNudge: could not persist the cleared delivered terminal marker for %s",
                loop.id,
            )
        if cleared:
            self._terminal_reprobe_unknowns.pop(loop.id, None)
            logger.info(
                "AutoNudge: loop %s had its subject come back after the final turn "
                "was delivered -- observing it normally again",
                loop.id,
            )

    if monitor.terminal_pending and still_open:
        # The subject came BACK. A gated loop defers its settlement as a durable
        # debt because only a delivered turn can carry the news, and that debt
        # outlives the observation that created it -- so a closed PR that is
        # REOPENED while the final fire is still owed would have its next
        # delivered turn claim the stale debt and deactivate a watch whose
        # subject is live again. Nothing else cleared it: the marker was written
        # once and read at settlement, which is the same absence-shaped defect
        # this review has now found twelve times.
        #
        # Only a TRUSTWORTHY reading clears it, and that needs BOTH signals to
        # agree: the reading reached the subject, and the kernel reached a verdict
        # about it. A reading that did not reach the subject proves nothing, and a
        # FALLBACK says the kernel could not conclude -- letting either erase real
        # debt would lose the terminal news for good, the opposite of the rule that
        # failure resolves toward spending.
        monitor.terminal_pending = ""
        try:
            async with self._lock:
                await self._write_monitor_snapshot_locked()
        except Exception:
            # NOT rolled back -- and there is deliberately no saved copy to roll
            # back TO. Restoring the debt here to keep memory and disk in
            # agreement is the right instinct almost everywhere and the
            # wrong one here: a trustworthy live observation has just DISPROVED
            # the debt, so restoring it lets the next delivered turn settle a
            # terminal state that has ended and silently stop a watch whose
            # subject is alive. The divergence is safe in exactly one direction --
            # memory saying "no debt" keeps the watch running, and if the process
            # restarts before the write lands, the disk's stale debt comes back and
            # the tick RE-OBSERVES it (an outstanding debt never spends the
            # observation-free follow-up tick), which clears it again. So the
            # failure path converges instead of stopping work.
            logger.exception(
                "AutoNudge: could not persist the cleared terminal debt for %s -- "
                "keeping it cleared in memory so a live subject is not settled",
                loop.id,
            )

    if publish_failed:
        # Nothing durable to screen against, so nothing to screen: fire, the same
        # answer the in-flight marker gives when its own write will not land.
        # Placed after the terminal-debt block so that block still ran, and
        # before the judge so it is never asked about a reading the record
        # refused.
        return False
    if verdict.outcome is irq.Outcome.QUIET:
        # The ONE tick a judge screens on a monitor-backed loop. Every outcome that
        # MEANS something -- a terminal, a wake, a fallback, an interrupted poll, a
        # drifted target -- has returned above this line. What the judge adds here is
        # the evidence no typed reading produces: a review left in prose, a comment
        # thread, a watched session's transcript tail.
        #
        # ASKED BEFORE the quiet counters are charged. A judge that answers wake
        # or fallback makes this a DELIVERED tick, and charging first would book
        # it as a free one -- overstating the very saving this feature exists to
        # report -- while also walking a loop that keeps delivering toward a
        # forced floor tick it never earned.
        if (
            short_digest
            and _holds_short_reading(loop, monitor, short_digest)
            and await _commit_short_reading_hold(
                self,
                loop,
                monitor,
                staged_for_spec=staged_for_spec,
                staged_for_message=staged_for_message,
            )
        ):
            # A repeat of the short reading the owner was last handed a turn on. Held
            # BEFORE the judge is asked, because the judge can only answer a short
            # reading by firing -- it counts the pull request as unread -- so asking
            # would spend the turn this exists to save, and commit a baseline for a
            # verdict that read nothing. The baseline is left exactly as it was, so
            # the remarks this tick carried still read as new when a turn is next
            # delivered.
            #
            # Not a quiet verdict, and charged to none of the quiet counters: the
            # subject was not read whole, so nothing here says it is calm, and the
            # quiet floor keeps counting only ticks that were. A hold whose count did
            # not reach the record is not taken at all, and the tick goes on to the
            # judge and delivers as any short reading does.
            logger.info(
                "AutoNudge: loop %s holding a repeated short reading (%d of %d)",
                loop.id,
                monitor.short_reading_held,
                _SHORT_READING_HOLD_CEILING - 1,
            )
            if self._emit_judge_notice is not None:
                try:
                    await self._emit_judge_notice(loop, _short_reading_notice(monitor))
                except Exception:
                    logger.debug(
                        "AutoNudge: could not write the short-reading notice for loop %s",
                        loop.id,
                        exc_info=True,
                    )
            return True
        if _unchanged_reading_skips_judge(self, loop, monitor, reading_unchanged):
            # An unchanged board asks no judge: everything it would be shown is the
            # reading the last verdict was reached on. ``None`` takes the judge-less
            # quiet below, so the quiet counters and the floor apply unchanged.
            judged = None
        else:
            judged = await self._judge_tick_is_quiet(loop)
        # PAST the await, so a verdict exists -- including the ``None`` that says no
        # judge ran, which is itself this tick's answer. Cancellation lands inside
        # the await and nothing here runs, which is what leaves the baseline as it
        # was and the new remark still unseen.
        if staged_pr_seen:
            committed = await self._commit_judge_pr_seen(
                loop,
                staged_pr_seen,
                staged_for_spec=staged_for_spec,
                staged_for_message=staged_for_message,
            )
            if committed is None:
                logger.info(
                    "AutoNudge: loop %s was re-aimed while this tick judged -- "
                    "leaving its pull-request baseline cleared",
                    loop.id,
                )
            elif not committed:
                # Nothing was published, so the baseline is exactly what the stored
                # record has: the next tick re-reads these remarks, which costs a
                # turn and withholds nothing, the only safe direction here.
                logger.warning(
                    "AutoNudge: loop %s judged but its pull-request baseline did "
                    "not persist -- leaving the stored baseline in force",
                    loop.id,
                )
        if judged is not False:
            # A typed blocker the owner has NOT been shown wakes the loop whatever the
            # judge said. This is the one fact a judge must never be able to silence:
            # the gap this repairs is a narrow custom brief answering QUIET while a
            # check the last delivered turn did not carry has just gone red, or the
            # branch has just started conflicting -- the typed classifier already holds
            # "checks_failed"/"merge_conflict" as ACTIONABLE, but on a gated loop the
            # fetcher raises no observation, so once a judge runs nothing else gets a
            # say. Measured against the LAST DELIVERED reading, not the last tick, so a
            # red PR already under repair (the same failing set the owner saw) stays
            # quiet -- which is why the judge's own override bar still has a reason to
            # exist. Checked only on a path that would otherwise go quiet (``judged``
            # is True or None); a judge that already said WAKE has returned above.
            new_blockers = _newly_blocked(monitor)
            if new_blockers:
                if judged is True:
                    # The judge claimed this tick quiet, and this path FIRES it: its
                    # suppression row would otherwise take a false ``missed`` label
                    # from the delivery, so withdraw it the way the quiet-floor
                    # override does. Awaited and paired with the withdrawal for the
                    # same reason given there.
                    self._withdraw_judge_suppression(loop)
                    await self._persist_judge_state(loop)
                monitor.quiet_streak = 0
                monitor.last_observed_at = time.time()
                self._persist_soon()
                logger.info(
                    "AutoNudge: loop %s waking on a blocker the last delivered turn "
                    "did not carry (%s) -- the judge's quiet does not silence a typed "
                    "fact",
                    loop.id,
                    "; ".join(new_blockers[:3]),
                )
                if self._emit_judge_notice is not None:
                    try:
                        await self._emit_judge_notice(
                            loop,
                            # Neutral lead-in: a new blocker is a failing check OR a
                            # fresh conflict, and each label in ``new_blockers`` already
                            # names its own kind ("check failed: ..." / "the branch now
                            # conflicts ..."), so the lead-in must not claim a check.
                            "Watch woke on a blocker not present at the last delivery "
                            "\u00b7 " + "; ".join(new_blockers[:3]),
                        )
                    except Exception:
                        logger.debug(
                            "AutoNudge: could not write the new-blocker notice for " "loop %s",
                            loop.id,
                            exc_info=True,
                        )
                return False
        if judged is False:
            # The judge overrides the probe's quiet on evidence the probe cannot
            # read, so this tick spends a turn and is accounted for as one.
            monitor.quiet_streak = 0
            monitor.last_observed_at = time.time()
            self._persist_soon()
            return False
        nothing_to_act_on = reading_unchanged or checks_only_progressed
        if judged is None and observation is not None and not nothing_to_act_on:
            # No judge ran, and this probe is a FETCHER: it published a reading and
            # raised no observations, so the kernel's quiet reports that nothing was
            # DECIDED rather than that nothing is there. Charging it as quiet would
            # withhold a failing check or a reviewer's request until the streak
            # floor, with nothing on screen -- and the judge-less paths are the
            # ordinary ones, not corners: an explicit ``judge: false``, a build with
            # no collector, and this point's egress scope, which is fail-closed and
            # ungranted on a stock install. So an unowned quiet DELIVERS.
            #
            # EXCEPT where the reading is byte-identical to the previous one AND
            # read the subject whole, which is the one judge-less quiet that is
            # earned rather than assumed: no criterion ABOUT the subject can have
            # become true while the subject did not change, so nothing is being
            # withheld. Wholeness is half of that claim -- two identical PARTIAL
            # readings agree only about the part that was read -- so the match is
            # taken against a whole reading or not at all. That keeps the cost
            # promise true for a watch on a machine with no judge -- an unchanged
            # board is still free -- and the streak floor still covers a criterion
            # about elapsed time, which is the one kind a digest cannot see.
            #
            # Check progress is earned only under ``judge: false``, while a check is still
            # pending and every remark was read (``subject._pr_checks_only_progressed``).
            #
            # Keyed on the published reading rather than on the loop's shape,
            # because that is what says this probe judges nothing: a classifying
            # probe reaches the same line having already found nothing, and its
            # quiet is a finding that still stands on its own.
            monitor.quiet_streak = 0
            monitor.last_observed_at = time.time()
            self._persist_soon()
            return False
        monitor.quiet_ticks += 1
        monitor.quiet_streak += 1
        monitor.last_observed_at = time.time()
        backstop = _patrol_backstop(loop, monitor)
        if backstop == "due":
            logger.info(
                "AutoNudge: loop %s delivered no turn for %d s -- the patrol backstop "
                "delivers this tick",
                loop.id,
                _PATROL_BACKSTOP_SECS,
            )
        floor_reached = monitor.quiet_streak >= _quiet_floor(loop, monitor)
        if (
            floor_reached
            and backstop == "clear"
            and await _floor_check_is_quiet(self, loop, monitor, _ledger_is_idle(loop, monitor))
        ):
            # The code check found nothing the floor turn would act on. The streak
            # restarts, so the check runs again one floor later, and the backstop
            # above bounds how long this can repeat.
            monitor.quiet_streak = 0
            self._persist_soon()
            return True
        if floor_reached or backstop == "due":
            # Floor reached: deliver anyway. The gate can only see the
            # SUBJECT, and a loop whose duty is to act while the subject is
            # quiet -- refresh a heartbeat, chase a silent reviewer, rebase
            # onto a moving base -- is invisible to it and would otherwise
            # never be delivered again. Inference cannot read that intent out
            # of the wording, so the honest answer is not to guess it but to
            # bound how long any loop can go undelivered.
            monitor.quiet_streak = 0
            # NOT charged here, for the same reason the WAKE branch is not: this
            # tick has decided to deliver but has not delivered, and the fire can
            # still be refused by a busy slot. Charging now would report a turn
            # that never ran, and since the honest free-tick figure is
            # ``quiet_ticks`` minus ``floor_ticks``, an over-counted floor
            # UNDERSTATES the saving -- the safe direction, but still a wrong
            # number.
            #
            # The counter stays rather than being reverted until it can be charged
            # after delivery: it is what separates a quiet verdict from a free
            # tick, so deleting it would remove the subtraction that makes the
            # metering honest. It is charged only on confirmed delivery, by the
            # mechanism the wake charge already uses.
            #
            # Two counters carry the same owed-charge shape through the same fire
            # cycle. They belong in one structure rather than a third set later.
            self._pending_floor_tick.add(loop.id)
            # And durably, because that claim is in memory while the reset above
            # is not: a process that stops between this decision and the turn
            # landing keeps the reset, so the next tick reads the subject as calm
            # and the forced delivery is gone with nothing recording it was due.
            # Set BEFORE either write below, so the debt and the reset that hides
            # it ride ONE snapshot -- they land together or neither lands. A lost
            # write is the converging case: the increment above is memory-only, so
            # the store keeps the pre-increment streak and the next quiet tick
            # reaches the floor again.
            monitor.floor_fire_pending = True
            if floor_reached:
                logger.info(
                    "AutoNudge: loop %s hit the quiet-streak floor after %d quiet ticks",
                    loop.id,
                    _quiet_floor(loop, monitor),
                )
            # Persisted AFTER the reset, not before it: a restart reading a
            # streak that was never reset would deliver one extra turn and
            # under-count the floor.
            if judged is True:
                # This branch FIRES, so a judge row from this tick claiming to have
                # withheld the turn is wrong: left standing it takes a ``missed``
                # label from the next delivery for a tick that actually spent its
                # turn, which is a wrong row in the calibration log. Withdrawing
                # returns the row to the undecided state the fire path stamps, the
                # same correction the judge's own persist-failure path makes. The
                # two streaks are independent fields, which is what makes this
                # reachable: a gated loop whose judge arms mid-life climbs to the
                # probe's floor with the judge's own streak still below its floor.
                #
                # AWAITED rather than scheduled, and paired with the withdrawal
                # here for that reason: the withdrawal is a memory edit and this
                # tick is about to dispatch. A deferred write that has not landed
                # when the process stops leaves a restart reading the row as
                # suppressed, and the next delivery then records exactly the false
                # ``missed`` this exists to prevent -- the stale row is never
                # revisited, because the tick after a restart withdraws its own new
                # row instead. The result is deliberately unchecked: that check
                # belongs to a caller deciding whether to suppress, and this one is
                # already firing.
                self._withdraw_judge_suppression(loop)
                await self._persist_judge_state(loop)
            else:
                # Nothing was asked on this tick, so there is no claim of its own
                # to withdraw: the newest row belongs to an earlier tick, and
                # clearing it would take back a suppression that is TRUE and hand
                # that verdict the actions of whatever turn this fire produces.
                # Only the streak reset has to reach the store.
                self._persist_soon()
            return False
        self._persist_soon()
        logger.debug("AutoNudge: loop %s quiet tick (%s)", loop.id, verdict.body)
        return True

    # WAKE, and FALLBACK, both spend a turn. FALLBACK is counted separately
    # from a wake so the metering cannot flatter itself: a gate that never
    # works would otherwise read as a busy, well-used watch.
    monitor.quiet_streak = 0
    if verdict.outcome is irq.Outcome.WAKE:
        # NOT charged here. A wake is a DELIVERED turn, and this tick has not
        # delivered one yet -- the fire that follows can still be refused (a
        # busy slot, a callback error, a loop deactivated mid-flight). Charging
        # now would report a turn that never ran and would hand out the
        # follow-up allowance for it, so the next tick would skip its
        # observation to protect work that was never started. The charge is
        # claimed at the one point delivery is confirmed, in
        # :meth:`_run_fire_cycle`. A process that dies in between charges
        # nothing, which is the right direction: never invent a turn.
        #
        # The claim CARRIES the kernel's wake text, because ``verdict.body`` is the
        # only place the probe's briefs exist: a gated loop's fire path builds its
        # prompt from the loop's own message and has no envelope for them, so letting
        # the verdict go out of scope here is why a delivered work-ledger wake said
        # nothing about which item moved. Written on the WAKE arm alone -- a quiet
        # tick observed no news and a fallback observed nothing, so neither may
        # overwrite text an earlier wake is still owed, and the follow-up tick that
        # retries a refused fire returns before polling and produces no verdict of
        # its own.
        #
        # ADDED to a wake still owed, never written over it: a tick a worker's push
        # brought forward polls while a wake is owed, and the probe has already
        # spent the earlier report, so this verdict's body names only the newer one.
        self._pending_monitor_wake[loop.id] = _with_owed_wake(
            self._pending_monitor_wake.get(loop.id, ""), str(verdict.body or "")
        )
    else:
        # A fallback is an OBSERVATION outcome, not a delivery, so it is
        # counted here where it happened.
        monitor.gate_fallbacks += 1
    monitor.last_observed_at = time.time()
    self._persist_soon()
    return False


def _with_owed_wake(owed: str, body: str) -> str:
    """The wake text to owe after a WAKE verdict: *owed*'s news, then *body*'s.

    A *body* already inside *owed* adds nothing. The kernel ends every body with
    its probe's footer (``irq.Probe.wake_suffix``), so when both texts end in
    the same last paragraph *owed*'s copy is dropped and the footer stays once,
    after every brief. Nothing else is dropped from either text.
    """
    if not owed or body in owed:
        return owed or body
    head, sep, footer = owed.rpartition("\n\n")
    if sep and body.endswith(sep + footer):
        return f"{head}{sep}{body}"
    return f"{owed}\n\n{body}"


def _publish_holds_settlement(loop: NudgeLoop, staged: NudgeLoop) -> None:
    """Copy a durably written ``holds`` settlement onto the live loop and monitor."""
    monitor = loop.monitor
    staged_monitor = staged.monitor
    assert monitor is not None and staged_monitor is not None
    monitor.terminal_pending = staged_monitor.terminal_pending
    monitor.terminal_delivered = staged_monitor.terminal_delivered
    monitor.outcome = staged_monitor.outcome
    monitor.stopped_reason = staged_monitor.stopped_reason
    monitor.stopped_at = staged_monitor.stopped_at
    loop.stopped_reason = staged.stopped_reason
    loop.active = staged.active


async def _commit_delivered_settlement(
    svc: AutoNudgeService, loop: NudgeLoop, pending: str
) -> None:
    """Durably settle a confirmed delivered terminal, then announce it once.

    Called under the loop's mutation lock and inside a drained section. The
    settlement is staged on a copy, so a writer queued on ``_lock`` cannot serialize
    an unconfirmed settlement and a failed write leaves the live loop at the state a
    restart would load; the next tick then retries.
    """
    published = False
    try:
        async with svc._lock:
            staged = deepcopy(loop)
            staged_monitor = staged.monitor
            assert staged_monitor is not None
            staged_monitor.terminal_delivered = ""
            staged_monitor.terminal_pending = ""
            staged_monitor.outcome = (
                MonitorOutcome.SUCCESS if pending == "success" else MonitorOutcome.BLOCKED
            )
            staged_monitor.stopped_reason = MONITOR_TERMINAL_REASON
            staged_monitor.stopped_at = time.time()
            staged.stopped_reason = MONITOR_TERMINAL_REASON
            staged.active = False
            svc._terminal_settlement_writes.add(loop.id)
            try:
                try:
                    await svc._write_monitor_snapshot_locked(
                        svc._monitor_snapshot_with_replacement(loop, staged)
                    )
                except asyncio.CancelledError:
                    # The writer re-raises only after the write settled, so
                    # the store holds the settlement and memory takes it.
                    _publish_holds_settlement(loop, staged)
                    svc._cancel_timer(loop.id)
                    published = True
                    raise
                _publish_holds_settlement(loop, staged)
                svc._cancel_timer(loop.id)
                published = True
            finally:
                svc._terminal_settlement_writes.discard(loop.id)
                if published:
                    svc._terminal_reprobe_unknowns.pop(loop.id, None)
    except asyncio.CancelledError:
        if published:
            # The durable settlement landed before cancellation propagated,
            # so the terminal notice is owed in this process and never by a
            # re-fire.
            svc._emit("expired", loop)
        raise
    except Exception:
        logger.exception(
            "AutoNudge: could not persist the delivered terminal settlement "
            "for %s -- leaving the watch live so it retries",
            loop.id,
        )
        return
    svc._emit("expired", loop)


async def _settle_observed_delivered_terminal(
    svc: AutoNudgeService,
    loop: NudgeLoop,
    monitor: MonitorState,
    binding: tuple,
    classification: str,
) -> bool:
    """Settle a delivered terminal that an ordinary tick read again; never fire.

    Returns the tick's quiet answer. Only a loop that changed under the reading --
    retargeted, removed, or its marker cleared -- answers ``False`` and fires as
    usual; every other path, a refused lock or a failed write included, stays quiet
    because the terminal turn has already landed, and the next tick reads again.
    """
    if not svc._accepting_mutations:
        return True
    settle_lock = await svc._acquire_mutation_lock(loop.id)
    if settle_lock is None:
        return True
    try:
        fresh = loop_subject(loop)
        if (
            loop.monitor is not monitor
            or loop.id not in svc._loops
            or monitor.terminal_delivered != classification
            or ((monitor.kind, monitor.target, fresh.message) if fresh is not None else None)
            != binding
        ):
            logger.info(
                "AutoNudge: loop %s changed before its delivered terminal settled -- firing",
                loop.id,
            )
            return False
        logger.info(
            "AutoNudge: loop %s read its delivered terminal (%s) again -- settling "
            "without a second turn",
            loop.id,
            classification,
        )
        with _drain_registered_section(svc):
            await _commit_delivered_settlement(svc, loop, classification)
        return True
    finally:
        _release_mutation_lock(settle_lock)


async def _settle_delivered_terminal(self: AutoNudgeService, loop: NudgeLoop) -> None:
    """Settle a terminal turn already recorded as delivered, without firing again.

    The provider re-probe is the one step here outside the shutdown drain: shutdown
    cancels it like any running callback, and the delivered marker stays owed for the
    next start. Only the writes that act on a re-probe that returned are drained.

    A definite ``holds`` settles the terminal and a definite ``gone`` clears it. An
    ``unknown`` keeps the marker and adds one to the loop's in-memory count, which
    writes nothing. At :data:`_DELIVERED_REPROBE_UNKNOWN_LIMIT` the gate stops routing
    quiet ticks here and observes the subject normally with the marker still set, so
    an unreadable re-probe neither silences the watch nor buys a second terminal turn.
    """
    if not self._accepting_mutations:
        # Checked before the first await: a callback shutdown drained up to here
        # leaves the durable delivered marker for the next start and starts no
        # provider I/O, because shutdown is not waiting to cancel it.
        return
    settle_lock = await self._acquire_mutation_lock(loop.id)
    if settle_lock is None:
        return
    try:
        monitor = loop.monitor
        pending = monitor.terminal_delivered if monitor is not None else ""
        if monitor is None or not pending or loop.id not in self._loops:
            return
        reprobe = await self._terminal_still_holds(loop, monitor)
        # Entered with no await after the re-probe returns: the drain covers the
        # writes that act on its answer, never the re-probe itself.
        with _drain_registered_section(self):

            if reprobe not in ("holds", "gone"):
                unknowns = self._terminal_reprobe_unknowns.get(loop.id, 0) + 1
                self._terminal_reprobe_unknowns[loop.id] = unknowns
                if unknowns >= _DELIVERED_REPROBE_UNKNOWN_LIMIT:
                    logger.warning(
                        "AutoNudge: loop %s terminal settlement stayed indeterminate "
                        "for %d re-probes -- observing the subject normally again, "
                        "keeping the delivered marker",
                        loop.id,
                        unknowns,
                    )
                else:
                    logger.info(
                        "AutoNudge: loop %s terminal settlement re-probe was "
                        "indeterminate (%d/%d) -- retaining the delivered marker",
                        loop.id,
                        unknowns,
                        _DELIVERED_REPROBE_UNKNOWN_LIMIT,
                    )
                return

            if reprobe == "gone":
                # Stage the cleared marker. A failed write leaves the live monitor at
                # the state a restart would load, so the next settlement-only tick
                # re-probes and retries.
                try:
                    async with self._lock:
                        staged = deepcopy(loop)
                        staged_monitor = staged.monitor
                        assert staged_monitor is not None
                        staged_monitor.terminal_delivered = ""
                        try:
                            await self._write_monitor_snapshot_locked(
                                self._monitor_snapshot_with_replacement(loop, staged)
                            )
                        except asyncio.CancelledError:
                            # The writer re-raises only after the write settled, so
                            # the store holds the staged state and memory takes it.
                            monitor.terminal_delivered = ""
                            raise
                        monitor.terminal_delivered = ""
                except Exception:
                    logger.exception(
                        "AutoNudge: could not persist the cleared delivered terminal "
                        "marker for %s -- the re-probe state stays as stored",
                        loop.id,
                    )
                    return
                self._terminal_reprobe_unknowns.pop(loop.id, None)
                logger.info(
                    "AutoNudge: loop %s had its subject come back after the final "
                    "turn was delivered -- dropping the owed settlement and keeping "
                    "the watch alive",
                    loop.id,
                )
                return

            await _commit_delivered_settlement(self, loop, pending)
    finally:
        _release_mutation_lock(settle_lock)


async def _terminal_still_holds(
    self: AutoNudgeService, loop: NudgeLoop, monitor: MonitorState
) -> _TerminalReprobeResult:
    """Re-observe a delivered terminal as ``holds``, ``gone``, or ``unknown``.

    Used only where settlement is about to deactivate a loop, because that is the
    one action here that stops work silently. ``holds`` requires a fresh terminal
    carrying the SAME classification. ``gone`` requires a definite reading that the
    subject reopened or ended under another classification. ``unknown`` means no
    trustworthy answer exists: no target or probe, a failed or unreachable fetch, a
    raised probe, its consecutive-failure backstop, or an observation-less wake whose
    source the kernel cannot distinguish from that backstop.

    The caller retries ``unknown`` settlement without delivery on each quiet tick, up
    to :data:`_DELIVERED_REPROBE_UNKNOWN_LIMIT`; then ordinary observation takes the
    tick with the marker kept, so the watch cannot remain silent forever and a
    matching terminal it reads settles without a second turn. The helper never reads
    an owed-turn ``terminal_pending`` marker, so that path keeps its pre-change
    fire-on-uncertainty behavior.

    Matching the classification matters as much as matching terminality. A pull
    request can be closed, reopened and MERGED inside one channel turn, and accepting
    any terminal would settle the merge under the stale ``blocked`` marker.

    Reuses the tick's fetch machinery and the same merged-versus-closed rule the
    tick's own terminal branch applies. The classification it compares is the one
    the delivery recorded in ``terminal_delivered``.
    """
    expected = monitor.terminal_delivered
    target = loop_subject(loop)
    probe = probes.build(
        monitor.kind,
        worker_running=self._worker_running,
        worker_closed=self._worker_closed,
        worker_looping=self._worker_looping,
        worker_loop_held=self._worker_loop_held,
        worker_background=self._worker_background,
    )
    if (
        target is None
        or probe is None
        or not same_subject(target.kind, target.subject, monitor.kind, monitor.target)
    ):
        return "unknown"
    # A DISTINCT identity, because this call throws its verdict away. ``identity``
    # is the kernel's dedupe key -- ``poll``'s own contract says it "replaces the
    # cron job id in the state digest, so two drivers watching one subject keep
    # independent dedupe memories" -- so sharing the tick's key would let this
    # re-read consume the tick's credit for the consecutive-failure backstop.
    identity = f"{loop.id}:{target.host_key}:terminal-recheck"
    try:
        verdict = await asyncio.get_running_loop().run_in_executor(
            None, lambda: irq.poll(identity, target.message, probe)
        )
    except Exception:
        logger.warning(
            "AutoNudge: could not revalidate the terminal verdict for %s -- "
            "retaining the delivered marker for a bounded retry",
            loop.id,
            exc_info=True,
        )
        return "unknown"
    if verdict.outcome is irq.Outcome.FALLBACK:
        return "unknown"
    observation = _pr_observation_of(probe)
    if observation is None:
        # The observation-less work-ledger kind carries a typed terminal in the
        # kernel verdict. QUIET is a definite still-open reading. WAKE is
        # indeterminate here because the same outcome carries the kernel's blind
        # consecutive-failure report and no typed bit distinguishes the two.
        if verdict.outcome is irq.Outcome.QUIET:
            return "gone"
        if verdict.outcome is not irq.Outcome.TERMINAL:
            return "unknown"
        fresh = "success" if probes.terminal_succeeded(verdict.keys) else "blocked"
        if fresh != expected:
            logger.info(
                "AutoNudge: loop %s owed a %s settlement but now observes %s -- "
                "dropping the owed one rather than announcing the wrong ending",
                loop.id,
                expected,
                fresh,
            )
            return "gone"
        return "holds"
    if not observation.reached:
        return "unknown"
    if not observation.is_terminal:
        return "gone"
    fresh = "success" if observation.merged else "blocked"
    if fresh != expected:
        logger.info(
            "AutoNudge: loop %s owed a %s settlement but now observes %s -- dropping "
            "the owed one rather than announcing the wrong ending",
            loop.id,
            expected,
            fresh,
        )
        return "gone"
    return "holds"
