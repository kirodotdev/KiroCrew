"""Chats an app opens in the owner's sidebar: ``crew.chat`` on ``POST /v1/conversations``,
and ``POST /v1/conversations/{conversation_id}/archive``.

A conversation an app's grant creates with ``crew.chat`` is also one chat in the
owner's dashboard. The chat is a slot of its own, opened when the conversation is
made, under the key ``resp-g-c-<conversation hex>`` (``crew_api_work_chat_terms``). It
belongs to the grant: its ``app`` is the grant's claim. Tool calls wait for the owner,
except calls the owner lets this app run unattended, whoever typed the message. Its
row in the sidebar carries the app's name (``crew_chat_app`` on the slot and its metadata line).
A History resume restores app authority only when the protected conversation record
binds that grant to this transcript and the chat is not archived, checked again
under the construction mark; the editable metadata alone grants no authority.

* Who: an app credential whose grant holds ``chats:write`` (403 ``insufficient_scope``
  otherwise) while the ``installed_app_crew_api`` feature preview is on. With the
  preview off, ``crew.chat`` is ignored, and the answer carries no ``crew.chat``. The
  machine owner has the dashboard and is answered 400. ``crew.chat`` with
  ``crew.workdir``, and a turn that asks for ``text.format`` ``json_schema``, are 400.
* ``crew.chat`` holds ``title`` (at most 80 characters), ``folder`` (a name, at most
  100) and ``tags`` (names in the owner's tag list). The folder is the one this grant
  made under that name, made when there is none; the owner's own folders are never
  used. Tag names resolve with the vocabulary's ``lower()`` comparison and are
  deduplicated by resolved id; the record keeps each exact stripped spelling once.
  More than 100 names as sent is 422 ``invalid_request``, with the cap and received
  count in the message; nothing is created. A tag the owner's list does not hold, or
  that the owner's tag rules keep from an app, is 400 ``invalid_request``.
* The conversation record starts with a private ``chat.opening`` flag. Public
  readers omit pending snapshots, even after rollback releases the construction
  mark. The record drops the flag and emits ``conversation.created`` under the
  store lock before the birth transcript is written. History sees only committed
  conversations. The construction mark lasts until the birth write finishes.
  A failed final record write discards the pending record without a public event;
  a failed discard stays invisible. A failed birth deletes the committed record
  with ``conversation.deleted`` and removes its metadata-only transcript, or closes
  it if removal is impossible. If record deletion fails, the app can read the chat
  as closed and delete it. A crash before finalization leaves an invisible pending
  record; one after finalization but before birth leaves a closed conversation.
  Startup restore skips pending records. A folder this request made is removed
  only if unused and its full record is unchanged, and no completed chat adopted
  it, even if that chat has closed. Cancellation drains folder assignment, all
  creation writes and rollback before the slot can publish.
* Each turn of the conversation runs in that slot (``crew_api_responses``), one at a
  time: a turn while one runs, the owner's included, or while the chat is being
  opened is 409 ``response_in_progress``.
  A turn while a question card there waits on the owner's answer is 409
  ``response_in_progress`` too, and leaves the card open. A turn after the owner
  closed the chat is 409 ``chat_closed``, after an archive 409 ``chat_archived``, and
  one that names another Bot than the chat runs now (its last turn's, or the one the
  owner picked or switched it to) 409 ``chat_bot_fixed``.
* Archive closes the slot as the tab's close button does (``close_slot``): the
  owner's History keeps the transcript. The conversation stays readable with
  ``crew.chat.state`` ``archived``. ``DELETE`` archives first. Both refuse with
  404 ``not_found`` while its grant-owned slot is under construction, and
  409 ``response_in_progress`` while it is being closed, before changing the
  conversation record; a failed owner close can restore it.
  A close reservation lasts through the durable write. History reopening in that
  interval gets no app claim or label. Detached owner chats remain untouched and
  do not affect archive/delete answers, which follow the durable record result.

Grant authorization construction and the grant and memory reads run together off
the event loop.

Opening a chat is charged to the grant's session-create budget
(``create_rate_limit.SESSION_CREATE``): past it, 429 ``rate_limited``. Its live
slots count against ``session.max_per_creator`` as a session creator's do
(``creator_slot_cap_refusal``): past it, 429 ``concurrency_limit``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from typing import Any, AsyncIterator, Awaitable, Callable, Final, Iterator

from aiohttp import web

from kiro_crew.dashboard import crew_api_work_chat_terms as terms
from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX, session_memory_mode
from kiro_crew.dashboard.crew_api_scopes import CREDENTIAL_KEY

logger = logging.getLogger(__name__)

#: A chat's ``state``: open in the sidebar, archived by its app, or closed by the owner.
OPEN: Final = "open"
ARCHIVED: Final = "archived"
CLOSED: Final = "closed"
_FIELDS: Final = frozenset({"slot", "title", "folder", "tags", "archived"})


class ChatRefused(Exception):
    """Why a chat is not opened, driven or archived: the status, code and message."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ChatAsk:
    """What ``crew.chat`` asked for, checked."""

    title: str
    folder: str
    tags: tuple[str, ...]


