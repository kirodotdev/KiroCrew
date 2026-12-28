"""What the gateway keeps of the instance stream, for ``GET /v1/crew/events`` with no
``conversation``.

The instance stream holds the events that belong to no conversation's own stream: a
conversation made or deleted, a grant revoked, a turn ended in a dashboard chat. It is
kept as one stream per reader, each numbered from 1 on its own, in the files of a
conversation's stream (``crew_api_event_records``): ``instance/<reader>.jsonl`` under
the ``crew-api-events`` member records, which no sandbox can read or write. A reader
is the machine owner (:data:`OWNER_STREAM`), who sees every instance event but a grant's
wake ends, or a grant (its ``grt_`` id), who sees only the events written to it. A grant's stream holds
the chat events, for the chats its chat list shows: ``chat.turn.completed``
(``crew_api_chat_turn_events``) and ``chat.created``, ``chat.updated``, ``chat.closed``
and ``chat.turn.started`` (``crew_api_chat_list_events``); and ``bot.turn.completed``, for the turns its own
wakes ran (``crew_api_bot_wake``), and ``response.<status>``, for the ends of its
``background: true`` turns (``crew_api_responses``). The owner's stream holds the owner's wakes' ends,
and the other events are written to the owner's stream only. Writing an event to each stream that may see it, each with its own ``seq``, is
what keeps a grant from learning from its numbers or its lines that another grant,
another grant's conversation or a chat it may not list exists.

An event holds ids only: a conversation's id, a grant's id, a chat's ``chat_`` id
with its turn number and result word, or the names of the row fields that changed and
its status word, or a Bot's name with the ref the waking app sent and a result word.
No title, metadata, model or app name, so no text a person wrote reaches the stream,
and no app text but its own ref reaches its own stream.

An instance event reports a change another record holds (a conversation record, the
local authorization record). The change is written first, and the event after it,
never for a change that was not written. An event that cannot be written leaves the
stream broken, as a conversation's stream is left, and the change stands. An OSError
escaping a change also breaks each affected stream: the record may already be on disk
without its event. ValueError and authorization refusals do not break the stream.
So that a
process that dies between the two does not forget the event, :meth:`InstanceLog.prepare`
puts the stream's open marker beside it before the change is written. The marker stays
for the rest of the process, not for one turn as a conversation stream's does, and
:meth:`InstanceLog.closed_cleanly` removes it at the gateway's shutdown. A process that
finds a marker it did not write takes the stream as broken. One gateway runs on a data
home at a time (``gateway_lock``), and only the gateway writes this stream (its routes
make the changes), so a marker it did not write is one a gateway that died left. A
change is made inside :meth:`InstanceLog.change`, and the shutdown step keeps the marker
while one is in flight, so a gateway that dies after that step and before the change's
event is written also leaves the stream broken. A change of the local authorization
record does not run inside it, because a revoke must not wait for a stream's write that
hangs: it counts itself as in flight the same way, and its event is written on a pool of
its own, which can be after the revoke has answered (``local_authorization_streams``).

Every point between a change being stored and its event being stored, for
``conversation.created`` (``ConversationStore.create``), ``conversation.deleted``
(``ConversationStore.delete``) and ``grant.revoked`` (``LocalAuthorization``'s owner
revoke, ``/oauth/revoke``, a code used twice and a rotated-out refresh token used
again, which all run ``_revocations``), and what a reader with an older cursor gets
when the process dies or the call raises there:

====================================================  ==================================
Point                                                 The stream then shows
====================================================  ==================================
``prepare`` wrote the open marker; the change has     a gap (the next process takes the
not started, or failed before writing anything        marker as a loss): a resync, no
                                                      change missed
the record file is replaced and synced; the process   a gap (the marker)
dies before ``announce``
a grant's record is replaced and its directory sync, a gap (``change`` or
or a conversation's unlink, raises ``OSError``        ``around_change`` catches the
                                                      ``OSError`` and marks the stream
                                                      lost), and the marker
a conversation record's directory sync fails          the event (the store logs the
                                                      failure; see the power-loss limit)
``prepare`` could not write the marker; the process   nothing: the limit below
dies after the change, before ``announce``
a grant's record is written; ``_LOCK`` is let go;     a gap (the marker)
the process dies before ``announce``
a grant's record is written while another write of a  the event once that write ends; a
stream hangs, and the revoke has answered             gap (the marker) when the process
                                                      dies or stops first
``announce`` writes the line and dies mid-write       a gap: the cut line is not read,
                                                      the marker stands
``announce`` cannot write the line                    a gap (``.gap`` file), or held in
                                                      memory and the marker kept at the
                                                      shutdown step
the shutdown step runs while a change is in flight    a gap (the marker is kept)
the event is written                                  the event (a gateway that dies later
                                                      leaves a gap too, from the marker)
``ValueError`` (record full) or an authorization      nothing: no change was stored
refusal before any write
a revoke finds its grant already revoked or past     nothing: no grant is stored as
its expiry                                            revoked (``grant.revoked`` follows
                                                      the stored record)
====================================================  ==================================

The rows end in the event or a gap, except where no change was stored, as long as one
note of the loss reaches disk: the open marker, or the ``.gap`` file. A change of the local
authorization record that a write in progress keeps from the stream's lock writes the marker
without it (``mark_open_now``). The limit: when the marker could not be written (it is only
logged), or not within the short time that change waits for it, a gateway that dies between
the change and its event forgets it, and a loss that cannot be written either is held in
memory at most, until the stream is next written whole or the gateway stops. A power
loss can also undo a conversation's creation or deletion whose directory could not be
synced (``ConversationStore`` logs it), while its event stays.

The stream holds at most ``MAX_FILE_BYTES`` and then drops its oldest lines, as a
conversation's stream does. It has no time limit. A grant's stream goes with its grant:
local authorization removes it once the record that revokes the grant, or drops it past
its expiry, is written, and the startup step removes every grant stream whose grant is
not live (:meth:`InstanceLog.remove_ended`), one a failed removal left included.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import uuid
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from kiro_crew import platform_compat
from kiro_crew.atomic_write import fsync_dir
from kiro_crew.dashboard.crew_api_event_records import (
    _FIELDS,
    _GAP,
    EVENTS_KIND,
    QUESTION_REQUESTED,
    QUESTION_RESOLVED,
    EventLog,
    _is_int,
)
from kiro_crew.dashboard.crew_api_response_records import (
    RETENTION_LOCK,
    is_conversation_id,
    is_response_id,
)

logger = logging.getLogger(__name__)

#: The machine owner's instance stream: every instance event.
OWNER_STREAM: Final = "owner"
#: The directory of the instance streams, inside the ``crew-api-events`` records.
DIRECTORY: Final = "instance"

CONVERSATION_CREATED: Final = "conversation.created"
CONVERSATION_DELETED: Final = "conversation.deleted"
GRANT_REVOKED: Final = "grant.revoked"
#: ``turn_end_event.CHAT_TURN_COMPLETED``, written by ``crew_api_chat_turn_events``.
CHAT_TURN_COMPLETED: Final = "chat.turn.completed"
#: The end of a turn a wake started, written by ``crew_api_bot_wake`` to the waker's stream.
BOT_TURN_COMPLETED: Final = "bot.turn.completed"
#: The end of a ``background: true`` turn, written by ``crew_api_responses`` to its
#: caller's stream: one type per status a turn ends in.
RESPONSE_COMPLETED: Final = "response.completed"
RESPONSE_FAILED: Final = "response.failed"
RESPONSE_INCOMPLETE: Final = "response.incomplete"
RESPONSE_CANCELLED: Final = "response.cancelled"
RESPONSE_ENDS: Final = (
    RESPONSE_COMPLETED,
    RESPONSE_FAILED,
    RESPONSE_INCOMPLETE,
    RESPONSE_CANCELLED,
)
#: The chat list's events, written by ``crew_api_chat_list_events``.
CHAT_CREATED: Final = "chat.created"
CHAT_UPDATED: Final = "chat.updated"
CHAT_CLOSED: Final = "chat.closed"
CHAT_TURN_STARTED: Final = "chat.turn.started"
#: The event types the instance stream holds so far.
TYPES: Final = (
    CONVERSATION_CREATED,
    CONVERSATION_DELETED,
    GRANT_REVOKED,
    CHAT_TURN_COMPLETED,
    BOT_TURN_COMPLETED,
    CHAT_CREATED,
    CHAT_UPDATED,
    CHAT_CLOSED,
    CHAT_TURN_STARTED,
    QUESTION_REQUESTED,
    QUESTION_RESOLVED,
    *RESPONSE_ENDS,
)
#: The ``data`` keys of a wake's turn event.
_BOT_TURN_DATA: Final = frozenset({"bot", "wake_ref", "result"})
#: The ``data`` keys of each chat event.
_CHAT_DATA: Final = {
    CHAT_TURN_COMPLETED: frozenset({"chat", "turn", "result"}),
    CHAT_CREATED: frozenset({"chat", "status"}),
    CHAT_UPDATED: frozenset({"chat", "changed", "status"}),
    CHAT_CLOSED: frozenset({"chat"}),
    CHAT_TURN_STARTED: frozenset({"chat", "turn"}),
    QUESTION_REQUESTED: frozenset({"chat", "question_id", "kind"}),
    QUESTION_RESOLVED: frozenset({"chat", "question_id", "state"}),
}
#: The keys a chat event may hold besides.
_CHAT_DATA_MAY: Final = {QUESTION_RESOLVED: frozenset({"ended_reason"})}
#: The keys that hold one word or id each.
_CHAT_WORDS: Final = ("result", "status", "question_id", "kind", "state", "ended_reason")

#: A grant's id as local authorization makes it: ``grt_`` and ``token_urlsafe(12)``.
_GRANT_ID: Final = re.compile(r"grt_[A-Za-z0-9_-]{16}")


def _response_end(raw: dict[str, Any]) -> bool:
    """Whether a background turn's end holds what it may: its ``resp_`` id, a
    conversation or none, and its status word alone as data."""
    data, response = raw["data"], raw["response"]
    return (
        isinstance(response, str)
        and is_response_id(response)
        and isinstance(data, dict)
        and set(data) == {"status"}
        and isinstance(data["status"], str)
        and raw["type"] == "response." + data["status"]
    )


def is_stream_key(key: Any) -> bool:
    """Whether *key* names an instance stream: the owner's, or a grant's."""
    return isinstance(key, str) and (key == OWNER_STREAM or _GRANT_ID.fullmatch(key) is not None)


def _key(key: str) -> str:
    if not is_stream_key(key):
        raise ValueError("no such instance stream")
    return key


def _checked(raw: Any, after: int) -> dict[str, Any]:
    """A stored line of an instance stream, or ``ValueError``."""
    if isinstance(raw, dict) and set(raw) == {_GAP}:
        if not (_is_int(raw[_GAP]) and raw[_GAP] > after):
            raise ValueError("gap line has a wrong value")
        return raw
    if not isinstance(raw, dict) or set(raw) != _FIELDS:
        raise ValueError("event has the wrong fields")
    conversation, data = raw["conversation"], raw["data"]
    if not (
        _is_int(raw["seq"])
        and raw["seq"] > after
        and isinstance(raw["event_id"], str)
        and raw["event_id"].startswith("evt_")
        and raw["type"] in TYPES
        and (conversation is None or is_conversation_id(conversation))
        and (raw["response"] is None or raw["type"] in RESPONSE_ENDS)
        and (raw["type"] not in RESPONSE_ENDS or _response_end(raw))
        and _is_int(raw["created_at"])
        and isinstance(data, dict)
        and (raw["type"] not in _CHAT_DATA or _chat_data(raw["type"], conversation, data))
        and (raw["type"] != BOT_TURN_COMPLETED or _bot_turn_data(conversation, data))
    ):
        raise ValueError("event has a wrong value")
    return raw


def _chat_data(kind: str, conversation: Any, data: dict[str, Any]) -> bool:
    """Whether a chat event's line holds what it may: no conversation, a ``chat_`` id,
    and for its type an integer turn, a result word, the changed field names and a
    status word, or a question's id and state words."""
    must = _CHAT_DATA[kind]
    may = _CHAT_DATA_MAY.get(kind, frozenset())
    if conversation is not None or not must <= set(data) <= must | may:
        return False
    if not (isinstance(data["chat"], str) and data["chat"].startswith("chat_")):
        return False
    if "turn" in data and not _is_int(data["turn"]):
        return False
    if not all(isinstance(data[word], str) for word in _CHAT_WORDS if word in data):
        return False
    if "changed" in data:
        changed = data["changed"]
        if not (
            isinstance(changed, list) and changed and all(isinstance(name, str) for name in changed)
        ):
            return False
    return True


