"""A slot close's auto-nudge half: retire every watch on the slot before the close
persists (``_retire_slot_nudge_loop``), and give each back when the persist fails
(``_restore_slot_nudge_loop``). Split out of ``slot_lifecycle``, which calls both.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, TypeAlias

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import NudgeLoop, logger

    #: What a close retires: every watch on the slot, or (a stand-in) one loop or none.
    RetiredLoops: TypeAlias = "list[NudgeLoop] | NudgeLoop | None"


class _NudgeRetireFailed(Exception):
    """A slot close could not retire the slot's auto-nudge loop.

    Carries the loop so the caller can put it back in MEMORY, which is the point:
    the failure happens between ``remove()``'s in-memory drop and its registry
    write, so memory and disk disagree until one of them is corrected. Restoring
    memory re-agrees with the still-armed disk, leaving the session open and
    still driven rather than open and abandoned.
    """

    def __init__(self, loop: "RetiredLoops") -> None:
        super().__init__("autonudge loop removal on slot close failed")
        self.loop = loop


async def _retire_slot_nudge_loop(name: str) -> "RetiredLoops":
    """Retire *name*'s auto-nudge loop and return it (None if it had none).

    Retire this slot's loop at the moment the user dismissed the tab.
    "Respect the close" cannot rest on the fire path's rehydrate miss, because
    the fire path adopts THROUGH that miss (see ``_fire_dashboard_nudge``'s
    ``adopt_closed``) or idle archival kills loops terminally. Making the user's
    ✕ the explicit retirement keeps the rule intact without relying on a cache
    miss to enforce it.

    The initial call MUST happen BEFORE the close path's first await, and the
    app-owned path calls it again after its close hook. Two reasons, both of
    which resurrect a session the user closed:

    * The loop's timer can EXPIRE during an await of the close (the turn-cancel
      wait, the history persist, the session teardown). The slot is already out
      of ``state._slots`` by then, so the fire path takes its rehydrate branch
      and restores the transcript with ``adopt_closed=True`` — the very
      transcript the persist is marking closed.
    * Cancelling ``slot.task`` runs ``_run_chat``'s finally, which re-arms the
      timer through ``notify_turn_complete``. Disarming without removing is
      therefore not enough: the clock comes straight back mid-close.

    ``remove_by_slot()`` is what makes this generation-safe: it acquires the
    maintenance transaction before resolving the current loop, so a queued arm
    either lands first and is removed or runs after the synchronous slot pop.
    Its uncontended acquire does not yield, so the initial retirement also
    cancels a scheduled timer before the fire callback gets another turn.
    Legacy loops are removed. Structured monitors instead retain their durable
    outcome and clear their timer, so terminal history remains inspectable.

    The returned loop lets the persist-failure path put the clock back (see
    :func:`_restore_slot_nudge_loop`).

    A removal that FAILS raises :exc:`_NudgeRetireFailed` rather than logging and
    carrying on. Removal drops the loop from memory first and only then writes
    the registry, so a write that raises leaves memory retired while the DISK
    still lists the loop. Swallowing that let the close finish and persist
    the slot as closed, and the next start read the surviving record back: the
    fire path answers the missing slot with ``adopt_closed=True``, so the loop
    rebuilt the dismissed session and ran an unattended turn in it. Locating a
    session the user closed is exactly the outcome this function exists to
    prevent, so the close must not proceed on a half-applied retirement.
    """
    try:
        from kiro_crew.autonudge import (
            get_instance as _autonudge_get,  # circular: autonudge -> dashboard.chat -> chat_handlers
        )

        svc = _autonudge_get()
        if svc is None:
            return None
    except Exception:
        # Only the LOOKUP is tolerated: no service and no loop both legitimately
        # mean "nothing to retire", and neither can leave state half-applied.
        logger.warning("autonudge loop lookup on slot close failed", exc_info=True)
        return None
    from kiro_crew import autonudge_watches

    # Read before the retirement starts: a failure part way through has already
    # removed some rows, which only this copy still names for the rollback.
    before = autonudge_watches.slot_rows(svc, name)
    try:
        # Every watch the close retired (off: the slot's one loop), so a failed
        # persist restores each.
        return await svc.retire_slot(name)
    except Exception as exc:
        logger.warning("autonudge loop removal on slot close failed", exc_info=True)
        raise _NudgeRetireFailed(
            _union_retired(before, autonudge_watches.slot_rows(svc, name))
        ) from exc


async def _restore_slot_nudge_loop(
    loop: "RetiredLoops", admission_check: Callable[[], bool]
) -> None:
    """Give a session its clock back after a close that failed to persist.

    The close retires the loop before persisting, so a persist that raises would
    otherwise leave the restored session live with nothing driving it — an
    unattended babysit abandoned by a disk error, with no trace but a log line.

    The replacement carries the REMAINING budget, never a fresh one. ``add()``
    mints a new id and a new ``created_ts``, so the spent allowance is subtracted
    here instead: a failed close must not buy unattended cycles the user never
    granted. A loop whose cycle cap or runtime budget is already spent is not
    restored at all (it was one tick from terminal), and neither is a paused one
    — reviving that would override an explicit stop.
    """
    if isinstance(loop, (list, tuple)):
        # Every watch a failed close retired, each restored by the rules below.
        for row in loop:
            await _restore_slot_nudge_loop(row, admission_check)
        return
    if loop is None:
        return
    from kiro_crew.autonudge_service.model import MonitorUpdateConflict, is_structured_monitor_loop
    from kiro_crew.probes import WORK_LEDGER

    monitor = getattr(loop, "monitor", None)
    # shortcut: a trust-record loop (self_armed, a default patrol, re-armed at its next bind) or an
    # approval-held one keeps the old path: a re-add carries neither. A gated prompt loop has a
    # monitor but was removed like a prompt loop, so only a structured monitor goes here.
    as_before = loop.self_armed is True or loop.default_patrol is True or loop.approval_stalled
    if monitor is not None and (as_before or is_structured_monitor_loop(loop)):
        if (
            not loop.active
            and monitor.outcome is not None
            and monitor.outcome.value == "session_close"
        ):
            try:
                from kiro_crew.autonudge import (
                    get_instance as _autonudge_get,  # circular: autonudge -> dashboard
                )

                svc = _autonudge_get()
                if svc is not None:
                    await svc.restore_monitor_after_failed_session_close(
                        loop.id,
                        admission_check=admission_check,
                    )
            except Exception:
                logger.warning(
                    "structured monitor restore after failed slot close failed",
                    exc_info=True,
                )
        return
    if not loop.active:
        return
    # Gate and watch are configuration, replayed whole like the banner below. Create-only:
    # a row the slot holds now (a rolled-back removal, a newer arm) stands, by add()'s rules.
    replay: dict = {}
    if not as_before:
        replay = {"gate": loop.gate, "judge": dict(loop.judge) or None, "replace_existing": False}
        if monitor is not None:
            replay["watch"] = WORK_LEDGER if monitor.kind == WORK_LEDGER else ""
            replay["creation_surface"] = monitor.creation_surface
    try:
        from kiro_crew import autonudge  # circular: autonudge -> dashboard.chat -> chat_handlers
        from kiro_crew.autonudge_service.model import runtime_elapsed

        svc = autonudge.get_instance()
        if svc is None:
            return
        cycles_left = loop.max_cycles
        if loop.max_cycles:
            cycles_left = loop.max_cycles - loop.cycle_count
            if cycles_left <= 0:
                return
        runtime_left = loop.max_runtime_secs
        if loop.max_runtime_secs and loop.created_ts:
            if autonudge.runtime_budget_exceeded(loop):
                return
            # >=1: a budget of 0 means UNLIMITED, so a spent-to-the-second
            # remainder must not round into "no budget at all".
            runtime_left = max(
                1, int(loop.max_runtime_secs - runtime_elapsed(loop, loop.created_ts))
            )
        await svc.add(
            loop.slot_key,
            loop.message,
            idle_secs=loop.idle_secs,
            max_cycles=cycles_left,
            stop_sentinel_path=loop.stop_sentinel_path,
            max_runtime_secs=runtime_left,
            # Configuration, so it is replayed WHOLE — unlike the two budgets
            # above, which are deliberately reduced. Omitting it fails silently:
            # ``add()`` defaults it to "", the loop keeps running, and only the
            # transcript rows change — back to the full multi-KB message every
            # cycle, which is the harm the banner exists to remove. The blank is
            # then persisted, so one failed close would discard the setting for
            # good.
            banner=loop.banner,
            admission_check=admission_check,
            **replay,
        )
    except MonitorUpdateConflict:
        logger.info("autonudge loop restore skipped: slot %s holds a loop", loop.slot_key)
    except Exception:
        # Same wedged disk that failed the persist most likely fails this write
        # too. The 500 already tells the caller the close did not happen; the
        # retired loop is visible as gone in the dashboard, not silently dead.
        logger.warning("autonudge loop restore after failed slot close failed", exc_info=True)


def _union_retired(first: "RetiredLoops", later: "RetiredLoops") -> "RetiredLoops":
    """Every row either retire pass changed, first pass first, each once.

    A close that retires twice (around an app hook) restores from this union: the
    later pass finds only what the first left (a retained stopped monitor), never the
    prompt watch the first removed.
    """
    rows: list[Any] = []
    for part in (first, later):
        items: list[Any] = list(part) if isinstance(part, (list, tuple)) else [part]
        for row in items:
            if row is None or any(
                row is seen
                or (getattr(row, "id", None) or row) == (getattr(seen, "id", None) or seen)
                for seen in rows
            ):
                continue
            rows.append(row)
    return rows


async def _forget_held_watches(name: str) -> None:
    """After a close committed: drop *name*'s held watch rows. Fail-soft, logged.

    A gateway running with ``watches`` off stores a session's extra watches unarmed
    (held). Dropping them only now means a close that fails keeps them untouched.
    """
    try:
        from kiro_crew.autonudge import get_instance  # circular: autonudge -> dashboard

        svc = get_instance()
        if svc is not None:
            await svc.forget_held(name)
    except Exception:
        # Safe to report the close as done: a held row left on disk can never arm
        # into this session, because the load that would arm it first reads the
        # session's persisted closed marker and drops the row
        # (``autonudge_watches.screen_closed``).
        logger.warning("held watch drop after slot close failed", exc_info=True)
