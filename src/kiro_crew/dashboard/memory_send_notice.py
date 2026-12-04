"""Telling a bot that a ``memory.send`` card put memories in its memory.

When the copy job a card's Send started ends (:mod:`kiro_crew.dashboard.memory_copy_scheduler`),
the receiving bot's own chat gets one notice row, and its next turn gets one block of
reference data. Both are built from the job's counts and two names only: who sent
the set (a bot's display name, or nothing for an ordinary chat on Global memory) and
the receiving bot. No memory text is in either, so nothing the sender wrote can reach
the receiver as an instruction; the copies themselves are recalled the way every
memory is.

Nothing here starts a turn. The block waits in this gateway process until the bot's
next turn, the way change-card outcomes do; a gateway that restarts first loses the
block, and the row in the chat stays.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import OrderedDict
from typing import Any

logger = logging.getLogger(__name__)

#: ``kind`` / ``meta`` key of the notice row (``website/src/lib/systemNotice.ts``).
NOTICE_KIND = "memory_received"

#: Chats with unread blocks kept per gateway, and unread sets kept per chat; past
#: either bound the oldest is dropped unread (its row in the chat stays).
MAX_PENDING = 256
MAX_PER_CHAT = 12
_NAME_MAX = 80

_lock = threading.Lock()
_pending: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()


def reset() -> None:
    """Forget every unread block (tests)."""
    with _lock:
        _pending.clear()


def _name(value: object) -> str:
    """A display name as one plain line: brackets defused, clipped."""
    text = " ".join(str(value or "").split()).replace("[", "(").replace("]", ")")
    return text if len(text) <= _NAME_MAX else text[: _NAME_MAX - 1] + "…"


def _counts(job: dict) -> dict[str, int]:
    return {
        key: int(job.get(key) or 0)
        for key in ("copied", "existing", "kept_own", "deleted", "failed")
    }


def notice_text(sender: str, counts: dict[str, int]) -> str:
    """The row's text as stored in the transcript (the dashboard words it again).

    Counts what arrived: the new copies plus the rows the bot already had.
    """
    there = counts["existing"] + counts["kept_own"]
    sent = counts["copied"] + there
    noun = "memory" if sent == 1 else "memories"
    if sender:
        line = f"{sent} {noun} arrived here from {sender}."
    else:
        line = f"{sent} {noun} arrived here from Global memory."
    if there:
        line += f" {there} {'was' if there == 1 else 'were'} already here."
    return line


def _thread_slot_key(member: str) -> str:
    """The receiving bot's own chat, by its binding; ``""`` when it has none. Blocking."""
    from kiro_crew.members import MemberSlugError, member_slug
    from kiro_crew.members_parts.dm_bindings import read_dm_binding

    try:
        # The persisted identity: two names can slugify alike.
        binding = read_dm_binding(member_slug(member))
    except MemberSlugError:
        return ""
    key = (binding or {}).get("slot_key")
    return key if isinstance(key, str) else ""


def _sender_label(member: str) -> str:
    if not member:
        return ""
    from kiro_crew.agent_files import member_label
    from kiro_crew.config.loader import KiroCrewConfig

    return member_label(member, KiroCrewConfig.load().agents.get(member))


async def post(state: Any, note: dict, job: dict) -> None:
    """Tell ``note["to"]`` once: a row in its chat and a block for its next turn."""
    from kiro_crew.shared_crew.memory_changes import slot_for_session

    slot_key = await asyncio.to_thread(_thread_slot_key, str(note.get("to") or ""))
    if not slot_key:
        return
    sender = _name(await asyncio.to_thread(_sender_label, str(note.get("sender") or "")))
    counts = _counts(job)
    payload = {"sender": sender, **counts}
    with _lock:
        waiting = _pending.setdefault(slot_key, [])
        waiting.append(payload)
        del waiting[:-MAX_PER_CHAT]
        _pending.move_to_end(slot_key)
        while len(_pending) > MAX_PENDING:
            _pending.popitem(last=False)
    slot = slot_for_session(state, slot_key)
    if slot is None:
        return
    try:
        slot.append(
            "assistant",
            notice_text(sender, counts),
            "msg msg-a",
            meta={"kind": NOTICE_KIND, NOTICE_KIND: payload},
        )
    except Exception:  # noqa: BLE001 -- the copy is committed; only the row is lost
        logger.debug("memory received notice append failed", exc_info=True)


def take_unreported(slot_key: str) -> list[dict[str, Any]]:
    """The sets *slot_key*'s bot has not heard of yet; marks them heard."""
    with _lock:
        return _pending.pop(slot_key, [])