def _bot_turn_data(conversation: Any, data: dict[str, Any]) -> bool:
    """Whether a ``bot.turn.completed`` line holds what it may: no conversation, and
    the Bot's name, the wake's ref and a result word, each a string."""
    return (
        conversation is None
        and set(data) == _BOT_TURN_DATA
        and all(isinstance(data[key], str) for key in _BOT_TURN_DATA)
    )


@dataclass
class InstanceLog(EventLog):
    """One gateway's instance streams, and the requests waiting on them.

    *directory* is given by a test; the gateway's own is ``instance/`` under the
    ``crew-api-events`` member record directory (:func:`gateway_instance_log`).
    """

    #: How many changes are in flight (:meth:`change_began`). ``_changes_lock``, never held
    #: over disk work or while waiting for another lock, so counting one never waits for a
    #: write that hangs.
    _changes: int = 0
    _changes_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def _dir(self) -> Path:
        if self.directory is None:
            from kiro_crew import member_records

            self.directory = member_records.records_dir(EVENTS_KIND) / DIRECTORY
        return self.directory

    # Every file of a stream is named from its key, so no other key names a file.
    def _path(self, conversation_id: str) -> Path:
        return super()._path(_key(conversation_id))

    def _marker_path(self, conversation_id: str) -> Path:
        return super()._marker_path(_key(conversation_id))

    def _open_path(self, conversation_id: str) -> Path:
        return super()._open_path(_key(conversation_id))

    def _believe(self, raw: Any, key: str, after: int) -> dict[str, Any]:
        return _checked(raw, after)

    def _is_key(self, stem: str) -> bool:
        return is_stream_key(stem)

    def remove_ended(self, live_grants: Callable[[], Collection[str]]) -> int:
        """Remove the stream of every grant that *live_grants* does not name, the
        owner's kept; how many files went. Blocks. Call it without local
        authorization's lock: *live_grants* takes it, and nothing here holds
        ``RETENTION_LOCK`` while it runs. Raises what *live_grants* raises, with
        nothing removed.

        *live_grants* is read after the directory is listed. A grant's stream files
        are only ever written after the record that makes the grant, so a grant made
        while this runs either is in what *live_grants* reads, or has no file in that
        listing. A grant that is not live never becomes live again, so a file of it
        written after the listing is safe to remove too."""
        try:
            found = {
                stem
                for stem, dot, _suffix in (
                    entry.name.partition(".") for entry in os.scandir(self._dir())
                )
                if dot and is_stream_key(stem)
            }
        except OSError:
            return 0
        live = live_grants()
        ended = {key for key in found if key != OWNER_STREAM and key not in live}
        return self.remove_without(lambda key: key not in ended) if ended else 0

    def _write(self, path: Path, text: str) -> None:
        # The ``crew-api-events`` directory above ``instance/`` may not exist yet (the
        # startup step writes an open marker before any conversation stream does):
        # make it owner-only too, as the conversation streams' own write does.
        records = path.parent.parent
        records.mkdir(parents=True, exist_ok=True)
        try:
            # Defence in depth only: the sandbox mask is the fence.
            platform_compat.restrict_dir_to_owner(records)
        except OSError:
            pass
        super()._write(path, text)
        # One directory deeper than a conversation's stream: the ``member-records``
        # directory names ``crew-api-events``, which the first write may have made.
        fsync_dir(path.parent.parent.parent)

    def prepare(self, keys: tuple[str, ...] = (OWNER_STREAM,)) -> None:
        """Put the open marker beside each stream in *keys* before a change their
        next event reports is written, so a process that dies between the change and
        the event leaves the stream broken. Never raises: a marker that cannot be
        written now is tried again by :meth:`announce`, which breaks the stream when
        it still cannot be."""
        with RETENTION_LOCK:
            for key in keys:
                try:
                    # Before this process's marker takes the place of one another
                    # process left: that one is a loss, and is kept as one.
                    if key not in self._promised and self._broken(key):
                        self._break(key)
                    self._promise(key)
                except (OSError, ValueError) as exc:
                    logger.warning(
                        "Crew API instance stream %s has no open marker: %s",
                        key,
                        type(exc).__name__,
                    )

    def prepared(self, key: str) -> bool:
        """Whether this process holds *key*'s open marker on disk (:meth:`prepare`)."""
        with RETENTION_LOCK:
            return key in self._promised

    def mark_open_now(self, key: str) -> None:
        """Put *key*'s open marker on disk without waiting for a write in progress. It is not
        counted as this process's, so whoever reads or prepares the stream next takes it as a
        loss: a resync too many at worst. Raises the ``OSError`` of a failed write."""
        self._write(self._open_path(key), "1\n")

    def holds_marker(self, key: str) -> bool:
        """:meth:`prepared`, without waiting for a write in progress. Between
        :meth:`change_began` and :meth:`change_ended` a yes stays true:
        :meth:`closed_cleanly` takes no marker away then."""
        return key in self._promised

    def change_began(self) -> None:
        """A change some stream is to be told of is in flight, until as many calls of
        :meth:`change_ended`: :meth:`closed_cleanly` keeps every open marker."""
        with self._changes_lock:
            self._changes += 1

    def change_ended(self) -> None:
        with self._changes_lock:
            self._changes -= 1

    def prepare_if_open(self, keys: tuple[str, ...] = (OWNER_STREAM,)) -> None:
        """Prepare chat streams unless shutdown closed the log, under its lock."""
        with RETENTION_LOCK:
            if not self.closed:
                self.prepare(keys)

    @contextmanager
    def change(self, keys: tuple[str, ...] = (OWNER_STREAM,)) -> Iterator[None]:
        """Around a change the streams in *keys* will announce: :meth:`prepare` them
        first, and keep their open markers through the gateway's shutdown step until
        the change, its event included, is over. Write the change and call
        :meth:`announce` inside it. An escaping ``OSError`` may follow a committed
        write, so mark each stream lost before re-raising, after the body's locks
        have unwound. Other exceptions, including ``ValueError`` before a write and
        authorization refusals, leave the streams whole."""
        self.change_began()
        try:
            self.prepare(keys)
            yield
        except OSError:
            for key in keys:
                self.lost(key)
            raise
        finally:
            self.change_ended()

    def announce(
        self,
        kind: str,
        conversation: str | None,
        /,
        keys: tuple[str, ...] = (OWNER_STREAM,),
        response: str | None = None,
        **data: Any,
    ) -> None:
        """Write one event to each stream in *keys*, with one ``event_id``, then wake
        their readers. Call it after the change it reports was written. Raises
        ``ValueError`` for a key that names no stream, before anything is written, and
        nothing else: an event that cannot be written leaves its stream broken."""
        self.announce_all([(kind, data)], conversation, keys, response)

    def announce_all(
        self,
        events: Sequence[tuple[str, dict[str, Any]]],
        conversation: str | None,
        keys: tuple[str, ...] = (OWNER_STREAM,),
        response: str | None = None,
    ) -> None:
        """:meth:`announce` for the *events*, ``(kind, data)`` each, of one change: they
        go to each stream in this order, in one write with one sync, and its readers are
        woken once. A write that fails leaves the stream broken, as one event's does."""
        for key in keys:
            _key(key)
        now = int(self.clock())
        lines = [
            {
                "event_id": "evt_" + uuid.uuid4().hex,
                "type": kind,
                "conversation": conversation,
                "response": response,
                "created_at": now,
                "data": data,
            }
            for kind, data in events
        ]
        if not lines:
            return
        with RETENTION_LOCK:
            for key in keys:
                self._put(key, *lines)
        for key in keys:
            self._wake(key)

    def closed_cleanly(self, keep: frozenset[str] = frozenset()) -> None:
        """The gateway is stopping: remove the open markers this process wrote, except
        beside a stream that is broken in memory only, whose marker is all that tells
        the next process, and beside the streams in *keep*, which hold a question whose
        end is not written, and none while a change is in flight (:meth:`change`): its
        event may not be written before the process ends. Blocks; never raises."""
        with RETENTION_LOCK:
            with self._changes_lock:
                if self._changes:
                    logger.warning(
                        "Crew API instance stream markers kept: %d change(s) still in flight",
                        self._changes,
                    )
                    return
                # Taken back in the same step as the count is read: a change that begins
                # after it finds no marker and puts one there again.
                going = [k for k in self._promised if k not in self._unmarked and k not in keep]
                self._promised.difference_update(going)
            for key in going:
                try:
                    self._open_path(key).unlink(missing_ok=True)
                except (OSError, ValueError) as exc:
                    logger.warning(
                        "Crew API instance stream marker of %s could not be removed: %s",
                        key,
                        type(exc).__name__,
                    )


_gateways: dict[Path, InstanceLog] = {}
_gateway_lock = threading.Lock()


def gateway_instance_log() -> InstanceLog:
    """The gateway's instance streams: one object for a data home, so every writer and
    reader in the process shares its markers, its file ends and its waiting requests."""
    from kiro_crew import member_records

    directory = member_records.records_dir(EVENTS_KIND) / DIRECTORY
    with _gateway_lock:
        # Kept by directory: a job still running for another data home must not replace
        # this home's object, because two objects for one home take back each other's markers.
        log = _gateways.get(directory)
        if log is None:
            log = _gateways[directory] = InstanceLog(directory=directory)
        return log


__all__ = [
    "BOT_TURN_COMPLETED",
    "CHAT_CLOSED",
    "CHAT_CREATED",
    "CHAT_TURN_COMPLETED",
    "CHAT_TURN_STARTED",
    "CHAT_UPDATED",
    "CONVERSATION_CREATED",
    "CONVERSATION_DELETED",
    "GRANT_REVOKED",
    "OWNER_STREAM",
    "QUESTION_REQUESTED",
    "QUESTION_RESOLVED",
    "TYPES",
    "InstanceLog",
    "gateway_instance_log",
    "is_stream_key",
]
