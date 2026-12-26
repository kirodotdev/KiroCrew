"""The compaction arm for a harness that keeps its session across ``/compact``.

:func:`compact_kept_session` is what ``CompactionCoordinator._compact_session`` runs
on a backend whose ``keeps_session_across_compaction`` capability is set (claude).
Such a harness compacts inside the ``/compact`` prompt turn, so the turn's own end is
the result, and the arm waits for that end the way a manual ``/compact`` does: the
harness finishes or reports a failure, its process dies, a person presses Stop, or the
prompt reaches the ceiling every turn has. No clock of this arm's own cuts it, because
a summary that is merely slow would be counted as failed while the harness finishes
it, and the turn permit would go to a prompt that then queues behind it.
``session.compact_wait_secs`` is the one exception, and only when a person set it.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.session_compaction import CompactionCoordinator


async def _send_compact(provider: Any, limit: float | None) -> None:
    """One ``/compact`` on *provider*; raises when the harness reports it failed."""
    await asyncio.wait_for(provider.compact(), timeout=limit)
    # ``compact()`` returns normally on "Compacting failed" (or a refusal) and keeps the
    # verdict for ``wait_for_compaction``, whose queue wait can block when no status came.
    take = getattr(provider, "take_compaction_verdict", None)
    verdict = take() if callable(take) else None
    if isinstance(verdict, dict) and verdict.get("type") == "failed":
        raise RuntimeError(f"/compact reported failed: {verdict.get('summary') or 'no reason'}")


def _may_still_be_running(exc: BaseException) -> bool:
    """Whether *exc* ended the wait for a ``/compact`` the harness can still finish."""
    # circular import: the ACP package reaches the session layer while it loads.
    from kiro_crew.agent_sdk.drivers.acp_vocab import AcpTimeoutError

    return isinstance(exc, (asyncio.TimeoutError, AcpTimeoutError))


async def compact_kept_session(
    co: CompactionCoordinator, key: str, session: Any, pct: float, *, idle: bool
) -> str:
    """Compact *session* in place and settle the result; the durable mapping is untouched.

    The turn permit is waited for without a limit, as every claimant waits for it: it
    comes free when the turn ends or when the session leaves the registry
    (``retire_turn_permit``). A session that left meanwhile is not sent anything.
    """
    # circular import: ``session_compaction`` imports this module at load.
    from kiro_crew.session_compaction import COMPACT_OUTCOME_RESET

    owner = co._owner
    log = co._deps.logger
    # Read once, so a config change mid-compaction cannot give it two limits.
    limit = co._deps.compact_run_limit_secs()

    # Manual acquire/release, not ``async with``: a hard Stop that lands on this
    # compaction pops the session and hands the permit to a woken claimant, and a
    # context manager would release it a second time under that claimant. Same
    # ownership record as ``_compact_in_place``'s ``finally``: this task names itself
    # the holder, ``reset`` orphans it.
    await session.semaphore.acquire()
    session.turn_owner = asyncio.current_task()
    # Read with the permit held: a Stop that ended the turn waited for above is not
    # this compaction's cancel.
    stop_gen = co._stop_generation(key)
    error: Exception | None = None
    try:
        if owner._sessions.get(key) is not session:
            log.debug("Session %s left while its compaction waited for the turn", key)
            return "absent"
        await _send_compact(session.provider, limit)
    except (Exception, asyncio.TimeoutError) as exc:
        error = exc
    finally:
        if not owner.absorb_orphaned_release(key):
            session.semaphore.release()
            session.turn_owner = None

    if error is not None:
        return await _settle_failure(co, key, session, pct, error, stop_gen, idle=idle)

    # The guarded reset must happen before the callback, whose arbitrary surface I/O
    # could otherwise let a queued turn complete and then be erased by this verdict.
    did_reset = False
    if owner._settle_compact_cooldown(key, session.provider, pct) and not idle:
        did_reset = await owner._reset_still_critical(
            key, pct, session.provider.context_usage_pct(), expect=session
        )
    log.info("Compacted session %s (context overflow)", key)
    await owner._fire_compact_callback(
        key, pct, success=True, outcome=COMPACT_OUTCOME_RESET if did_reset else None
    )
    return "reset" if did_reset else "ok"


async def _settle_failure(
    co: CompactionCoordinator,
    key: str,
    session: Any,
    pct: float,
    error: Exception,
    stop_gen: int,
    *,
    idle: bool,
) -> str:
    """The verdict for a ``/compact`` that raised: cancelled, absent, or failed."""
    owner = co._owner
    log = co._deps.logger
    if co._stop_generation(key) > stop_gen:
        return await co._settle_cancelled(key, pct)
    if owner._sessions.get(key) is not session:
        # The key holds another session than the one this compaction ran on, or none
        # (closed, or replaced by a reset or an agent switch). The error belongs to a
        # session the key does not run, so nothing is reported, counted, cooled down
        # or marked for the key's next session. Unlike ``_compact_in_place``, which
        # still restarts a replaced session, this arm never recycles, so a replaced
        # session needs nothing from it either.
        log.debug("Session %s left during claude /compact — nothing to report", key)
        return "absent"
    if _may_still_be_running(error):
        log.error("Compact for %s was given up on while it ran: %r", key, error)
        # Its /compact may still finish, and the next turn's pre-turn drain drops the
        # late frames only after that turn's prompt was built.
        session.needs_context_reinjection = True
        await co._persist_reinjection_mark(key)
        # The write yields: a Stop that lands during it ends this compaction as the
        # guard above does.
        if co._stop_generation(key) > stop_gen:
            return await co._settle_cancelled(key, pct)
    else:
        log.error("Compact failed for %s", key, exc_info=error)
    co.state.cooldown_until[key] = time.monotonic() + co._deps.compact_failure_cooldown_secs
    if not idle:
        co.retry.arm_after_failure(key, session)
    await owner._fire_compact_callback(key, pct, success=False)
    return "failed"
