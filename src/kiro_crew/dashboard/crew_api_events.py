"""``GET /v1/crew/events``: the event stream of one conversation, or the instance stream,
as paged JSON or SSE.

What this route serves so far:

* The machine owner, and an app credential of local authorization, as the
  conversation routes do. A Shared Crew teammate and an internal caller get
  ``403 owner_only`` before anything is read and before any wait or stream begins,
  whichever stream they ask for.
* A caller reads the stream of a conversation it started and of no other: the
  owner's own, or the ones an app's grant opened. Another caller's conversation
  answers ``404 not_found`` before its events are read, as an id nobody was given
  does, so no cursor, ``latest_seq`` or ``410`` of it is ever answered.
* An app credential needs ``conversations:read`` for a conversation stream, and
  ``chats:list`` or ``bots:wake`` for its own grant's instance stream
  (``403 insufficient_scope`` without the one it needs, whatever other scope let it
  through the route's row). On its instance stream it is sent only the event types
  of the scopes its token holds now (:data:`INSTANCE_EVENT_SCOPES`), so a token
  refreshed to fewer scopes than its grant holds is sent no type it lost. A page
  whose ``has_more`` is false was read to its ``latest_seq``, so the reader may
  continue from there, and an SSE stream moves the reader's last event id past the
  events it is not sent (``crew_api_event_sse``): no read looks at them twice.
  Both are answered before anything is read or counted.
* The conversation stream, with ``?conversation=conv_...``: the events
  ``turn.started``, ``message.created`` and ``turn.completed`` of the turns
  ``POST /v1/responses`` runs in the conversation (``crew_api_responses``), and the
  approval events of the tool prompts those turns wait on. An event holds ids and a
  result word, never a message's text: the texts are read from
  ``GET /v1/conversations/{conversation_id}/items``.
* The instance stream, with no ``conversation`` (``crew_api_instance_events``),
  numbered from 1 on its own for each reader. The owner's holds
  ``conversation.created``, ``conversation.deleted``, ``grant.revoked``,
  ``chat.created``, ``chat.updated``, ``chat.closed``, ``chat.turn.started``,
  ``chat.turn.completed``, ``question.requested`` and ``question.resolved``
  (``crew_api_question_index``) and the end of each wake the owner sent; a grant's holds
  those same chat events for the chats its chat list shows
  (``crew_api_chat_list_events``, ``crew_api_chat_turn_events``) and
  ``bot.turn.completed`` for the turns its wakes
  ran (``crew_api_bot_wake``). The ``bot`` parameter is not read.
* ``since=c``: the events with ``seq > c``, at most ``limit`` of them (0 to
  :data:`LIMIT_MAX`, default :data:`LIMIT_DEFAULT`). Without ``since``: only events
  from now on. ``410 resync_required`` for a cursor past the newest event, for one
  below an event that could not be written, for one that would pass over an event
  a full stream dropped, and for any cursor while the stream is broken
  (``crew_api_event_records``).
* ``wait=n`` (0 to :data:`WAIT_MAX_SECS`): when there is nothing to answer yet, the
  request stays open until the stream's next event or for ``n`` seconds, and then
  answers what there is.
* ``Accept: text/event-stream``: the same stream as Server-Sent Events
  (``crew_api_event_sse``). Its cursor is ``Last-Event-ID`` when that header is sent
  and not empty, else ``since``; ``limit`` and ``wait`` are checked and not used.
* At most :data:`MAX_WAITING` waiting requests and SSE streams at once for each
  caller (the owner, and each grant whichever of its tokens it sends), of both
  streams counted together; one more is ``429 concurrency_limit`` before any wait or
  frame. One caller's count never refuses another's request. Closing the gateway
  ends every wait and every stream.
* An app credential is judged again after each read and before anything of it is sent
  (:func:`_judged`), and while its SSE stream is open (``crew_api_event_sse``): a grant
  revoked, expired or paused meanwhile, or a credential that lost a scope the read uses,
  gets the 401 or 403 it would get now, and no events.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import sys
from collections.abc import Callable, Collection
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_decision_card_events
from kiro_crew.dashboard import crew_api_event_sse as event_sse
from kiro_crew.dashboard import crew_api_question_index, decision_cards_gate, tab_waits
from kiro_crew.dashboard.crew_api_auth import (
    OWNER_ONLY_PUBLIC_ROUTES,
    app_credential_refusal_for,
)
from kiro_crew.dashboard.crew_api_chat_names import SCOPE as CHATS_SCOPE
from kiro_crew.dashboard.crew_api_conversations import (
    CONVERSATIONS_KEY,
    Caller,
    ConversationStore,
    audit,
    caller_of,
    missing,
    refused,
    unavailable,
)
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_event_records import (
    DECISION_CARD_REQUESTED,
    DECISION_CARD_RESOLVED,
    EventLog,
    Resync,
)
from kiro_crew.dashboard.crew_api_instance_events import (
    BOT_TURN_COMPLETED,
    CHAT_CLOSED,
    CHAT_CREATED,
    CHAT_TURN_COMPLETED,
    CHAT_TURN_STARTED,
    CHAT_UPDATED,
    OWNER_STREAM,
    RESPONSE_ENDS,
    TYPES,
    is_stream_key,
)
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_reads import _Invalid, _whole_number
from kiro_crew.dashboard.crew_api_response_records import RETENTION_LOCK, is_conversation_id
from kiro_crew.dashboard.crew_api_scopes import (
    APP_REFUSED,
    CREDENTIAL_KEY,
    LAST_CHECK_KEY,
    Refusal,
)
from kiro_crew.dashboard.crew_api_stream_pool import stream_ask, stream_write
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

PATH: Final = "/v1/crew/events"
#: Not a ``.read``: a read removes a conversation whose retention is over and moves
#: a damaged file aside.
OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH]

#: The contract's page sizes and its longest wait.
LIMIT_MAX: Final = 1000
LIMIT_DEFAULT: Final = 100
WAIT_MAX_SECS: Final = 30
#: The most waiting requests and SSE streams at once. A proposal: the contract's own
#: proposed ceiling of event streams for one user, 10, as the accepted amendment (8)
#: of the operation applies it to waits. Counted for each caller on its own.
MAX_WAITING: Final = 10
#: The owner's key in the count of waits and streams. A grant's key is its id.
OWNER_COUNT: Final = "owner"
#: The scope a conversation stream needs, whatever else the route's row admits.
CONVERSATION_SCOPE: Final = "conversations:read"
#: The event types a grant's instance stream holds, each with the scope a credential
#: must hold now to be sent it. A token refreshed to fewer scopes than its grant's is
#: sent only the types of the scopes it holds; a type not named here is sent to none.
INSTANCE_EVENT_SCOPES: Final = MappingProxyType(
    {
        CHAT_CREATED: CHATS_SCOPE,
        CHAT_UPDATED: CHATS_SCOPE,
        CHAT_CLOSED: CHATS_SCOPE,
        CHAT_TURN_STARTED: CHATS_SCOPE,
        CHAT_TURN_COMPLETED: CHATS_SCOPE,
        BOT_TURN_COMPLETED: "bots:wake",
        # A background turn's end names a turn in one of the grant's conversations.
        **dict.fromkeys(RESPONSE_ENDS, CONVERSATION_SCOPE),
    }
)
#: The scopes of which a grant's instance stream needs one.
INSTANCE_SCOPES: Final = tuple(dict.fromkeys(INSTANCE_EVENT_SCOPES.values()))
#: The event types the owner is not sent while the ``decision_cards`` preview is off.
_CARD_TYPES: Final = frozenset({DECISION_CARD_REQUESTED, DECISION_CARD_RESOLVED})
#: The header a browser's ``EventSource`` sends on reconnect: the last ``id:`` it read.
LAST_EVENT_ID: Final = "Last-Event-ID"
SSE: Final = "text/event-stream"


@dataclass(frozen=True)
class _Stream:
    """One stream a request reads: where its events are, which of them, and how a
    page after a cursor is read (``None`` when the stream names nothing). Blocks."""

    log: EventLog
    key: str
    read: Callable[[str, int | None, int], dict[str, Any] | None]
    #: What the audit row says the request named.
    named: str
    #: The scopes that chose what *read* gives. A credential that lost one while the
    #: request was open is sent nothing more on it. No default: a stream that names none
    #: is judged on none, so each says which, and the owner's own streams say so too.
    needs: frozenset[str]


def _read(
    store: ConversationStore,
    conversation_id: str,
    since: int | None,
    limit: int,
    caller: Caller,
) -> dict[str, Any] | None:
    """The page of *caller*'s conversation, or ``None`` when it names none of theirs.
    The record and the stream are read under one lock, so a delete comes before both
    or after both. Blocks."""
    with RETENTION_LOCK:
        if store.load(conversation_id, caller) is None:
            return None
        return store.events.events_after(conversation_id, since, limit)


def _conversation_stream(store: ConversationStore, conversation_id: str, caller: Caller) -> _Stream:
    def read(cid: str, since: int | None, limit: int) -> dict[str, Any] | None:
        # Looked up at each call: a test reads through it.
        return _read(store, cid, since, limit, caller)

    # An owner's request carries no app credential, so nothing is asked of it.
    needs = frozenset({CONVERSATION_SCOPE})
    return _Stream(store.events, conversation_id, read, f"conversation={conversation_id}", needs)


def _held_types(scopes: Collection[str]) -> frozenset[str]:
    """The instance event types a credential holding *scopes* is sent."""
    return frozenset(kind for kind, scope in INSTANCE_EVENT_SCOPES.items() if scope in scopes)


def _sent(log: EventLog, key: str, since: int, limit: int, types: frozenset[str]) -> dict[str, Any]:
    """The page after *since* of the events of *types* alone, at most *limit* of them.

    The bound of the scan: one ``events_after`` call, which reads the stream file once
    (at most ``MAX_FILE_BYTES``) and looks at every event after *since*. The page holds
    the last ``seq`` it looked at as :data:`~crew_api_event_sse.SCANNED`: the newest
    ``seq`` when ``has_more`` is false, else the last event it holds. A read that starts
    there looks at none of the events of other types before it again. Blocks.
    """
    page = log.events_after(key, since, sys.maxsize)
    kept = [event for event in page["events"] if event["type"] in types]
    more = len(kept) > limit
    return {
        **page,
        "events": kept[:limit],
        "has_more": more,
        event_sse.SCANNED: kept[limit - 1]["seq"] if more else page["latest_seq"],
    }


def _instance_stream(store: ConversationStore, key: str, scopes: Collection[str] | None) -> _Stream:
    """The instance stream of *key*: the owner's, or a grant's own. Blocks.

    *scopes* are those of the app credential that reads a grant's stream, ``None`` for
    the owner: such a reader is sent only the types its scopes name now. The owner is
    sent every type, but no decision card's event while that preview is off.
    """
    from kiro_crew.dashboard.crew_api_chat_turn_events import lose_missed_grant_lines

    log = store.instance
    types = None if scopes is None else _held_types(scopes)
    # The owner's own stream asks for none.
    needs = frozenset() if scopes is None else frozenset(INSTANCE_SCOPES) & frozenset(scopes)

    def read(stream_key: str, since: int | None, limit: int) -> dict[str, Any]:
        # Before every read, an open SSE stream's and a long poll's included: a turn
        # that ended while the grant record was unreadable skipped the grants, so
        # their readers must be told to resync first.
        lose_missed_grant_lines()
        if types is None or since is None or not limit:
            page = log.events_after(stream_key, since, limit)
            if types is None:
                # A page with no cursor holds no event. The preview is read at each page
                # with a card's event, so a switch holds for an open stream too.
                held = any(e["type"] in _CARD_TYPES for e in page["events"])
                if since is None or not held or decision_cards_gate.enabled():
                    return page
                return _sent(log, stream_key, since, limit, frozenset(TYPES) - _CARD_TYPES)
            return {**page, "events": [e for e in page["events"] if e["type"] in types]}
        return _sent(log, stream_key, since, limit, types)

    return _Stream(log, key, read, "stream=instance", needs)


def _too_many(request: web.Request) -> web.Response:
    return contract_error(
        429,
        "concurrency_limit",
        "too many event streams are open or waiting",
        request_id_for(request),
        headers={"Retry-After": "1"},
        extra={"limit": "event_streams"},
    )


def _resync_required(request: web.Request, resync: Resync) -> web.Response:
    return contract_error(
        410,
        "resync_required",
        "the cursor cannot be continued from; read the current state, then "
        "continue from latest_seq",
        request_id_for(request),
        extra={"oldest_seq": resync.oldest_seq, "latest_seq": resync.latest_seq},
    )


def _last_event_id(request: web.Request) -> int | None:
    """The ``Last-Event-ID`` cursor, ``None`` when absent or empty; ``_Invalid`` else."""
    raw = request.headers.get(LAST_EVENT_ID, "")
    if not raw:
        return None
    # The bounds ``since`` has (``_whole_number``).
    if not raw.isascii() or not raw.isdigit() or len(raw) > 9:
        raise _Invalid(f"{LAST_EVENT_ID} must be a whole number")
    return int(raw)


def _full(counter: EventLog, who: str) -> bool:
    """Whether *who* already holds every wait and stream one caller may."""
    return counter.waits.get(who, 0) >= MAX_WAITING


def _hold(counter: EventLog, who: str) -> None:
    counter.waits[who] = counter.waits.get(who, 0) + 1


def _release(counter: EventLog, who: str) -> None:
    left = counter.waits.get(who, 0) - 1
    if left > 0:
        counter.waits[who] = left
    else:
        # No row is kept for a caller that holds nothing: a grant can be revoked.
        counter.waits.pop(who, None)


async def _app_refusal(request: web.Request, conversation_id: str | None) -> web.Response | None:
    """Why an app credential may not read the stream it asks for, or ``None``.

    The route's row lets a credential through that holds any one of its scopes. A
    conversation stream is the class ``conversations:read`` names, and the grant's
    own instance stream the classes ``chats:list``, ``bots:wake`` and
    ``conversations:read`` name: it holds only the ends of the chats that scope lists,
    of the turns the grant woke and of its own background turns. A chat's or a wake's
    end is written only to a grant that holds its scope; a background turn's
    ``response.*`` end is always written and is left out when the stream is read, for a
    credential without ``conversations:read``.
    """
    credential = request.get(CREDENTIAL_KEY)
    if credential is None:
        return None
    needed = (CONVERSATION_SCOPE,) if conversation_id is not None else INSTANCE_SCOPES
    headers: dict[str, str] | None = None
    if conversation_id is None and not is_stream_key(credential.grant_id):
        # Not a grant local authorization made: it has no instance stream.
        refusal = Refusal("owner_only", APP_REFUSED, "owner_only")
        headers = {"X-Auth-Required": "true"}
    elif not set(needed) & set(credential.scopes):
        wanted = " or ".join(needed)
        refusal = Refusal("insufficient_scope", f"needs {wanted}", "insufficient_scope")
    else:
        return None
    caller = str(request.get("user") or "unknown")

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=OPERATION,
            outcome="denied",
            source="crew_api",
            resources="stream=instance" if conversation_id is None else "stream=conversation",
            error=refusal.audit,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:  # the audit row must never change the outcome
        logger.warning("No audit row written for %s (denied, %s)", OPERATION, refusal.audit)
    return refusal.response(request, headers)


async def _chat_refusal(request: web.Request, conversation_id: str | None) -> web.Response | None:
    """Why the caller may not read a chat's stream, or ``None``: it serves the machine
    owner alone (``403 owner_only`` to an app credential, whatever its scopes), and a
    request names a chat or a conversation, not both (``400``)."""
    if request.get(CREDENTIAL_KEY) is not None:
        caller = str(request.get("user") or "unknown")

        def write() -> None:
            sel().log_api_access(
                caller=caller,
                operation=OPERATION,
                outcome="denied",
                source="crew_api",
                resources="stream=chat",
                error="owner_only",
            )

        try:
            await asyncio.to_thread(write)
        except Exception:  # the audit row must never change the outcome
            logger.warning("No audit row written for %s (denied, owner_only)", OPERATION)
        return Refusal("owner_only", APP_REFUSED, "owner_only").response(
            request, {"X-Auth-Required": "true"}
        )
    if conversation_id is not None:
        return contract_error(
            400,
            "invalid_request",
            "name a chat or a conversation, not both",
            request_id_for(request),
        )
    return None


def _lists(state: Any, chat: str, key: bytes, is_owner: Any, shared: bool) -> bool:
    """Whether the chat list lists *chat* now. On the loop, where the slots change.
    Every listed chat is compared, so the time taken does not say where."""
    import hmac

    from kiro_crew.dashboard import crew_api_chat_rows

    slots = dict(state._slots)
    hit = False
    for row in state.serialize_slots():
        slot = slots.get(str(row.get("key") or ""))
        if not crew_api_chat_rows.listed(row, slot, is_owner, shared=shared):
            continue
        mine = crew_api_chat_rows.chat_id(key, row["history_key"])
        hit = hmac.compare_digest(mine, chat) or hit
    return hit


async def chat_stream(request: web.Request, chat: str) -> _Stream | None:
    """The stream of the chat *chat* names, started on its first open, or ``None`` when
    ``GET /v1/crew/chats`` does not list that chat to the owner now. Every live chat is
    compared each time; no id is kept that maps to a chat."""
    from kiro_crew.dashboard import crew_api_chat_events, crew_api_chat_rows
    from kiro_crew.dashboard.crew_api_chat_event_records import gateway_chat_log, is_chat_id
    from kiro_crew.dashboard.crew_api_chats import owner_test
    from kiro_crew.dashboard.token_secret import _get_secret
    from kiro_crew.shared_crew.owner import owner_principal_ids
    from kiro_crew.shared_crew.preview import preview_enabled

    if not is_chat_id(chat):
        return None
    state = request.app["state"]
    owner_id = str(getattr(state, "owner_id", "") or "")

    def facts() -> tuple[bytes, Any, bool]:
        key = crew_api_chat_rows.id_key(_get_secret())
        return key, owner_test(owner_principal_ids(owner_id)), preview_enabled()

    def start() -> None:
        gateway_chat_log().create(chat)
        crew_api_chat_events.opened(state, chat)

    key, is_owner, shared = await asyncio.to_thread(facts)
    if not _lists(state, chat, key, is_owner, shared):
        return None
    await stream_ask(request, start)
    if not _lists(state, chat, key, is_owner, shared):
        # A close took the chat out while its stream started: the list compare may
        # have removed the stream before this start wrote it again.
        await stream_write(crew_api_chat_events.closed, chat, state)
        return None
    log = gateway_chat_log()
    # Served to the machine owner alone (:func:`_chat_refusal`), who holds no scopes.
    return _Stream(log, chat, log.page, "stream=chat", frozenset())


async def _refusal_now(
    request: web.Request, stream: _Stream, found: bool | None
) -> web.Response | None:
    """The refusal of a finished read of *stream* whose credential would not be let in now
    with every scope the stream uses, else ``None`` and the read's ``allowed`` row: a
    refused one has its ``denied`` row alone. *found* is whether the stream was there,
    ``None`` for a read that did not finish, which has no row."""
    denied = await app_credential_refusal_for(request, stream.needs)
    if denied is None and found is not None:
        await audit(request, OPERATION, f"{stream.named} found={'yes' if found else 'no'}")
    return denied


async def _judged(
    request: web.Request, stream: _Stream, answer: web.Response, found: bool | None
) -> web.Response:
    """*answer*, what a finished read of *stream* told, when the credential that asked
    would be let in now with every scope the stream uses; else its refusal, which holds
    no event and no ``seq``. Every answer of a read leaves through here: a check before
    the read would not see what was taken away during it. An owner's request carries no
    app credential and is not judged. *found* as in :func:`_refusal_now`. The route's row
    asks for any one scope, and waits while an App is being updated, so the stream's own
    scopes are asked for last too (:data:`crew_api_scopes.LAST_CHECK_KEY`)."""
    request[LAST_CHECK_KEY] = functools.partial(
        app_credential_refusal_for, request, stream.needs, expired_ok=True
    )
    denied = await _refusal_now(request, stream, found)
    return answer if denied is None else denied


async def _page(
    request: web.Request,
    counter: EventLog,
    who: str,
    stream: _Stream,
    since: int | None,
    limit: int,
    wait: int,
) -> tuple[web.Response, bool | None]:
    """What a JSON read of *stream* finds, not yet judged, and whether the stream was
    there (:func:`_judged`). *counter* and *who* are those of :func:`_sse`."""
    log, key = stream.log, stream.key
    found: bool | None = None
    # Listening before the read: an event written between the two ends the wait.
    heard = log.listen(key)
    try:
        page = await stream_ask(request, stream.read, key, since, limit)
        found = page is not None
        if page is None:
            return missing(request), found
        if wait and not page["events"] and limit:
            if _full(counter, who):
                return _too_many(request), found
            # A request with no cursor waits for what comes after this moment, and a
            # filtered read for what comes after the events it looked at.
            cursor = page["latest_seq"] if since is None else page.get(event_sse.SCANNED, since)
            _hold(counter, who)
            try:
                await asyncio.wait_for(asyncio.shield(heard), wait)
            except asyncio.TimeoutError:
                pass
            finally:
                _release(counter, who)
            page = await stream_ask(None, stream.read, key, cursor, limit)
            if page is None:
                return missing(request), False
    except Resync as resync:
        # A stream that asks for a resync is there, on the first read too.
        return _resync_required(request, resync), True
    except OSError as exc:
        logger.warning("Crew API event stream was not read: %s", type(exc).__name__)
        return unavailable(request), found
    finally:
        log.unlisten(key, heard)
    # Where a filtered read stopped looking is no field of the page.
    page.pop(event_sse.SCANNED, None)
    return web.json_response(page), found


async def _sse(
    request: web.Request, counter: EventLog, who: str, stream: _Stream, since: int | None
) -> web.StreamResponse:
    """*stream* as SSE from *since*, or the refusal that opens none. *counter* holds
    the count of the waits and streams of each caller, *who* is this one's key."""
    log, key = stream.log, stream.key
    # Listening before the read: an event written between the two ends the first wait.
    heard = log.listen(key)
    counted = False
    try:
        page = await stream_ask(request, stream.read, key, since, LIMIT_MAX)
        if page is None:
            return await _judged(request, stream, missing(request), False)
        if _full(counter, who):
            return await _judged(request, stream, _too_many(request), True)
        _hold(counter, who)
        counted = True
        # The first frame names a ``seq`` of the page just read.
        denied = await _refusal_now(request, stream, True)
        if denied is not None:
            return denied
        cursor = page["latest_seq"] if since is None else since
        return await event_sse.serve(
            request, log, key, stream.read, page, cursor, heard, stream.needs
        )
    except Resync as resync:
        return await _judged(request, stream, _resync_required(request, resync), True)
    except OSError as exc:
        logger.warning("Crew API event stream was not read: %s", type(exc).__name__)
        return await _judged(request, stream, unavailable(request), None)
    finally:
        if counted:
            _release(counter, who)
        log.unlisten(key, heard)