def _preview_on() -> bool:
    from kiro_crew import edition_locks
    from kiro_crew.apps.crew_api_grant import PREVIEW_NAME

    return bool(edition_locks.preview_on(PREVIEW_NAME))


def _text(given: Any, name: str, most: int) -> str:
    if given is None:
        return ""
    if not isinstance(given, str) or len(given.strip()) > most:
        raise ChatRefused(400, "invalid_request", f"crew.chat.{name} is a string of at most {most}")
    text = given.strip()
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ChatRefused(400, "invalid_request", f"crew.chat.{name} holds a control character")
    return text


def asked(request: web.Request, body: dict[str, Any]) -> ChatAsk | None:
    """The chat *body* asks for, ``None`` when it asks for none or the preview is off.

    Raises :class:`ChatRefused` for a caller that may not open one and for a
    ``crew.chat`` of the wrong shape. Reads the live config.
    """
    crew = body.get("crew")
    if crew is None or (isinstance(crew, dict) and "chat" not in crew):
        return None
    if not _preview_on():
        return None
    if not isinstance(crew, dict) or not isinstance(crew["chat"], dict):
        raise ChatRefused(400, "invalid_request", "crew.chat must be an object")
    chat = crew["chat"]
    if set(chat) - {"title", "folder", "tags"}:
        raise ChatRefused(400, "invalid_request", "crew.chat holds title, folder and tags only")
    credential = request.get(CREDENTIAL_KEY)
    if credential is None:
        raise ChatRefused(
            400, "invalid_request", "crew.chat opens a chat for an app; the owner has the dashboard"
        )
    if not credential.allows(terms.SCOPE):
        raise ChatRefused(403, "insufficient_scope", f"needs {terms.SCOPE}")
    folder = _text(chat.get("folder"), "folder", terms.FOLDER_MAX)
    if folder.startswith(".") or "/" in folder or "\\" in folder:
        raise ChatRefused(400, "invalid_request", "crew.chat.folder is a name, not a path")
    tags = chat.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(tag, str) and tag.strip() for tag in tags):
        raise ChatRefused(400, "invalid_request", "crew.chat.tags is a list of tag names")
    if len(tags) > terms.TAGS_MAX:
        raise ChatRefused(
            422,
            "invalid_request",
            f"crew.chat.tags holds at most {terms.TAGS_MAX} names; got {len(tags)}",
        )
    return ChatAsk(
        title=_text(chat.get("title"), "title", terms.TITLE_MAX),
        folder=folder,
        tags=tuple(dict.fromkeys(tag.strip() for tag in tags)),
    )


def slot_key(conversation_id: str) -> str:
    return terms.SLOT_PREFIX + conversation_id.removeprefix("conv_")


def _committed_chat(name: str, history_key: str, meta: dict[str, Any]) -> dict[str, Any] | None:
    """Read a committed chat, return None if absent, or raise OSError if unreadable."""
    from kiro_crew.dashboard.crew_api_conversations import Caller, ConversationStore
    from kiro_crew.history import transcript_stem

    claim = meta.get("app")
    if not (
        name.startswith(terms.SLOT_PREFIX)
        and transcript_stem(history_key) == transcript_stem("dashboard:" + name)
        and isinstance(claim, str)
        and claim.startswith(LOCAL_GRANT_APP_PREFIX)
    ):
        return None
    conversation_id = "conv_" + name.removeprefix(terms.SLOT_PREFIX)
    record = ConversationStore().load(
        conversation_id, Caller(claim.removeprefix(LOCAL_GRANT_APP_PREFIX))
    )
    chat = record.get("chat") if record is not None else None
    if not isinstance(chat, dict) or chat.get("slot") != name:
        return None
    return chat


