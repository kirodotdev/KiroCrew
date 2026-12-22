"""``POST /v1/conversations`` and the ``GET``, ``POST`` and ``DELETE`` of
``/v1/conversations/{conversation_id}``, and what the gateway keeps about each
conversation. The two paged reads are in ``crew_api_conversation_lists``.

A conversation is the turns ``POST /v1/responses`` ran one after another under one
``conv_`` id. It is a record, not a session: one JSON file per conversation under
``member-records/crew-api-conversations/``, which no sandbox can read or write. The
record holds the conversation's ``metadata``, the ids of its turns whose records were
kept, the ``model`` its latest turn asked for, and who made it. ``POST
/v1/responses`` reads those turns' own records to give a later turn what came before
(``crew_api_responses``). A dashboard chat is not a conversation. A conversation is
not a dashboard chat either, unless an app created it with ``crew.chat``
(``crew_api_chat_conversations``): its turns then run in that one chat.

What these routes serve:

* The machine owner, and an app credential of local authorization whose scope the
  route's row in ``crew_api_scopes`` admits. Each reaches only its own conversations:
  the owner the owner's, an app the ones its own grant made, here or by a turn that
  started one. Any other conversation reads as an id nobody has. A Shared Crew
  teammate and an internal caller get ``403 owner_only`` before a record is read.
* ``POST /v1/conversations``: a conversation with no turn in it. ``items`` must be
  empty. ``Idempotency-Key`` is read (``crew_api_idempotency``). An app whose grant
  already keeps :data:`GRANT_EMPTY_CONVERSATIONS_MAX` conversations with no turn in
  them is ``403 conversation_limit_reached``.
* ``GET /v1/conversations/{conversation_id}``: the conversation, with ``crew.status``
  ``running`` while a turn runs in it. An id that names no conversation, an id of
  another shape and a conversation whose retention is over are one ``404 not_found``.
* ``POST /v1/conversations/{conversation_id}``: replaces the conversation's
  ``metadata`` whole. The body holds ``metadata`` and nothing else. The
  conversation's retention is not renewed. ``Idempotency-Key`` is read: a retry
  answers the first update again, whatever changed since.
* ``DELETE /v1/conversations/{conversation_id}``: removes the conversation and the
  records of the turns it lists. ``409 response_in_progress`` while a turn runs in
  it; the delete holds the conversation as a turn does, so a turn asked for during
  it is ``409`` too.
* ``POST /v1/conversations/{conversation_id}/archive``: closes the chat of a
  conversation an app made with ``crew.chat`` and keeps the conversation
  (``crew_api_chat_conversations``). ``Idempotency-Key`` replays the first answer
  without closing a chat the owner reopened meanwhile. The route takes no body.
  With ``crew.chat``, ``POST /v1/conversations``
  also opens that chat, and ``DELETE`` closes it before the records go. Creation
  drains the record write before handling cancellation: a committed record keeps
  its chat; a write that did not commit rolls the chat back.
* Each conversation made, here or by a turn that starts one, and each one deleted is
  announced on the instance stream (``crew_api_instance_events``), once its record is
  written or removed. For a chat, finalizing its pending record announces creation
  before writing the birth transcript that History reads. Public readers omit
  pending records. Finalization failure silently discards the pending record;
  birth failure publicly deletes the committed record. Archive and delete refuse
  a slot still under construction. Raw store reads remain available to rollback
  and History restore. A conversation removed because its time is up is not announced.

Who a record belongs to is its ``created_by_grant``, written here from the caller the
route verified: ``None`` for the machine owner, the grant's id for an app credential
(:func:`caller_of`). Every read and every change names its caller
(:class:`Caller`), and a record of another caller reads as absent. ``model`` is a
label for ``GET`` to show. It is never what a turn is allowed by: each turn's own
``model`` is judged when that turn is asked for.

A conversation is kept :data:`RETENTION_SECS` after its latest turn ended, or after
it was made while it holds none. Admitting a continuation renews that period before
its history is read; completion renews it again. The turns it lists are kept as long
as it is (``ResponseStore.keep_with``), with their file times set before the
conversation's record is written. That a turn is running in a conversation is held in
memory only, so a restart leaves no conversation busy. An open chat keeps its grant
binding after expiry, with metadata, turn ids, model and events cleared. Its archived
record expires normally. Once the owner closes the slot, the next read or sweep
removes the expired binding; construction and an unfinished close keep it alive.

Every method of the store that touches the disk blocks; the routes call them off the
event loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import AsyncExitStack, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from aiohttp import web

from kiro_crew import platform_compat, session_mounts
from kiro_crew.atomic_write import (
    atomic_write,
    fsync_dir,
    read_bytes_with_retry,
    rename_with_retry,
)
from kiro_crew.bounded_read import bounded_read
from kiro_crew.dashboard import crew_api_chat_conversations as work_chats
from kiro_crew.dashboard import crew_api_idempotency as idempotency
from kiro_crew.dashboard.chat_utils_awaits import drained_to_thread
from kiro_crew.dashboard.crew_api_approval_records import set_aside
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_event_records import EventLog
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_instance_events import (
    CONVERSATION_CREATED,
    CONVERSATION_DELETED,
    InstanceLog,
    gateway_instance_log,
)
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_records import (
    NAMESPACE,
    RETENTION_LOCK,
    RETENTION_SECS,
    STORE_KEY,
    SWEEP_EVERY_SECS,
    ResponseStore,
    belongs_to,
    is_conversation_id,
    is_response_id,
)
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: The record kind under ``member-records/``; one of ``member_records.RECORD_KINDS``.
CONVERSATIONS_KIND: Final = "crew-api-conversations"
#: The member-records kind that lists, per App, every work folder the gateway made.
#: A sealed store: a sandboxed process could otherwise name a folder for a purge.
WORK_FOLDERS_KIND: Final = "app-work-folders"
#: Where the routes find the gateway's store on the application.
CONVERSATIONS_KEY: Final = "crew_api_conversation_store"

CREATE_PATH: Final = "/v1/conversations"
READ_PATH: Final = "/v1/conversations/{conversation_id}"
CREATE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[CREATE_PATH]
READ_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[READ_PATH]
#: The other methods of the two paths. ``OWNER_ONLY_PUBLIC_ROUTES`` names a path once,
#: and every method of a path it names is behind the owner gate.
UPDATE_OPERATION: Final = "crew_api.conversations.update"
DELETE_OPERATION: Final = "crew_api.conversations.delete"
ARCHIVE_PATH: Final = "/v1/conversations/{conversation_id}/archive"
ARCHIVE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[ARCHIVE_PATH]

#: The most of a record file that is read, and so the most that is written. A record
#: holds 16 metadata pairs and one 37-character id for each turn that was kept. The
#: turns that completed fit one prompt together; a write past this size is refused.
MAX_FILE_BYTES: Final = 8 * 1024 * 1024
#: The most conversations with no turn in them that ``POST /v1/conversations`` lets an
#: app's grant keep at once. A turn is not refused by it, and the machine owner has no
#: such limit.
GRANT_EMPTY_CONVERSATIONS_MAX: Final = 1000
#: The contract's limits for ``metadata`` ("as in OpenAI").
METADATA_MAX_PAIRS: Final = 16
METADATA_KEY_MAX: Final = 64
METADATA_VALUE_MAX: Final = 512

FIELDS: Final = (
    "id",
    "created_at",
    "updated_at",
    "metadata",
    "turns",
    "model",
    "created_by_grant",
    "namespace",
)
#: The one field a record holds only when its conversation has its own working
#: directory (``session_mounts``). A build that predates it reads such a record as
#: damaged and sets it aside, so after a downgrade the conversation is gone, never
#: run in another folder.
WORKSPACE_FIELD: Final = "workspace"
#: A record of a conversation that is also a chat in the owner's dashboard holds this
#: field too (``crew_api_chat_conversations``); every other record has none.
CHAT_FIELD: Final = "chat"
_SUFFIX: Final = ".json"
_ASIDE: Final = ".damaged-"


@dataclass(frozen=True)
class Caller:
    """Who asks for a conversation: the machine owner, or the grant of an app credential."""

    #: The grant's id, as the gateway verified it; ``None`` for the machine owner.
    grant: str | None


#: The machine owner.
OWNER: Final = Caller(None)


def caller_of(request: web.Request) -> Caller:
    """Whose records the request reaches: its app credential's grant, else the owner's."""
    credential = request.get(CREDENTIAL_KEY)
    return OWNER if credential is None else Caller(credential.grant_id)


async def refused(request: web.Request, operation: str) -> web.Response | None:
    """The refusal of a caller that is neither the machine owner nor an app credential.

    The owner gate has already judged an app credential by its route's row.
    """
    if request.get(CREDENTIAL_KEY) is not None:
        return None
    return await _host_owner_refusal(request, operation)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def metadata_refusal(given: Any) -> str | None:
    """Why *given* is not a ``metadata`` object the contract allows, or ``None``."""
    if not isinstance(given, dict) or len(given) > METADATA_MAX_PAIRS:
        return f"metadata must be an object of at most {METADATA_MAX_PAIRS} pairs"
    for key, value in given.items():
        if (
            len(key) > METADATA_KEY_MAX
            or not isinstance(value, str)
            or len(value) > METADATA_VALUE_MAX
        ):
            return (
                f"a metadata key holds at most {METADATA_KEY_MAX} characters and its value is a "
                f"string of at most {METADATA_VALUE_MAX}"
            )
    return None


def _checked(raw: Any, conversation_id: str) -> dict[str, Any]:
    """A stored record, or ``ValueError``: a record is never half believed."""
    if not isinstance(raw, dict) or set(raw) - {WORKSPACE_FIELD, CHAT_FIELD} != set(FIELDS):
        raise ValueError("conversation record has the wrong fields")
    if WORKSPACE_FIELD in raw:
        session_mounts.from_record(raw[WORKSPACE_FIELD])
    if CHAT_FIELD in raw and not work_chats.checked(raw[CHAT_FIELD], conversation_id):
        raise ValueError("conversation record has a wrong chat")
    grant, model, turns = raw["created_by_grant"], raw["model"], raw["turns"]
    if not (
        raw["id"] == conversation_id
        and _is_int(raw["created_at"])
        and _is_int(raw["updated_at"])
        and metadata_refusal(raw["metadata"]) is None
        and isinstance(turns, list)
        and all(isinstance(turn, str) and is_response_id(turn) for turn in turns)
        and len(set(turns)) == len(turns)
        and (model is None or isinstance(model, str))
        and (grant is None or isinstance(grant, str))
        and isinstance(raw["namespace"], str)
    ):
        raise ValueError("conversation record has a wrong value")
    return raw


@dataclass
class ConversationStore:
    """One gateway's conversation records, and the conversations a turn runs in now.

    *directory* is given by a test; the gateway's own is the ``crew-api-conversations``
    member record directory, found on first use.
    """

    directory: Path | None = None
    clock: Callable[[], float] = time.time
    #: None when reading before live slots are available, such as History restore.
    chat_is_open: Callable[[str], bool] | None = None
    #: Each conversation's event stream, kept as long as the conversation and removed
    #: with it (``GET /v1/crew/events``).
    events: EventLog = field(default_factory=EventLog)
    #: The conversations a turn is running in. Memory only: a restart empties it.
    _busy: set[str] = field(default_factory=set)
    _swept_at: float | None = None
    #: The instance streams a test's directory keeps; ``None``: the gateway's own.
    _instance: InstanceLog | None = None

    def __post_init__(self) -> None:
        # A test's directory keeps its streams inside it; the gateway's own are the
        # ``crew-api-events`` member records.
        if self.directory is not None and self.events.directory is None:
            self.events.directory = self.directory / "events"
            self.events.clock = self.clock
        if self.directory is not None and self._instance is None:
            # Where the gateway's own are: inside the conversation streams' directory.
            self._instance = InstanceLog(
                directory=self.directory / "events" / "instance", clock=self.clock
            )

    @property
    def instance(self) -> InstanceLog:
        """The instance streams that hear of each conversation made and deleted
        (``GET /v1/crew/events`` with no ``conversation``)."""
        return self._instance if self._instance is not None else gateway_instance_log()

    def _dir(self) -> Path:
        if self.directory is None:
            from kiro_crew import member_records

            self.directory = member_records.records_dir(CONVERSATIONS_KIND)
        return self.directory

    def _path(self, conversation_id: str) -> Path:
        return self._dir() / (conversation_id + _SUFFIX)

    def _expired(self, updated_at: float) -> bool:
        return updated_at + RETENTION_SECS <= self.clock()

    # ── the turn that runs in a conversation ────────────────────────────────

    def claim(self, conversation_id: str) -> bool:
        """Take *conversation_id* for one turn; ``False`` when a turn already runs in it.

        Call it on the event loop, and :meth:`release` in a ``finally``.
        """
        if conversation_id in self._busy:
            return False
        self._busy.add(conversation_id)
        return True

    def release(self, conversation_id: str) -> None:
        self._busy.discard(conversation_id)

    def is_busy(self, conversation_id: str) -> bool:
        return conversation_id in self._busy

    # ── the records ─────────────────────────────────────────────────────────

    def _write(self, record: dict[str, Any]) -> None:
        kept = {name: record[name] for name in FIELDS}
        for extra in (WORKSPACE_FIELD, CHAT_FIELD):
            if extra in record:
                kept[extra] = record[extra]
        serialized = json.dumps(kept) + "\n"
        if len(serialized) > MAX_FILE_BYTES:
            # ASCII, so characters are bytes. Never a file that could not be read back.
            raise ValueError("the conversation record is too large to keep")
        path = self._path(record["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # Defence in depth only: the sandbox mask is the fence.
            platform_compat.restrict_dir_to_owner(path.parent)
        except OSError:
            pass
        # No newline translation: the file holds the bytes the size above counted.
        atomic_write(path, serialized, fsync=True, restrict_to_owner=True, newline="\n")
        try:
            # The sweep reads a record's age from its file, without opening it.
            os.utime(path, (record["updated_at"], record["updated_at"]))
            fsync_dir(path.parent)
            fsync_dir(path.parent.parent)
        except OSError as exc:
            # The record reads back; only its survival of a power loss is unconfirmed.
            logger.warning(
                "Crew API conversation %s was recorded, and it is not confirmed that the "
                "record survives a power loss: %s",
                record["id"],
                type(exc).__name__,
            )

    def create(
        self,
        metadata: dict[str, str],
        caller: Caller,
        *,
        conversation_id: str | None = None,
        workspace: session_mounts.SessionWorkspace | None = None,
        chat: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Make and keep a conversation of *caller* with no turn in it, running every
        turn in *workspace* when one is given; *chat* is the ``chat`` field of one that
        is also a chat in the owner's dashboard."""
        now = int(self.clock())
        record = {
            "id": conversation_id if conversation_id is not None else "conv_" + uuid.uuid4().hex,
            "created_at": now,
            "updated_at": now,
            "metadata": dict(metadata),
            "turns": [],
            "model": None,
            "created_by_grant": caller.grant,
            "namespace": NAMESPACE,
        }
        if workspace is not None:
            record[WORKSPACE_FIELD] = session_mounts.to_record(workspace)
        if chat is not None:
            record[CHAT_FIELD] = chat
        instance = self.instance
        with RETENTION_LOCK, instance.change():
            # Written first: a record that is not written is announced to nobody.
            self._write(record)
            if chat is None:
                instance.announce(CONVERSATION_CREATED, str(record["id"]))
        self.sweep()
        return record

    def finish_opening(self, conversation_id: str, caller: Caller) -> dict[str, Any]:
        """Publish a newborn record and its creation event under the reader lock."""
        with RETENTION_LOCK, self.instance.change():
            record = self.load(conversation_id, caller)
            if record is None or not record.get(CHAT_FIELD, {}).get("opening"):
                raise ValueError("the conversation is not opening")
            del record[CHAT_FIELD]["opening"]
            self._write(record)
            self.instance.announce(CONVERSATION_CREATED, conversation_id)
            return record

    def discard_opening(self, conversation_id: str, caller: Caller) -> bool:
        """Remove only an unpublished newborn, without a public deletion event."""
        with RETENTION_LOCK:
            record = self.load(conversation_id, caller)
            if record is None or not record.get(CHAT_FIELD, {}).get("opening"):
                return False
            path = self._path(conversation_id)
            path.unlink()
            fsync_dir(path.parent)
            self._drop_events(conversation_id)
            return True

    def load(self, conversation_id: str, caller: Caller) -> dict[str, Any] | None:
        """Read *caller*'s unexpired conversation, or ``None``.

        An expired open chat reads as absent without writing or removing its binding.
        Only archive, delete and the retention sweep read that binding.
        """
        return self._load(conversation_id, caller, binding=False)

    def load_binding(self, conversation_id: str, caller: Caller) -> dict[str, Any] | None:
        """Read a conversation for archive or delete, including an expired open chat.

        Expiry clears history but keeps the binding until its slot closes. The sweep
        uses the same retention rule, even when live slot state is unavailable.
        """
        return self._load(conversation_id, caller, binding=True)

    def _load(
        self, conversation_id: str, caller: Caller, *, binding: bool
    ) -> dict[str, Any] | None:
        """Check ownership and retention. Unreadable records are moved aside;
        an ``OSError`` leaves the file in place and propagates to the caller."""
        if not is_conversation_id(conversation_id):
            return None
        path = self._path(conversation_id)
        with RETENTION_LOCK:
            try:
                raw = read_bytes_with_retry(path, max_bytes=MAX_FILE_BYTES)
            except FileNotFoundError:
                return None
            try:
                record = _checked(json.loads(raw.decode("utf-8")), conversation_id)
            except (ValueError, RecursionError):
                self._set_aside(path)
                return None
            if self._expired(record["updated_at"]):
                chat = record.get(CHAT_FIELD)
                if (
                    chat is None
                    or chat["archived"]
                    or (
                        not self.is_busy(conversation_id)
                        and self.chat_is_open is not None
                        and not self.chat_is_open(chat["slot"])
                    )
                ):
                    path.unlink(missing_ok=True)
                    self._drop_events(conversation_id)
                    return None
                if not binding:
                    return None
                # Keep the grant's close authority, never the expired response history.
                # A claimed close still needs this binding after it removes the slot.
                if record["turns"] or record["metadata"] or record["model"] is not None:
                    record.update(turns=[], metadata={}, model=None)
                    self._write(record)
                self._drop_events(conversation_id)
            if record["created_by_grant"] != caller.grant:
                return None
            return record

    def turn_started(
        self,
        conversation_id: str,
        caller: Caller,
        *,
        keep_turns: Callable[[list[str], float], None],
    ) -> dict[str, Any] | None:
        """Admit a claimed conversation before its time is up, and renew its retention.

        Keep its listed turns first, then its record, as :meth:`turn_ended` does.
        Reads and sweeps keep both through a turn shorter than the retention period.
        """
        with RETENTION_LOCK:
            record = self.load(conversation_id, caller)
            if record is None:
                return None
            record["updated_at"] = max(int(self.clock()), record["updated_at"])
            # shortcut: one retention period; hold records if turns can outlast that period.
            keep_turns(record["turns"], record["updated_at"])
            self._write(record)
            return record

    def turn_ended(
        self,
        conversation_id: str,
        caller: Caller,
        *,
        model: str | None,
        kept: str | None,
        keep_turns: Callable[[list[str], float], None] | None = None,
    ) -> dict[str, Any] | None:
        """Note that a turn of *caller*'s conversation ended; the record as it is
        now, ``None`` when the conversation is not the caller's to change.

        *model* is what the turn ran, or ``None`` to preserve the prior model when
        Stop prevented dispatch. *kept* is the turn's response id when
        its record was kept, however the turn ended; ``None`` for a turn that was
        not kept. The caller holds the conversation (:meth:`claim`), so no other
        turn changes the record meanwhile. The conversation's retention counts from
        this moment.

        *keep_turns* is given the turns the record will list and that moment, before
        the record is written, and keeps the turns' own records until then
        (``ResponseStore.keep_with``). In that order a gateway that stops between
        the two leaves turns kept longer than their conversation, never shorter.
        When it raises, the record is not written.
        """
        with RETENTION_LOCK:
            record = self.load(conversation_id, caller)
            if record is None:
                return None
            if kept is not None and kept not in record["turns"]:
                record["turns"].append(kept)
            if model is not None:
                record["model"] = model
            record["updated_at"] = max(int(self.clock()), record["updated_at"])
            if keep_turns is not None:
                keep_turns(record["turns"], record["updated_at"])
            self._write(record)
            return record

    def kept_turn(
        self, responses: ResponseStore, response_id: str, caller: Caller
    ) -> dict[str, Any] | None:
        """The kept record of the turn *response_id*, or ``None``. Blocks: it reads
        the turn's record and its conversation's.

        The conversation's record is what says a turn is one of its turns. A turn's
        own record that names a conversation which is gone, or which does not list
        it, reads as absent: the gateway stopped before it listed the turn, or could
        neither list it nor remove it. Every return requires the turn's own grant
        to match *caller*, including a record with no conversation.
        """
        kept = responses.load(response_id)
        if kept is None or not belongs_to(kept, caller.grant):
            return None
        named = kept["response"].get("conversation")
        if named is None:
            return kept
        record = self.load(str(named["id"]), caller)
        if record is None or response_id not in record["turns"]:
            return None
        return kept

    def listed(self, caller: Caller) -> list[dict[str, Any]]:
        """Every kept conversation of *caller*, oldest first; equal ages by id.

        The order is by ``created_at``, which never changes, so a conversation a turn
        runs in between two pages keeps its place. A record that cannot be read
        raises its ``OSError``.
        """
        # shortcut: every record in the directory is read on each call; keep an index
        # of (created_at, id) per caller when one data home holds many thousands.
        try:
            names = [entry.name for entry in os.scandir(self._dir())]
        except FileNotFoundError:
            return []
        records = []
        for name in names:
            if not name.endswith(_SUFFIX):
                continue
            record = self.load(name.removesuffix(_SUFFIX), caller)
            if record is not None:
                records.append(record)
        return sorted(records, key=lambda record: (record["created_at"], record["id"]))

    def set_metadata(
        self, conversation_id: str, caller: Caller, metadata: dict[str, str]
    ) -> dict[str, Any] | None:
        """Replace the ``metadata`` of *caller*'s conversation; the record as it is
        now, ``None`` when the conversation is not the caller's to change.

        Nothing else changes: ``updated_at`` stays, so the conversation's retention
        still counts from its latest turn. Held under the lock a turn's end writes
        the record under, so neither write loses the other's.
        """
        with RETENTION_LOCK:
            record = self.load(conversation_id, caller)
            if record is None:
                return None
            record["metadata"] = dict(metadata)
            self._write(record)
            return record

    def set_archived(self, conversation_id: str, caller: Caller) -> dict[str, Any] | None:
        """Mark the chat of *caller*'s conversation archived; the record as it is now,
        ``None`` when the conversation is not the caller's or is not a chat."""
        with RETENTION_LOCK:
            record = self.load_binding(conversation_id, caller)
            if record is None or CHAT_FIELD not in record:
                return None
            if not record[CHAT_FIELD]["archived"]:
                record[CHAT_FIELD]["archived"] = True
                self._write(record)
            if self._expired(record["updated_at"]):
                self._path(conversation_id).unlink(missing_ok=True)
                self._drop_events(conversation_id)
            return record

    def delete(self, conversation_id: str, caller: Caller, responses: ResponseStore) -> bool:
        """Remove *caller*'s conversation and the records of the turns it lists;
        ``False`` when the conversation is not the caller's to remove.

        The caller holds the conversation (:meth:`claim`), so no turn runs in it.
        The conversation's record goes first: from then on every turn it listed
        reads as absent (:meth:`kept_turn`), whether or not its own record is gone
        yet. A turn's record that cannot be removed is logged and goes with the
        sweep when its time is up.
        """
        instance = self.instance
        with RETENTION_LOCK:
            record = self.load_binding(conversation_id, caller)
            if record is None:
                return False
            with instance.change():
                path = self._path(conversation_id)
                path.unlink()
                try:
                    # Synced before it is announced: a power loss does not bring back
                    # a conversation whose deletion a reader was told of.
                    fsync_dir(path.parent)
                except OSError as exc:
                    # Deleted; only its survival of a power loss is unconfirmed.
                    logger.warning(
                        "Crew API conversation %s was deleted, and it is not confirmed that "
                        "the deletion survives a power loss: %s",
                        conversation_id,
                        type(exc).__name__,
                    )
                # After the record is gone: a delete that failed is announced to nobody.
                instance.announce(CONVERSATION_DELETED, conversation_id)
            self._drop_events(conversation_id)
            for response_id in record["turns"]:
                try:
                    responses.discard(response_id)
                except OSError as exc:
                    logger.warning(
                        "Crew API response %s of the deleted conversation %s is still on "
                        "disk: %s",
                        response_id,
                        conversation_id,
                        type(exc).__name__,
                    )
            return True

    def _drop_events(self, conversation_id: str) -> None:
        """Remove the event stream of a conversation whose record is gone. A stream
        that cannot be removed is unreadable without its conversation, and goes with
        the sweep."""
        try:
            self.events.remove(conversation_id)
        except OSError as exc:
            logger.warning(
                "Crew API event stream of the removed conversation %s is still on disk: %s",
                conversation_id,
                type(exc).__name__,
            )

    def _set_aside(self, path: Path) -> None:
        try:
            target = set_aside(path, self.clock())
        except OSError:
            logger.warning("Crew API conversation record %s is unreadable", path.name)
            return
        logger.warning(
            "Crew API conversation record %s is unreadable; kept as %s", path.name, target
        )

    def sweep(self) -> int:
        """Remove the records whose time is up; how many went. At most once an hour.

        A record's age is its file's modification time, which every write sets to the
        record's ``updated_at``. A file that was moved aside keeps that time.
        """
        now = self.clock()
        if self._swept_at is not None and now - self._swept_at < SWEEP_EVERY_SECS:
            return 0
        self._swept_at = now
        removed = 0
        try:
            entries = list(os.scandir(self._dir()))
        except OSError:
            return 0
        for entry in entries:
            name, _, aside = entry.name.partition(_ASIDE)
            if not name.endswith(_SUFFIX) or not is_conversation_id(name.removesuffix(_SUFFIX)):
                continue
            if entry.name != name and not aside:
                continue
            try:
                with RETENTION_LOCK:
                    if self._expired(os.stat(entry.path, follow_symlinks=False).st_mtime):
                        if entry.name == name:
                            # Keep only the binding needed to close an expired chat.
                            self.load_binding(name.removesuffix(_SUFFIX), OWNER)
                            removed += int(not Path(entry.path).exists())
                        else:
                            os.unlink(entry.path)
                            removed += 1
            except OSError:
                continue
        # The streams of the conversations that went, here or by any other way.
        self.events.remove_without(lambda conversation_id: self._path(conversation_id).exists())
        return removed


