"""The wake judge's screening of one tick, and the labelling of its verdicts.

:func:`_judge_tick_is_quiet` asks the ``nudge.wake`` decision point whether a tick is
worth a turn, commits the verdict, cursors and streak durably before it answers, and
bounds how long a judge may keep a loop quiet. The delivery stamp, the owner-action
label and the calibration rows it writes keep the judge's per-loop hit rate honest.
The decisions graph is imported inside each function, never here, so it stays off the
gateway boot path.

Its functions are :class:`~kiro_crew.autonudge.AutoNudgeService` methods: each is bound
on the class by name and runs against the service's state through ``self``, and a call
to any other service method goes through ``self`` too, so a patch on the instance
reaches it.
"""

from __future__ import annotations

import asyncio
import logging
from copy import deepcopy
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from kiro_crew.autonudge_service.gate import _JUDGE_QUIET_STREAK_FLOOR_DEFAULT  # noqa: F401
from kiro_crew.autonudge_service.model import NudgeLoop
from kiro_crew.monitoring import gated_tick

if TYPE_CHECKING:
    from kiro_crew.autonudge import AutoNudgeService

# The service's own logger: callers and tests filter on it by name.
logger = logging.getLogger("kiro_crew.autonudge")


def _judge_quiet_streak_floor(self: AutoNudgeService) -> int:
    """:func:`~kiro_crew.monitoring.gated_tick.judge_quiet_streak_floor`."""
    return gated_tick.judge_quiet_streak_floor()


async def _judge_tick_is_quiet(self: AutoNudgeService, loop: NudgeLoop) -> bool | None:
    """:func:`~kiro_crew.monitoring.gated_tick.judge_tick_is_quiet`, with the service as host."""
    return await gated_tick.judge_tick_is_quiet(self, loop)


def _record_judge_verdict(
    self: AutoNudgeService,
    loop: NudgeLoop,
    verdict: Any,
    evidence_items: int,
    verdict_id: str,
    *,
    suppressed: bool,
    answered: bool,
) -> None:
    """:func:`~kiro_crew.monitoring.gated_tick.record_judge_verdict`."""
    gated_tick.record_judge_verdict(
        loop, verdict, evidence_items, verdict_id, suppressed=suppressed, answered=answered
    )


def _withdraw_judge_suppression(self: AutoNudgeService, loop: NudgeLoop) -> None:
    """:func:`~kiro_crew.monitoring.gated_tick.withdraw_judge_suppression`."""
    gated_tick.withdraw_judge_suppression(loop)


def _confirm_judge_delivery(self: AutoNudgeService, loop: NudgeLoop) -> None:
    """Stamp the verdict whose turn just went out, so its label can be read.

    Called from the fire path at the point delivery is confirmed, which is the only
    place that knows a turn really went out. A tick that decided to wake leaves an
    undecided row behind; until this stamp lands, no label pass will touch it, so a
    refused fire, a cancelled timer or a busy slot cannot hand that verdict the
    actions of whatever turn happens to finish next.
    """
    # The local import keeps the decisions graph off the gateway boot path.
    from kiro_crew import autonudge_judge as judge

    try:
        history, stamped = judge.confirm_delivery(loop.judge_recent_verdicts)
    except Exception:
        logger.debug(
            "AutoNudge: could not confirm the judge delivery for loop %s",
            loop.id,
            exc_info=True,
        )
        return
    if stamped:
        loop.judge_recent_verdicts = history


