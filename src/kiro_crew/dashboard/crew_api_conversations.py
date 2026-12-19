"""``POST /v1/conversations`` and the ``GET``, ``POST`` and ``DELETE`` of
``/v1/conversations/{conversation_id}``, and what the gateway keeps about each
conversation. The two paged reads are in ``crew_api_conversation_lists``.

A conversation is the turns ``POST /v1/responses`` ran one after another under one
``conv_`` id. It is a record, not a session: one JSON file per conversation under
``member-records/crew-api-conversations/``, which no sandbox can read or write. The
record holds the conversation's ``metadata``, the ids of its turns whose records were
kept, the ``model`` its latest turn asked for, and who made it. ``POST
/v1/responses`` reads those turns' own records to give a later turn what came before
(``crew_api_responses``). A dashboard chat is not a conversation, and no conversation
is a dashboard chat.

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
* Each conversation made, here or by a turn that starts one, and each one deleted is
  announced on the instance stream (``crew_api_instance_events``), once its record is
  written or removed. A conversation removed because its time is up is not.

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
memory only, so a restart leaves no conversation busy.

Every method of the store that touches the disk blocks; the routes call them off the
event loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import sys
import threading
import time
import uuid
from collections.abc import Callable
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
from kiro_crew.dashboard import crew_api_idempotency as idempotency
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
#: The one field a record holds only when its conversation has its own folders or
#: tier (``session_mounts``). A build that predates it reads such a record as damaged
#: and sets it aside, so after a downgrade the conversation is gone, never unconfined.
WORKSPACE_FIELD: Final = "workspace"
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
    if not isinstance(raw, dict) or set(raw) - {WORKSPACE_FIELD} != set(FIELDS):
        raise ValueError("conversation record has the wrong fields")
    if WORKSPACE_FIELD in raw:
        session_mounts.from_record(raw[WORKSPACE_FIELD])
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
        if WORKSPACE_FIELD in record:
            kept[WORKSPACE_FIELD] = record[WORKSPACE_FIELD]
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
    ) -> dict[str, Any]:
        """Make and keep a conversation of *caller* with no turn in it, running every
        turn in *workspace* when one is given."""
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
        instance = self.instance
        with RETENTION_LOCK, instance.change():
            # Written first: a record that is not written is announced to nobody.
            self._write(record)
            instance.announce(CONVERSATION_CREATED, str(record["id"]))
        self.sweep()
        return record

    def load(self, conversation_id: str, caller: Caller) -> dict[str, Any] | None:
        """*caller*'s conversation *conversation_id*, or ``None``.

        ``None`` for an id of another shape, an id that names nothing, a conversation
        whose retention is over and one another caller made: the four read alike. A
        file that was read and cannot be believed is moved aside and reads as absent.
        A file that cannot be read raises its ``OSError`` and stays where it is.
        """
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
                path.unlink(missing_ok=True)
                self._drop_events(conversation_id)
                return None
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
        model: str,
        kept: str | None,
        keep_turns: Callable[[list[str], float], None] | None = None,
    ) -> dict[str, Any] | None:
        """Note that a turn of *caller*'s conversation ended; the record as it is
        now, ``None`` when the conversation is not the caller's to change.

        *model* is what the turn asked for. *kept* is the turn's response id when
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
            record = self.load(conversation_id, caller)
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
                        os.unlink(entry.path)
                        removed += 1
            except OSError:
                continue
        # The streams of the conversations that went, here or by any other way.
        self.events.remove_without(lambda conversation_id: self._path(conversation_id).exists())
        return removed


# ── the routes ──────────────────────────────────────────────────────────────


def served(record: dict[str, Any], busy: bool) -> dict[str, Any]:
    """The ``Conversation`` object of *record*. ``metadata`` goes back as it was sent."""
    crew: dict[str, Any] = {"title": None, "status": "running" if busy else "idle"}
    if record["model"] is not None:
        crew["model"] = record["model"]
    if WORKSPACE_FIELD in record:
        crew.update(session_mounts.served(session_mounts.from_record(record[WORKSPACE_FIELD])))
    return {
        "id": record["id"],
        "object": "conversation",
        "created_at": record["created_at"],
        "metadata": record["metadata"],
        "crew": crew,
    }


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
    # Judged inside the call ``run_once`` makes, so a retry of a request that was
    # answered is answered the same, whatever the folders are now.
    return await idempotency.run_once(
        request, body, lambda: _created(request, metadata, body.get("crew"), "crew" in body)
    )