def _resume_binding(
    name: str, history_key: str, meta: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None]:
    """Read the chat once and return its claim, empty if absent, or None if unknown.

    The chat distinguishes a confirmed record with an unreadable grant store from
    an unreadable record. Only the former can safely keep its existing claim.
    """
    from kiro_crew.dashboard import local_authorization

    try:
        chat = _committed_chat(name, history_key, meta)
    except OSError:
        return None, None
    if chat is not None and chat.get("opening"):
        return None, None
    if chat is None or chat.get("archived") is not False:
        return chat, ""
    claim = str(meta["app"])
    try:
        grant = local_authorization.gateway_local_authorization().grant(
            claim.removeprefix(LOCAL_GRANT_APP_PREFIX)
        )
    except Exception:  # noqa: BLE001 - a read failure must not confer owner authority
        return chat, None
    return chat, claim if grant is not None else ""


def bound_resume_app(name: str, history_key: str, meta: dict[str, Any]) -> str:
    """Return the bound claim, or refuse an unreadable conversation record.

    Blocks on disk: History resume calls this off-loop, before and during construction.
    Missing, foreign, archived or permanently ended bindings confer no app authority.
    Stored app rows remain subject to replay guards. A paused grant or an unreadable
    grant store keeps the claim only after the conversation record confirms it.
    An unreadable conversation raises HTTP 503, so History can retry without
    publishing a detached tab; the construction caller rolls back on this exception.
    """
    chat, claim = _resume_binding(name, history_key, meta)
    if claim is None:
        if chat is None:
            raise web.HTTPServiceUnavailable(
                text=json.dumps(
                    {
                        "error": "chat binding is unavailable; try again",
                        "code": "instance_unavailable",
                    }
                ),
                content_type="application/json",
            )
        return str(meta["app"])
    return claim


def restored_line(meta: dict[str, Any], name: str, history_key: str) -> dict[str, Any] | None:
    """Restore a metadata line after checking its binding once. Blocks on disk.

    An unreadable conversation returns None: open-tab restore keeps the reopen key
    and no startup reader publishes a slot.
    An archived chat or one whose grant ended becomes the owner's plain chat.
    An unreadable grant store keeps the claim only when the record confirms it.
    """
    if not (meta and name.startswith(terms.SLOT_PREFIX) and meta.get("app")):
        return meta
    chat, claim = _resume_binding(name, history_key, meta)
    if chat is None and claim is None:
        return None
    if claim or claim is None:
        return meta
    return {key: value for key, value in meta.items() if key not in ("app", terms.LABEL_KEY)}


@contextmanager
def closing(state: Any, key: str) -> Iterator[None]:
    """Fence History's app authority until the durable close operation finishes.

    Only the event loop accesses this set. The caller holds the conversation claim
    and drains record writes before releasing this reservation, even on cancellation.
    """
    keys = getattr(state, "_crew_chat_closing", None)
    if keys is None:
        keys = state._crew_chat_closing = set()
    keys.add(key)
    try:
        yield
    finally:
        keys.discard(key)


async def recheck_resume_app(slot: Any, history_key: str, meta: dict[str, Any], app: str) -> None:
    """Recheck a prefetched claim while the caller holds the construction mark.

    History reopening during archive or delete becomes a plain owner chat. Otherwise
    re-read the binding after checking the fence, so an earlier delete is visible.
    An authenticated app resume keeps its independently checked request claim.
    An unreadable conversation raises HTTP 503; the caller removes the constructed
    slot and releases its mark before propagating the retryable response.
    """
    if app or not slot._app:
        return
    # Slots bind their broadcast callback to the gateway that owns their lifecycle.
    state = getattr(slot._on_message, "__self__", None)
    if state is None or slot.key in getattr(state, "_crew_chat_closing", ()):
        slot._app = ""
    else:
        slot._app = await asyncio.to_thread(bound_resume_app, slot.key, history_key, meta)
    if not slot._app:
        setattr(slot, terms.LABEL_ATTR, None)