# ── the routes ──────────────────────────────────────────────────────────────


def served(record: dict[str, Any], busy: bool, slots: Any = None) -> dict[str, Any]:
    """The ``Conversation`` object of *record*. ``metadata`` goes back as it was sent.

    Only an unarchived chat whose live slot retains its grant's claim contributes
    live activity. A detached owner's chat contributes neither open nor busy state.
    """
    if CHAT_FIELD in record:
        slot = work_chats.owned_slot(slots, record)
        if slot is not None:
            busy = busy or slot.running or (slot.task is not None and not slot.task.done())
    crew: dict[str, Any] = {"title": None, "status": "running" if busy else "idle"}
    if record["model"] is not None:
        crew["model"] = record["model"]
    if WORKSPACE_FIELD in record:
        crew.update(session_mounts.served(session_mounts.from_record(record[WORKSPACE_FIELD])))
    if CHAT_FIELD in record:
        crew["chat"] = work_chats.served(record, slots)
    return {
        "id": record["id"],
        "object": "conversation",
        "created_at": record["created_at"],
        "metadata": record["metadata"],
        "crew": crew,
    }


def public_record(state: Any, record: dict[str, Any] | None) -> dict[str, Any] | None:
    """Hide pending record snapshots even after their live slot has been retracted."""
    chat = record.get(CHAT_FIELD) if record is not None else None
    return None if chat is not None and chat.get("opening") else record