#: The status each workspace refusal is answered with; any other code is a 400.
_WORKSPACE_STATUS: Final = {
    "workspace_not_granted": 403,
    "mount_outside_grant": 403,
    "mount_forbidden": 403,
    "capability_unavailable": 422,
}
#: What ``crew`` may hold on ``POST /v1/conversations``.
_CREW_FIELDS: Final = frozenset({"sandbox", "mounts", "workdir"})


#: The file the gateway writes into an App's work folder when it makes it.
WORK_FOLDER_MARK: Final = ".kiro-crew-app-work-folder"
#: The name a purge moves a work folder aside under before it deletes it; no App's.
_PURGED_PREFIX: Final = ".purged-"
#: One first use at a time makes a work folder and its mark (``workspace_roots``).
_WORK_FOLDER_LOCK: Final = threading.Lock()
#: Windows has no ``O_NOFOLLOW``; mounts are Linux only, the mark is checked everywhere.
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


def _recorded_entries(app: str, *, strict: bool = False) -> dict[str, set[tuple[int, int]]]:
    """The work folders recorded for *app*: each absolute path with the
    ``(st_dev, st_ino)`` of every folder the gateway made there. Empty when there is
    no record; an unreadable one is empty too, or ``OSError`` when *strict*."""
    try:
        with open(_work_folder_record(app), encoding="utf-8") as handle:
            # One entry per "\n", "<path>\t<dev>\t<ino>"; a path holding a line
            # break or a tab is never recorded.
            lines = handle.read(1 << 20).split("\n")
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


def _recorded_work_folders(app: str, *, strict: bool = False) -> list[str]:
    """The paths of :func:`_recorded_entries`."""
    return list(_recorded_entries(app, strict=strict))


def _is_recorded(folder: str, app: str, *, refresh: bool = False) -> bool:
    """Whether *folder* is, by name and by identity, a folder the gateway recorded for
    *app*: a copy, or another folder put at the name, is not.

    ``st_dev`` is not stable across remounts (btrfs subvolumes, NFS, some container
    bind mounts), so with *refresh* a recorded folder whose inode still matches is
    recorded again under its new device number. Only for a caller that holds the lock
    and has checked the folder carries the App's mark."""
    try:
        info = os.lstat(folder)
    except OSError:
        return False
    identities = _recorded_entries(app).get(folder, set())
    if (info.st_dev, info.st_ino) in identities:
        return True
    if refresh and any(ino == info.st_ino for _, ino in identities):
        _remember_work_folder(folder, app, (info.st_dev, info.st_ino))
        return True
    return False


def _remember_work_folder(folder: str, app: str, identity: tuple[int, int] | None = None) -> None:
    """Add *folder*, with its identity (read now unless given), to *app*'s record, or
    raise ``OSError``. Caller holds the lock."""
    if "\n" in folder or "\t" in folder:
        raise OSError("a work folder path holds a line break or a tab")
    if identity is None:
        info = os.lstat(folder)
        identity = (info.st_dev, info.st_ino)
    if identity in _recorded_entries(app).get(folder, set()):
        return
    record = _work_folder_record(app)
    os.makedirs(os.path.dirname(record), mode=0o700, exist_ok=True)
    with open(record, "a", encoding="utf-8") as handle:
        handle.write(f"{folder}\t{identity[0]}\t{identity[1]}\n")
        handle.flush()
        os.fsync(handle.fileno())


