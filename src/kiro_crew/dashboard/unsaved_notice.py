"""Say so when a chat opened from an old file name cannot save new messages.

A tab saves to ``dashboard_<tab name>.jsonl``. An earlier version could store a chat as
``dashboard_dashboard_<name>.jsonl``, or under letters a tab name does not keep
(``dashboard_café.jsonl`` opens as the tab ``caf-``). Such a chat is read from its file, but
the save guard finds no file at the tab's own name, takes the chat for a deleted one and
drops the rows. Nothing here changes a file.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import ResumeOutcome
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot
    from kiro_crew.history import ConversationLog

logger = logging.getLogger(__name__)

#: The wait before a failed read is tried again.
_REREAD_SECS = 0.05


def saves_elsewhere(slot: _ChatSlot, history_key: str) -> bool:
    """Whether *slot* saves to another file than the one *history_key* names. String work
    only, so a chat under its own name costs no read."""
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.history import transcript_stem

    return transcript_stem(slot_history_key(slot)) != transcript_stem(history_key)


def _save_is_refused(log: ConversationLog, slot: _ChatSlot) -> bool:
    """What the save guard answers for *slot* now. MAY BLOCK: it reads the disk.

    Raises ``OSError`` as the guard does. A save that meets it is tried again, so it is
    not a lost one.
    """
    from kiro_crew.dashboard.chat_utils import slot_history_key
    from kiro_crew.dashboard.slot_persistence import write_guards

    key = slot_history_key(slot)
    meta, readable, corrupt = write_guards.read_line_for_save(log, slot, key)
    return write_guards.delete_won(
        slot,
        log._path(key),
        meta,
        meta_readable=readable,
        line_corrupt=corrupt,
        history_key=key,
        conv_log=log,
    )


async def _ask_twice(
    log: ConversationLog, slot: _ChatSlot, read: Callable[..., Awaitable[bool]]
) -> bool:
    """:func:`_save_is_refused` off the loop, asked again once after a failed read. Not after
    one whose time ran out: each of those counts toward giving up the whole start."""
    from kiro_crew.history_patience import FolderNotAnswering, NoAnswer

    try:
        return await read(_save_is_refused, log, slot)
    except (NoAnswer, FolderNotAnswering):
        raise
    except OSError:
        await asyncio.sleep(_REREAD_SECS)
        return await read(_save_is_refused, log, slot)


def row_index(slot: _ChatSlot) -> int:
    """Where the row is in *slot*'s window; the window's length when it has none."""
    from kiro_crew.dashboard import gateway_notice as gn

    tokens = (gn.GATEWAY_NOTICE_CHAT_NOT_SAVED, gn.GATEWAY_NOTICE_BOT_CHAT_NOT_SAVED)
    rows = slot.messages
    told = (i for i, row in enumerate(rows) if (row.get("meta") or {}).get("notice") in tokens)
    return next(told, len(rows))


def _add_row(slot: _ChatSlot) -> bool:
    """Append the row to *slot* unless it is there. Needs the slot's rows in memory."""
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.slot_ownership import is_member_thread

    if row_index(slot) < len(slot.messages):
        return False
    bot = is_member_thread(slot)
    token = gn.GATEWAY_NOTICE_BOT_CHAT_NOT_SAVED if bot else gn.GATEWAY_NOTICE_CHAT_NOT_SAVED
    # Nobody wrote in the chat, so the row takes the time of the row before it, or none, and
    # is not sent live: a newer time or a live row would mark the chat unread at each start.
    last_ts = slot.messages[-1].get("ts", "") if slot.messages else ""
    clean, all_saved = not slot._dirty, slot._disk_window_len == len(slot.messages)
    row = slot.append(
        "notice",
        gn.GATEWAY_BOT_CHAT_NOT_SAVED_TEXT if bot else gn.GATEWAY_CHAT_NOT_SAVED_TEXT,
        "msg msg-info",
        ts=last_ts,
        broadcast=False,
        meta=gn.gateway_notice_meta(token),
    )
    row["ts"] = last_ts  # ``append`` stamps the time now when it gets none
    # Only this row leaves the queue: a turn may have started since the build.
    slot._pending[:] = [queued for queued in slot._pending if queued is not row]
    # Nor is the row owed to disk: each open makes it again. Counted as unsaved, it would
    # fail a close that a new message interrupts, though nothing the person wrote is lost.
    if all_saved:
        slot._resumed_count = slot._disk_window_len = len(slot.messages)
    if clean:
        slot._dirty = False
    return True


def waits_for_rows(slot: _ChatSlot) -> bool:
    """Whether the row comes with *slot*'s window load, so a page read from disk lacks it."""
    return getattr(slot._lazy_window, "after_load", None) is _add_row


async def note(
    state: DashboardState,
    slot: _ChatSlot | None,
    history_key: str,
    *,
    read: Callable[..., Awaitable[bool]] = asyncio.to_thread,
) -> bool:
    """Add the row to *slot*, just filled from *history_key*, when it is true and not there.

    A tab whose rows still wait on disk gets it when they load, so the start reads none of
    them. Never raises: the chat opens without the row when the question has no answer.
    *read* runs the disk reads off the loop; the start passes its own, which has a time limit.
    """
    from kiro_crew.dashboard.relay_archive import is_cron_run_read_only, is_relay_archive

    log = state.conversation_log
    if slot is None or log is None or not history_key:
        return False
    if not saves_elsewhere(slot, history_key):
        return False
    if is_cron_run_read_only(slot) or is_relay_archive(slot):
        return False  # a read-only chat takes no new message, so it has none to lose
    if not slot._disk_meta_created_at and slot.memory_mode == "persistent":
        # The first turn writes the plain file's metadata line (``bind_session_execution``),
        # and the guard, with no creation time to compare, then lets every save through.
        return False
    try:
        refused = await _ask_twice(log, slot, read)
    except Exception:
        logger.warning("Cannot tell whether chat %s can be saved", slot.key, exc_info=True)
        return False
    if not refused or state._slots.get(slot.key) is not slot:
        return False
    from kiro_crew.dashboard.state import _LAZY_WINDOW_LOCK

    with _LAZY_WINDOW_LOCK:  # a load on another thread ends before or sees the row
        pending: Any = slot._lazy_window
        if pending is not None:
            pending.after_load = _add_row
            return False
    return _add_row(slot)


async def after_reopen(
    state: DashboardState, outcome: ResumeOutcome, history_key: str | None
) -> ResumeOutcome:
    """*outcome* with the row counted, when the reopen built a slot that needs one."""
    if outcome.refusal is not None or outcome.already_live:
        return outcome
    noted = await note(state, outcome.slot, history_key or "")
    return outcome._replace(total=outcome.total + 1) if noted else outcome