async def _events(request: web.Request) -> web.StreamResponse:
    denied = await refused(request, OPERATION)
    if denied is not None:
        return denied
    caller = caller_of(request)
    sse = SSE in request.headers.get("Accept", "")
    conversation_id = request.query.get("conversation")
    chat = request.query.get("chat")
    # Before anything is read or counted, whatever else the request sends.
    if chat is not None:
        denied = await _chat_refusal(request, conversation_id)
    else:
        denied = await _app_refusal(request, conversation_id)
    if denied is not None:
        return denied
    try:
        since = _whole_number(request, "since", 0, None)
        limit = _whole_number(request, "limit", 0, LIMIT_MAX)
        wait = _whole_number(request, "wait", 0, WAIT_MAX_SECS) or 0
        resumed = _last_event_id(request) if sse else None
    except _Invalid as invalid:
        return contract_error(400, "invalid_request", str(invalid), request_id_for(request))
    limit = LIMIT_DEFAULT if limit is None else limit
    store: ConversationStore = request.app[CONVERSATIONS_KEY]
    if chat is not None:
        try:
            found, loading = await tab_waits.crew_api_find(
                request, lambda: chat_stream(request, chat)
            )
        except OSError as exc:
            logger.warning("Crew API chat stream was not opened: %s", type(exc).__name__)
            return unavailable(request)
        if loading is not None:
            return loading
        if found is None:
            await audit(request, OPERATION, "chat=unknown found=no")
            return missing(request)
        stream = found
    elif conversation_id is None:
        try:
            credential = request.get(CREDENTIAL_KEY)
            scopes = None if credential is None else credential.scopes
            stream = await asyncio.to_thread(
                _instance_stream, store, caller.grant or OWNER_STREAM, scopes
            )
        except OSError as exc:
            logger.warning("Crew API event stream was not read: %s", type(exc).__name__)
            return unavailable(request)
    elif not is_conversation_id(conversation_id):
        await audit(request, OPERATION, "conversation=invalid found=no")
        return missing(request)
    else:
        stream = _conversation_stream(store, conversation_id, caller)
    # The waits and streams of one caller count against that caller's own ceiling.
    counter = store.events
    who = caller.grant or OWNER_COUNT
    if sse:
        return await _sse(request, counter, who, stream, since if resumed is None else resumed)
    answer, there = await _page(request, counter, who, stream, since, limit, wait)
    return await _judged(request, stream, answer, there)