def _mark_work_folder(folder: str, app: str) -> None:
    """Make sure *folder* carries this gateway's mark for *app*, or raise ``OSError``.

    The mark is written only into a folder that holds nothing else yet: one this call
    just made, or one a first use left when it stopped before the mark was in place.
    It is written whole beside its final name and linked in, so no reader ever sees a
    mark half written and no mark already there is replaced. A staged file a cut-off
    first use left behind stays; it holds only the mark's text."""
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
            # Recorded before it is marked, so an uninstall finds it even after the
            # workspace root moves (``purge_work_folder``).
            _remember_work_folder(folder, app)
            try:
                os.link(staged, mark)
            except FileExistsError:
                raise
            except OSError:
                # A filesystem without hard links (exFAT, FAT, some shares): created
                # exclusively instead, so it never replaces another gateway's mark;
                # one read while it is being written mismatches and is refused.
                fd = os.open(mark, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(want)
                    handle.flush()
                    os.fsync(handle.fileno())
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
    if not _is_recorded(folder, app, refresh=True):
        raise OSError("the work folder is not one this gateway recorded")


def workspace_roots(credential: Any) -> tuple[str, ...]:
    """The folders *credential*'s grant may show a conversation; ``()`` for none.

    An installed App's grant gives its own work folder, ``<workspace root>/apps/<App>``,
    which the gateway makes for it: outside the Kiro Crew data home, where a Bot's
    project may live, and given to no other App. The owner approved the App; the folder
    holds only what that App puts there, so a mount in it shows its session nothing
    another App or the owner keeps. No other caller has a folder yet. Blocking; makes
    the folder when it is missing, and ``GET /v1/crew/grant`` reports it.
    """
    from kiro_crew.dashboard.local_authorization import KIND_INSTALLED

    if credential is None or getattr(credential, "kind", "") != KIND_INSTALLED:
        return ()
    app = str(getattr(credential, "app", "") or "")
    if not app or os.sep in app or app in (".", ".."):
        return ()
    from kiro_crew.config.loader_locations import workspace_root

    try:
        base = os.path.join(str(workspace_root()), "apps")
        folder = os.path.join(base, app)
        with _WORK_FOLDER_LOCK:
            for path in (base, folder):
                try:
                    os.mkdir(path, 0o700)
                except FileExistsError:
                    pass
                # Never through a link: a folder made through one would sit elsewhere.
                if not _real_directory(path):
                    raise OSError("not a real directory")
            # The folder is the App's only when this gateway made it for the App: a
            # folder at the name with files and no such mark is somebody else's.
            _mark_work_folder(folder, app)
    except (OSError, ValueError):
        raise session_mounts.WorkspaceRefused(
            "workspace_not_granted", "this app's work folder cannot be made now"
        ) from None
    # Spelled as made, never resolved: a link anywhere below the workspace root makes
    # the folder fail ``session_mounts.checked_roots``.
    return (os.path.join(base, app),)


def purge_work_folder(app: str) -> bool:
    """Delete *app*'s work folders, each one this gateway made for *app*: the purge of
    an uninstall, so a later App under the name starts with an empty one. Blocking.

    It deletes the folders the sealed record lists, and only those: every folder the
    gateway made is recorded before it is marked, one made under an earlier workspace
    root included, and a copy of one is not. Each is first moved
    aside under a name no App can have, then deleted with its mark last, so a reinstall
    never sees part of it and a later purge can finish one that stopped partway. A
    folder without this gateway's mark for *app*, or one that is a link, is left alone.
    ``False`` when some of the App's files stay; a failure never raises.
    """
    if not app or os.sep in app or app in (".", ".."):
        return True
    try:
        folders = _recorded_work_folders(app, strict=True)
    except OSError:
        logger.warning("could not read an uninstalled app's work folder record", exc_info=True)
        return False
    done = True
    for folder in folders:
        done = _purge_one_work_folder(folder, app) and done
    if done:
        try:
            os.unlink(_work_folder_record(app))
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("could not clear an uninstalled app's work folder record", exc_info=True)
    return done


def _carries_mark(folder: str, app: str) -> bool:
    """Whether *folder*, a real directory, holds this gateway's mark for *app*. Raises
    ``OSError`` when that cannot be read, so a purge keeps the folder's record."""
    try:
        if not _real_directory(folder):
            return False
        fd = os.open(os.path.join(folder, WORK_FOLDER_MARK), os.O_RDONLY | _NOFOLLOW | _NONBLOCK)
    except (FileNotFoundError, NotADirectoryError):
        return False
    try:
        with os.fdopen(fd, encoding="utf-8") as handle:
            return stat.S_ISREG(os.fstat(handle.fileno()).st_mode) and (
                handle.read(4096) == _work_folder_mark(app)
            )
    except (IsADirectoryError, ValueError):
        return False


def _purge_one_work_folder(folder: str, app: str) -> bool:
    """Delete *folder* when it is *app*'s; ``False`` when some of it stays. A missing
    or unmarked folder is ``True``: nothing of the App's is left there. A marked one
    that is not the folder the gateway recorded stays, and is ``False``."""
    base = os.path.dirname(folder)
    if os.path.basename(folder).startswith(_PURGED_PREFIX):
        # A tree an earlier purge moved aside and could not finish deleting.
        return _delete_moved_aside(folder, app)
    try:
        with _WORK_FOLDER_LOCK:
            if not _real_directory(base) or not _carries_mark(folder, app):
                return True
            # Only the very folder the gateway made: a copy or a folder put at the name
            # since holds somebody's files, and they stay, so the purge is not done.
            if not _is_recorded(folder, app, refresh=True):
                return False
            info = os.lstat(folder)
            doomed = os.path.join(base, f"{_PURGED_PREFIX}{uuid.uuid4().hex}")
            # Recorded first, so a delete that stops partway is retried by the next purge.
            _remember_work_folder(doomed, app, (info.st_dev, info.st_ino))
            rename_with_retry(folder, doomed)
    except FileNotFoundError:
        return True
    except (OSError, ValueError):
        logger.warning("could not delete an uninstalled app's work folder", exc_info=True)
        return False
    return _delete_moved_aside(doomed, app)


def _delete_moved_aside(doomed: str, app: str) -> bool:
    """Delete a tree :func:`_purge_one_work_folder` moved aside, its mark last, so a
    tree that still holds the mark is one a retry may finish. ``False`` when some of
    it stays. A tree without the mark is left alone."""
    from kiro_crew.platform_compat import rmtree_force

    try:
        with _WORK_FOLDER_LOCK:
            if not _carries_mark(doomed, app):
                return True
            if not _is_recorded(doomed, app, refresh=True):
                return False
    except OSError:
        logger.warning("could not read an uninstalled app's work folder mark", exc_info=True)
        return False
    clear = True
    try:
        names = os.listdir(doomed)
    except OSError:
        names = []
        clear = False
    for name in names:
        if name == WORK_FOLDER_MARK:
            continue
        path = os.path.join(doomed, name)
        try:
            if _real_directory(path):
                clear = rmtree_force(path) and clear
            elif platform_compat.is_link_or_junction(path):
                # Removed as a link, never walked: its target is not the App's.
                platform_compat.unlink_link_or_junction(path)
            else:
                os.unlink(path)
        except FileNotFoundError:
            continue
        except OSError:
            clear = False
    if clear:
        try:
            os.unlink(os.path.join(doomed, WORK_FOLDER_MARK))
            os.rmdir(doomed)
            return True
        except OSError:
            pass
    logger.warning("could not delete all of an uninstalled app's work folder %s", app)
    return False


def workspace_screens(roots: tuple[str, ...]) -> tuple[str, ...]:
    """The folders a mounted turn hides whole, of which its mounts are reopened, for
    the grant *roots* that ``workspace_roots`` gave: every App's work folder, the
    container ``<workspace root>/apps``, so a turn sees no other App's checkouts.
    Derived from the same roots, never looked up again, so both name one workspace
    root. Every ``apps`` container an earlier workspace root left, which the record
    names and is still a real folder, is hidden too. Blocking."""
    screens = [os.path.dirname(root) for root in roots]
    if screens:
        screens.extend(_recorded_apps_containers())
    return tuple(dict.fromkeys(screens))


def _recorded_apps_containers() -> list[str]:
    """The ``apps`` folders that hold a recorded work folder of any App, real folders only."""
    from kiro_crew import member_records

    out: list[str] = []
    try:
        names = os.listdir(member_records.records_dir(WORK_FOLDERS_KIND))
    except (OSError, ValueError):
        return out
    for name in names:
        for folder in _recorded_work_folders(name):
            container = os.path.dirname(folder)
            try:
                if os.path.realpath(container) == container and stat.S_ISDIR(
                    os.lstat(container).st_mode
                ):
                    out.append(container)
            except (OSError, ValueError):
                continue
    return out


def workspace_forbidden(credential: Any) -> tuple[str, ...]:
    """Folders no mount of *credential*'s may hold or sit inside: the data home's masked
    and read-only leaves and the masks its App declares. Blocking."""
    from kiro_crew.sandbox_leaves import _CREW_HIDDEN_LEAVES, _CREW_READONLY_LEAVES
    from kiro_crew.sandbox_tiers import _relocated_crew_targets

    leaves = (*_CREW_HIDDEN_LEAVES, *_CREW_READONLY_LEAVES)
    app = str(getattr(credential, "app", "") or "")
    if app:
        from kiro_crew.apps.credential_masks import declared_crew_leaves_for

        leaves = (*leaves, *declared_crew_leaves_for(app, builtin=False))
    from kiro_crew.config.paths import config_dir

    home = str(config_dir())
    targets = [os.path.join(home, leaf) for leaf in leaves] + list(_relocated_crew_targets(leaves))
    return tuple(dict.fromkeys(os.path.realpath(t) for t in targets))


def workspace_sealed(credential: Any) -> tuple[str, ...]:
    """The folders *credential*'s App declares read-only for agents (``agentReadOnlyDirs``),
    which a ``read_write`` mount may not reopen. Blocking."""
    app = str(getattr(credential, "app", "") or "")
    if not app:
        return ()
    from kiro_crew.sandbox_tiers import app_declared_readonly_targets

    targets = app_declared_readonly_targets(app, builtin=False, mode=session_mounts.TIER)
    return tuple(dict.fromkeys((*targets, *(os.path.realpath(t) for t in targets))))


def workspace_requested(crew: Any, credential: Any) -> session_mounts.SessionWorkspace:
    """The workspace ``crew`` asks for, judged against *credential*'s grant. Blocking.

    Raises :class:`session_mounts.WorkspaceRefused`. ``sandbox`` alone is the tier
    only, which any caller may ask for: it takes nothing away from the owner.
    """
    from kiro_crew.sandbox import credential_mask_applies

    if not isinstance(crew, dict) or not crew or set(crew) - _CREW_FIELDS:
        raise session_mounts.WorkspaceRefused(
            "invalid_request", "crew may hold sandbox, mounts and workdir, and must hold one"
        )
    # A field that is given is judged, a null included: nothing given is dropped.
    if "sandbox" in crew and crew["sandbox"] != session_mounts.TIER:
        raise session_mounts.WorkspaceRefused("invalid_request", "crew.sandbox must be strict")
    if "workdir" in crew and "mounts" not in crew:
        raise session_mounts.WorkspaceRefused("invalid_request", "crew.workdir needs crew.mounts")
    if "workdir" in crew and not isinstance(crew["workdir"], str):
        raise session_mounts.WorkspaceRefused("invalid_request", "crew.workdir must be a path")
    if "mounts" in crew and (not isinstance(crew["mounts"], list) or not crew["mounts"]):
        raise session_mounts.WorkspaceRefused(
            "invalid_request", "crew.mounts must be a non-empty list"
        )
    if not credential_mask_applies(session_mounts.TIER):
        raise session_mounts.WorkspaceRefused(
            "capability_unavailable", "this Kiro Crew cannot run a conversation in its sandbox"
        )
    if sys.platform == "darwin":
        from kiro_crew.sandbox_delegation import kiro_internal_sandbox_enabled

        # kiro-cli's own sandbox cannot start inside Kiro Crew's Seatbelt, so every turn
        # of a kiro-family Bot would be refused at launch (``acp.launch``).
        if kiro_internal_sandbox_enabled():
            raise session_mounts.WorkspaceRefused(
                "capability_unavailable",
                "kiro-cli's own sandbox is on, and it cannot run inside Kiro Crew's "
                "sandbox; turn it off to run a conversation in the strict sandbox",
            )
    if "mounts" not in crew:
        return session_mounts.SessionWorkspace()
    readonly = session_mounts.readonly_layer()
    return session_mounts.check_workspace(
        crew["mounts"],
        crew.get("workdir"),
        workspace_roots(credential),
        forbidden=workspace_forbidden(credential),
        readonly=readonly,
        sealed=workspace_sealed(credential),
    )


def _create_within_limit(
    store: ConversationStore,
    metadata: dict[str, Any],
    caller: Caller,
    workspace: session_mounts.SessionWorkspace | None = None,
) -> dict[str, Any] | None:
    """A new conversation of *caller*; ``None``, with nothing written, when *caller* is a
    grant that already keeps :data:`GRANT_EMPTY_CONVERSATIONS_MAX` with no turn in them.

    Counted before the write and not under one lock, which every caller's turns share:
    requests that run at the same time can each take the last place.
    """
    if caller.grant is not None:
        empty = sum(1 for record in store.listed(caller) if not record["turns"])
        if empty >= GRANT_EMPTY_CONVERSATIONS_MAX:
            return None
    if workspace is None:
        return store.create(metadata, caller)
    return store.create(metadata, caller, workspace=workspace)


async def _created(
    request: web.Request, metadata: dict[str, Any], crew: Any = None, given: bool = False
) -> web.Response:
    store: ConversationStore = request.app[CONVERSATIONS_KEY]
    workspace: session_mounts.SessionWorkspace | None = None
    if given:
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
                param=refused_ws.param,
            )
    try:
        record = await asyncio.to_thread(
            _create_within_limit, store, metadata, caller_of(request), workspace
        )
    except (OSError, ValueError) as exc:
        logger.warning("Crew API conversation was not recorded: %s", type(exc).__name__)
        return unavailable(request)
    if record is None:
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
    await audit(request, CREATE_OPERATION, f"conversation={record['id']}")
    return web.json_response(served(record, False))