def live_slots(request: web.Request) -> Any:
    """The gateway's live slots by key, which say whether a chat is open; ``None``
    for an application with no dashboard state."""
    return getattr(request.app.get("state"), "_slots", None)


def _bad(request: web.Request, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id_for(request))


def unavailable(request: web.Request) -> web.Response:
    return contract_error(
        503,
        "instance_unavailable",
        "the conversation records cannot be used right now",
        request_id_for(request),
    )


def missing(request: web.Request) -> web.Response:
    """One answer for an id that never existed, one of another shape, one whose time
    is up and a conversation of another caller."""
    return contract_error(
        404, "not_found", "no such conversation, or it is no longer kept", request_id_for(request)
    )


async def audit(request: web.Request, operation: str, resources: str, error: str = "") -> None:
    """One audit row: ``denied`` with *error*, else ``allowed``. Never the content."""
    caller = str(request.get("user") or "unknown")
    refusal: dict[str, Any] = {"error": error} if error else {}

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome="denied" if error else "allowed",
            source="crew_api",
            resources=resources,
            **refusal,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s", operation)


async def _create(request: web.Request) -> web.StreamResponse:
    denied = await refused(request, CREATE_OPERATION)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return _bad(request, "the body must be JSON")
    if not isinstance(body, dict):
        return _bad(request, "the body must be a JSON object")
    if body.get("items") not in (None, []):
        return _bad(request, "items must be empty: a conversation starts with no turn in it")
    metadata = body.get("metadata")
    metadata = {} if metadata is None else metadata
    refusal = metadata_refusal(metadata)
    if refusal is not None:
        return _bad(request, refusal)
    try:
        chat = work_chats.asked(request, body)
    except work_chats.ChatRefused as refused_chat:
        await audit(request, CREATE_OPERATION, f"status={refused_chat.status}", refused_chat.code)
        return _chat_refused(request, refused_chat)
    crew = body.get("crew")
    if chat is not None and isinstance(crew, dict) and "workdir" in crew:
        # shortcut: a chat's session outlives each turn, and a working directory is
        # bound to one request's session; serve the two together once a chat can hold it.
        await audit(request, CREATE_OPERATION, "status=400", "invalid_request")
        return _bad(request, "crew.chat and crew.workdir cannot be asked for together")
    # Judged inside the call ``run_once`` makes, so a retry of a request that was
    # answered is answered the same, whatever the folders are now.
    return await idempotency.run_once(
        request, body, lambda: _created(request, metadata, chat, crew, "crew" in body)
    )


