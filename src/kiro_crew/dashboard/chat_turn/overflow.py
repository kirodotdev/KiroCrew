"""An oversized conversation made smaller, so the turn it refused may go on: the images
taken out of the native transcript, or ``/compact`` when there is none to take out, and
the Stop or newer message that calls it off. The arm that resends the turn after it is
``acp_recovery._on_acp_context_overflow``."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from kiro_crew.dashboard import turn_credit_cap
from kiro_crew.dashboard.chat_utils import TRANSIENT_RETRY_KIND
from kiro_crew.dashboard.steer_wire_origin import person_pending_steers

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_runner import (
        _has_user_queued_followup,
        _should_suppress_requeue,
        capabilities_of,
        claude_image_strip,
        effective_session_key,
        logger,
        subagents_attached_async,
    )
    from kiro_crew.dashboard.chat_turn.turn_context import _restore_skills_context_after_compaction
    from kiro_crew.dashboard.chat_turn.turn_entry import _session_stop_generation, _stop_pressed
    from kiro_crew.dashboard.chat_turn.turn_ledgers import _replay_owes_delivery
    from kiro_crew.dashboard.chat_turn.turn_reply_seams import _persist_partial_reply


async def _overflow_recovered(turn) -> bool:
    """Make an oversized conversation smaller; True when the turn may go on.

    Only claude. Images are what grow a request past the size limit, so they are
    taken out of the transcript first, which keeps every word; the rewrite runs
    when the turn releases its session. With no image to take out, ``/compact``
    is tried. The automatic continuation tries neither step again until a turn
    lands, so a conversation that stays too big ends on the error card.
    """
    client = turn.client
    if turn._prompt_depth != 0 or not capabilities_of(client).keeps_session_across_compaction:
        return False
    if _overflow_superseded(turn):
        return False
    # Read before the awaits: a Stop landing during them must veto the replay.
    turn._overflow_stop_gens = (
        getattr(turn.slot, "_stop_generation", 0),
        _session_stop_generation(turn),
    )
    sid = await _strippable_sid(turn)
    if _overflow_superseded(turn) or (not sid and turn._escalation.one_shot_spent):
        return False
    if turn_credit_cap.ends_on_error(turn):
        # Neither /compact nor the resend: each is one more billed prompt. Images
        # cost nothing to take out, so the next message still fits.
        if sid:
            turn.slot._overflow_images_stripped = True
            turn.strip_images_sid = sid
            needs_session_reset = True
            turn.needs_session_reset = needs_session_reset
        return False
    from kiro_crew.dashboard import gateway_notice as gn

    await _persist_partial_reply(turn, "error: context overflow")
    if sid:
        text = "ℹ️ This chat got too big to send. Images are removed to continue."
        token = gn.GATEWAY_NOTICE_CONTEXT_OVERFLOW_REMOVING_IMAGES
    else:
        text = "ℹ️ This chat got too big to send. It is compacted to continue."
        token = gn.GATEWAY_NOTICE_CONTEXT_OVERFLOW_COMPACTING
    # A quiet notice, since nothing is asked of the person; the retry kind keeps
    # it out of a failed wake's transcript the way other auto-retry rows are.
    turn.slot.append(
        "notice",
        text,
        "msg msg-info",
        meta={"kind": TRANSIENT_RETRY_KIND, **gn.gateway_notice_meta(token)},
    )
    if sid:
        turn.slot._overflow_images_stripped = True
        turn.strip_images_sid = sid
        needs_session_reset = True  # the rewrite needs the process down
        turn.needs_session_reset = needs_session_reset
        return True
    budget = turn.state.sessions.compact_wait_budget_secs()
    # An inline harness finishes /compact inside that turn and sends no status
    # afterwards, so the turn's own end is the verdict; a wait would hold the slot.
    verdict_wait = 0.0 if capabilities_of(client).compacts_inline else budget
    try:
        await asyncio.wait_for(client.compact(), timeout=budget)
        result = await client.wait_for_compaction(timeout=verdict_wait)
    except Exception:
        logger.warning("Overflow compaction failed for slot %s", turn.slot.key, exc_info=True)
        # It may still finish before the next prompt, which then needs the skills
        # context back; a second injection does no harm.
        _restore_skills_context_after_compaction(turn)
        return False
    if result.get("type") != "completed":
        logger.warning("Overflow compaction %s for slot %s", result.get("type"), turn.slot.key)
        return False
    _restore_skills_context_after_compaction(turn)
    # Spent only now, so a compaction that failed leaves the next turn its try.
    turn._escalation.arm_discard(clear_streak=True)
    return effective_session_key(turn.slot) == turn.session_key


def _overflow_superseded(turn) -> bool:
    """Whether a Stop or a newer message means an overflow must not go on."""
    if _replay_owes_delivery(turn):
        return False
    return bool(
        _should_suppress_requeue(turn.slot)
        or _stop_pressed(turn)
        or _has_user_queued_followup(turn.slot)
        or person_pending_steers(turn.slot)
    )


async def _strippable_sid(turn) -> str:
    """The native session whose images may be taken out now, else ``""``.

    A non-persistent chat's teardown deletes its history, and attached
    sub-agents still use the process the rewrite has to stop.
    """
    slot = turn.slot
    # The flag stops only the automatic continuation from trying again, so a
    # rewrite that failed leaves the next message a person sends its try.
    if (slot._overflow_images_stripped and turn._synthetic_recovery_turn) or getattr(
        slot, "memory_mode", "persistent"
    ) != "persistent":
        return ""
    sid = turn.state.sessions.mapped_sid(turn.session_key)
    if not sid:
        logger.info("Overflow on slot %s: no native session to take images out of", slot.key)
        return ""
    if not await asyncio.to_thread(_has_strippable_images, sid):
        return ""
    if await subagents_attached_async(turn.state, slot, turn.session_key, "context_overflow"):
        return ""
    return sid


def _has_strippable_images(sid: str) -> bool:
    try:
        path = claude_image_strip.transcript_path(sid)
        if path is None:
            logger.info("Overflow on session %s: its transcript was not found", sid)
            return False
        return claude_image_strip.has_images(path)
    except (OSError, UnicodeError):
        logger.warning("Could not read the transcript of session %s", sid, exc_info=True)
        return False
