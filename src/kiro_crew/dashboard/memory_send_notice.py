"""Telling a bot that a ``memory.send`` card put memories in its memory.

When the copy job a card's Send started ends (:mod:`kiro_crew.dashboard.memory_copy_scheduler`),
the receiving bot's own chat gets one ``card`` row (``chat_cards.memory_received_row``,
drawn as one quiet line), and its next turn gets one block of reference data. Both are built from the job's counts and two names only: who sent
the set (a bot's display name, or nothing for an ordinary chat on Global memory) and
the receiving bot. No memory text is in either, so nothing the sender wrote can reach
the receiver as an instruction; the copies themselves are recalled the way every
memory is.

A thread that is not loaded (after a restart, an idle sweep or a ✕) is loaded
from its transcript first, the way a goal check-in loads it, so the row lands
there. Nothing here starts a turn. The block waits in this gateway process until the bot's
next turn, the way change-card outcomes do; a gateway that restarts first loses the
block, and the row in the chat stays.

Both stay true after the send. The block is checked when it is delivered
(:func:`take_live`): it names only the copies still in the bot's memory as the job
wrote them, and a set none of whose copies are left is dropped. An Undo that
starts takes the job's set back at once (:func:`forget_job`), and an Undo that
leaves none of the copies hides the line (:func:`hide_line_after_undo`).
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import OrderedDict
from typing import Any

logger = logging.getLogger(__name__)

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


def _arrived(counts: dict[str, int]) -> int:
    """What arrived: only the rows this send added to the bot's memory.

    Rows the bot already had (``existing``) and rows it keeps its own value for or
    had deleted (``kept_own``) were not copied, so they did not arrive.
    """
    return counts["copied"]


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
    """Tell ``note["to"]`` once: a line in its chat and a block for its next turn.

    Returns what happened as data, ``{"outcome": "posted", "chat": <key>}`` or the
    reason no row was written, for the card's result (``get_change_status``).
    """
    from kiro_crew.dashboard import chat_cards
    from kiro_crew.shared_crew.memory_changes import slot_for_session

    counts = _counts(job)
    if not _arrived(counts):
        return {"outcome": "nothing_added", "to": str(note.get("to") or "")}
    slot_key = await asyncio.to_thread(_thread_slot_key, str(note.get("to") or ""))
    if not slot_key:
        return {"outcome": "no_bound_chat", "to": str(note.get("to") or "")}
    from kiro_crew.context_blocks import _card_text

    # One line, brackets defused: the same guard the receiver's block applies.
    sender = _card_text(await asyncio.to_thread(_sender_label, str(note.get("sender") or "")))
    # The job the set came from: an Undo of it takes the set back (``forget_job``),
    # and delivery counts its copies again (``take_live``).
    payload = {
        "sender": sender,
        **counts,
        "job": _job_key(job.get("target_store"), job.get("job_id")),
        "store": str(job.get("target_store") or ""),
        "job_id": str(job.get("job_id") or ""),
    }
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
        content, meta = chat_cards.memory_received_row(slot_key, sender, _arrived(counts))
        slot.append(chat_cards.ROLE_CARD, content, "msg msg-card", meta=meta)
        row_id = str(meta["card"]["id"])
    except Exception as exc:  # noqa: BLE001 -- the copy is committed; only the row is lost
        logger.debug("memory received notice append failed", exc_info=True)
        return {"outcome": "append_failed", "chat": slot_key, "detail": type(exc).__name__}
    # ``row``: the line's id, so an Undo that leaves none of the copies can hide it.
    return {
        "outcome": "posted",
        "chat": slot_key,
        "slot": str(getattr(slot, "key", "")),
        "row": row_id,
    }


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


def _job_key(store: Any, job_id: Any) -> str:
    return f"{store or ''}:{job_id or ''}"


def forget_job(store: str, job_id: str) -> None:
    """Take back the unheard set a copy job queued, once its Undo has started.

    The bot has not been told yet, and the copies are on their way out, so its next
    turn must not hear that they are in its memory. The line in its chat stays: it
    said what arrived, which was true.
    """
    key = _job_key(store, job_id)
    with _lock:
        for entry in _pending.values():
            entry["sets"] = [held for held in entry["sets"] if held.get("job") != key]


def take_unreported(slot_key: str) -> tuple[list[dict[str, Any]], int]:
    """The sets *slot_key*'s bot has not heard of yet, and how many more were dropped
    unread; marks them all heard."""
    with _lock:
        entry = _pending.pop(slot_key, None)
    if entry is None:
        return [], 0
    return entry["sets"], int(entry["dropped"])


async def _tier(state: Any, store: str) -> Any:
    from kiro_crew.dashboard.handlers._shared import vector_memory_for_store
    from kiro_crew.memory_stores import named_store_or_empty

    return await vector_memory_for_store(state, named_store_or_empty(store))


async def take_live(state: Any, slot_key: str) -> tuple[list[dict[str, Any]], int]:
    """:func:`take_unreported`, with each set's added count read again now.

    The block was queued when the copy ended and is delivered at the bot's next
    turn; in between an undo, a delete or an edit can take copies away. Each set
    says how many of its job's copies are in the bot's memory now as the job wrote
    them (``memory_copy_job.live_copies``), and a set with none left is dropped. A
    set whose copies cannot be read is dropped too: the block never says a memory
    is there that may not be.
    """
    from kiro_crew import memory_copy_job as jobs

    sets, dropped = take_unreported(slot_key)
    live: list[dict[str, Any]] = []
    for held in sets:
        try:
            tier = await _tier(state, str(held.get("store") or ""))
            left = (
                0
                if tier is None
                else await asyncio.to_thread(jobs.live_copies, tier, str(held.get("job_id") or ""))
            )
        except Exception:  # noqa: BLE001 -- unread is not told
            logger.debug("memory received set dropped: its copies could not be read", exc_info=True)
            continue
        if left > 0:
            live.append({**held, "copied": min(left, int(held.get("copied") or 0))})
    return live, dropped


async def hide_line_after_undo(state: Any, tier: Any, job: dict) -> None:
    """Hide the received line of *job*'s send once an Undo has left none of its copies.

    The line said "N memories arrived"; with every one of them gone it would say
    something untrue. It is hidden in place (``chat_cards.hide_received_row``), found
    through the card that started the send (``result.receiver_notice``). While any
    of the job's copies is still there, edited since or not, the line stays: after
    an Undo that kept a copy the receiver edited, or one that stopped before it
    reached them all. Never raises.
    """
    from kiro_crew import memory_copy_job as jobs
    from kiro_crew.dashboard import chat_cards
    from kiro_crew.dashboard.change_cards import card_store_for
    from kiro_crew.shared_crew.memory_changes import slot_for_session

    try:
        job_id = str(job.get("job_id") or "")
        card_id = await asyncio.to_thread(jobs.note_card, tier, job_id)
        if not card_id:
            return
        if await asyncio.to_thread(jobs.live_copies, tier, job_id, as_written=False) > 0:
            return
        store = card_store_for(state)
        await store.warm()
        card = store.get(card_id) or {}
        told = (card.get("result") or {}).get("receiver_notice") or {}
        chat, row = str(told.get("chat") or ""), str(told.get("row") or "")
        if told.get("outcome") != "posted" or not chat or not row:
            return
        if slot_for_session(state, chat) is None:
            from kiro_crew.dashboard.goal_reminder import _load_thread

            if await _load_thread(state, chat):
                return
        slot = slot_for_session(state, chat)
        if slot is None:
            return
        if getattr(slot, "window_pending", False) is True:
            from kiro_crew.dashboard.state import load_window_off_loop

            await load_window_off_loop(slot)
            if slot_for_session(state, chat) is not slot:
                return
        chat_cards.hide_received_row(state, slot, row)
    except Exception:  # noqa: BLE001 -- the undo is committed; only the line stays
        logger.debug("received line not hidden after an undo", exc_info=True)


#: A stop that leaves the receiver with no store an Undo can write: the card
#: withdraws its Undo instead of offering one that is refused.
_UNDO_GONE_REASONS = frozenset({"bot_deleted"})

#: The phases of a job whose current run is an undo.
_UNDO_PHASES = frozenset({"undoing", "undone", "undo_ended"})


def send_end(job: dict) -> dict | None:
    """How the end of a send's job settles its card (``CardStore.settle_send_end``).

    *job* is a finished job's row: its phase, failed rows, reason, undo counts,
    run and the store's copy epoch (``memory_copy_job.ended_sends`` or the
    scheduler's header). ``None`` for a job that has not finished. The outcome is
    data the dashboard and the proposing agent's block word: ``{"failed", "reason"}``
    for a copy that ended short, ``{"undo_left", "reason"}`` for an undo that
    stopped before it reached every copy, and ``None`` for a clean end. Undo is
    re-armed on the job's current run and epoch (a restore gives the store a new
    epoch), or withdrawn when the receiver's store is gone.
    """
    from kiro_crew import memory_copy_job as jobs

    phase = job.get("phase")
    reason = job.get("reason") or None
    rearm = (
        None
        if reason in _UNDO_GONE_REASONS
        else {"run": job.get("run"), "epoch": str(job.get("store_epoch") or "")}
    )
    if phase in ("done", "ended"):
        failed = int(job.get("failed") or 0)
        short = failed > 0 or reason is not None
        return {
            "edge": "copy",
            "outcome": {"failed": failed, "reason": reason} if short else None,
            "rearm": rearm,
        }
    if phase in ("undone", "undo_ended"):
        left = jobs.undo_left(job)
        return {
            "edge": "undo",
            "run": job.get("run"),
            "outcome": {"undo_left": left, "reason": reason} if left > 0 else None,
            "rearm": rearm,
        }
    return None


async def settle_own_end(store: Any, rec: dict) -> None:
    """A send's press settles its job's end right after its own accepted write.

    An end the scheduler reached while the press was in flight did not move the
    card (``CardStore.settle_send_end`` waits for the press), so the press reads
    that end itself, the way discovery would, before the card is published. A
    job that has not ended changes nothing; the scheduler's end write does it
    later. Never raises.
    """
    from kiro_crew import change_card_catalog as catalog

    if rec.get("kind") != catalog.KIND_MEMORY_SEND:
        return
    undo = (rec.get("plan") or {}).get("undo") or []
    body = undo[0].get("body") if undo and isinstance(undo[0], dict) else None
    if not isinstance(body, dict) or not body.get("job_id") or not body.get("store"):
        return
    from kiro_crew.dashboard import memory_copy_scheduler as scheduler
    from kiro_crew.dashboard.change_cards import STATUS_UNDONE

    target, job_id = str(body["store"]), str(body["job_id"])
    try:
        if rec.get("status") == STATUS_UNDONE:
            head = await asyncio.to_thread(scheduler.send_header, target, job_id)
            if head is not None and head.get("phase") in _UNDO_PHASES:
                # This Undo started the job's current run: an end of an earlier
                # run read late (a Memory-page Undo, a run from before a restore)
                # says nothing about it, and this run's own end is let through.
                store.fence_undo_run(rec["id"], int(head["run"]) - 1)
        job = await asyncio.to_thread(scheduler.ended_send, target, job_id)
        end = send_end(job) if job is not None else None
        if end is not None:
            store.settle_send_end(rec["id"], end)
    except Exception:  # noqa: BLE001 -- discovery settles it on its next pass
        logger.debug("memory send card not settled from its own press", exc_info=True)


async def settle_card_from_job_end(state: Any, card_id: str, job: dict) -> None:
    """Settle a send's card from its job's END, for copy and for undo alike.

    The one place a ``memory.send`` card learns how its copy or its undo ended:
    the scheduler calls it when it ends a job itself, and each discovery pass
    calls it for every finished job a card started, whatever ended it. The card
    then says only what is true at that end (``send_end``), and every open
    dashboard and the card's conversation row learn the new status through the
    same publish a route's change goes through. Never raises.
    """
    from kiro_crew.dashboard.change_cards import CardError, card_store_for

    end = send_end(job)
    if not card_id or end is None:
        return
    try:
        store = card_store_for(state)
        await store.warm()
        rec = store.get(card_id)
        before = store.snapshot(rec)
        moved = store.settle_send_end(card_id, end)
        if moved is None:
            return
        # Saved before anyone is told: when the save fails the card is put back
        # to what disk holds, and the next discovery pass settles it again.
        try:
            await store.flush(strict=True)
        except CardError:
            store.restore(rec, before)
            logger.warning("memory send card %s not saved; its job's end is settled later", card_id)
            return
        # The one publish every public card change passes: its row, the crew log
        # and the owners' ``card_update`` frames.
        from kiro_crew.dashboard.handlers.change_cards import _broadcast

        await _broadcast(state, moved)
    except Exception:  # noqa: BLE001 -- the job is committed; only the card's status stays
        logger.debug("memory send card not settled from its job's end", exc_info=True)
