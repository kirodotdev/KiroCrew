"""``GET /v1/crew/chats/{chat_id}/stream``: the route over the running-turn records of
:mod:`crew_api_chat_stream`, which says what it serves, to whom, and how a reader
resumes. The machine owner, and an app on its own chat (``crew_api_app_chats``) while
the running turn is one it started: any other is ``404 turn_not_running`` for it, and its
stream ends once the owner joins that turn. A Shared Crew teammate gets ``403 owner_only``."""

from __future__ import annotations

import asyncio
import hmac
import logging
import re
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_chat_rows, crew_api_event_sse, tab_waits
from kiro_crew.dashboard.chat_handlers import write_sse_or_abort
from kiro_crew.dashboard.crew_api_app_chats import caller_grant, own_chat
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_chat_names import PATH as CHATS_PATH
from kiro_crew.dashboard.crew_api_chat_stream import _Builder, _Turn, book, running
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_stream import encode

logger = logging.getLogger(__name__)

PATH: Final = CHATS_PATH + "/{chat_id}/stream"
#: The audit operation, from the map the app-scope refusal reads.
OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[PATH]
#: The most live streams the machine owner holds open at once. The basis is the most
#: chats one dashboard socket streams (``ws_chunk_scope.MAX_CHUNK_WATCH_SLOTS``). It
#: bounds open sockets and their reader tasks. Not counted among the event streams.
MAX_STREAMS: Final = 64
_RESPONSE_ID: Final = re.compile(r"resp_[0-9a-f]{32}")


def _bad(request: web.Request, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id_for(request))


def _shown(row: dict[str, Any], slot: Any, ctx: Any) -> bool:
    """Whether the caller of *ctx* reaches the chat of *row*: for an app, one of its own
    chats (``crew_api_app_chats``), else a chat the owner's list shows."""
    if ctx.door_grant:
        return own_chat(row, slot, ctx.door_grant)
    return crew_api_chat_rows.listed(row, slot, ctx.is_owner(), shared=ctx.shared)


async def _find(state: Any, chat: str, grant: str = "") -> tuple[dict[str, Any], Any, Any] | None:
    """The sidebar row, live slot and chat list context of the listed chat *chat*; of the
    chat *grant* made (``crew_api_app_chats``) when *grant* is given."""
    from kiro_crew.dashboard.crew_api_chats import _Context

    owner_id = str(getattr(state, "owner_id", "") or "")
    ctx = await asyncio.to_thread(_Context, grant or None, owner_id, door=bool(grant))
    # Minimal rows judge who may reach each chat; only the matched chat is
    # serialized, for the full sidebar row callers read.
    for row, slot in crew_api_chat_rows.live_minimal_rows(state):
        if not _shown(row, slot, ctx):
            continue
        made = crew_api_chat_rows.chat_id(ctx.key, row["history_key"])
        if hmac.compare_digest(made.encode(), chat.encode()):
            full = state.serialize_slot(slot)
            if full.get("history_key") == row["history_key"] and _shown(full, slot, ctx):
                return full, slot, ctx
            return None
    return None


def _still_listed(state: Any, record: _Turn, ctx: Any) -> bool:
    """Whether the chat of *record* is still the one the list shows under its id."""
    slot = state._slots.get(record.key)
    if slot is None:
        # A close took the chat out and has yet to end this stream: keep it for that.
        return record.closing > 0
    row = crew_api_chat_rows.minimal_row(state, slot)
    return _shown(row, slot, ctx) and row.get("history_key") == record.history_key


