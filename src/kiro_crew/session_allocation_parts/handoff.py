"""The last, yield-free floor check before a newly allocated session is handed out."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from kiro_crew.chat_sandbox_floor import below_floor

if TYPE_CHECKING:
    from kiro_crew.session_allocation import SessionAllocationService


async def retire_below_floor(
    allocation: SessionAllocationService, key: str, session: Any, retries: int, *, resumed: bool
) -> bool:
    """Retire a looser new session with the live-session recycle, then bound its retry.

    The caller already holds the turn permit. Registration, SID promotion, queue
    adoption and every startup await are behind it. A passing check does not yield
    or do IO; the caller must return without another suspension point.
    """
    if not below_floor(session.provider, key):
        return False
    from kiro_crew.session_allocation_parts.eviction import _drain_despite_cancellation

    if not resumed:
        allocation._owner.rearm_first_turn(key, session.provider, resumed=resumed)
    try:
        await _drain_despite_cancellation(
            allocation._evict_stale_session(key, session, held_by_caller=True)
        )
    finally:
        # Eviction returned this task's old permit; no caller received it to release.
        allocation._owner.absorb_orphaned_release(key)
    maximum = allocation._deps.constants.won_race_max_retries
    if retries >= maximum:
        raise RuntimeError(
            f"session {key!r} stayed below its sandbox floor after {maximum} retries"
        )
    return True
