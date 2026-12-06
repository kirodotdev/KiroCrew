"""Telling a bot that a ``memory.send`` card put memories in its memory.

When the copy job a card's Send started ends (:mod:`kiro_crew.dashboard.memory_copy_scheduler`),
the receiving bot's own chat gets one notice row, and its next turn gets one block of
reference data. Both are built from the job's counts and two names only: who sent
the set (a bot's display name, or nothing for an ordinary chat on Global memory) and
the receiving bot. No memory text is in either, so nothing the sender wrote can reach
the receiver as an instruction; the copies themselves are recalled the way every
memory is.

A thread that is not loaded (after a restart, an idle sweep or a ✕) is loaded
from its transcript first, the way a goal check-in loads it, so the row lands
there. Nothing here starts a turn. The block waits in this gateway process until the bot's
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

#: Chats holding unread sets per gateway, and unread sets kept per chat. Past either
#: bound the oldest sets are dropped unread (their rows in the chat stay) and counted,
#: and the chat's next block says how many it missed.
MAX_PENDING = 256
MAX_PER_CHAT = 12

_lock = threading.Lock()
#: Chat key -> ``{"sets": [...], "dropped": n}``. A chat whose sets were all evicted
#: keeps a count-only entry, outside ``MAX_PENDING``: a key is only ever a bot's own
#: chat binding, so those entries are bounded by the number of bots.
_pending: OrderedDict[str, dict[str, Any]] = OrderedDict()


def reset() -> None:
    """Forget every unread block (tests)."""
    with _lock:
        _pending.clear()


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
    from kiro_crew.members import MemberSlugError, member_slug, read_dm_binding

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


async def post(state: Any, note: dict, job: dict) -> dict[str, str]:
    """Tell ``note["to"]`` once: a row in its chat and a block for its next turn.

    Returns what happened as data, ``{"outcome": "posted", "chat": <key>}`` or the
    reason no row was written, for the card's result (``get_change_status``).
    """
    from kiro_crew.shared_crew.memory_changes import slot_for_session

    slot_key = await asyncio.to_thread(_thread_slot_key, str(note.get("to") or ""))
    if not slot_key:
        return {"outcome": "no_bound_chat", "to": str(note.get("to") or "")}
    from kiro_crew.context_blocks import _card_text

    # One line, brackets defused: the same guard the receiver's block applies.
    sender = _card_text(await asyncio.to_thread(_sender_label, str(note.get("sender") or "")))
    counts = _counts(job)
    payload = {"sender": sender, **counts}
    with _lock:
        entry = _pending.setdefault(slot_key, {"sets": [], "dropped": 0})
        waiting = entry["sets"]
        waiting.append(payload)
        over = len(waiting) - MAX_PER_CHAT
        if over > 0:
            del waiting[:over]
            entry["dropped"] += over
        _pending.move_to_end(slot_key)
        holding = [key for key, held in _pending.items() if held["sets"]]
        for key in holding[: max(0, len(holding) - MAX_PENDING)]:
            evicted = _pending[key]
            evicted["dropped"] += len(evicted["sets"])
            evicted["sets"] = []
    if state is not None and slot_for_session(state, slot_key) is None:
        # A restart, an idle sweep or a ✕ leaves the bot's thread unloaded until
        # someone opens it: load it from its transcript, as a check-in does, so
        # the row is written now and not only to a thread nobody has opened.
        from kiro_crew.dashboard.goal_reminder import _load_thread

        skipped = await _load_thread(state, slot_key)
        if skipped:
            logger.info("memory received notice: the thread %s could not be loaded", slot_key)
            return {"outcome": "chat_not_loaded", "chat": slot_key, "detail": skipped}
    slot = slot_for_session(state, slot_key)
    if slot is None:
        return {"outcome": "no_chat_slot", "chat": slot_key}
    try:
        # A restored sidebar row reads its transcript on first access: read it off
        # the event loop, then append only if the chat still holds that slot.
        if getattr(slot, "window_pending", False) is True:
            from kiro_crew.dashboard.state import load_window_off_loop

            await load_window_off_loop(slot)
            if slot_for_session(state, slot_key) is not slot:
                return {"outcome": "chat_replaced", "chat": slot_key}
        slot.append(
            "assistant",
            notice_text(sender, counts),
            "msg msg-a",
            meta={"kind": NOTICE_KIND, NOTICE_KIND: payload},
        )
    except Exception as exc:  # noqa: BLE001 -- the copy is committed; only the row is lost
        logger.debug("memory received notice append failed", exc_info=True)
        return {"outcome": "append_failed", "chat": slot_key, "detail": type(exc).__name__}
    return {"outcome": "posted", "chat": slot_key, "slot": str(getattr(slot, "key", ""))}


async def record_on_card(state: Any, note: dict, job: dict, told: dict[str, str]) -> None:
    """Keep the copy's end and the notice's outcome on the card that started it.

    Data only, under the card's ``result``, so ``get_change_status`` reads it; the
    dashboard draws nothing from it. Flushed before it returns: the note is
    already marked told, so an entry lost to a restart would never come back. A
    card gone from the store records nothing.
    """
    from kiro_crew.dashboard.change_cards import CardError, card_store_for

    try:
        store = card_store_for(state)
        # After a restart the copy can end before anything loaded the store: load
        # it off the event loop first, so the write below never reads disk on it.
        await store.warm()
        store.add_result_data(
            str(note.get("card_id") or ""),
            "receiver_notice",
            {**told, "job_phase": str(job.get("phase") or ""), **_counts(job)},
        )
        await store.flush()
    except (CardError, AttributeError, TypeError, OSError):
        logger.debug("memory send notice outcome not recorded", exc_info=True)


def take_unreported(slot_key: str) -> tuple[list[dict[str, Any]], int]:
    """The sets *slot_key*'s bot has not heard of yet, and how many more were dropped
    unread; marks them all heard."""
    with _lock:
        entry = _pending.pop(slot_key, None)
    if entry is None:
        return [], 0
    return entry["sets"], int(entry["dropped"])
