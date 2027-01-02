"""One tick of a gated pull-request watch, past its reading: the quiet branch and the judge.

A gated watch runs as an auto-nudge loop or as a watch row on the Event service.
Both run these functions, so the order of the hold, the judge, the baseline commit, the
new-blocker override, the judge-less wake, the quiet counters and the floor stays one rule.
Every save, notice and read a tick does goes through its *host*: the auto-nudge service on
one side (``autonudge_service.gate._GateHost``), an Event watch row on the other. The two
Protocols below name exactly what these functions call. Nothing here imports
``autonudge_service``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence

from kiro_crew import irq, validation
from kiro_crew.monitoring.gated_rules import (
    _JUDGE_QUIET_STREAK_FLOOR_DEFAULT,
    _PATROL_BACKSTOP_SECS,
    _SHORT_READING_HOLD_CEILING,
    LoopFields,
    _ledger_is_idle,
    _quiet_floor,
    _short_reading_notice,
)
from kiro_crew.monitoring.models import MonitorState

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


class JudgeHost(Protocol):
    """What the judge's tick calls on whoever runs it."""

    @property
    def _collect_judge_evidence(self) -> Callable[..., Awaitable[Any]] | None: ...

    @property
    def _emit_judge_notice(self) -> Callable[[Any, str], Awaitable[Any]] | None: ...

    def _worker_closed(self, target: str) -> bool: ...

    def _judge_quiet_streak_floor(self) -> int: ...

    def _record_judge_verdict(
        self,
        loop: LoopFields,
        verdict: Any,
        evidence_items: int,
        verdict_id: str,
        *,
        suppressed: bool,
        answered: bool,
    ) -> None: ...

    def _withdraw_judge_suppression(self, loop: LoopFields) -> None: ...

    async def _persist_judge_state(self, loop: LoopFields) -> bool: ...


class GatedHost(JudgeHost, Protocol):
    """What the quiet branch calls, besides the judge's own members."""

    @property
    def _pending_floor_tick(self) -> set[str]: ...

    def _persist_soon(self) -> None: ...

    async def _judge_tick_is_quiet(self, loop: LoopFields) -> bool | None: ...

    def _holds_short_reading(
        self, loop: LoopFields, monitor: MonitorState, digest: str
    ) -> bool: ...

    async def _commit_short_reading_hold(
        self,
        loop: LoopFields,
        monitor: MonitorState,
        *,
        staged_for_spec: Any,
        staged_for_message: str,
    ) -> bool: ...

    def _unchanged_reading_skips_judge(
        self, loop: LoopFields, monitor: MonitorState, reading_unchanged: bool
    ) -> bool: ...

    async def _commit_judge_pr_seen(
        self,
        loop: LoopFields,
        staged_pr_seen: dict,
        *,
        staged_for_spec: Any,
        staged_for_message: str,
    ) -> bool | None: ...

    def _newly_blocked(self, monitor: MonitorState) -> list[str]: ...

    def _patrol_backstop(self, loop: LoopFields, monitor: MonitorState) -> str: ...

    async def _floor_check_is_quiet(
        self, loop: LoopFields, monitor: MonitorState, idle: bool
    ) -> bool: ...