def _chat_refused(request: web.Request, refusal: work_chats.ChatRefused) -> web.Response:
    return contract_error(refusal.status, refusal.code, refusal.message, request_id_for(request))


#: The status each workspace refusal is answered with; any other code is a 400.
_WORKSPACE_STATUS: Final = {
    "workspace_not_granted": 403,
    "mount_outside_grant": 403,
    "mount_forbidden": 403,
}
#: What ``crew`` may hold on ``POST /v1/conversations`` besides ``chat``
#: (``crew_api_chat_conversations``), which asks for no workspace.
_CREW_FIELDS: Final = frozenset({"workdir"})


#: The file the gateway writes into an App's work folder when it makes it.
WORK_FOLDER_MARK: Final = ".kiro-crew-app-work-folder"
#: One first use at a time makes a work folder and its mark (``workspace_roots``).
_WORK_FOLDER_LOCK: Final = threading.Lock()
#: Windows has no ``O_NOFOLLOW``; the mark is checked everywhere.
_NOFOLLOW: Final = getattr(os, "O_NOFOLLOW", 0)
_NONBLOCK: Final = getattr(os, "O_NONBLOCK", 0)


def _real_directory(path: str) -> bool:
    """Whether *path* is a directory of its own: not a link, and on Windows not a
    junction, which ``lstat`` reports as a directory while it names another one."""
    info = os.lstat(path)
    return stat.S_ISDIR(info.st_mode) and not platform_compat.lstat_is_name_surrogate(info)


def _work_folder_mark(app: str) -> str:
    """What the mark holds: the App and the data home of the gateway that made it, so a
    second gateway with its own data home never takes the folder over."""
    from kiro_crew.config.paths import config_dir

    return f"{app}\n{os.path.realpath(config_dir())}\n"


def _work_folder_record(app: str) -> str:
    """The sealed record that lists every work folder made for *app*. Raises
    ``OSError`` when the member records cannot be read yet."""
    from kiro_crew import member_records

    return os.path.join(str(member_records.records_dir(WORK_FOLDERS_KIND)), app)


#: Characters one App's work folder record may hold. The writer refuses a record
#: past it, so a reader never takes a cut-off record for the whole one.
_WORK_FOLDER_RECORD_LIMIT: Final = 1 << 20


