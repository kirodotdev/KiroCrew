"""The probe gate's helpers: the commits and settlements around one gated observation.

The observation itself, ``_monitor_tick_is_quiet``, lives in
:mod:`kiro_crew.autonudge_service.gated_observe` and calls these: the owed-wake text, the
ledger revision and wake-retry records, the judge and short-reading commits, the
publication of a pull request reading, the delivered-terminal settlement and
``_GateHost``, the service as the quiet branch's host.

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
from typing import TYPE_CHECKING, Any, Literal, cast

from kiro_crew import irq, probes
from kiro_crew.autonudge_service.maintenance import _release_mutation_lock
from kiro_crew.autonudge_service.model import (
    MONITOR_TERMINAL_REASON,
    NudgeLoop,
)
from kiro_crew.autonudge_service.patrol_floor import (  # noqa: F401 -- re-exported
    _PATROL_BACKSTOP_SECS,
    _floor_check_is_quiet,
    _patrol_backstop,
)
from kiro_crew.autonudge_service.subject import _pr_observation_of, loop_subject
from kiro_crew.autonudge_service.timers import _drain_registered_section
from kiro_crew.monitoring import gated_rules as _rules
from kiro_crew.monitoring.gated_rules import (  # noqa: F401 -- the gate's names, re-exported
    _CLIPPED_CHECKS_MARK,
    _DELIVERED_REPROBE_UNKNOWN_LIMIT,
    _IDLE_LEDGER_QUIET_FLOOR,
    _JUDGE_QUIET_STREAK_FLOOR_DEFAULT,
    _MAX_QUIET_STREAK,
    _REVIEW_WAIT_QUIET_FLOOR,
    _SHORT_READING_HOLD_CEILING,
    _WAKE_FOLLOWUP_TICKS,
    _conflict_still_computing,
    _delivered_terminal_reread,
    _delivery_basis,
    _DeliveryBasis,
    _judge_reads_only_the_watched_pr,
    _ledger_is_idle,
    _newly_blocked,
    _pr_waits_only_on_review,
    _quiet_floor,
    _reading_blockers,
    _reads_still_open,
    _record_delivered_reading,
    _record_delivered_revision,
    _short_reading_digest,
    _short_reading_notice,
    _stage_pr_reading,
    _terminal_note,
    _waits_on_a_reviewer,
)
from kiro_crew.monitoring.models import MonitorOutcome, MonitorState
from kiro_crew.probes.targets import same_subject

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


_TerminalReprobeResult = Literal["holds", "gone", "unknown"]


def _note_ledger_revision(monitor: MonitorState, probe: object) -> None:
    """Keep the revision a work-ledger probe just read.

    A probe that read nothing leaves ``revision`` as ``None``, and that keeps the
    stored value: no reading is no evidence that the ledger moved or stayed still.
    """
    revision = getattr(probe, "revision", None)
    if isinstance(revision, str):
        monitor.ledger_revision = revision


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
    """:func:`~kiro_crew.monitoring.gated_rules._holds_short_reading`, reading this
    module's :func:`_judge_reads_only_the_watched_pr`."""
    return _rules._holds_short_reading(
        loop, monitor, digest, reads_only=lambda lp, mon: _judge_reads_only_the_watched_pr(lp, mon)
    )