def checked(raw: Any, conversation_id: str) -> bool:
    """Whether *raw* is a stored ``chat`` field of conversation *conversation_id*."""
    return (
        isinstance(raw, dict)
        and set(raw) in (_FIELDS, _FIELDS | {"opening"})
        and isinstance(raw.get("opening", False), bool)
        and raw["slot"] == slot_key(conversation_id)
        and isinstance(raw["title"], str)
        and isinstance(raw["folder"], str)
        and isinstance(raw["tags"], list)
        and all(isinstance(tag, str) for tag in raw["tags"])
        and isinstance(raw["archived"], bool)
    )


def record_of(ask: ChatAsk, conversation_id: str) -> dict[str, Any]:
    """The ``chat`` field a conversation record keeps of *ask*."""
    return {
        "slot": slot_key(conversation_id),
        "title": ask.title,
        "folder": ask.folder,
        "tags": list(ask.tags),
        "archived": False,
    }


def owned_slot(slots: Any, record: dict[str, Any]) -> Any:
    """The live slot whose claim belongs to this unarchived conversation's grant.

    History can reuse a slot key for an owner's plain chat; the key alone does not
    authorize exposing that chat's activity to the app.
    """
    chat = record["chat"]
    if chat["archived"] or slots is None:
        return None
    slot = slots.get(chat["slot"])
    if slot is None or slot._app != LOCAL_GRANT_APP_PREFIX + record["created_by_grant"]:
        return None
    return slot


def chat_state(record: dict[str, Any], slots: Any) -> str:
    """:data:`ARCHIVED`, :data:`OPEN` for its grant's live slot, else :data:`CLOSED`."""
    if record["chat"]["archived"]:
        return ARCHIVED
    return OPEN if owned_slot(slots, record) is not None else CLOSED


def served(record: dict[str, Any], slots: Any) -> dict[str, Any]:
    """The ``crew.chat`` of a Conversation, exposing only its grant's live state."""
    chat = record["chat"]
    return {
        "title": chat["title"],
        "folder": chat["folder"] or None,
        "tags": list(chat["tags"]),
        "state": chat_state(record, slots),
    }


async def _folder_id(state: Any, name: str, claim: str) -> tuple[str, dict[str, Any] | None]:
    """The folder id and a deep copy of its created record, or None when reused.

    Looked up and made under the folders lock, so parallel opens naming one absent
    folder make it once.
    """
    from kiro_crew.dashboard.chat_folders_records import FolderCapError, create_folder_record

    try:
        made = await create_folder_record(state, name=name, request_app=claim, reuse_own_name=True)
    except FolderCapError:
        raise ChatRefused(
            403, "folder_limit_reached", "the sidebar holds the most folders it can"
        ) from None
    except OSError:
        raise ChatRefused(503, "instance_unavailable", "the chat could not be saved") from None
    created = None if made.get("reused") else copy.deepcopy(made)
    return str(made["id"]), created


async def _drop_unused_folder(state: Any, folder_id: str, created: dict[str, Any]) -> None:
    """Remove an unchanged folder only if no live or committed chat adopted it.

    The folder lock protects the check; committed adoption survives closing the tab.
    """
    from kiro_crew.dashboard.chat_folders_records import folder_ids_filed_into

    def _drop(folders: list[dict[str, Any]]) -> tuple[bool, None]:
        in_use = any(getattr(slot, "folder_id", "") == folder_id for slot in state._slots.values())
        if (
            in_use
            or folder_id in folder_ids_filed_into(state)
            or any(str(f.get("parent_id") or "") == folder_id for f in folders)
        ):
            return False, None
        before = len(folders)
        folders[:] = [f for f in folders if str(f.get("id") or "") != folder_id or f != created]
        return len(folders) != before, None

    try:
        await state.mutate_folders(_drop)
    except Exception:  # noqa: BLE001 - the refusal it follows is the answer
        logger.warning("Crew API chat folder %s was not removed", folder_id, exc_info=True)


async def _tag_ids(state: Any, names: tuple[str, ...]) -> list[str]:
    """The ids of the owner's tags *names*, judged as an app's tag write is."""
    from kiro_crew.dashboard.chat_tag_grants import refresh_cache

    if names:
        await asyncio.to_thread(refresh_cache)
    return _checked_tag_ids(state, names)