async def quiet_tick(
    host: GatedHost,
    loop: LoopFields,
    monitor: MonitorState,
    *,
    verdict: Any,
    observation: Any,
    reading_unchanged: bool,
    staged_pr_seen: dict,
    short_digest: str,
    staged_for_spec: Any,
    staged_for_message: str,
) -> bool:
    """Whether a tick the kernel answered QUIET stays quiet. ``True`` skips the turn.

    *observation* is this tick's pull-request reading (``None`` when none was read),
    already published; *reading_unchanged* and *staged_pr_seen* are the publish step's
    answer; *short_digest* is the reading's short-reading digest, ``""`` when it is whole.
    """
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
        and host._holds_short_reading(loop, monitor, short_digest)
        and await host._commit_short_reading_hold(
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
        if host._emit_judge_notice is not None:
            try:
                await host._emit_judge_notice(loop, _short_reading_notice(monitor))
            except Exception:
                logger.debug(
                    "AutoNudge: could not write the short-reading notice for loop %s",
                    loop.id,
                    exc_info=True,
                )
        return True
    if host._unchanged_reading_skips_judge(loop, monitor, reading_unchanged):
        # An unchanged board asks no judge: everything it would be shown is the
        # reading the last verdict was reached on. ``None`` takes the judge-less
        # quiet below, so the quiet counters and the floor apply unchanged.
        judged = None
    else:
        judged = await host._judge_tick_is_quiet(loop)
    # PAST the await, so a verdict exists -- including the ``None`` that says no
    # judge ran, which is itself this tick's answer. Cancellation lands inside
    # the await and nothing here runs, which is what leaves the baseline as it
    # was and the new remark still unseen.
    if staged_pr_seen:
        committed = await host._commit_judge_pr_seen(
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
        new_blockers = host._newly_blocked(monitor)
        if new_blockers:
            if judged is True:
                # The judge claimed this tick quiet, and this path FIRES it: its
                # suppression row would otherwise take a false ``missed`` label
                # from the delivery, so withdraw it the way the quiet-floor
                # override does. Awaited and paired with the withdrawal for the
                # same reason given there.
                host._withdraw_judge_suppression(loop)
                await host._persist_judge_state(loop)
            monitor.quiet_streak = 0
            monitor.last_observed_at = time.time()
            host._persist_soon()
            logger.info(
                "AutoNudge: loop %s waking on a blocker the last delivered turn "
                "did not carry (%s) -- the judge's quiet does not silence a typed "
                "fact",
                loop.id,
                "; ".join(new_blockers[:3]),
            )
            if host._emit_judge_notice is not None:
                try:
                    await host._emit_judge_notice(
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
        host._persist_soon()
        return False
    if judged is None and observation is not None and not reading_unchanged:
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
        # Keyed on the published reading rather than on the loop's shape,
        # because that is what says this probe judges nothing: a classifying
        # probe reaches the same line having already found nothing, and its
        # quiet is a finding that still stands on its own.
        monitor.quiet_streak = 0
        monitor.last_observed_at = time.time()
        host._persist_soon()
        return False
    monitor.quiet_ticks += 1
    monitor.quiet_streak += 1
    monitor.last_observed_at = time.time()
    backstop = host._patrol_backstop(loop, monitor)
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
        and await host._floor_check_is_quiet(loop, monitor, _ledger_is_idle(loop, monitor))
    ):
        # The code check found nothing the floor turn would act on. The streak
        # restarts, so the check runs again one floor later, and the backstop
        # above bounds how long this can repeat.
        monitor.quiet_streak = 0
        host._persist_soon()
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
        host._pending_floor_tick.add(loop.id)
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
            host._withdraw_judge_suppression(loop)
            await host._persist_judge_state(loop)
        else:
            # Nothing was asked on this tick, so there is no claim of its own
            # to withdraw: the newest row belongs to an earlier tick, and
            # clearing it would take back a suppression that is TRUE and hand
            # that verdict the actions of whatever turn this fire produces.
            # Only the streak reset has to reach the store.
            host._persist_soon()
        return False
    host._persist_soon()
    logger.debug("AutoNudge: loop %s quiet tick (%s)", loop.id, verdict.body)
    return True


def judge_quiet_streak_floor() -> int:
    """Consecutive judge QUIET verdicts allowed before a tick fires anyway.

    Configurable DOWNWARD only -- clamped into ``1 .. the shipped floor`` whatever the config
    holds, because the config is agent-writable and this number bounds how long
    a judge may keep a loop silent. An unreadable value is the default, not an
    error: a broken knob must not change whether a loop is delivered.
    """
    try:
        from kiro_crew.config import live

        snapshot = live.snapshot()
        section = getattr(getattr(snapshot, "decisions", None), "nudge_wake", None)
        raw = getattr(section, "quiet_streak_floor", _JUDGE_QUIET_STREAK_FLOOR_DEFAULT)
        floor = int(raw)
    except Exception:
        return _JUDGE_QUIET_STREAK_FLOOR_DEFAULT
    if floor < 1:
        return _JUDGE_QUIET_STREAK_FLOOR_DEFAULT
    # The shipped floor is itself the ceiling, so this knob only ever shortens the
    # silence window. An upward range would be a second way to keep a loop quiet,
    # and ``config.json`` is agent-writable, which is precisely the threat named
    # above -- a raised floor needs no new code to silence a watch, only a number.
    # Clamped rather than rejected, the way ``decisions.gate.in_bucket`` clamps its
    # sample: a typo must not change whether a loop is delivered.
    return min(floor, _JUDGE_QUIET_STREAK_FLOOR_DEFAULT)


async def judge_tick_is_quiet(host: JudgeHost, loop: LoopFields) -> bool | None:
    """The wake judge's answer for this tick, or ``None`` when no judge applies.

    ``None`` means no judge applies, so the caller falls through to the typed probe
    path: ungated loops, opted-out ones, machines without the evidence scope, and a
    loop under the default brief whose message names no target it can read, or only
    sessions that are closed or deleted.
    Once the scope is granted, a GATED loop with no brief runs under
    :func:`~kiro_crew.autonudge_judge.default_spec`.

    ``gate=False`` is a loop that acts WHILE its subject is quiet, so its quiet ticks
    are its work; ``judge: false`` wants observation gating without a judge.

    ``True`` skips the turn, only for a QUIET verdict under the streak floor; WAKE,
    TERMINAL and FALLBACK return ``False`` and spend the tick.

    Runs BEFORE the probe guard: a conductor watching sibling sessions has no
    ``MonitorState``.
    """
    if host._collect_judge_evidence is None or not getattr(loop, "gate", False):
        # The cheapest possible exit: two plain attribute reads, before any import.
        # The modules below pull the whole decisions graph, so a build with no
        # collector and an ungated loop must not pay for it. ``gate`` is the
        # faithful record of the arming decision -- monitor_start's directive gates
        # unless told otherwise, the generic REST route does not -- so reading it
        # here is reading what the owner chose, not re-inferring it from the message.
        return None
    if loop.judge_wake_pending:
        # An earlier verdict already decided this loop should fire and that
        # delivery was never confirmed -- this process stopped in between, or the
        # fire was refused. Deliver it WITHOUT asking the judge again: the cursors
        # it advanced are durable, so a second reading finds nothing new, answers
        # quiet, and would suppress the very turn that is owed. The flag stays set
        # until the fire is settled, so a refusal re-owes it rather than dropping
        # it, and the per-failure backoff bounds how fast that retries.
        logger.info("AutoNudge: loop %s owes a judge wake -- delivering it", loop.id)
        return False
    from kiro_crew import autonudge_judge as judge
    from kiro_crew import decisions as core_decisions
    from kiro_crew.decisions.points import nudge_wake as point_nudge_wake

    stored = judge.spec_of(loop)
    # The MESSAGE is captured too, because it is half of what the tick is judging.
    # The spec carries the criteria; the targets are parsed out of the message, so a
    # message-only retarget changes WHAT the judge reads while leaving the spec
    # identical. Comparing the spec alone let such a retarget pass both fences below
    # and commit a verdict reached against the previous target's evidence -- which
    # then suppressed the new target's due turn on a streak it never earned.
    stored_message = loop.message
    if validation.judge_is_off(stored):
        # The explicit bypass. Checked before the default is built, because the
        # marker carries no criteria and would otherwise look like a loop that
        # simply named none.
        return None
    brief_kind = judge.BRIEF_CUSTOM
    spec = stored
    if not judge.criteria_of(stored)[0] and not judge.criteria_of(stored)[1]:
        # No criterion of the owner's own: the default applies ONLY where they
        # granted this point's egress scope. ``is_enabled`` below is not enough, as
        # ``gate._judge_authority`` counts the loop's own spec as half the LLM lane's
        # authorization. Keyed on CRITERIA: a targets-only brief keeps its targets.
        if not await asyncio.to_thread(
            core_decisions.judge_evidence_scope_granted, session_key=loop.slot_key
        ):
            return None
        spec = {**stored, **judge.default_spec()}
        brief_kind = judge.BRIEF_DEFAULT
    # The only reading of the seam's authority: ``gate._judge_authority`` picks the
    # lane and whether it is armed in one answer; a second rule here could only
    # disagree with it. Threaded because the keystone is a file read and this runs
    # on the gateway's event loop.
    if not await asyncio.to_thread(
        core_decisions.is_enabled, point_nudge_wake.POINT, session_key=loop.slot_key
    ):
        # No lane can serve this tick. Deliberately NOT a FALLBACK verdict: nothing
        # was asked, so recording a provider failure would put rows in the
        # calibration log for a call that never happened. Returning ``None`` leaves
        # the tick exactly as it found it, which for a judge-only loop means it
        # fires as it would without a brief and for a gated pull-request loop means
        # the typed probe still gets its say. The spec stays stored, so granting the
        # scope later arms every loop already carrying one.
        return None
    wake_when, quiet_when = judge.criteria_of(spec)
    targets_wanted = judge.parse_targets(spec, loop.message, watched=judge.watched_pr_subject(loop))
    if not targets_wanted:
        if brief_kind == judge.BRIEF_DEFAULT:
            # Nothing the default brief can read, such as the gateway's conductor
            # patrol, which names no session and no pull request. No judge applies,
            # so the tick keeps the answer it has with the scope off; firing here
            # turned every quiet probe tick into a turn once the scope was granted.
            logger.debug("AutoNudge: loop %s has no target the default brief can read", loop.id)
            return None
        logger.debug("AutoNudge: loop %s has a judge spec naming no usable target", loop.id)
        return False
    gone_unread = 0
    if brief_kind == judge.BRIEF_DEFAULT:
        # The default brief reads around a session that is closed or deleted. Counted
        # as unread on every tick, a gone session would fire until the loop ends,
        # because it never comes back on its own. It counts once, on the tick that
        # finds it gone while it still holds a read cursor, since nothing it wrote
        # after that read can be read once it is gone. One only unreadable for now
        # still fires.
        gone = [t for t in targets_wanted if judge.is_session_target(t) and host._worker_closed(t)]
        targets_wanted = [target for target in targets_wanted if target not in gone]
        if not targets_wanted:
            # Every session it would read is gone, so it has nothing to read, as above.
            logger.debug("AutoNudge: loop %s names only sessions that are gone", loop.id)
            return None
        # The collector hands back no cursor for a target it was not given, so the
        # verdict that commits this count also drops the gone session's cursor.
        gone_unread = sum(1 for target in gone if target in loop.judge_cursors)
    verdict_trace: dict[str, Any] = {}
    try:
        evidence, dropped, staged_cursors = await host._collect_judge_evidence(loop, targets_wanted)
    except Exception:
        logger.debug(
            "AutoNudge: judge evidence collection failed for loop %s -- firing as usual",
            loop.id,
            exc_info=True,
        )
        return False
    dropped += gone_unread
    # Minted before the call so the decision row and the label row that judges it
    # later carry the same key. Random, because the tick and the turn-complete hook
    # do not lock against each other and a restart between them must not reissue a
    # key a verdict already used.
    verdict_id = judge.new_verdict_id()
    verdict = await point_nudge_wake.judge_tick(
        loop.message,
        wake_when=wake_when,
        quiet_when=quiet_when,
        evidence=evidence,
        dropped=dropped,
        last_verdict=loop.judge_last_verdict or None,
        recent_verdicts=judge.recent_for_state(loop.judge_recent_verdicts),
        since_last_wake_s=judge.since_last_wake_s(loop.last_fire_ts),
        quiet_streak=loop.judge_quiet_streak,
        session_key=loop.slot_key,
        extra={
            "loop": loop.id,
            "targets": len(targets_wanted),
            "dropped_targets": dropped,
            # The join key for this verdict's later label row. On the decision row
            # rather than only on the loop record, because the curve the thresholds
            # are tuned from is read out of this file alone.
            "verdict_id": verdict_id,
        },
        trace=verdict_trace,
    )
    if judge.spec_of(loop) != stored or loop.message != stored_message:
        # The brief was REPLACED, or the message RETARGETED, outside the service
        # lock. Compared against what was STORED, not the merged default spec, which
        # would flag every default-brief tick. Every staged fact (streak, verdict,
        # cursors) belongs to the withdrawn brief, so drop them as the update path
        # does, and fire: an unneeded turn is cheap, a suppressed one is not.
        loop.judge_cursors = {}
        logger.info(
            "AutoNudge: loop %s had its judge brief replaced mid-tick -- "
            "discarding the verdict and firing",
            loop.id,
        )
        return False
    # The count the judge actually received, which the point publishes on every
    # return path. The length of ``evidence`` is the pre-scrub input, so a
    # notice or a verdict record built from it credits the judge with rows the
    # scrub rejected and reads as a calmer tick than the one that happened.
    screened_items = int(verdict_trace.get("evidence_items") or 0)
    # Whether the judge was ASKED, which the point reports on every return path. It
    # decides two things and both keep the calibration curve honest: an unasked
    # verdict has no decision row for a label to join to, and it sat on no evidence,
    # so it must not be scored as a suppression the judge got wrong.
    answered = verdict_trace.get("answered") is True
    # The join key is kept only for a verdict the judge answered. Minting one for an
    # unasked tick would write a label row pointing at a decision row that was never
    # written, which a reader tallying the curve cannot tell from a real one.
    row_id = verdict_id if answered else ""
    # RENDERED here, PUBLISHED at the bottom. One line on the owning session for
    # every verdict including a quiet one, because a tick that spent no turn is
    # otherwise indistinguishable from a loop that died -- and that is exactly why
    # it cannot go out before the write it describes. Emitting first meant the
    # notice was a claim about state that might never land, and it also gave the
    # brief a window to be replaced during the emit await, after which the streak
    # and verdict below were committed against criteria nobody armed.
    notice_text = point_nudge_wake.notice_line(
        verdict,
        verdict_trace.get("answers"),
        screened_items,
        brief_kind,
    )
    # The LAST look before anything is committed. The guard above ran before this
    # tick's awaits; the render has none, but the reads and the decision did, so a
    # brief replaced at any point up to here belongs to a question that is gone,
    # and so does a message retargeted at any point up to here: the verdict answers
    # the old target, so committing it would suppress the new one.
    if judge.spec_of(loop) != stored or loop.message != stored_message:
        loop.judge_cursors = {}
        logger.info(
            "AutoNudge: loop %s had its judge brief replaced before the verdict "
            "was committed -- discarding it and firing",
            loop.id,
        )
        return False
    # The read positions are published HERE, with the verdict, and nowhere earlier.
    # The collector returns them rather than assigning them so that every path which
    # leaves before this line -- a cancelled await, a brief replaced mid-tick, a
    # retargeted message -- leaves the stored cursors exactly as they were. A tick
    # that did not reach a verdict has not consumed anything.
    loop.judge_cursors = staged_cursors
    loop.judge_last_verdict = judge.verdict_record(verdict, screened_items)
    # Every branch below writes durably before the notice goes out, and the answer
    # is carried rather than returned, so one publish serves all of them. The
    # collector may have advanced a read cursor, and rows it consumed must not be
    # re-read on the next tick even if this process stops before the verdict is
    # acted on: re-reading them is harmless for a fire and wrong for a quiet,
    # because the same evidence would be judged twice and could hold a loop quiet
    # on rows it had already passed on.
    answer = False
    if verdict.outcome is irq.Outcome.QUIET:
        loop.judge_quiet_streak += 1
        floor = host._judge_quiet_streak_floor()
        if loop.judge_quiet_streak >= floor:
            # Floor reached: deliver anyway. The judge can only read the
            # evidence it was given, and a loop whose duty is to act while its
            # subjects are quiet is invisible to it. Reset before the persist so
            # a restart cannot re-read a streak that was already spent.
            streak = loop.judge_quiet_streak
            loop.judge_quiet_streak = 0
            # Owed exactly as a wake is owed. This branch FIRES, and the reset it
            # just persisted is what makes the loss silent: a refused delivery or a
            # process that stops here leaves the next tick re-judging against
            # durable cursors, finding nothing new, answering quiet, and pushing the
            # forced turn out another whole floor with nothing recording that one was
            # due. The monitor path's re-owe and its gate-free retry both need a
            # monitor record, and a judge-only loop -- a conductor watching sibling
            # sessions -- has none, so this flag is the only thing covering it.
            loop.judge_wake_pending = True
            # A floor delivery SPENDS the turn, so it withholds nothing and is
            # labelled by what the woken turn does. That is why the label keys off
            # delivery rather than off the verdict's outcome: this row says quiet
            # and fires, and a reader tallying quiet verdicts as suppressions would
            # count it on the wrong side of the curve.
            host._record_judge_verdict(
                loop, verdict, screened_items, row_id, suppressed=False, answered=answered
            )
            await host._persist_judge_state(loop)
            logger.info(
                "AutoNudge: loop %s hit the judge quiet-streak floor after %d quiet verdicts",
                loop.id,
                streak,
            )
            # The notice is the one line that tells a reader why a turn did or did not
            # go out, and this tick says quiet AND delivers: name the reason.
            notice_text = (
                f"{notice_text} \u00b7 delivering anyway: {streak} quiet verdicts in a row "
                "reached the quiet-streak floor"
            )
        else:
            host._record_judge_verdict(
                loop, verdict, screened_items, row_id, suppressed=True, answered=answered
            )
            if not await host._persist_judge_state(loop):
                logger.warning(
                    "AutoNudge: loop %s judged quiet but its state did not persist -- firing",
                    loop.id,
                )
                # The write did not land, so nothing on disk claims this verdict
                # suppressed anything -- and this tick now FIRES. The row's claim to
                # have withheld the turn is therefore wrong, and left standing it
                # would take a ``missed`` label from the next delivery for a tick
                # that spent its turn. Withdrawing the claim returns the row to the
                # undecided state, where the fire path's own stamp confirms it.
                host._withdraw_judge_suppression(loop)
                notice_text = (
                    f"{notice_text} \u00b7 delivering anyway: this quiet verdict could not "
                    "be saved"
                )
            else:
                logger.debug("AutoNudge: loop %s judge quiet (%s)", loop.id, verdict.body)
                answer = True
    else:
        loop.judge_quiet_streak = 0
        # Marked BEFORE the write that carries it, so the flag and the advanced
        # cursors land together or not at all. The cursors are what make this
        # necessary: they have moved, so a process that stops between here and the
        # fire leaves the next tick reading nothing new, answering quiet, and the
        # owed turn gone until the streak floor.
        loop.judge_wake_pending = True
        host._record_judge_verdict(
            loop, verdict, screened_items, row_id, suppressed=False, answered=answered
        )
        await host._persist_judge_state(loop)
        logger.info("AutoNudge: loop %s judge verdict %s", loop.id, verdict.outcome.value)
    if host._emit_judge_notice is not None:
        try:
            await host._emit_judge_notice(loop, notice_text)
        except Exception:
            logger.debug(
                "AutoNudge: could not render the judge notice for loop %s",
                loop.id,
                exc_info=True,
            )
    return answer


def record_judge_verdict(
    loop: LoopFields,
    verdict: Any,
    evidence_items: int,
    verdict_id: str,
    *,
    suppressed: bool,
    answered: bool,
) -> None:
    """Append one verdict to this loop's labelled history, in memory.

    Called before the durable write that carries it, so the row and the cursors
    and streak it belongs with land together or not at all. It records only what
    the tick knows: the outcome, how much evidence it read, whether it withheld
    the turn, whether the judge was asked at all, and the key its label row will
    join on. Whether a turn actually went out is stamped later, by the fire path.
    """
    # The local import keeps the decisions graph off the gateway boot path.
    from kiro_crew import autonudge_judge as judge

    try:
        loop.judge_recent_verdicts = judge.append_verdict(
            loop.judge_recent_verdicts,
            judge.verdict_entry(
                verdict,
                evidence_items,
                suppressed=suppressed,
                answered=answered,
                verdict_id=verdict_id,
            ),
        )
    except Exception:
        # Calibration history is an observation: losing a row must not cost the
        # tick its verdict, which is the decision the loop actually needs.
        logger.debug(
            "AutoNudge: could not record the judge verdict history for loop %s",
            loop.id,
            exc_info=True,
        )


def withdraw_judge_suppression(loop: LoopFields) -> None:
    """Take back the newest row's claim that it withheld the turn."""
    # The local import keeps the decisions graph off the gateway boot path.
    from kiro_crew import autonudge_judge as judge

    try:
        loop.judge_recent_verdicts = judge.mark_fired(loop.judge_recent_verdicts)
    except Exception:
        logger.debug(
            "AutoNudge: could not correct the judge verdict history for loop %s",
            loop.id,
            exc_info=True,
        )


def append_judge_labels(
    inflight: set[Any],
    loop: LoopFields,
    changed: Sequence[Mapping[str, Any]],
    *,
    tool_calls: int | None,
    reply_chars: int,
    tool_names_known: bool = False,
) -> None:
    """Write one calibration row per label just earned. Never raises.

    Rows go to the decisions log beside the verdict they judge, keyed by the same
    id, so the thresholds this seam reads can be tuned from one file. A row with no
    id is skipped: the judge was not asked for that verdict, so no decision row
    exists for a label to join to. Offloaded to a thread because the append opens
    and writes a file and this runs on the event loop; called only once the loop
    record's own write has landed, so no row here claims a label the record lacks.
    *inflight* keeps the write until it is done: the service's set, or a watch row's.
    """
    # The local imports keep the decisions graph off the gateway boot path.
    from kiro_crew.decisions import log as decisions_log
    from kiro_crew.decisions.points import nudge_wake as point_nudge_wake

    rows: list[dict[str, Any]] = []
    for row in changed:
        verdict_id = row.get("id")
        if not isinstance(verdict_id, str) or not verdict_id:
            continue
        label = "owner_acted" if isinstance(row.get("owner_acted"), bool) else "missed"
        value = row.get(label)
        if not isinstance(value, bool):
            continue
        rows.append(
            decisions_log.build_wake_label_row(
                verdict_id=verdict_id,
                point=point_nudge_wake.POINT,
                session_key=loop.slot_key,
                label=label,
                value=value,
                tool_calls=tool_calls,
                reply_chars=reply_chars,
                tool_names_known=tool_names_known,
                position_back=row.get("position_back"),
                age_s=row.get("age_s"),
            )
        )
    if not rows:
        return

    def _write() -> None:
        for row in rows:
            decisions_log.append(row)

    coroutine = asyncio.to_thread(_write)
    try:
        task = asyncio.ensure_future(coroutine)
    except RuntimeError:
        coroutine.close()
        # No running loop -- a synchronous test driving the hook directly. The
        # write is an observation, so doing it inline is correct here and costs
        # nothing a test cannot afford.
        _write()
        return
    inflight.add(task)

    def _finish(t: "asyncio.Task[None]") -> None:
        inflight.discard(t)
        if not t.cancelled() and t.exception() is not None:
            logger.warning(
                "AutoNudge: detached judge-label append failed for loop %s",
                loop.id,
                exc_info=t.exception(),
            )

    task.add_done_callback(_finish)