async def _label_judge_delivery_locked(
    self: AutoNudgeService,
    loop: NudgeLoop,
    acted: bool,
    *,
    tool_calls: int | None,
    reply_chars: int,
    tool_names_known: bool = False,
) -> None:
    """Label this loop's newest unlabelled delivery, and the quiets behind it.

    *acted* comes from :func:`~kiro_crew.autonudge_judge.owner_acted`. The loop
    record is written durably before any calibration row is published, so the log
    cannot claim a label the loop state does not carry. *tool_names_known* only
    rides to the log row, so threshold reads can exclude count-only rows.

    Every failure is swallowed: this runs on the turn-completion hook, which
    re-arms the loop's timer right after, and a label must never stop that.
    """
    # The local import keeps the decisions graph off the gateway boot path.
    from kiro_crew import autonudge_judge as judge

    snapshot = deepcopy(loop.judge_recent_verdicts)

    def _restore_unless_replaced() -> None:
        """Put the snapshot back, unless this loop's history has moved on.

        An update that lands while the write is in flight clears the history on
        purpose, and the snapshot would resurrect rows belonging to an instruction
        or a brief that is gone, with nothing downstream to purge them. The test is
        the one the publication below makes, and it lives here once because two
        restores with two hand-written conditions is how the third one comes to
        disagree.
        """
        if self._loops.get(loop.id) is loop and loop.judge_recent_verdicts is history:
            loop.judge_recent_verdicts = snapshot

    history = snapshot
    try:
        history, changed = judge.label_latest_delivery(loop.judge_recent_verdicts, acted=acted)
        if not changed:
            # No delivery awaiting a label: this loop has no judge history, or this
            # turn was not the one a verdict delivered. Nothing to write either way.
            return
        loop.judge_recent_verdicts = history
        if not await self._persist_judge_state(loop):
            _restore_unless_replaced()
            logger.debug(
                "AutoNudge: left judge delivery unlabelled for loop %s after "
                "its state did not persist",
                loop.id,
            )
            return
        if self._loops.get(loop.id) is not loop or loop.judge_recent_verdicts is not history:
            logger.debug(
                "AutoNudge: skipped judge label publication for loop %s after "
                "its loop or history changed while state persisted",
                loop.id,
            )
            return
        self._append_judge_labels(
            loop,
            changed,
            tool_calls=tool_calls,
            reply_chars=reply_chars,
            tool_names_known=tool_names_known,
        )
    except Exception:
        _restore_unless_replaced()
        logger.debug(
            "AutoNudge: could not label the judge delivery for loop %s",
            loop.id,
            exc_info=True,
        )


def _append_judge_labels(
    self: AutoNudgeService,
    loop: NudgeLoop,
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
    self._inflight_adds.add(task)

    def _finish(t: "asyncio.Task[None]") -> None:
        self._inflight_adds.discard(t)
        if not t.cancelled() and t.exception() is not None:
            logger.warning(
                "AutoNudge: detached judge-label append failed for loop %s",
                loop.id,
                exc_info=t.exception(),
            )

    task.add_done_callback(_finish)


async def _persist_judge_state(self: AutoNudgeService, loop: NudgeLoop) -> bool:
    """Write this tick's judge state durably. ``True`` when it landed.

    Awaited, not scheduled: the cursors, quiet streak and verdict are already in
    memory, and a write lost at process stop makes a restart re-read consumed
    rows and recount a spent streak. Never answer "quiet" on state that has not
    landed, since a suppressed turn is irreversible: a suppressing caller fires
    on ``False``.

    CANCELLATION SAFETY (same contract as :meth:`update`): this runs BEFORE
    ``_firing``, so user input can cancel it mid-write, and ``_persist_locked``
    would release ``_lock`` and let a later write be clobbered by this stale
    snapshot. So the write is a SHIELDED task drained through ``_inflight_adds``.
    ``CancelledError`` is not caught. The callback's admission lease is passed
    explicitly, since a contextvar copy is not recognised as the owner's.
    """
    inner: "asyncio.Task[None]" = asyncio.ensure_future(
        self._persist_locked(admission=self._effective_admission(None))
    )
    self._inflight_adds.add(inner)

    def _finish(t: "asyncio.Task[None]") -> None:
        self._inflight_adds.discard(t)
        if t.cancelled():
            return
        if t.exception() is not None:
            logger.warning(
                "AutoNudge: detached judge-state persist failed for loop %s",
                loop.id,
                exc_info=t.exception(),
            )

    inner.add_done_callback(_finish)
    try:
        await asyncio.shield(inner)
    except Exception:
        logger.warning(
            "AutoNudge: could not persist judge state for loop %s",
            loop.id,
            exc_info=True,
        )
        return False
    return True