async def close_event_waits(app: web.Application) -> None:
    """An ``on_shutdown`` step: end every wait and every stream, so no request holds
    the gateway open, and take away the instance and chat streams' open markers.

    The queued chat-turn lines are waited for first (``drain_chat_turn_writes``). When
    one is still pending at its bound, the markers stay: the next gateway answers the
    instance streams' readers ``410 resync_required`` rather than let a finished turn
    go unseen. They stay too while a grant that missed a turn during a grant-record
    outage cannot yet be marked (``lose_missed_grant_lines``), and when the chat
    list's book cannot be kept (``crew_api_chat_list_events.save_book``). The owner's
    stream keeps its marker while a question its readers may know has no written end, or a
    decision card's change was not told.
    """
    from kiro_crew.dashboard import crew_api_chat_event_records as chat_records
    from kiro_crew.dashboard.crew_api_chat_events import close_streams, unfinished_chats
    from kiro_crew.dashboard.crew_api_chat_list_events import save_book
    from kiro_crew.dashboard.crew_api_chat_list_events import stop as stop_chat_list_events
    from kiro_crew.dashboard.crew_api_chat_turn_events import (
        drain_chat_turn_writes,
        lose_missed_grant_lines,
    )

    # Nothing more is published once shutdown begins; the book below holds the rest.
    stop_chat_list_events(app.get("state"))
    store: ConversationStore = app[CONVERSATIONS_KEY]
    store.events.close()
    # A chat's own streams end with the others. Their markers stay until queued
    # writes drain and the shutdown steps below finish.

    close_streams()
    try:
        instance = await asyncio.to_thread(lambda: store.instance)
    except Exception as exc:  # noqa: BLE001 - the other shutdown steps still run
        # The records cannot be found: no stream of them was opened or written.
        logger.warning("Crew API instance stream was not closed: %s", type(exc).__name__)
        return
    written = await drain_chat_turn_writes()
    if not written:
        # No disk work and no lock here: a wedged write still holds RETENTION_LOCK.
        instance.close()
        logger.warning("Crew API instance stream markers kept: a chat turn line is unwritten")
        return
    # A grant still owed a resync keeps its marker, so the next gateway tells it.
    settled = await stream_write(lose_missed_grant_lines)
    instance.close()
    if not settled:
        logger.warning("Crew API instance stream markers kept: a grant is owed a resync")
        return
    # The chat list's book, which the next gateway compares its first list with.
    if not await asyncio.to_thread(save_book, app.get("state")):
        logger.warning("Crew API instance stream markers kept: the chat list book is unwritten")
        return
    # A question still waiting, or one whose end the stop dropped, keeps the marker when
    # a reader may know it. So does a decision card's change the stop dropped.
    dashboard = app.get("state")
    if crew_api_question_index.unfinished(dashboard) or crew_api_decision_card_events.unfinished(
        dashboard
    ):
        await stream_write(instance.closed_cleanly, frozenset({OWNER_STREAM}))
    else:
        await stream_write(instance.closed_cleanly)
    if chat_records._gateway is not None:
        # A turn still running, or one whose end the stop dropped, keeps its marker.
        keep = unfinished_chats(app.get("state"))
        await stream_write(chat_records._gateway.closed_cleanly, keep)


#: GET /v1/crew/events. An app credential is judged by the route's row; every other
#: caller by the owner gate, then by the machine-owner check in the handler.
api_events = owner_route(_events, OPERATION, app_route=("GET", PATH))
