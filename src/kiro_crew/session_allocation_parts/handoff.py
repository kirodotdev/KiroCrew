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
        provider = session.provider
        sid = (
            provider.client._session_id
            if allocation._deps.is_acp_provider(provider)
            else provider.session_id
        )
        session_map = allocation._owner._session_map
        # Only this unused start's id; a deferred promotion keeps its older conversation.
        if sid and session_map.mapped_sid(key) == sid:
            session_map.clear_sid(key)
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