def _unchanged_reading_skips_judge(
    svc: AutoNudgeService, loop: NudgeLoop, monitor: MonitorState, reading_unchanged: bool
) -> bool:
    """:func:`~kiro_crew.monitoring.gated_rules._unchanged_reading_skips_judge`, with the
    service's judge floor and this module's :func:`_judge_reads_only_the_watched_pr`."""
    return _rules._unchanged_reading_skips_judge(
        loop,
        monitor,
        reading_unchanged,
        judge_floor=svc._judge_quiet_streak_floor,
        reads_only=lambda lp, mon: _judge_reads_only_the_watched_pr(lp, mon),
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
    # The comparison and the baseline it stages: one rule for every gated watch.
    unchanged, staged_baseline = _stage_pr_reading(loop.judge_pr_seen, facts)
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
    return unchanged, staged_baseline


def _ledger_moved_since_read(probe: Any) -> bool:
    """Whether the ledger the probe read was written since, in this process.

    True when the probe cannot say: doubt keeps the watch for another tick.
    """
    moved = getattr(probe, "board_moved_since_read", None)
    return True if moved is None else bool(moved())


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
    answer = _delivered_terminal_reread(expected, observation)
    if answer == "gone" and observation.is_terminal:
        logger.info(
            "AutoNudge: loop %s owed a %s settlement but now observes %s -- dropping "
            "the owed one rather than announcing the wrong ending",
            loop.id,
            expected,
            "success" if observation.merged else "blocked",
        )
    return cast(_TerminalReprobeResult, answer)


class _GateHost:
    """The service as :class:`~kiro_crew.monitoring.gated_tick.GatedHost`.

    Every member reads the service, or this module's function of the same name, at call
    time: a patch on the instance or on this module reaches the moved code as it reached
    the method it was cut from.
    """

    __slots__ = ("_svc",)

    def __init__(self, svc: AutoNudgeService) -> None:
        self._svc = svc

    @property
    def _collect_judge_evidence(self) -> Any:
        return self._svc._collect_judge_evidence

    @property
    def _emit_judge_notice(self) -> Any:
        return self._svc._emit_judge_notice

    @property
    def _pending_floor_tick(self) -> set[str]:
        return self._svc._pending_floor_tick

    def _persist_soon(self) -> None:
        self._svc._persist_soon()

    def _worker_closed(self, target: str) -> bool:
        return bool(self._svc._worker_closed(target))

    def _judge_quiet_streak_floor(self) -> int:
        return int(self._svc._judge_quiet_streak_floor())

    def _record_judge_verdict(self, loop: NudgeLoop, *args: Any, **kwargs: Any) -> None:
        self._svc._record_judge_verdict(loop, *args, **kwargs)

    def _withdraw_judge_suppression(self, loop: NudgeLoop) -> None:
        self._svc._withdraw_judge_suppression(loop)

    async def _persist_judge_state(self, loop: NudgeLoop) -> bool:
        return bool(await self._svc._persist_judge_state(loop))

    async def _judge_tick_is_quiet(self, loop: NudgeLoop) -> bool | None:
        answer: bool | None = await self._svc._judge_tick_is_quiet(loop)
        return answer

    async def _commit_judge_pr_seen(
        self, loop: NudgeLoop, staged_pr_seen: dict, **kw: Any
    ) -> bool | None:
        answer: bool | None = await self._svc._commit_judge_pr_seen(loop, staged_pr_seen, **kw)
        return answer

    def _holds_short_reading(self, loop: NudgeLoop, monitor: MonitorState, digest: str) -> bool:
        return _holds_short_reading(loop, monitor, digest)

    async def _commit_short_reading_hold(
        self, loop: NudgeLoop, monitor: MonitorState, **kw: Any
    ) -> bool:
        return await _commit_short_reading_hold(self._svc, loop, monitor, **kw)

    def _unchanged_reading_skips_judge(
        self, loop: NudgeLoop, monitor: MonitorState, reading_unchanged: bool
    ) -> bool:
        return _unchanged_reading_skips_judge(self._svc, loop, monitor, reading_unchanged)

    def _newly_blocked(self, monitor: MonitorState) -> list[str]:
        return _newly_blocked(monitor)

    def _patrol_backstop(self, loop: NudgeLoop, monitor: MonitorState) -> str:
        return _patrol_backstop(loop, monitor)

    async def _floor_check_is_quiet(
        self, loop: NudgeLoop, monitor: MonitorState, idle: bool
    ) -> bool:
        return await _floor_check_is_quiet(self._svc, loop, monitor, idle)
