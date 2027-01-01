"""The gated pull-request watch's rules that read only a loop's and its monitor's fields.

A gated watch runs as an auto-nudge loop (``autonudge_service``) or as a watch row on the
Event service. Both read these, so the two cannot come to disagree: the reading
digest, the quiet floors, the new-blocker rule, the short-reading hold and the delivered
basis. Nothing here holds state or does I/O, and nothing here imports ``autonudge_service``
(``test_gated_rules_imports``). The judge's helpers are imported inside each function, so this
module stays off the gateway boot path.
"""

from __future__ import annotations

import hashlib
import json
import logging
from types import MappingProxyType
from typing import Any, Callable, Mapping

from kiro_crew import probes
from kiro_crew.monitoring.models import MonitorState

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")

#: A gated loop's fields: an auto-nudge ``NudgeLoop``, or the loop record an Event watch row
#: keeps. Duck-typed, since this module imports neither.
LoopFields = Any


#: Keys on a published reading that describe the TICK rather than the subject.
#: ``observed_at`` is the clock, a remark's ``age_s`` grows on every tick, and
#: ``first_seen_this_tick`` is the delta the core stamps for the judge. A digest
#: carrying any of them would call every reading a change, and the comparison it
#: exists for would never hold once.
#: ``failed_identities`` repeats ``checks.failed`` with what tells two same-named checks
#: apart; a workflow GitHub could not name on one tick changes it with no check changing,
#: and :func:`_newly_blocked` compares it on its own.
_PR_FACTS_TICK_KEYS = ("observed_at", "age_s", "first_seen_this_tick", "failed_identities")


#: Facts GitHub computes in the background, each with the value it reports until it has.
#: ``mergeable`` and ``mergeStateStatus`` read ``UNKNOWN`` for a while after the head or
#: the base moves, which says only that GitHub has not finished. Every other fact on a
#: reading is a state of the subject: a pending check is a run in progress, and a
#: ``PENDING`` review is a draft its author has not submitted.
_PR_FACTS_STILL_COMPUTING: Mapping[str, str] = MappingProxyType(
    {"mergeability": "UNKNOWN", "merge_state": "UNKNOWN"}
)


#: How many remark ids the judged baseline retains. The reading itself is already
#: bounded to a fetch horizon, so this is the ceiling that keeps a long-lived watch
#: from growing one unbounded list in a persisted record. An id pushed out of it
#: reads as new again, which fires -- the safe direction.
_JUDGE_PR_SEEN_REMARKS = 200


def _pr_facts_digest(facts: Mapping[str, Any]) -> str:
    """A stable digest of WHAT a pull-request reading says, ignoring WHEN it was read.

    Two readings with the same digest describe the same subject state, so no criterion
    ABOUT the subject can have become true between them. ``observation_status`` is part
    of it, so a reading that went short of whole is a change rather than a match.

    Returns ``""`` when the facts cannot be rendered, which no caller may read as a
    match: an unanswerable comparison has to resolve toward spending the turn.
    """

    def strip(value: object) -> object:
        if isinstance(value, Mapping):
            return {
                key: strip(inner)
                for key, inner in sorted(value.items())
                if key not in _PR_FACTS_TICK_KEYS
            }
        if isinstance(value, (list, tuple)):
            return [strip(item) for item in value]
        return value

    try:
        rendered = json.dumps(strip(facts), sort_keys=True, default=str)
    except Exception:
        logger.debug("AutoNudge: could not digest a pull-request reading", exc_info=True)
        return ""
    return hashlib.sha256(rendered.encode("utf-8", "replace")).hexdigest()[:16]


def _pr_facts_as_last_settled(
    facts: Mapping[str, Any], baseline: object
) -> tuple[dict[str, Any], dict[str, str]]:
    """*facts* as the reading digest compares them, and the settled values to keep.

    A still-computing fact (:data:`_PR_FACTS_STILL_COMPUTING`) that reads its
    placeholder is compared as the value it last settled on, which the judged
    *baseline* keeps under ``settled``. A recompute that settles where it was is then
    no change, and one that settles anywhere else is a change on the tick that reads
    it. With nothing settled yet the placeholder is compared as read, so the doubt
    spends the turn. *facts* itself is not changed: the published reading still says
    what GitHub reported.

    The second value is what the baseline keeps next: this reading's value for each
    fact it has settled, and the carried value for each it has not.
    """
    recorded = baseline.get("settled") if isinstance(baseline, Mapping) else None
    last_settled = recorded if isinstance(recorded, Mapping) else {}
    comparable = dict(facts)
    settled: dict[str, str] = {}
    for name, placeholder in _PR_FACTS_STILL_COMPUTING.items():
        value = facts.get(name)
        if value != placeholder:
            if isinstance(value, str) and value:
                settled[name] = value
            continue
        carried = last_settled.get(name)
        if isinstance(carried, str) and carried and carried != placeholder:
            comparable[name] = carried
            settled[name] = carried
    return comparable, settled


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

