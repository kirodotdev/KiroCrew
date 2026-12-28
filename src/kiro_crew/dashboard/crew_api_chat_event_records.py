"""What the gateway keeps of each dashboard chat's event stream, for
``GET /v1/crew/events?chat=``.

One file per chat under ``chat/`` in the ``crew-api-events`` member records, which no
sandbox can read or write, kept the way a conversation's stream is kept
(``crew_api_event_records``): one JSON line per event, numbered from 1, a gap line for
what could not be written, an open marker for this process's lifetime. The
stream of a chat exists only from the first time a caller opens it
(:meth:`ChatLog.create`); a chat whose stream was never opened has no file, and its
events are not written (``crew_api_chat_events``). The stream goes when the chat leaves
the chat list, and leaves beside it the gap line the chat's next stream starts with: a
chat reopened from History keeps its id, and a cursor kept from before the close is told
to resync.

A line names its chat by the file it is in: ``conversation`` and ``response`` are
``null``, and ``data`` holds the chat's crew-log turn number and ids and state words
only (:data:`DATA`), never a title, a message's text, a tool's name, input or output,
or a plan's items.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from kiro_crew import platform_compat
from kiro_crew.atomic_write import fsync_dir
from kiro_crew.dashboard.crew_api_chat_names import ID_PREFIX
from kiro_crew.dashboard.crew_api_event_records import (
    _FIELDS,
    _GAP,
    APPROVAL_DECIDED,
    APPROVAL_REQUESTED,
    EVENTS_KIND,
    MESSAGE_CREATED,
    QUESTION_REQUESTED,
    QUESTION_RESOLVED,
    TURN_COMPLETED,
    TURN_STARTED,
    EventLog,
    _highest_number_named,
    _is_int,
)
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK

logger = logging.getLogger(__name__)

#: The directory under the ``crew-api-events`` member records.
DIRECTORY: Final = "chat"
#: Beside a closed chat's removed stream: the gap line its next stream starts with.
_CLOSED: Final = ".closed"
TOOL_CALLED: Final = "tool.called"
TOOL_COMPLETED: Final = "tool.completed"
PLAN_UPDATED: Final = "plan.updated"
#: The event types a chat's stream holds.
TYPES: Final = (
    TURN_STARTED,
    MESSAGE_CREATED,
    TOOL_CALLED,
    TOOL_COMPLETED,
    PLAN_UPDATED,
    APPROVAL_REQUESTED,
    APPROVAL_DECIDED,
    QUESTION_REQUESTED,
    QUESTION_RESOLVED,
    TURN_COMPLETED,
)
#: The ``data`` keys each type must hold, and the ones it may hold besides.
DATA: Final = {
    TURN_STARTED: (frozenset({"turn"}), frozenset()),
    MESSAGE_CREATED: (frozenset({"turn", "role"}), frozenset()),
    TOOL_CALLED: (frozenset({"turn", "tool_call_id"}), frozenset()),
    TOOL_COMPLETED: (frozenset({"turn", "tool_call_id"}), frozenset()),
    PLAN_UPDATED: (frozenset({"completed", "total"}), frozenset({"turn"})),
    APPROVAL_REQUESTED: (frozenset({"turn", "approval_id"}), frozenset()),
    APPROVAL_DECIDED: (frozenset({"approval_id", "state"}), frozenset({"expired_reason"})),
    QUESTION_REQUESTED: (frozenset({"question_id", "kind"}), frozenset({"turn"})),
    QUESTION_RESOLVED: (
        frozenset({"question_id", "state"}),
        frozenset({"ended_reason", "turn"}),
    ),
    TURN_COMPLETED: (frozenset({"turn", "result"}), frozenset()),
}
_INTEGERS: Final = frozenset({"turn", "completed", "total"})
#: A chat id as ``crew_api_chat_rows.chat_id`` makes it.
_CHAT_ID: Final = re.compile(re.escape(ID_PREFIX) + r"[0-9a-f]{32}")


def is_chat_id(key: Any) -> bool:
    """Whether *key* is shaped as a chat list id."""
    return isinstance(key, str) and _CHAT_ID.fullmatch(key) is not None


def _key(key: str) -> str:
    if not is_chat_id(key):
        raise ValueError("no such chat stream")
    return key


def data_ok(kind: str, data: Any) -> bool:
    """Whether *data* is what an event of *kind* may hold."""
    if kind not in DATA or not isinstance(data, dict):
        return False
    must, may = DATA[kind]
    if not must <= set(data) <= must | may:
        return False
    for name, value in data.items():
        if name in _INTEGERS:
            if not _is_int(value):
                return False
        elif not isinstance(value, str) or not value:
            return False
    return True


def _checked(raw: Any, after: int) -> dict[str, Any]:
    """A stored line of a chat's stream, or ``ValueError``."""
    if isinstance(raw, dict) and set(raw) == {_GAP}:
        if not (_is_int(raw[_GAP]) and raw[_GAP] > after):
            raise ValueError("gap line has a wrong value")
        return raw
    if not isinstance(raw, dict) or set(raw) != _FIELDS:
        raise ValueError("event has the wrong fields")
    if not (
        _is_int(raw["seq"])
        and raw["seq"] > after
        and isinstance(raw["event_id"], str)
        and raw["event_id"].startswith("evt_")
        and raw["type"] in TYPES
        and raw["conversation"] is None
        and raw["response"] is None
        and _is_int(raw["created_at"])
        and data_ok(raw["type"], raw["data"])
    ):
        raise ValueError("event has a wrong value")
    return raw