def _checked_tag_ids(state: Any, names: tuple[str, ...]) -> list[str]:
    """Resolve names and authorize against the live vocabulary and installed grants cache.

    The final caller holds the tag write lock across cache refresh, this check and
    assignment, with no await between the check and assignment.
    """
    from kiro_crew.dashboard.chat_tag_grants import capture_grants_snapshot
    from kiro_crew.dashboard.chat_tags_policy import agent_slot_tags_refusal

    if not names:
        return []
    by_name = {str(tag.get("name") or "").lower(): tag.get("id") for tag in state._tags}
    ids: list[str] = []
    for name in names:
        tag_id = by_name.get(name.lower())
        if not isinstance(tag_id, str):
            raise ChatRefused(
                400,
                "invalid_request",
                "crew.chat.tags names a tag the owner's tag list does not hold",
            )
        if tag_id not in ids:
            ids.append(tag_id)
    snapshot = capture_grants_snapshot()
    if agent_slot_tags_refusal(state, [], ids, snapshot) is not None:
        raise ChatRefused(
            400, "invalid_request", "the owner's tag rules keep a tag of crew.chat.tags from an app"
        )
    return ids


@asynccontextmanager
async def open_chat(
    request: web.Request,
    conversation_id: str,
    ask: ChatAsk,
    finish_record: Callable[[], Awaitable[None]],
) -> AsyncIterator[Any]:
    """Keep a newborn unpublished until its record and birth line both commit.

    Push suspension covers only allocation and its construction mark, with no await.
    The caller writes the pending conversation record at yield. finish_record
    commits it and its creation event before the birth line publishes to History.
    The construction mark stays through the birth write. Failed finalization
    discards pending records; failed births publicly delete committed records and
    remove their metadata-only transcripts. Other chats publish during storage waits.
    The slot takes its folder id before the assignment task yields, so another
    open's rollback sees it even while this newborn is unpublished.
    After the folder lock is released, the tag write lock covers a fresh grants
    cache read, the final tag check and assignment. It is released before birth IO.
    """
    from kiro_crew.dashboard import local_authorization
    from kiro_crew.dashboard.chat_folders_records import note_folder_filed
    from kiro_crew.dashboard.chat_handlers import (
        _persist_birth_line,
        _retract_failed_newborn,
    )
    from kiro_crew.dashboard.chat_tag_grants import refresh_cache
    from kiro_crew.dashboard.chat_tags_store import _tags_write_lock
    from kiro_crew.dashboard.chat_utils_awaits import run_to_completion
    from kiro_crew.dashboard.create_rate_limit import SESSION_CREATE, allow_create
    from kiro_crew.dashboard.crew_api_responses import MAX_LIVE_SLOTS
    from kiro_crew.dashboard.state import creator_slot_cap_refusal

    state = request.app["state"]
    credential = request[CREDENTIAL_KEY]
    claim = LOCAL_GRANT_APP_PREFIX + credential.grant_id
    if state.live_slot_count() >= MAX_LIVE_SLOTS:
        raise ChatRefused(429, "concurrency_limit", "too many sessions are live")
    # The per-creator cap the session-control verbs use: the grant is charged the
    # slots whose app it is (``creator_slot_count``), so one app cannot fill the table.
    if (cap_reason := creator_slot_cap_refusal(state, claim)) is not None:
        raise ChatRefused(429, "concurrency_limit", cap_reason)
    if not allow_create(SESSION_CREATE, claim):
        raise ChatRefused(429, "rate_limited", "this app opened too many chats just now")

    def read_grant() -> tuple[dict[str, Any] | None, str]:
        authorization = local_authorization.gateway_local_authorization()
        return authorization.grant(credential.grant_id), authorization.memory_setting(
            credential.grant_id
        )

    try:
        grant, memory = await asyncio.to_thread(read_grant)
    except Exception:  # noqa: BLE001 - no record text is kept
        raise ChatRefused(503, "instance_unavailable", "the grant record is unavailable") from None
    if grant is None:
        raise ChatRefused(403, "grant_paused", "the grant does not work now")
    # Finish all read-only checks before creating a slot or a folder.
    await _tag_ids(state, ask.tags)
    key = slot_key(conversation_id)
    if state.get_slot(key) is not None:
        raise ChatRefused(500, "internal_error", "the chat could not be opened")
    # Grant and tag reads yield. Reserve the last place before the folder step,
    # with no await between these checks and the slot allocation.
    if state.live_slot_count() >= MAX_LIVE_SLOTS:
        raise ChatRefused(429, "concurrency_limit", "too many sessions are live")
    if (cap_reason := creator_slot_cap_refusal(state, claim)) is not None:
        raise ChatRefused(429, "concurrency_limit", cap_reason)
    with state.suspend_slots_push():
        slot = state.get_or_create_slot(key, app=claim, memory_mode=session_memory_mode(memory))
        # Push suspension alone does not hide the slot from direct snapshot readers.
        state.begin_slot_construction(key)
    folder_id = ""
    folder_created: dict[str, Any] | None = None
    record_written = record_committed = committed = False

    async def assign_folder() -> None:
        nonlocal folder_id, folder_created
        folder_id, folder_created = await _folder_id(state, ask.folder, claim)
        slot.folder_id = folder_id

    async def persist_birth() -> None:
        nonlocal record_committed, committed
        await finish_record()
        record_committed = True
        committed = await _persist_birth_line(state, slot)
        if committed:
            note_folder_filed(state, folder_id)

    def retract_birth() -> None:
        log = state.conversation_log
        if log is None:
            return
        history_key = "dashboard:" + key
        try:
            if log.delete_if_metadata_only(history_key, lambda meta: meta.get("app") == claim):
                return
        except OSError:
            logger.warning("Crew API chat %s transcript could not be removed", key)
        # A concurrent message or unreadable file must not be deleted by rollback.
        try:
            log.update_metadata_if(
                history_key, {"closed": True}, lambda meta: meta.get("app") == claim
            )
        except OSError:
            logger.warning("Crew API chat %s transcript could not be closed", key)

    async def finish() -> None:
        try:
            if not committed:
                if record_written:
                    from kiro_crew.dashboard.crew_api_conversations import (
                        CONVERSATIONS_KEY,
                        STORE_KEY,
                        caller_of,
                    )

                    store = request.app[CONVERSATIONS_KEY]
                    try:
                        if record_committed:
                            await asyncio.to_thread(
                                store.delete,
                                conversation_id,
                                caller_of(request),
                                request.app[STORE_KEY],
                            )
                        else:
                            await asyncio.to_thread(
                                store.discard_opening, conversation_id, caller_of(request)
                            )
                    except OSError:
                        logger.warning("Crew API chat %s conversation was not removed", key)
                if record_committed:
                    await asyncio.to_thread(retract_birth)
                _retract_failed_newborn(state, slot)
                if folder_created is not None:
                    await _drop_unused_folder(state, folder_id, folder_created)
        finally:
            state.end_slot_construction(key)
            state.push_slots_update()

    try:
        if ask.folder:
            await run_to_completion(assign_folder())
        setattr(
            slot,
            terms.LABEL_ATTR,
            {"id": credential.grant_id, "name": str(grant["client_name"])},
        )
        if ask.title:
            slot.title = ask.title
            slot._titled = True
        slot.folder_id = folder_id
        async with _tags_write_lock(state):
            await asyncio.to_thread(refresh_cache)
            slot.tags = _checked_tag_ids(state, ask.tags)
        slot._dirty = True
        # _created writes the pending record before the transcript can exist.
        yield slot
        record_written = True
        await run_to_completion(persist_birth())
        if not committed:
            raise ChatRefused(503, "instance_unavailable", "the chat could not be saved")
    finally:
        await run_to_completion(finish())


