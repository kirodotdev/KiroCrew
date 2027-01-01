"""The bell note about a wake-up whose chat is not open: which chat or reminder waits, and
since when. One note per wake-up, also across a gateway restart: the wake-up each chat was
told about is kept in :data:`FILE_NAME` beside the schedules' store while anything waits for
that chat, so the file holds no more chats than the store does.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import replace
from datetime import datetime
from typing import Any

from kiro_crew.channel_host import chat_gone
from kiro_crew.notifications.bus import (
    NotificationPayload,
    NotificationValidationError,
    payload_from_legacy,
)
from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import Conversation

logger = logging.getLogger(__name__)

FILE_NAME = "told.json"
#: How much of a reminder's text a note shows.
_TEXT_MAX = 120
#: What follows a wake-up's id in :data:`FILE_NAME` once a note said that its Bot is deleted.
_BOT_DELETED = "bot-deleted"


class WakeNotes:
    """What the closed chats of one gateway were told."""

    def __init__(self) -> None:
        #: Chat inbox -> the id of the wake-up it was told about. None until it was read.
        self._told: dict[str, str] | None = None
        #: Whether the file is behind :attr:`_told`; the next look at the chat writes it.
        self._unsaved = False
        self._lock = asyncio.Lock()

    async def tell(
        self,
        state: Any,
        chat: Conversation,
        wake_id: str,
        *,
        due: float,
        said: str,
        bot_deleted: bool = False,
    ) -> bool:
        """Raise the note about the wake-up *wake_id* of *chat*, unless it was raised. *said*
        is the reminder's text, or "" when *chat*'s own agent did not write it. False for a
        note that could not be stored, which counts as not raised: the reader's next look
        tries again. *bot_deleted* is another note, in place of one that said it waits."""
        mark = f"{wake_id} {_BOT_DELETED}" if bot_deleted else wake_id
        async with self._lock:
            told = await self._read()
            if told.get(chat.inbox) != mark:
                note = await asyncio.to_thread(_note, state, chat, wake_id, due, said, bot_deleted)
                if note is not None and not await _push(state, note):
                    return False
                told[chat.inbox] = mark
                self._unsaved = True
            await self._write()
            return True

    async def forget(self, chat: Conversation) -> None:
        """Nothing waits for *chat* any more."""
        async with self._lock:
            if (await self._read()).pop(chat.inbox, None) is not None:
                self._unsaved = True
            await self._write()

    async def _read(self) -> dict[str, str]:
        if self._told is None:
            self._told = await asyncio.to_thread(_load)
        return self._told

    async def _write(self) -> None:
        if not self._unsaved:
            return
        try:
            await asyncio.to_thread(_save, dict(self._told or {}))
        except OSError:
            logger.warning("chat wakes: could not save %s; the next look tries again", FILE_NAME)
        else:
            self._unsaved = False


async def _push(state: Any, note: NotificationPayload) -> bool:
    """Whether *note* needs no other try. One the bell refuses never passes, and must not
    fail the wake-up it is about."""
    try:
        state.notification_bus.push(note)
    except NotificationValidationError:
        logger.warning("chat wakes: the bell refused a note", exc_info=True)
        return True
    # Read before any await: a later note replaces the state-wide future.
    stored = getattr(state, "last_notification_persist", None)
    return stored is None or bool(await stored)


def _note(
    state: Any, chat: Conversation, wake_id: str, due: float, said: str, bot_deleted: bool
) -> NotificationPayload | None:
    """The note's words and links. None when there is nothing to say. Blocking."""
    from kiro_crew.cron_service.schedule import get_local_tz
    from kiro_crew.history_derivation import is_incognito_transcript
    from kiro_crew.history_files import transcript_stem
    from kiro_crew.row_cut import cut_text

    text = " ".join(said.split())
    if len(text) > _TEXT_MAX:
        text = cut_text(text, _TEXT_MAX).rstrip() + "…"
    # The dashboard writes the time in the reader's own zone and language; this one is for
    # what shows the stored text.
    when = datetime.fromtimestamp(due, get_local_tz()[1]).strftime("%Y-%m-%d %H:%M %Z")
    params: dict[str, Any] = {"due": due, **({"text": text} if text else {})}
    meta: dict[str, Any] = {}
    saved = chat_gone.saved_meta(state, chat)
    if bot_deleted:
        if not text:
            return None  # An event the deleted Bot subscribed to: nobody waits for it.
        title = "Canceled because its bot was deleted"
        body = f"“{text}” was due {when}. If you still need this, ask another bot."
        copy = "wake_bot_deleted"
    elif chat_gone.is_deleted(state, chat):
        if not text:
            return None  # An event the deleted chat subscribed to: nobody waits for it.
        title = "Canceled because its chat was deleted"
        body = f"“{text}” was due {when}. If you still need this, ask in another chat."
        copy = "wake_chat_deleted"
    else:
        name = str(saved.get("title") or "").strip()
        if name:
            params["chat"] = name
        title = f"Open “{name}” to continue" if name else "Open the chat to continue"
        body = (
            f"“{text}” was due {when}. The agent will start on it when you open the chat."
            if text
            else f"This chat was due to continue {when}. The agent will start when you open it."
        )
        copy = "wake_waits" + ("_named" if name else "") + ("" if text else "_event")
        meta["slot"] = chat.tab
        # A tab not named after its transcript (a Task Runner result) opens by this key. A
        # channel tab with no channel session runs on a dashboard one, which names another
        # file, so only a key of this chat's own transcript is taken.
        key = chat_wakes.closed_chat_session_key(state, chat)
        own = key and transcript_stem(key) == chat.history
        meta["history_key"] = key if own else chat.history
    i18n = {"id": copy, "params": params}
    return replace(
        payload_from_legacy("agent", title, body, meta, i18n=i18n),
        # One note per wake-up, also when a try is repeated.
        key=f"wake:{wake_id[:200]}",
        # An export leaves the note out unless the saved chat shows that it is no Incognito
        # or Temporary one: a closed chat has no tab to ask, a deleted one nothing at all.
        restricted=not saved or is_incognito_transcript(saved.get("memory_mode")),
    )


def _load() -> dict[str, str]:
    """Blocking. Anything unreadable is nothing told."""
    try:
        data = json.loads((chat_wakes.store_dir() / FILE_NAME).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        logger.warning("chat wakes: %s is unreadable; a note may repeat", FILE_NAME)
        return {}
    if not isinstance(data, dict):
        return {}
    return {inbox: wake for inbox, wake in data.items() if isinstance(wake, str)}


def _save(told: dict[str, str]) -> None:
    """Blocking."""
    from kiro_crew.atomic_write import atomic_write

    path = chat_wakes.store_dir() / FILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(told, ensure_ascii=False), restrict_to_owner=True)