@dataclass
class ChatLog(EventLog):
    """One gateway's chat streams, and the requests waiting on them.

    *directory* is given by a test; the gateway's own is ``chat/`` under the
    ``crew-api-events`` member records (:func:`gateway_chat_log`).
    """

    def _dir(self) -> Path:
        if self.directory is None:
            from kiro_crew import member_records

            self.directory = member_records.records_dir(EVENTS_KIND) / DIRECTORY
        return self.directory

    # Every file of a stream is named from its chat id, so no other key names a file.
    def _path(self, conversation_id: str) -> Path:
        return super()._path(_key(conversation_id))

    def _marker_path(self, conversation_id: str) -> Path:
        return super()._marker_path(_key(conversation_id))

    def _open_path(self, conversation_id: str) -> Path:
        return super()._open_path(_key(conversation_id))

    def _closed_path(self, chat: str) -> Path:
        return self._dir() / (_key(chat) + _CLOSED)

    def _believe(self, raw: Any, key: str, after: int) -> dict[str, Any]:
        return _checked(raw, after)

    def _is_key(self, stem: str) -> bool:
        return is_chat_id(stem)

    def _write(self, path: Path, text: str) -> None:
        # The ``crew-api-events`` directory above ``chat/`` may not exist yet: make it
        # owner-only too, as the conversation streams' own write does.
        records = path.parent.parent
        records.mkdir(parents=True, exist_ok=True)
        try:
            # Defence in depth only: the sandbox mask is the fence.
            platform_compat.restrict_dir_to_owner(records)
        except OSError:
            pass
        super()._write(path, text)
        # One directory deeper than a conversation's stream.
        fsync_dir(path.parent.parent.parent)

    def chats(self) -> set[str]:
        """The chats that have a stream file; a closed chat's gap line is none. Blocks;
        a missing directory has none. Other ``OSError`` failures propagate."""
        try:
            names = [entry.name for entry in os.scandir(self._dir())]
        except (FileNotFoundError, NotADirectoryError):
            return set()
        return {
            stem
            for stem, dot, suffix in (n.partition(".") for n in names)
            if dot and dot + suffix != _CLOSED and is_chat_id(stem)
        }

    def prepare(self, chat: str) -> None:
        """Hold *chat*'s open marker before any event can be queued, until a clean
        shutdown. A marker another process left means a loss. Blocks; never raises."""
        with RETENTION_LOCK:
            try:
                if chat not in self._promised and self._broken(chat):
                    self._break(chat)
                self._promise(chat)
            except (OSError, ValueError) as exc:
                logger.warning(
                    "Crew API chat stream %s has no open marker: %s",
                    chat,
                    type(exc).__name__,
                )

    def closed_cleanly(self, keep: frozenset[str] = frozenset()) -> None:
        """Remove this process's open markers after queued writes drained, except
        beside streams broken in memory only and the streams in *keep*, whose turn
        has not ended: its end, and an approval it waits on, are never written.
        Blocks; never raises."""
        with RETENTION_LOCK:
            for chat in list(self._promised):
                if chat in self._unmarked or chat in keep:
                    continue
                self._promised.discard(chat)
                try:
                    self._open_path(chat).unlink(missing_ok=True)
                except (OSError, ValueError) as exc:
                    logger.warning(
                        "Crew API chat stream marker of %s could not be removed: %s",
                        chat,
                        type(exc).__name__,
                    )

    def _stream_present(self, chat: str) -> bool:
        try:
            os.stat(self._path(chat))
        except (FileNotFoundError, NotADirectoryError):
            return False
        return True

    def create(self, chat: str) -> None:
        """Start *chat*'s stream unless it has one: empty, or with the gap line a close
        left (:meth:`remove`), whose file then goes; one that cannot be removed stays.
        Blocks. Raises the ``OSError`` of a file that could not be read or written, and
        ``ValueError`` for a key that names no chat."""
        path = self._path(chat)
        with RETENTION_LOCK:
            if not self._stream_present(chat):
                closed = self._closed_path(chat)
                try:
                    start = _highest_number_named(closed)
                except FileNotFoundError:
                    start = 0
                if start:
                    self._store(chat, [{_GAP: start}])
                else:
                    self._write(path, "")
                    self._ends[chat] = (0, 0)
                try:
                    # Read only while the stream is missing; the next close writes it again.
                    closed.unlink(missing_ok=True)
                except OSError as exc:
                    logger.warning(
                        "Crew API chat stream gap line file of %s could not be removed: %s",
                        chat,
                        type(exc).__name__,
                    )
            self.prepare(chat)

    def remove(self, conversation_id: str) -> None:
        """Remove the chat's stream as :meth:`EventLog.remove` does. A stream file first
        gets beside it the gap line its next stream starts with, one above the highest
        number it names (1 for one that names none), so no cursor from it reads on in
        that stream. Raises the ``OSError`` of a file that could not be read, written or
        removed; the stream is kept, marked broken, when it could not be read or its gap
        line could not be written."""
        with RETENTION_LOCK:
            try:
                if self._stream_present(conversation_id):
                    newest = _highest_number_named(self._path(conversation_id))
                    text = json.dumps({_GAP: newest + 1}) + "\n"
                    self._write(self._closed_path(conversation_id), text)
            except OSError:
                self._break(conversation_id)
                raise
            super().remove(conversation_id)

    def lost(self, chat: str) -> None:
        """Mark *chat*'s stream broken, as :meth:`EventLog.lost` does, unless it was
        removed: a closed chat keeps no marker that a later stream of it would read as
        broken. Never raises."""
        with RETENTION_LOCK:
            try:
                if not self._stream_present(chat):
                    return
            except ValueError:
                return
            except OSError:
                pass
            super().lost(chat)

    def page(self, chat: str, since: int | None, limit: int) -> dict[str, Any] | None:
        """:meth:`events_after` for *chat*, or ``None`` once its stream was removed (the
        chat left the list), so a reader of an empty stream ends too. The check and the
        read hold one lock, so a removal comes before both or after both. Blocks."""
        with RETENTION_LOCK:
            if not self._stream_present(chat):
                return None
            return self.events_after(chat, since, limit)

    def put(self, chat: str, kind: str, /, **data: Any) -> bool:
        """Write one event to *chat*'s stream, then wake its readers; whether it was
        written. Never raises: an event that cannot be written leaves the stream
        broken. A chat with no stream file gets none."""
        if kind not in DATA or not data_ok(kind, data):
            logger.warning("Crew API chat event %s not written: its data is not allowed", kind)
            return False
        with RETENTION_LOCK:
            try:
                if not self._stream_present(chat):
                    return False
            except ValueError:
                return False
            except OSError:
                self._break(chat)
                self._wake(chat)
                return False
            written = self._put(
                chat,
                {
                    "event_id": "evt_" + uuid.uuid4().hex,
                    "type": kind,
                    "conversation": None,
                    "response": None,
                    "created_at": int(self.clock()),
                    "data": data,
                },
            )
        self._wake(chat)
        return written


_gateway: ChatLog | None = None
_gateway_lock = threading.Lock()


def gateway_chat_log() -> ChatLog:
    """The gateway's shared chat streams, with no filesystem work here.

    The directory is resolved lazily on first disk use in :meth:`ChatLog._dir`.
    """
    global _gateway
    with _gateway_lock:
        if _gateway is None:
            _gateway = ChatLog()
        return _gateway


__all__ = [
    "DATA",
    "PLAN_UPDATED",
    "TOOL_CALLED",
    "TOOL_COMPLETED",
    "TYPES",
    "ChatLog",
    "data_ok",
    "gateway_chat_log",
    "is_chat_id",
]