def slot_for_turn(state: Any, chat: dict[str, Any], claim: str) -> Any:
    """The live slot a turn of *chat* runs in, or :class:`ChatRefused`."""
    if chat["archived"]:
        raise ChatRefused(409, "chat_archived", "the chat was archived")
    if chat["slot"] in getattr(state, "_slots_under_construction", ()):
        raise ChatRefused(409, "response_in_progress", "the chat is being opened")
    slot = state.get_slot(chat["slot"])
    if slot is None or getattr(slot, "_app", "") != claim or slot.is_closing:
        raise ChatRefused(409, "chat_closed", "the owner closed the chat")
    if slot.running or (slot.task is not None and not slot.task.done()):
        raise ChatRefused(409, "response_in_progress", "a turn is running in the chat")
    return slot


def bound_bot(session_key: str) -> str:
    """The Bot the execution record of *session_key* picks, ``""`` for none. Blocking.

    The owner's picker writes this record without a message, and turn admission runs
    the Bot it names, so it fixes the chat's Bot as an earlier turn does. A template
    pick, no record and a record that cannot be read answer ``""``: admission reads
    the same record and refuses a turn it cannot resolve.
    """
    from kiro_crew.config import KiroCrewConfig, live
    from kiro_crew.execution_context import member_config_for_id, read_session_execution

    try:
        execution = read_session_execution(session_key)
        if execution is None or execution.selection_kind != "member":
            return ""
        if execution.member_id is None:
            return execution.selection_name
        name, _member = member_config_for_id(
            live.snapshot() or KiroCrewConfig.load(), execution.member_id
        )
    except Exception:  # noqa: BLE001 - admission answers an unreadable record
        logger.debug("Crew API chat %s: its Bot pick is not readable", session_key, exc_info=True)
        return ""
    return str(name)


