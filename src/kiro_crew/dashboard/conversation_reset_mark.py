"""The hidden transcript row a landed conversation discard leaves, so later replays stop there."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)


class ConversationResetMark:
    """The hidden row that ends every later replay of a dropped conversation's transcript.

    The discard's skip-replay mark is spent by the next cold start, so without a
    durable boundary a later one (a context-cap trim, a restart) would hand the
    dropped conversation back. :meth:`stage` is the discard's ``on_discarded``:
    it runs in the lock hold that pops the session, so the row lands in the
    slot's window before any successor turn's rows. :meth:`persist` then saves
    it. The row names the dropped session, and only that session's replay stops
    at it. A slot whose window is not that session's transcript (rebound, or an
    unbound channel tab) gets no row; such a discard keeps only the one-time
    skip-replay mark, as before this row existed.
    """

    def __init__(self, slot: _ChatSlot, key: str) -> None:
        self._slot = slot
        self._key = key
        self._staged = False

    @staticmethod
    async def prepare(state: DashboardState, slot: _ChatSlot, key: str) -> None:
        """Read off the loop what :meth:`stage` needs, since it must not read disk.

        The restored tab's window, and *key*'s newest row on disk: another writer
        (a channel turn, a cron) may have stamped rows the window never saw, and
        the row must sort after them.
        """
        from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key
        from kiro_crew.dashboard.state import load_window_off_loop

        await load_window_off_loop(slot)
        log = getattr(state, "conversation_log", None)
        if log is None or effective_session_key(slot) != key or slot_history_key(slot) != key:
            return  # another transcript's stamp must not move this window's floor
        try:
            tail = await asyncio.to_thread(log.last_row_ts, key)
        except Exception:  # an unreadable tail only loses the ordering hint
            logger.debug("Could not read the transcript tail of %s", key, exc_info=True)
            return
        # Re-read after the await: the slot may have been rebound meanwhile.
        if isinstance(tail, str) and effective_session_key(slot) == key:
            if slot_history_key(slot) == key:
                slot.note_disk_tail(tail)

    def stage(self) -> None:
        from kiro_crew.clear_command import (
            CONVERSATION_RESET_KIND,
            CONVERSATION_RESET_ROLE,
            CONVERSATION_RESET_SESSION,
        )
        from kiro_crew.dashboard.chat_utils import effective_session_key, slot_history_key

        slot, key = self._slot, self._key
        if slot.window_pending is True:
            return
        if effective_session_key(slot) != key or slot_history_key(slot) != key:
            return
        slot.append(
            CONVERSATION_RESET_ROLE,
            "",
            broadcast=False,
            meta={"kind": CONVERSATION_RESET_KIND, CONVERSATION_RESET_SESSION: key},
        )
        self._staged = True

    async def persist(self, state: DashboardState) -> bool:
        """Whether the staged write landed or no row was needed. Retry failures at flush."""
        from kiro_crew.dashboard.chat_persistence import save_slot_off_loop

        if not self._staged:
            return True
        try:
            if state.conversation_log is not None and await save_slot_off_loop(
                state, self._slot, rows_only=True, best_effort=False
            ):
                return True
        except Exception:
            logger.warning(
                "Failed to mark the conversation reset for slot %s", self._slot.key, exc_info=True
            )
        self._slot._dirty = True
        return False