async def _read(request: web.Request) -> web.Response:
    denied = await refused(request, READ_OPERATION)
    if denied is not None:
        return denied
    store: ConversationStore = request.app[CONVERSATIONS_KEY]
    conversation_id = request.match_info["conversation_id"]
    try:
        record = await asyncio.to_thread(store.load, conversation_id, caller_of(request))
    except OSError:
        return unavailable(request)
    # The id is the caller's text until it has this gateway's shape.
    named = conversation_id if is_conversation_id(conversation_id) else "invalid"
    await audit(request, READ_OPERATION, f"conversation={named} found={'yes' if record else 'no'}")
    if record is None:
        return missing(request)
    return web.json_response(served(record, store.is_busy(conversation_id)))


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
    return web.json_response(served(record, store.is_busy(conversation_id)))


async def busy_is_callers(store: ConversationStore, conversation_id: str, caller: Caller) -> bool:
    """Whether a conversation that is taken is *caller*'s, so it may be told it is busy.

    Another caller's conversation reads as absent, with or without a turn running
    in it: a route answers ``409`` only after this says yes. Raises ``OSError`` for
    a record that cannot be read.
    """
    return await asyncio.to_thread(store.load, conversation_id, caller) is not None


async def _delete(request: web.Request) -> web.Response:
    denied = await refused(request, DELETE_OPERATION)
    if denied is not None:
        return denied
    store: ConversationStore = request.app[CONVERSATIONS_KEY]
    responses: ResponseStore = request.app[STORE_KEY]
    conversation_id = request.match_info["conversation_id"]
    caller = caller_of(request)
    if not is_conversation_id(conversation_id):
        await audit(request, DELETE_OPERATION, "conversation=invalid found=no")
        return missing(request)
    # Taken as a turn takes it: a turn that runs is not deleted under, and no turn
    # starts in a conversation that is being deleted.
    if not store.claim(conversation_id):
        try:
            mine = await busy_is_callers(store, conversation_id, caller)
        except OSError as exc:
            logger.warning("Crew API conversation was not read: %s", type(exc).__name__)
            return unavailable(request)
        if not mine:
            await audit(request, DELETE_OPERATION, f"conversation={conversation_id} found=no")
            return missing(request)
        return contract_error(
            409,
            "response_in_progress",
            "the conversation has a turn running",
            request_id_for(request),
        )
    try:
        deleted = await asyncio.to_thread(store.delete, conversation_id, caller, responses)
    except OSError as exc:
        logger.warning("Crew API conversation was not deleted: %s", type(exc).__name__)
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

#: GET /v1/conversations/{conversation_id}. The same checks.
api_conversation_read = owner_route(_read, READ_OPERATION, app_route=("GET", READ_PATH))