async def _stream(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.crew_api_conversations import audit
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal

    grant = caller_grant(request)
    denied = None if grant else await _host_owner_refusal(request, OPERATION)
    if denied is not None:
        return denied
    response_id = request.query.get("response_id")
    after_text = request.query.get("starting_after")
    if response_id is not None and not _RESPONSE_ID.fullmatch(response_id):
        return _bad(request, "response_id is not a response id")
    after: int | None = None
    if after_text is not None:
        if response_id is None:
            return _bad(request, "starting_after needs response_id")
        if not (after_text.isascii() and after_text.isdigit()) or len(after_text) > 18:
            return _bad(request, "starting_after must be a whole number")
        after = int(after_text)
    state = request.app.get("state")
    chat = request.match_info["chat_id"]
    request_id = request_id_for(request)
    try:
        if state is None:
            raise RuntimeError("no dashboard state")
        found, loading = await tab_waits.crew_api_find(request, lambda: _find(state, chat, grant))
    except Exception as exc:
        logger.warning("Crew API chat stream read failed: %s", type(exc).__name__)
        return contract_error(503, "instance_unavailable", "the chat is unavailable", request_id)
    if loading is not None:
        return loading
    if found is None:
        await audit(request, OPERATION, "found=no")
        return contract_error(404, "not_found", "no chat has that id", request_id)
    row, _slot, ctx = found
    await audit(request, OPERATION, "found=yes")
    record = running(state, row["key"])
    if record is not None and (
        record.result is not None
        or record.history_key != row["history_key"]
        # An app follows only a turn it started.
        or (grant and record.starter != grant)
    ):
        record = None
    if response_id is not None and (record is None or response_id != record.response_id):
        # A cursor of a run that ended, or that a regenerate replaced, is 410 even
        # when no turn runs now: the reader learns its run is gone, not that it was
        # never there.
        return contract_error(
            410,
            "response_ended",
            "that response is not this chat's running turn; open the stream without "
            "response_id, or read the chat's items",
            request_id,
        )
    if record is None:
        return contract_error(
            404,
            "turn_not_running",
            "no turn is running in this chat; its items hold the reply",
            request_id,
        )
    records = book(state)
    if records is None or records.readers >= MAX_STREAMS:
        return contract_error(
            429,
            "concurrency_limit",
            "too many chat streams are open",
            request_id,
            headers={"Retry-After": "1"},
            extra={"limit": "chat_streams"},
        )
    records.readers += 1
    try:
        return await _serve(request, state, record, chat, ctx, after)
    finally:
        records.readers -= 1


async def _serve(
    request: web.Request, state: Any, record: _Turn, chat: str, ctx: Any, after: int | None
) -> web.StreamResponse:
    resp = crew_api_event_sse.stream_response(request)
    clock = crew_api_event_sse.clock
    builder = _Builder(record, chat)
    let_goes = record.let_goes
    checked_at = clock()

    async def still_valid() -> bool:
        nonlocal checked_at
        checked_at = clock()
        # A reader a close let go is owed its end also once that close is over.
        owed = record.let_goes != let_goes and record.key not in state._slots
        return (owed or _still_listed(state, record, ctx)) and (
            await crew_api_event_sse.credential_still_valid(request, ())
        )

    try:
        await resp.prepare(request)
        events = builder.start()
        sent = 0
        while True:
            changed = record.changed
            # Up to an approval whose id is being read: its settling wakes ``changed``.
            # An app follows a turn up to the owner's steer, then is told it ended.
            cut = record.joined_at if ctx.door_grant else None
            taken, used = builder.take(record.parts[sent:cut])
            sent += used
            events += taken
            stopped = record.let_goes != let_goes or cut is not None
            result = "incomplete" if stopped else record.result
            ended = result is not None and sent == (len(record.parts) if cut is None else cut)
            if ended:
                events += builder.end(result)  # type: ignore[arg-type]
            frames = [
                encode(event)
                for event in events
                if after is None or event["sequence_number"] > after
            ]
            events = []
            revoked = False
            for frame in frames:
                # A write a slow reader holds up stops no check: once a keepalive
                # interval has passed since the last one, check again first.
                if clock() - checked_at >= crew_api_event_sse.HEARTBEAT_SECS:
                    if not await still_valid():
                        revoked = True
                        break
                await write_sse_or_abort(request, resp, frame)
            if revoked or ended:
                break
            due = max(0.0, checked_at + crew_api_event_sse.HEARTBEAT_SECS - clock())
            try:
                await asyncio.wait_for(changed.wait(), due)
            except asyncio.TimeoutError:
                if not await still_valid():
                    break
                await write_sse_or_abort(request, resp, crew_api_event_sse.KEEPALIVE)
    except OSError:
        pass  # the reader left or stopped reading; the headers have left
    return resp


#: The machine owner, and an app on a turn it started in its own chat.
api_chat_stream = owner_route(_stream, OPERATION, app_route=("GET", PATH))
