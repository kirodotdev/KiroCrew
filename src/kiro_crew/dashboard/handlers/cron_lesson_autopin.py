"""Pin a lesson a person taught to the chat they taught it in.

With ``memory.pinned_memory`` on, a lesson saved on a turn that a person sent in a
dashboard chat is also pinned to that chat, so it comes back whole after every
compaction without the agent having to decide to pin it. The pin goes through the
pin route's own path (its lock, binding, mode and size checks, and its one
"Pinned: ..." chat row); this module only decides whether to ask.

Asked only when every one of these holds:

- the request is the agent's own ``learn_add`` (internal auth, a session key the
  transport attests), and not ``remember_and_pin``, which pins on its own;
- a person is in the turn the chat is running: its frozen opener
  (``slot._turn_row``) is a person's (``memory_origin_gate.classify_turn``), or a
  person's message was steered into it after it opened. A worker hand-off, a nudge,
  a cron wake or another session's message alone never counts;
- the lesson is in the store under a key: the row this save wrote, or the stored row
  that already holds the exact rule (``match_key``, on an exact repeat). A lesson a
  stored one contains or resembles is never pinned: that row can say the opposite;
- that stored row is a standing rule (``applies`` unstated or ``always``), read from
  the row itself, since a repeat or an enrichment keeps the tier the row already had:
  a finding tiered ``on_topic`` stays out of the always-sent block.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger("kiro_crew.dashboard.handlers.cron")

#: Tiers a lesson auto-pins at: a standing rule, stated or not.
_STANDING = ("unstated", "always")


def _person_in_turn(slot: Any, classify: Any, human: str) -> bool:
    """Whether a person opened *slot*'s running turn or steered a message into it.

    The rows after the opener are the ones admitted into this turn; a message still
    queued for the next turn has its own role and does not count. A steer counts only
    once the turn has read it (``consumed``): one still ``written``, taken back or
    requeued may never reach the turn.
    """
    opener = getattr(slot, "_turn_row", None)
    if opener is None:
        return False
    if classify(opener) == human:
        return True
    rows = getattr(slot, "messages", None) or []
    after = next((i for i, row in enumerate(rows) if row is opener), None)
    return after is not None and any(
        classify(row) == human and _read_by_turn(row) for row in rows[after + 1 :]
    )


def _read_by_turn(row: dict[str, Any]) -> bool:
    """Whether the turn read *row*: any row but a steer, and a steer once ``consumed``."""
    from kiro_crew.dashboard.chat_delivery import STEER_STATE_CONSUMED

    meta = row.get("meta")
    if not isinstance(meta, dict) or meta.get("steer") is not True:
        return True
    return meta.get("steerState") == STEER_STATE_CONSUMED


def _stored_tier(vectors: Any, key: str) -> str:
    """The tier of the stored lesson *key*; ``""`` when it cannot be read."""
    from kiro_crew.lesson_value_decode import UNREADABLE, decode_lesson_value
    from kiro_crew.vector_memory_runtime.lessons import _lesson_applies

    row = vectors.get_semantic(key)
    if not row:
        return ""
    decoded = decode_lesson_value(row.get("value_json") or "null")
    return "" if decoded is UNREADABLE else _lesson_applies(decoded)


async def maybe_pin(
    request: Any,
    state: Any,
    session_key: str,
    body: dict[str, Any],
    *,
    stored: bool,
    key: str | None,
    vectors: Any,
) -> str:
    """Pin the saved lesson *key* to *session_key*'s chat when a person taught it.

    Returns ``""`` when no pin was asked for, else the pin route's outcome:
    ``pinned``, ``already_pinned``, or the reason it refused. Never raises: the
    lesson is already saved.
    """
    try:
        if (
            not stored
            or not key
            or vectors is None
            or body.get("pin_follows") is True
            or request.get("internal_auth") is not True
            or not session_key.startswith("dashboard:")
        ):
            return ""
        from kiro_crew import pinned_memory
        from kiro_crew.member_memory_auth import session_key_is_attested
        from kiro_crew.memory_origin_gate import TURN_HUMAN, classify_turn
        from kiro_crew.shared_crew import memory_changes

        if await asyncio.to_thread(pinned_memory.configured_mode) == pinned_memory.MODE_OFF:
            return ""
        slot = memory_changes.slot_for_session(state, session_key)
        if not _person_in_turn(slot, classify_turn, TURN_HUMAN):
            return ""
        if not await asyncio.to_thread(session_key_is_attested, request, session_key):
            return ""
        if await asyncio.to_thread(_stored_tier, vectors, key) not in _STANDING:
            return ""
        from kiro_crew.dashboard.handlers import pinned_memory as pin_route

        return await pin_route.pin_lesson(state, session_key, key)
    except Exception:
        logger.warning("auto-pin of a taught lesson failed for %s", session_key, exc_info=True)
        return "failed"