#: The marker a ``gh-pr`` reading puts in its ``unknown`` bucket when a bucket held
#: more check identities than it keeps (``PrObservation._bounded_buckets``).
_CLIPPED_CHECKS_MARK = "checks:incomplete"


def _quiet_floor(loop: LoopFields, monitor: MonitorState) -> int:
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


def _ledger_is_idle(loop: LoopFields, monitor: MonitorState) -> bool:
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


#: Longest a work-ledger watch goes without a delivered turn while its quiet-floor
#: code check keeps answering quiet. Checked on every quiet tick, outside the check,
#: so a defect in the check delays a dead worker's report by at most this plus one
#: interval. Two hours halves a four-hour blind spot for a few more turns a week;
#: the decision record in ``docs/decisions`` on the patrol floor check has the numbers.
_PATROL_BACKSTOP_SECS = 2 * 60 * 60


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
    basis and the live comparison cannot drift apart. ``failed_identities``, present
    when two checks could publish one name, is read in place of the names. A reading with no facts, or one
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
        raw = facts.get("failed_identities") or checks.get("failed")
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


#: ``probes.gh_pr._LANE_MARK``, spelled here so this module does not load the probe.
_LANE_MARK = "|w"


def _was_delivered(identity: str, seen: list[str]) -> bool:
    """Whether *identity*, a failing check of this reading, is one of *seen*.

    An Actions job is the same job when the digests of its name and its workflow are,
    whatever its published name: that holds the workflow only while another run has the
    job's name. When one side's workflow is unknown the job's name decides, so a lookup that
    failed on one tick wakes nobody. A check delivered before jobs carried these digests
    matches the name and the plain mark this job had then, which its identity still ends on.
    """
    if identity in seen:
        return True
    name, mark, digests = identity.partition(_LANE_MARK)
    if not mark:
        return False
    digests, bar, plain_mark = digests.partition("|")
    job, _, workflow = digests.partition("-")
    before_digests = f"{name}{bar}{plain_mark}"
    for delivered in seen:
        _name, other_mark, other_digests = delivered.partition(_LANE_MARK)
        if other_mark:
            other_job, _, other_workflow = other_digests.partition("|")[0].partition("-")
            if job == other_job and (
                not workflow or not other_workflow or workflow == other_workflow
            ):
                return True
        elif delivered == before_digests:
            return True
    return False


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
    seen = monitor.delivered_failed_checks
    new = [identity for identity in failed if not _was_delivered(identity, seen)]
    if isinstance(facts, Mapping) and facts.get("failed_identities"):
        new = [identity.partition("|")[0] for identity in new]
    labels = [f"check failed: {name}" for name in new]
    if conflicting and not monitor.delivered_conflicting:
        labels.append("the branch now conflicts with its target")
    return labels


#: What a turn about to be dispatched carries, as :func:`_delivery_basis` reads it:
#: the monitor, the instruction, the brief, the short-reading digest of the published
#: reading (``""`` when it is whole), and the blockers that reading carried (the
#: failing-check set and the conflict flag) so a later tick can tell a NEW blocker
#: from one already delivered.
_DeliveryBasis = tuple[MonitorState, str, dict[str, Any], str, list[str], bool]


def _delivery_basis(loop: LoopFields) -> _DeliveryBasis | None:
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


def _record_delivered_reading(loop: LoopFields, basis: _DeliveryBasis | None) -> None:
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


def _holds_short_reading(
    loop: LoopFields,
    monitor: MonitorState,
    digest: str,
    *,
    reads_only: Callable[[LoopFields, MonitorState], bool] | None = None,
) -> bool:
    """Whether this tick's short reading is a repeat the gate may hold without a turn.

    Every condition is a reason the repeat carries nothing new for the owner:

    * the reading is the one the last delivered turn was decided on, byte for byte
      after the clock fields are stripped -- so a new remark, a lane that turned red
      in the half that WAS read, or a different reason for coming back short (a
      truncated page against an exhausted retry budget, say) is a different reading
      and delivers at once;
    * the hold has not reached its ceiling, so the unread half still gets a turn at
      the same bound the quiet floor gives every loop;
    * it shows no blocker the last delivered turn did not carry: two checks that publish one
      name can trade places with every digested fact the same;
    * no turn is already owed -- a judge wake an earlier verdict decided is delivered,
      never folded into a hold;
    * every target the loop's judge would read IS the watched pull request
      (:func:`_judge_reads_only_the_watched_pr`, or *reads_only* in its place).
    """
    if not digest or digest != monitor.short_reading_digest:
        return False
    if monitor.short_reading_held + 1 >= _SHORT_READING_HOLD_CEILING:
        return False
    if loop.judge_wake_pending or monitor.terminal_pending:
        return False
    if _newly_blocked(monitor):
        return False
    return (reads_only or _judge_reads_only_the_watched_pr)(loop, monitor)