def _recorded_entries(app: str, *, strict: bool = False) -> dict[str, set[tuple[int, int]]]:
    """The work folders recorded for *app*: each absolute path with the
    ``(st_dev, st_ino)`` of every folder the gateway made there. Empty when there is
    no record; an unreadable one, or one past the limit, is empty too, or ``OSError``
    when *strict*."""
    try:
        with open(_work_folder_record(app), encoding="utf-8") as handle:
            # One entry per "\n", "<path>\t<dev>\t<ino>"; a path holding a line
            # break or a tab is never recorded.
            text = bounded_read(handle, _WORK_FOLDER_RECORD_LIMIT + 1)
        if len(text) > _WORK_FOLDER_RECORD_LIMIT:
            raise OSError("the work folder record is past its limit")
        lines = text.split("\n")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        if strict:
            raise OSError("the work folder record cannot be read") from None
        return {}
    entries: dict[str, set[tuple[int, int]]] = {}
    for line in lines:
        path, _, rest = line.partition("\t")
        dev, _, ino = rest.partition("\t")
        if os.path.isabs(path) and dev.isdigit() and ino.isdigit():
            entries.setdefault(path, set()).add((int(dev), int(ino)))
    return entries


def _is_recorded(folder: str, app: str, *, remounted: bool = False) -> bool:
    """Whether *folder* is, by name and by identity, a folder the gateway recorded for
    *app*: a copy, or another folder put at the name, is not.

    ``st_dev`` is not stable across remounts (btrfs subvolumes, NFS, some container
    bind mounts), so with *remounted* a recorded folder whose inode still matches is
    accepted too. Only for a caller that has checked the folder carries the App's mark,
    and only to use it: an inode number alone does not tell the folder from a snapshot
    of it, so the record, which a purge deletes by, is never changed on that match."""
    try:
        info = os.lstat(folder)
    except OSError:
        return False
    identities = _recorded_entries(app).get(folder, set())
    if (info.st_dev, info.st_ino) in identities:
        return True
    return remounted and any(ino == info.st_ino for _, ino in identities)


def _write_work_folder_record(app: str, entries: dict[str, set[tuple[int, int]]]) -> None:
    """Replace *app*'s record with *entries*, or raise ``OSError``. Caller holds the lock."""
    record = _work_folder_record(app)
    parent = os.path.dirname(record)
    made: list[str] = []
    walk = parent
    while not os.path.isdir(walk):
        made.append(walk)
        walk = os.path.dirname(walk)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    # Replaced whole, never appended to: a write cut off by a full disk leaves the
    # record as it was, so a retry once there is room records the folder.
    rows = "".join(
        f"{path}\t{dev}\t{ino}\n"
        for path, ids in sorted(entries.items())
        for dev, ino in sorted(ids)
    )
    if len(rows) > _WORK_FOLDER_RECORD_LIMIT:
        raise OSError("the work folder record would pass its limit")
    atomic_write(record, rows, fsync=True, newline="\n")
    # The record's name, and each folder made for it, is on disk before a caller
    # publishes a mark that relies on the record.
    fsync_dir(parent)
    for folder in made:
        fsync_dir(os.path.dirname(folder))


def _remember_work_folder(
    folder: str, app: str, identity: tuple[int, int] | None = None
) -> tuple[int, int] | None:
    """Add *folder*, with its identity (read now unless given), to *app*'s record, or
    raise ``OSError``. Returns the identity when this call added the row, ``None`` when
    the record already held it. Caller holds the lock."""
    if "\n" in folder or "\r" in folder or "\t" in folder:
        raise OSError("a work folder path holds a line break or a tab")
    if identity is None:
        info = os.lstat(folder)
        identity = (info.st_dev, info.st_ino)
    # Strict: a record that cannot be read is never replaced by one that lost its rows.
    entries = _recorded_entries(app, strict=True)
    if identity in entries.get(folder, set()):
        # A row a writer cut off before its own directory sync may still be in memory
        # only; synced here before the caller marks the folder.
        fsync_dir(os.path.dirname(_work_folder_record(app)))
        return None
    entries.setdefault(folder, set()).add(identity)
    _write_work_folder_record(app, entries)
    return identity


def _forget_work_folder(folder: str, app: str, identity: tuple[int, int]) -> None:
    """Remove the one row *folder* with *identity* from *app*'s record, leaving every
    other row, or raise ``OSError``; the record goes when no row is left. Caller holds
    the lock."""
    entries = _recorded_entries(app, strict=True)
    identities = entries.get(folder, set())
    if identity not in identities:
        return  # an uninstall already withdrew the record
    identities.discard(identity)
    if not identities:
        del entries[folder]
    if entries:
        _write_work_folder_record(app, entries)
        return
    record = _work_folder_record(app)
    try:
        os.unlink(record)
    except FileNotFoundError:
        return
    fsync_dir(os.path.dirname(record))


# ``os.rename`` refuses an existing target only on Windows.
_RENAME_KEEPS_TARGET: Final = platform_compat.IS_WINDOWS


def _mark_work_folder(folder: str, app: str, added: list[tuple[int, int]]) -> None:
    """Make sure *folder* carries this gateway's mark for *app*, or raise ``OSError``.

    The mark is written only into a folder that holds nothing else yet: one this call
    just made, or one a first use left when it stopped before the mark was in place.
    It is written whole beside its final name and linked in, so no reader ever sees a
    mark half written and no mark already there is replaced. A staged file a cut-off
    first use left behind stays; it holds only the mark's text.

    The identity of a row this call adds to the record goes into *added* as soon as it
    is written, so the caller learns of it even when the call then raises."""
    mark = os.path.join(folder, WORK_FOLDER_MARK)
    want = _work_folder_mark(app)
    stage_prefix = WORK_FOLDER_MARK + ".new."
    present = os.listdir(folder)
    if not os.path.lexists(mark) and all(name.startswith(stage_prefix) for name in present):
        # Each writer stages its own file, so no two writers ever share one.
        staged = os.path.join(folder, stage_prefix + uuid.uuid4().hex)
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(want)
                handle.flush()
                os.fsync(handle.fileno())  # on disk before any name points at it
            # Recorded before it is marked, so an uninstall finds it even after the
            # workspace root moves (``leave_work_folders``).
            identity = _remember_work_folder(folder, app)
            if identity is not None:
                added.append(identity)
            try:
                os.link(staged, mark)
            except FileExistsError:
                raise
            except OSError:
                # A filesystem without hard links (exFAT, FAT, some shares). Only
                # Windows renames without replacing, so only there is the whole staged
                # mark moved in; elsewhere the folder gets no mark and is refused, and
                # no mark cut off halfway is ever left at the final name.
                if not _RENAME_KEEPS_TARGET:
                    raise
                rename_with_retry(staged, mark)
        except FileExistsError:
            pass  # another gateway marked it first; checked below
        finally:
            if os.path.lexists(staged):
                os.unlink(staged)
    # Never waits on a pipe planted at the name: the type is checked before any read.
    fd = os.open(mark, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
    with os.fdopen(fd, encoding="utf-8") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode) or handle.read(4096) != want:
            raise OSError("the work folder is not marked as this gateway's App's")
    # A mark is copied with its folder; only the sealed record says the gateway made it here.
    if not _is_recorded(folder, app, remounted=True):
        raise OSError("the work folder is not one this gateway recorded")


