"""The bell note about a wake-up whose chat is not open: which chat or reminder waits, and
since when. One note per wake-up, also across a gateway restart: the last wake-up each chat
was told about is kept in :data:`FILE_NAME` beside the schedules' store.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime
from typing import Any

from kiro_crew.scheduling import chat_wakes
from kiro_crew.scheduling.chat_wakes import Conversation

logger = logging.getLogger(__name__)

FILE_NAME = "told.json"
#: How many chats the file remembers, the ones told last.
CHATS_MAX = 1000
#: How much of a reminder's text a note shows.
_TEXT_MAX = 120


class WakeNotes:
    """What the closed chats of one gateway were told."""

    def __init__(self) -> None:
        #: Chat inbox -> the id of the wake-up it was told about. None until it was read.
        self._told: dict[str, str] | None = None
        self._lock = asyncio.Lock()

    async def tell(
        self, state: Any, chat: Conversation, wake_id: str, *, due: float, said: str
    ) -> None:
        """Raise the note about the wake-up *wake_id* of *chat*, unless it was raised. *said*
        is the reminder's text, or "" when *chat*'s own agent did not write it."""
        async with self._lock:
            if self._told is None:
                self._told = await asyncio.to_thread(_load)
            if self._told.get(chat.inbox) == wake_id:
                return
            self._told.pop(chat.inbox, None)
            self._told[chat.inbox] = wake_id
            while len(self._told) > CHATS_MAX:
                self._told.pop(next(iter(self._told)))
            note = await asyncio.to_thread(_note, state, chat, due, said)
            if note is not None:
                state.notify("agent", note.pop("title"), note.pop("body"), **note)
            try:
                await asyncio.to_thread(_save, dict(self._told))
            except OSError:
                logger.warning(
                    "chat wakes: could not save %s; a restart may repeat a note", FILE_NAME
                )


def _note(state: Any, chat: Conversation, due: float, said: str) -> dict[str, Any] | None:
    """The note's words and links. None when there is nothing to say. Blocking."""
    from kiro_crew.cron_service.schedule import get_local_tz
    from kiro_crew.row_cut import cut_text

    text = " ".join(said.split())
    if len(text) > _TEXT_MAX:
        text = cut_text(text, _TEXT_MAX).rstrip() + "…"
    # The dashboard writes the time in the reader's own zone and language; this one is for
    # what shows the stored text.
    when = datetime.fromtimestamp(due, get_local_tz()[1]).strftime("%Y-%m-%d %H:%M %Z")
    params: dict[str, Any] = {"due": due, **({"text": text} if text else {})}
    if chat_wakes.is_deleted(state, chat):
        if not text:
            return None  # An event the deleted chat subscribed to: nobody waits for it.
        return {
            "title": "Wake-up of a deleted chat",
            "body": f"“{text}” was due {when}. Its chat is deleted, so it cannot come.",
            "i18n": {"id": "wake_chat_deleted", "params": params},
        }
    name = chat_wakes.title_of(state, chat)
    if name:
        params["chat"] = name
    return {
        "title": f"Wake-up waiting in “{name}”" if name else "Wake-up waiting in a closed chat",
        "body": (f"“{text}” was due {when}." if text else f"It was due {when}.")
        + " It comes when you open the chat.",
        "meta": {"slot": chat.tab},
        "i18n": {
            "id": "wake_waits" + ("_named" if name else "") + ("" if text else "_event"),
            "params": params,
        },
    }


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