def _judge_reads_only_the_watched_pr(loop: LoopFields, monitor: MonitorState) -> bool:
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
    loop: LoopFields,
    monitor: MonitorState,
    reading_unchanged: bool,
    *,
    judge_floor: Callable[[], int],
    reads_only: Callable[[LoopFields, MonitorState], bool] | None = None,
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
    *judge_floor* answers that knob's floor; *reads_only* stands in for
    :func:`_judge_reads_only_the_watched_pr`.
    """
    if not reading_unchanged:
        return False
    if loop.judge_wake_pending or monitor.terminal_pending:
        return False
    if not (reads_only or _judge_reads_only_the_watched_pr)(loop, monitor):
        return False
    return judge_floor() >= _MAX_QUIET_STREAK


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


def _stage_pr_reading(judge_pr_seen: Any, facts: dict[str, Any]) -> tuple[bool, dict]:
    """``(unchanged, staged_baseline)`` for one pull-request reading's *facts*, against
    *judge_pr_seen*, the baseline the last verdict was reached on. Marks each remark of
    *facts* with ``first_seen_this_tick``.

    ``unchanged`` is ``False`` whenever the comparison could not be made, so an
    unanswerable one resolves toward spending the turn. ``staged_baseline`` is what
    ``judge_pr_seen`` should become once a verdict exists.
    """
    from kiro_crew import autonudge_judge as judge

    # Both comparisons are against the last reading this loop reached a VERDICT on,
    # never against the last one it merely published. An empty digest means the
    # comparison could not be made, and an unanswerable comparison is not a match.
    # A match also requires the reading to be WHOLE, decided by the one function
    # that already owns that question: two byte-identical PARTIAL readings agree
    # only about the half that was read, so treating them as an unchanged subject
    # would withhold a red lane sitting in the half that was not. A fact GitHub is
    # still computing is compared as the value it last settled on, so its recompute
    # is a change only once it settles somewhere new.
    judged = judge_pr_seen if isinstance(judge_pr_seen, dict) else {}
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
    return unchanged, staged_baseline


def _owed_turn(monitor: MonitorState, *, pushed: bool) -> str:
    """The turn a gated watch owes before it observes again: ``"floor"``, ``"followup"``,
    or ``""`` for none. Spends the follow-up credit it uses. *pushed* says a worker's
    push brought this tick forward.
    """
    if monitor.floor_fire_pending:
        # An owed floor delivery fires WITHOUT observing: the streak that earned it
        # is already reset on disk, so a fresh probe would answer quiet and
        # suppress the owed turn.
        #
        # AHEAD of the follow-up allowance: a refused floor fire leaves the
        # allowance and this debt standing for ONE owed turn, so the debt consumes
        # one allowance credit (decremented, not zeroed, to keep credits it did not
        # create).
        if monitor.followup_ticks > 0:
            monitor.followup_ticks -= 1
        return "floor"
    # A wake buys the agent one more turn BEFORE any observation: a woken turn that
    # has not pushed yet leaves the subject unchanged, and observing would starve it.
    # One tick per wake, because an unbounded allowance disables gating where the
    # completion signal never arrives. A work-ledger wake is granted none; its only
    # allowance is the one a refused fire grants to retry its delivery.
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
        return "followup"
    return ""


#: Ticks the gate is bypassed for after each wake, so a woken agent gets a
#: second turn to finish. One, because the cost is paid per wake and a second
#: free turn buys progress the probe cannot observe; raising it multiplies the
#: cost of every wake, and lowering it to zero reintroduces the stall.
#:
#: A work-ledger wake gets none: its next news is a worker's report, which pulls
#: the loop forward by itself.
_WAKE_FOLLOWUP_TICKS = 1


def _record_delivered_revision(monitor: MonitorState) -> None:
    """A turn landed: remember the work-ledger revision it was delivered at."""
    if monitor.kind == probes.WORK_LEDGER:
        monitor.ledger_delivered_revision = monitor.ledger_revision


def _charge_delivered_turn(loop: LoopFields, now: float) -> None:
    """A turn this watch fired landed: count it."""
    loop.cycle_count += 1
    loop.last_fire_ts = now


def _discharge_judge_wake(loop: LoopFields) -> bool:
    """A delivered turn discharges an owed judge wake. ``True`` when one was owed."""
    if not loop.judge_wake_pending:
        return False
    # The owed judge wake landed, so the doubt it carried across the fire is
    # discharged -- here and nowhere earlier, because a refused fire settles
    # nothing and must leave the turn owed.
    loop.judge_wake_pending = False
    return True


def _mark_terminal_delivered(monitor: MonitorState) -> bool:
    """A delivered turn was the owed final one: mark it delivered. ``True`` when it was."""
    if not monitor.terminal_pending:
        return False
    # Delivery and settlement are separate durable states, so the owed outcome moves
    # into ``terminal_delivered`` for its settlement to read.
    monitor.terminal_delivered = monitor.terminal_pending
    monitor.terminal_pending = ""
    return True


def _settle_delivered_monitor(
    loop: LoopFields,
    monitor: MonitorState,
    basis: _DeliveryBasis | None,
    *,
    claimed_wake: bool,
    claimed_floor: bool,
) -> bool:
    """Charge a delivered turn on its watch: the wake it carried, the floor it paid and
    the reading it was delivered on. ``True`` when it was a work-ledger watch's wake,
    whose retry baseline the caller notes.
    """
    ledger_wake = False
    if claimed_wake:
        # The turn happened, so it is a wake, and only now does the agent own
        # work the probe cannot see -- which is what the follow-up allowance
        # protects. A refused fire never reaches here, so it is not charged.
        monitor.wakes += 1
        # Not for a work-ledger watch. Its next news is a worker's report, and that
        # report pulls the loop forward by itself, so a free tick here only buys an
        # idle turn. The gate re-delivers instead when this woken turn fails.
        if monitor.kind != probes.WORK_LEDGER:
            monitor.followup_ticks = _WAKE_FOLLOWUP_TICKS
        else:
            ledger_wake = True
    if claimed_floor:
        # The floor's turn happened. No follow-up allowance goes with it: the floor
        # exists to break a silence, not to protect work the agent had already
        # started, so there is nothing in progress for a bypassed tick to shield.
        monitor.floor_ticks += 1
        # And the durable debt is discharged HERE and nowhere earlier, because this
        # is the one place the turn is known to have landed. A refused fire keeps it
        # owed, and so does a process that never reaches this line.
        monitor.floor_fire_pending = False
    # A work-ledger watch remembers the revision this turn was delivered at, so
    # a later quiet floor can tell whether the ledger moved since.
    _record_delivered_revision(monitor)
    # And a pull-request watch remembers the short reading this turn carried, if
    # any, so a repeat of it can be held instead of delivering again.
    _record_delivered_reading(loop, basis)
    return ledger_wake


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


def _terminal_classification(observation: Any) -> str:
    """``"success"`` for a merged pull request, ``"blocked"`` for one closed unmerged."""
    return "success" if observation.merged else "blocked"


def _delivered_terminal_reread(expected: str, observation: Any) -> str:
    """What a fresh pull-request reading says of a delivered terminal *expected*:
    ``"holds"`` (the same ending, so it settles), ``"gone"`` (reopened, or ended under
    the other classification, so the marker is dropped) or ``"unknown"`` (nothing read).

    Matching the classification matters as much as matching terminality: a pull request
    can be closed, reopened and merged inside one turn, and accepting any terminal would
    settle the merge under the stale ``blocked`` marker.
    """
    if observation is None or not observation.reached:
        return "unknown"
    if not observation.is_terminal:
        return "gone"
    return "holds" if _terminal_classification(observation) == expected else "gone"


def _reads_still_open(observation: Any, *, fallback: bool) -> bool:
    """Whether a tick's reading is a trustworthy still-open one, which alone clears a
    stale terminal debt or delivered marker.

    Both signals must agree: the reading reached the subject, and the kernel reached a
    verdict about it (*fallback* says it did not). A reading that did not reach the
    subject proves nothing, and clearing on it would lose the terminal news for good.
    The caller has already taken a terminal reading's own branch.
    """
    return observation is not None and observation.reached and not fallback


#: Why a gated watch on MCP events refuses a session target.
SESSION_TARGET_REFUSAL = (
    "a watch on MCP events reads only its pull request, and the message or the judge "
    "brief names a session too. Call it without deliver to watch both."
)


def names_a_session(message: str, judge: Mapping[str, Any] | None) -> bool:
    """Whether the judge would read a session for *message* and *judge*. A gated watch on
    MCP events reads only its pull request, so such a target would count unread, and
    wake, on every tick."""
    from kiro_crew import autonudge_judge

    targets = autonudge_judge.parse_targets(judge or {}, message)
    return any(autonudge_judge.is_session_target(target) for target in targets)