def _unmark_unused_work_folder(folder: str, app: str) -> None:
    """Take this gateway's mark for *app* out of *folder* when the mark is all it holds,
    so a folder whose row was withdrawn is made the App's again at its next first use;
    a mark without a row would refuse the folder for good. Caller holds the lock."""
    mark = os.path.join(folder, WORK_FOLDER_MARK)
    try:
        if os.listdir(folder) != [WORK_FOLDER_MARK]:
            return
        fd = os.open(mark, os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return
            if handle.read(4096) != _work_folder_mark(app):
                return  # another gateway's mark
        os.unlink(mark)
    except (OSError, ValueError):
        logger.error("could not unmark an uninstalled app's unused work folder", exc_info=True)


def _inside_app_trees(folder: str, home: Path) -> bool:
    """Whether *folder* sits in a tree an App uninstall deletes whole (``apps``,
    ``app-sources`` in the data home *home*), where it would lose the files it keeps
    for the owner. Judged by name and by the identity of every folder above it, so a
    name spelled in another letter case or reached through a bind mount is caught."""
    real = os.path.realpath(folder)
    trees: set[tuple[int, int]] = set()
    for tree in ("apps", "app-sources"):
        doomed = os.path.realpath(home / tree)
        if real == doomed or session_mounts._within(real, doomed):
            return True
        try:
            info = os.stat(doomed)
        except FileNotFoundError:
            continue
        if info.st_ino:  # 0 on a filesystem without inode numbers names nothing
            trees.add((info.st_dev, info.st_ino))
    path = real
    while trees:
        try:
            info = os.stat(path)
        except FileNotFoundError:
            pass
        else:
            if (info.st_dev, info.st_ino) in trees:
                return True
        parent = os.path.dirname(path)
        if parent == path:
            return False
        path = parent
    return False


def _owner_workspace_roots() -> tuple[str, ...]:
    """The machine owner's work folder: the workspace root, where the Bots' projects
    are, when it is a real directory; else none. The owner's turn runs at the owner's
    own tier, so the folder only says where it starts."""
    from kiro_crew.config.loader_locations import workspace_root

    try:
        # The root the gateway works in, its fallback included: ``create=False`` only
        # resolves the saved path and would miss a fallback.
        return session_mounts.checked_roots((str(workspace_root()),))
    except (OSError, ValueError):
        return ()


def workspace_roots(credential: Any) -> tuple[str, ...]:
    """The folders *credential*'s grant gives a conversation to work in; ``()`` for none.

    An installed App's grant gives its own work folder, ``<workspace root>/apps/<App>``,
    which the gateway makes for it: outside the Kiro Crew data home, where a Bot's
    project may live, and given to no other App. The owner approved the App; the folder
    holds only what that App puts there, so a working directory in it starts its session
    in nothing another App or the owner keeps. Blocking; makes the folder when it is
    missing, and ``GET /v1/crew/grant`` reports it.

    A local grant gives the folders the owner gave it on the consent decision, each
    while it is still the real directory the owner gave (``local_authorization_roots``).
    The machine owner (*credential* ``None``) has the workspace root, the folder that
    holds the Bots' projects.
    """
    from kiro_crew.dashboard import local_authorization as la
    from kiro_crew.dashboard.local_authorization import KIND_INSTALLED, KIND_LOCAL

    if credential is None:
        return _owner_workspace_roots()
    if getattr(credential, "kind", "") == KIND_LOCAL:
        try:
            return la.gateway_local_authorization().workspace_roots(
                str(getattr(credential, "grant_id", "") or "")
            )
        except (OSError, ValueError):
            raise session_mounts.WorkspaceRefused(
                "workspace_not_granted", "this grant's work folders cannot be read now"
            ) from None
    if getattr(credential, "kind", "") != KIND_INSTALLED:
        return ()
    app = str(getattr(credential, "app", "") or "")
    if not app or os.sep in app or app in (".", ".."):
        return ()
    from kiro_crew.apps.manager import INSTALLED_META_FILENAME, app_dir
    from kiro_crew.config.loader_locations import workspace_root
    from kiro_crew.config.paths import config_dir

    try:
        installed = app_dir(app) / INSTALLED_META_FILENAME
        base = os.path.join(str(workspace_root()), "apps")
        folder = os.path.join(base, app)
        if _inside_app_trees(folder, config_dir()):
            raise OSError("the workspace root is inside the Apps' own files")
        with _WORK_FOLDER_LOCK:
            # An uninstall removes the App's record and then, when it deletes the
            # App's data, withdraws its work folder record; this lookup checks the
            # App's record, writes the work folder record, then checks again.
            # Whichever order a CLI uninstall in its own process runs in, the row this
            # lookup wrote is withdrawn: an uninstall that reads the work folder record
            # after the write withdraws it, and one that read it before had already
            # removed the App's record, which the second check sees. The second check
            # removes only the row this lookup added, so the rows a Keep Data
            # uninstall leaves for a reinstall stay.
            # shortcut: an App reinstalled under the name between the uninstall and
            # the second check keeps the folder; a lock file both processes take
            # would close that.
            if not os.path.isfile(installed):
                raise OSError("the App is no longer installed")
            for path in (base, folder):
                try:
                    os.mkdir(path, 0o700)
                except FileExistsError:
                    pass
                # Never through a link: a folder made through one would sit elsewhere.
                if not _real_directory(path):
                    raise OSError("not a real directory")
            # On a volume that ignores letter case the folder takes the spelling on
            # disk, which ``session_mounts.checked_roots`` compares against. Any other
            # difference is a link above the workspace root: the folder keeps the
            # spelling as made, so it fails ``session_mounts.checked_roots``.
            real = os.path.realpath(folder)
            if os.path.normcase(real) == os.path.normcase(folder):
                folder = real
            # The folder is the App's only when this gateway made it for the App: a
            # folder at the name with files and no such mark is somebody else's.
            added: list[tuple[int, int]] = []
            try:
                _mark_work_folder(folder, app, added)
            finally:
                # Also when the mark failed: the row may be written by then.
                gone = not os.path.isfile(installed)
                if gone:
                    for identity in added:
                        try:
                            _forget_work_folder(folder, app, identity)
                        except OSError:
                            logger.error(
                                "could not withdraw an uninstalled app's work folder row",
                                exc_info=True,
                            )
                    if added:
                        _unmark_unused_work_folder(folder, app)
            if gone:
                raise OSError("the App was uninstalled while its folder was made")
    except (OSError, ValueError):
        raise session_mounts.WorkspaceRefused(
            "workspace_not_granted", "this app's work folder cannot be made now"
        ) from None
    return (folder,)


def leave_work_folders(app: str) -> tuple[list[str], str | None]:
    """At an uninstall that deletes *app*'s data: the paths of every work folder the
    gateway recorded for *app*, for the uninstall to list so the owner can look at
    them, and the record that still grants them when it could not be withdrawn (else
    ``None``). Blocking.

    Nothing is deleted, and no folder is judged: a path may by now hold the App's
    files, a copy, or something the owner put there. The record is renamed aside in
    one step (``<app>.left-<id>``, which needs no free space), so the folders stay
    listed but grant nothing: a later App under the name finds a marked folder its
    record does not name and gets no folder.
    """
    if not app or os.sep in app or app in (".", ".."):
        return [], None
    with _WORK_FOLDER_LOCK:
        try:
            record = _work_folder_record(app)
        except OSError:
            logger.warning("could not find the work folder records", exc_info=True)
            return [], None
        readable = True
        try:
            folders = sorted(_recorded_entries(app, strict=True))
        except OSError:
            logger.warning("could not read an uninstalled app's work folder record", exc_info=True)
            readable = False
            folders = [f"the folders listed in {record}"]
        if not folders:
            return [], None
        still_granted: str | None = None
        aside = f"{record}.left-{uuid.uuid4().hex[:12]}"
        try:
            rename_with_retry(record, aside)
            if not readable:
                folders = [f"the folders listed in {aside}"]
        except OSError:
            try:
                os.unlink(record)  # the uninstall lists the folders the record listed
                if not readable:
                    folders = ["the folders listed in its work folder record, which was removed"]
            except FileNotFoundError:
                pass
            except OSError:
                logger.error(
                    "could not withdraw an uninstalled app's work folder record", exc_info=True
                )
                still_granted = record
        if still_granted is None:
            # Unsynced, a power loss can bring the record, and so its grant, back.
            try:
                fsync_dir(os.path.dirname(record))
            except OSError:
                logger.error(
                    "could not sync the withdrawal of an uninstalled app's work folder record",
                    exc_info=True,
                )
                still_granted = record
    for folder in folders:
        logger.warning("an uninstalled app's work folder path is kept: %s", folder)
    return folders, still_granted


def workspace_requested(crew: Any, credential: Any) -> session_mounts.SessionWorkspace:
    """The workspace ``crew`` asks for, judged against *credential*'s grant. Blocking.

    Raises :class:`session_mounts.WorkspaceRefused`.
    """
    if not isinstance(crew, dict) or set(crew) - {"chat"} != _CREW_FIELDS:
        raise session_mounts.WorkspaceRefused(
            "invalid_request", "crew must hold workdir, besides chat alone"
        )
    # A field that is given is judged, a null included: nothing given is dropped.
    if not isinstance(crew["workdir"], str):
        raise session_mounts.WorkspaceRefused("invalid_request", "crew.workdir must be a path")
    return still_granted(
        session_mounts.check_workspace(crew["workdir"], workspace_roots(credential)), credential
    )


def still_granted(
    workspace: session_mounts.SessionWorkspace, credential: Any
) -> session_mounts.SessionWorkspace:
    """*workspace*, admitted, once its roots are read again after its working directory
    was pinned. Blocking.

    A granted folder replaced between the first read and the pin would otherwise give a
    working directory in a folder the owner did not give; read after the pin, the
    replacement is caught and the working directory pinned before it is the one kept.
    """
    if not set(workspace.roots) <= set(workspace_roots(credential)):
        raise session_mounts.WorkspaceRefused(
            "workspace_not_granted", "this grant does not give the conversation's folder now"
        )
    return workspace


def _at_limit(store: ConversationStore, caller: Caller) -> bool:
    """Whether *caller* is a grant that already keeps
    :data:`GRANT_EMPTY_CONVERSATIONS_MAX` conversations with no turn in them."""
    if caller.grant is None:
        return False
    empty = sum(1 for record in store.listed(caller) if not record["turns"])
    return empty >= GRANT_EMPTY_CONVERSATIONS_MAX


def _create_within_limit(
    store: ConversationStore,
    metadata: dict[str, Any],
    caller: Caller,
    conversation_id: str | None = None,
    chat: dict[str, Any] | None = None,
    workspace: session_mounts.SessionWorkspace | None = None,
) -> dict[str, Any] | None:
    """A new conversation of *caller*; ``None``, with nothing written, when *caller* is a
    grant that already keeps :data:`GRANT_EMPTY_CONVERSATIONS_MAX` with no turn in them.

    Counted before the write and not under one lock, which every caller's turns share:
    requests that run at the same time can each take the last place.
    """
    if _at_limit(store, caller):
        return None
    # Only a chat names its id ahead (its slot is keyed by it); any other create keeps
    # the call it had, and the store mints the id.
    extra: dict[str, Any] = {}
    if workspace is not None:
        extra["workspace"] = workspace
    if chat is not None:
        extra.update(conversation_id=conversation_id, chat=chat)
    return store.create(metadata, caller, **extra)


class _RecordNotCreated(Exception):
    """The record step failed to write or refused its conversation limit."""

    def __init__(self, *, write_failed: bool) -> None:
        super().__init__()
        self.write_failed = write_failed


async def _created(
    request: web.Request,
    metadata: dict[str, Any],
    ask: work_chats.ChatAsk | None,
    crew: Any = None,
    given: bool = False,
) -> web.Response:
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion

    store: ConversationStore = request.app[CONVERSATIONS_KEY]
    caller = caller_of(request)
    conversation_id = "conv_" + uuid.uuid4().hex
    chat = None if ask is None else work_chats.record_of(ask, conversation_id)
    record: dict[str, Any] | None = None
    workspace: session_mounts.SessionWorkspace | None = None
    # A ``crew`` that holds only ``chat`` asks for no working directory.
    wants_workspace = given and not (isinstance(crew, dict) and set(crew) == {"chat"})

    if chat is not None:
        chat["opening"] = True

    async def finish_record() -> None:
        nonlocal record
        try:
            record = await drained_to_thread(store.finish_opening, conversation_id, caller)
        except (OSError, ValueError):
            raise work_chats.ChatRefused(
                503, "instance_unavailable", "the chat could not be saved"
            ) from None

    async def create_record() -> None:
        nonlocal record
        # Named only when given: a conversation with no working directory is made as
        # it always was.
        given_workspace = {} if workspace is None else {"workspace": workspace}
        record = await asyncio.to_thread(
            _create_within_limit, store, metadata, caller, conversation_id, chat, **given_workspace
        )

    if ask is not None or wants_workspace:
        # Counted first, so a create over the limit spends no session budget and leaves
        # no slot, folder, work folder or History entry. The count in the write below
        # stays the gate: a create that runs at the same time can pass both.
        try:
            full = await asyncio.to_thread(_at_limit, store, caller)
        except (OSError, ValueError) as exc:
            logger.warning("Crew API conversations could not be counted: %s", type(exc).__name__)
            await audit(request, CREATE_OPERATION, "status=503", "instance_unavailable")
            return unavailable(request)
        if full:
            return await _limit_reached(request)
    if wants_workspace:
        try:
            # Off the loop: each folder is read from disk.
            workspace = await asyncio.to_thread(
                workspace_requested, crew, request.get(CREDENTIAL_KEY)
            )
        except session_mounts.WorkspaceRefused as refused_ws:
            await audit(request, CREATE_OPERATION, "status=refused", refused_ws.code)
            return contract_error(
                _WORKSPACE_STATUS.get(refused_ws.code, 400),
                refused_ws.code,
                refused_ws.message,
                request_id_for(request),
            )
    try:
        async with AsyncExitStack() as creation:
            if ask is not None:
                await creation.enter_async_context(
                    work_chats.open_chat(request, conversation_id, ask, finish_record)
                )

            try:
                await run_to_completion(create_record())
            except asyncio.CancelledError:
                # The worker has drained. A committed record keeps its chat even
                # though the handler has no caller left to answer.
                if record is not None:
                    await run_to_completion(creation.aclose())
                raise
            except (OSError, ValueError) as exc:
                logger.warning("Crew API conversation was not recorded: %s", type(exc).__name__)
                raise _RecordNotCreated(write_failed=True) from None
            if record is None:
                raise _RecordNotCreated(write_failed=False)
            await run_to_completion(creation.aclose())
    except _RecordNotCreated as refusal:
        if refusal.write_failed:
            await audit(request, CREATE_OPERATION, "status=503", "instance_unavailable")
            return unavailable(request)
        return await _limit_reached(request)
    except work_chats.ChatRefused as refusal:
        await audit(request, CREATE_OPERATION, f"status={refusal.status}", refusal.code)
        return _chat_refused(request, refusal)
    assert record is not None  # The creation context never suppresses a refusal.
    await audit(request, CREATE_OPERATION, f"conversation={record['id']}")
    return web.json_response(served(record, False, live_slots(request)))


async def _limit_reached(request: web.Request) -> web.Response:
    # 403 and not 429, as ``comment_limit_reached``: only a turn in one or a delete
    # makes room, so waiting does not help, and SDKs retry 429 by themselves.
    await audit(request, CREATE_OPERATION, "status=403", "conversation_limit_reached")
    return contract_error(
        403,
        "conversation_limit_reached",
        f"this app keeps {GRANT_EMPTY_CONVERSATIONS_MAX} conversations with no turn in "
        "them, the most it can; run a turn in one or delete one",
        request_id_for(request),
    )


async def _read(request: web.Request) -> web.Response:
    denied = await refused(request, READ_OPERATION)
    if denied is not None:
        return denied
    store: ConversationStore = request.app[CONVERSATIONS_KEY]
    conversation_id = request.match_info["conversation_id"]
    try:
        record = public_record(
            request.app.get("state"),
            await asyncio.to_thread(store.load, conversation_id, caller_of(request)),
        )
    except OSError:
        return unavailable(request)
    # The id is the caller's text until it has this gateway's shape.
    named = conversation_id if is_conversation_id(conversation_id) else "invalid"
    await audit(request, READ_OPERATION, f"conversation={named} found={'yes' if record else 'no'}")
    if record is None:
        return missing(request)
    return web.json_response(served(record, store.is_busy(conversation_id), live_slots(request)))


async def _update(request: web.Request) -> web.StreamResponse:
    denied = await refused(request, UPDATE_OPERATION)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except ValueError:
        return _bad(request, "the body must be JSON")
    if not isinstance(body, dict) or set(body) != {"metadata"}:
        return _bad(request, "the body must be a JSON object with metadata and nothing else")
    refusal = metadata_refusal(body["metadata"])
    if refusal is not None:
        return _bad(request, refusal)
    return await idempotency.run_once(request, body, lambda: _updated(request, body["metadata"]))


async def _updated(request: web.Request, metadata: dict[str, Any]) -> web.Response:
    store: ConversationStore = request.app[CONVERSATIONS_KEY]
    conversation_id = request.match_info["conversation_id"]
    try:
        record = public_record(
            request.app.get("state"),
            await asyncio.to_thread(store.load, conversation_id, caller_of(request)),
        )
        if record is not None:
            record = await asyncio.to_thread(
                store.set_metadata, conversation_id, caller_of(request), metadata
            )
    except (OSError, ValueError) as exc:
        logger.warning("Crew API conversation was not updated: %s", type(exc).__name__)
        return unavailable(request)
    named = conversation_id if is_conversation_id(conversation_id) else "invalid"
    await audit(
        request, UPDATE_OPERATION, f"conversation={named} found={'yes' if record else 'no'}"
    )
    if record is None:
        return missing(request)
    return web.json_response(served(record, store.is_busy(conversation_id), live_slots(request)))


async def busy_is_callers(store: ConversationStore, conversation_id: str, caller: Caller) -> bool:
    """Whether a conversation that is taken is *caller*'s, so it may be told it is busy.

    Another caller's conversation reads as absent, with or without a turn running
    in it: a route answers ``409`` only after this says yes. Raises ``OSError`` for
    a record that cannot be read.
    """
    return await asyncio.to_thread(store.load, conversation_id, caller) is not None


async def _taken(
    request: web.Request, store: ConversationStore, operation: str
) -> web.Response | None:
    """Claim an archive/delete target using the operation's binding lookup.

    Expired open chats remain closable; archive requires a chat even when busy.
    Turn admission uses the expiry-filtered lookup in ``busy_is_callers`` instead.
    """
    conversation_id = request.match_info["conversation_id"]
    if not is_conversation_id(conversation_id):
        await audit(request, operation, "conversation=invalid found=no")
        return missing(request)
    if store.claim(conversation_id):
        return None
    try:
        record = public_record(
            request.app.get("state"),
            await asyncio.to_thread(store.load_binding, conversation_id, caller_of(request)),
        )
        mine = record is not None and (operation != ARCHIVE_OPERATION or CHAT_FIELD in record)
    except OSError as exc:
        logger.warning("Crew API conversation was not read: %s", type(exc).__name__)
        await audit(request, operation, "status=503", "instance_unavailable")
        return unavailable(request)
    if not mine:
        await audit(request, operation, f"conversation={conversation_id} found=no")
        return missing(request)
    await audit(request, operation, "status=409", "response_in_progress")
    return contract_error(
        409, "response_in_progress", "the conversation has a turn running", request_id_for(request)
    )


async def _close_chat(
    request: web.Request, record: dict[str, Any], operation: str
) -> web.Response | None:
    """Close the chat of the caller's *record*, when it has one; the refusal when it
    could not be closed."""
    if CHAT_FIELD not in record:
        return None
    claim = work_chats.LOCAL_GRANT_APP_PREFIX + str(record["created_by_grant"])
    try:
        await work_chats.close(request.app["state"], record[CHAT_FIELD], claim)
    except work_chats.ChatRefused as refusal:
        await audit(request, operation, f"status={refusal.status}", refusal.code)
        return _chat_refused(request, refusal)
    return None


async def _reopened_chat(
    request: web.Request, record: dict[str, Any], operation: str
) -> web.Response | None:
    """Report a reopened slot only when it still carries this grant's claim.

    A detached owner tab does not change the durable operation's answer.
    """
    chat = record.get(CHAT_FIELD)
    state = request.app.get("state")
    slot = state._slots.get(chat["slot"]) if chat is not None and state is not None else None
    if (
        slot is not None
        and slot._app == work_chats.LOCAL_GRANT_APP_PREFIX + record["created_by_grant"]
    ):
        await audit(request, operation, "status=409", "response_in_progress")
        return contract_error(
            409, "response_in_progress", "the app chat reopened", request_id_for(request)
        )
    return None


async def _archive(request: web.Request) -> web.StreamResponse:
    denied = await refused(request, ARCHIVE_OPERATION)
    if denied is not None:
        return denied
    return await idempotency.run_once(request, None, lambda: _archived(request))


async def _archived(request: web.Request) -> web.Response:
    store: ConversationStore = request.app[CONVERSATIONS_KEY]
    conversation_id = request.match_info["conversation_id"]
    caller = caller_of(request)
    taken = await _taken(request, store, ARCHIVE_OPERATION)
    if taken is not None:
        return taken
    try:
        try:
            record = public_record(
                request.app.get("state"),
                await asyncio.to_thread(store.load_binding, conversation_id, caller),
            )
        except OSError:
            await audit(request, ARCHIVE_OPERATION, "status=503", "instance_unavailable")
            return unavailable(request)
        if record is None or CHAT_FIELD not in record:
            await audit(request, ARCHIVE_OPERATION, f"conversation={conversation_id} found=no")
            return missing(request)
        with work_chats.closing(request.app["state"], record[CHAT_FIELD]["slot"]):
            refusal = await _close_chat(request, record, ARCHIVE_OPERATION)
            if refusal is None:
                refusal = await _reopened_chat(request, record, ARCHIVE_OPERATION)
            if refusal is not None:
                return refusal
            try:
                archived = await drained_to_thread(store.set_archived, conversation_id, caller)
            except (OSError, ValueError) as exc:
                logger.warning("Crew API chat was not marked archived: %s", type(exc).__name__)
                await audit(request, ARCHIVE_OPERATION, "status=503", "instance_unavailable")
                return unavailable(request)
            refusal = await _reopened_chat(request, record, ARCHIVE_OPERATION)
            if refusal is not None:
                return refusal
            record = archived
    finally:
        store.release(conversation_id)
    await audit(
        request,
        ARCHIVE_OPERATION,
        f"conversation={conversation_id} found={'yes' if record else 'no'}",
    )
    if record is None:
        return missing(request)
    return web.json_response(served(record, False, live_slots(request)))


async def _delete(request: web.Request) -> web.Response:
    denied = await refused(request, DELETE_OPERATION)
    if denied is not None:
        return denied
    store: ConversationStore = request.app[CONVERSATIONS_KEY]
    responses: ResponseStore = request.app[STORE_KEY]
    conversation_id = request.match_info["conversation_id"]
    caller = caller_of(request)
    # Taken as a turn takes it: a turn that runs is not deleted under, and no turn
    # starts in a conversation that is being deleted.
    taken = await _taken(request, store, DELETE_OPERATION)
    if taken is not None:
        return taken
    try:
        try:
            record = public_record(
                request.app.get("state"),
                await asyncio.to_thread(store.load_binding, conversation_id, caller),
            )
        except OSError:
            await audit(request, DELETE_OPERATION, "status=503", "instance_unavailable")
            return unavailable(request)
        # The reservation outlives the slot close and the durable record write.
        chat = record.get(CHAT_FIELD) if record is not None else None
        with (
            work_chats.closing(request.app["state"], chat["slot"])
            if chat is not None
            else nullcontext()
        ):
            if record is not None:
                refusal = await _close_chat(request, record, DELETE_OPERATION)
                if refusal is None:
                    refusal = await _reopened_chat(request, record, DELETE_OPERATION)
                if refusal is not None:
                    return refusal
            deleted = record is not None and await drained_to_thread(
                store.delete, conversation_id, caller, responses
            )
            if record is not None:
                refusal = await _reopened_chat(request, record, DELETE_OPERATION)
                if refusal is not None:
                    return refusal
    except OSError as exc:
        logger.warning("Crew API conversation was not deleted: %s", type(exc).__name__)
        await audit(request, DELETE_OPERATION, "status=503", "instance_unavailable")
        return unavailable(request)
    finally:
        store.release(conversation_id)
    await audit(
        request,
        DELETE_OPERATION,
        f"conversation={conversation_id} found={'yes' if deleted else 'no'}",
    )
    if not deleted:
        return missing(request)
    return web.json_response(
        {"id": conversation_id, "object": "conversation.deleted", "deleted": True}
    )


#: POST /v1/conversations/{conversation_id}. The same checks as the routes below.
api_conversation_update = owner_route(_update, UPDATE_OPERATION, app_route=("POST", READ_PATH))

#: DELETE /v1/conversations/{conversation_id}. The same checks.
api_conversation_delete = owner_route(_delete, DELETE_OPERATION, app_route=("DELETE", READ_PATH))

#: POST /v1/conversations. An app credential is judged by its route's row, every other
#: caller by the owner gate and then by the machine-owner check in the handler.
api_conversation_create = owner_route(_create, CREATE_OPERATION, app_route=("POST", CREATE_PATH))

#: POST /v1/conversations/{conversation_id}/archive. An app credential only, judged by
#: its route's row: only an app's grant opens a chat (``crew_api_chat_conversations``).
api_conversation_archive = owner_route(
    _archive, ARCHIVE_OPERATION, app_route=("POST", ARCHIVE_PATH)
)

#: GET /v1/conversations/{conversation_id}. The same checks.
api_conversation_read = owner_route(_read, READ_OPERATION, app_route=("GET", READ_PATH))