async def turn_slot(state: Any, chat: dict[str, Any], claim: str) -> tuple[Any, str]:
    """The slot a turn of *chat* runs in, its window loaded, and :func:`bound_bot`.

    The window of a slot restored after a restart and the execution record are read
    off the loop. Both reads yield, so the slot is checked again after them; the
    caller judges it with no await before it reserves the slot.
    """
    from kiro_crew.dashboard.chat_utils_slots import effective_session_key
    from kiro_crew.dashboard.state import load_window_off_loop

    slot = slot_for_turn(state, chat, claim)
    await load_window_off_loop(slot)
    bound = await asyncio.to_thread(bound_bot, effective_session_key(slot))
    again = slot_for_turn(state, chat, claim)
    if again is not slot or getattr(slot, "window_pending", False):
        # Replaced or reloaded meanwhile: what was read is not this slot's.
        raise ChatRefused(409, "response_in_progress", "the chat changed; try again")
    return slot, bound


def retains_binding(state: Any, key: str) -> bool:
    """Inspect the slot lifecycle on its serving loop, without awaiting between reads.

    Unknown state preserves the binding. The next gateway read can reclaim it once
    the loop is available; shutdown must not make an open chat look closed.
    """
    from concurrent.futures import Future, TimeoutError

    from kiro_crew.dashboard.snapshot_commit import slots_with_a_close_in_flight

    def inspect() -> bool:
        return (
            key in state._slots
            or key in state._slots_under_construction
            or any(name == key for name, _slot in slots_with_a_close_in_flight(state))
        )

    loop = state.serving_loop
    if loop is None or not loop.is_running():
        return True
    if state._running_loop() is loop:
        return inspect()
    result: Future[bool] = Future()

    def snapshot() -> None:
        if result.set_running_or_notify_cancel():
            result.set_result(inspect())

    try:
        loop.call_soon_threadsafe(snapshot)
        # Bound a worker's wait if shutdown stops the loop after scheduling.
        return result.result(timeout=30)
    except (RuntimeError, TimeoutError):
        result.cancel()
        return True


async def close(state: Any, chat: dict[str, Any], claim: str) -> None:
    """Close *chat*'s slot as the tab's close button does; nothing when it is gone.

    Only this grant's claim authorizes closing or reporting a busy slot. Detached
    owner slots are ignored, including their construction and close-in-flight state.
    Raises :class:`ChatRefused` while an owned slot runs a turn, is being constructed
    or closed, and when its close did not commit.
    """
    from kiro_crew.dashboard.chat_handlers import close_slot
    from kiro_crew.dashboard.snapshot_commit import slots_with_a_close_in_flight

    key = chat["slot"]
    slot = state._slots.get(key)
    owned_closes = [
        closing_slot
        for name, closing_slot in slots_with_a_close_in_flight(state)
        if name == key and getattr(closing_slot, "_app", "") == claim
    ]
    if (slot is None or getattr(slot, "_app", "") != claim) and not owned_closes:
        return
    if key in state._slots_under_construction or owned_closes:
        raise ChatRefused(409, "response_in_progress", "the chat is being opened or closed")
    if slot.running or (slot.task is not None and not slot.task.done()):
        raise ChatRefused(409, "response_in_progress", "a turn is running in the chat")
    try:
        await close_slot(state, slot, slot.key)
    except Exception:  # noqa: BLE001 - the gateway put the slot back
        logger.warning("Crew API chat %s did not close", chat["slot"], exc_info=True)
        raise ChatRefused(503, "instance_unavailable", "the chat could not be closed") from None
