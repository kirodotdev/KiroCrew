"""``POST /v1/crew/chats/{chat_id}/close`` and ``POST /v1/crew/chats/{chat_id}/reopen``:
the machine owner closes one of their dashboard chats and opens a closed one again.

The machine owner only, with the checks of the chat's stream route: neither path is in
``APP_SERVED_ROUTES``, so the owner gate refuses an app credential, and a Shared Crew
teammate gets ``403 owner_only``. Which chats: the ids ``GET /v1/crew/chats``
lists, also once the chat is closed (``crew_api_closed_chats``); any other id is
``404 not_found``, or ``503 instance_unavailable`` when it may be the id of a saved chat
that could not be read. A close only archives, and no route here deletes a chat.

The close is the dashboard's own (``conductor_close.close_as_person``): it cancels a
running turn, saves the conversation as closed, and for a conductor or a Bot's own chat
closes the workers it still manages. Whether the chat is still listed is asked again in
the step that takes it out of the open chats. A stream that still follows a closed chat's
turn gets its terminal event (:func:`_end_streams`), also when the turn outlives the
close's bounded wait. A cron job's run belongs to the scheduler: closing the job's tab does
not stop it, here as in the dashboard, and the answer and the stream do not say it did.

The reopen is the dashboard's own too (``resume.resume_slot_from_history``), with this
API's rule asked of the saved line and of the built chat before it is shown. It looks for
the transcript first: the dashboard opens an empty chat for a history that is gone, this
route answers ``404``.

Each call says what is true once it returns, so a repeat is a ``200`` that says the chat
was closed, or open, already. A chat whose close still saves it is neither: it opens again
when the save fails, so both routes answer ``409 chat_busy`` until that close is over.
So does a reopen while a workflow's result tab shows the chat's transcript: two tabs must
not write one file, so the dashboard opens no second one either.

After a start an open chat has no slot until the restore built it, and an id does not say
which saved chat it is. So an id no open chat has waits for all of them first, as on the
chat's other routes, and a conductor's close waits until its workers are back. A wait that
runs out is ``503 instance_unavailable`` with nothing done.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import Iterable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Final, cast

from aiohttp import web

from kiro_crew.dashboard import crew_api_chat_rows, crew_api_chat_stream, owed_tabs, tab_waits
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_chat_names import CLOSE_PATH, REOPEN_PATH
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route

if TYPE_CHECKING:
    from kiro_crew.dashboard.chat_handlers import ResumeRefusal
    from kiro_crew.dashboard.crew_api_closed_chats import ClosedChat

logger = logging.getLogger(__name__)

#: The audit operations, from the map the app-scope refusal reads.
CLOSE_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[CLOSE_PATH]
REOPEN_OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[REOPEN_PATH]
#: The refusals of the dashboard's reopen that a later try can pass.
_BUSY_CODES: Final = frozenset({"resume_in_progress", "resume_conflict", "member_resume_conflict"})
#: The ones that say the transcript read is gone or another one took its place.
_GONE_CODES: Final = frozenset(
    {"resume_session_deleted", "resume_identity_mismatch", "slot_not_found"}
)
#: The ones a failed read of the saved line gives too.
_REREAD_CODES: Final = frozenset(
    {"resume_identity_mismatch", "resume_conflict", "member_resume_conflict"}
)
_UNKNOWN: Final = "it is not known whether the chat closed; try again"
_STILL_OPEN: Final = "the chat could not be closed and is still open; try again"


def _not_found(request: web.Request) -> web.Response:
    return contract_error(404, "not_found", "no chat has that id", request_id_for(request))


def _unavailable(request: web.Request, message: str) -> web.Response:
    return contract_error(503, "instance_unavailable", message, request_id_for(request))


def _busy(
    request: web.Request, message: str = "the chat is being closed, reopened or deleted; try again"
) -> web.Response:
    return contract_error(
        409,
        "chat_busy",
        message,
        request_id_for(request),
        headers={"Retry-After": "1"},
        extra={"retry_after": 1},
    )


def _being_closed(state: Any, chat: str, ctx: Any) -> bool:
    """Whether *chat* is out of the open chats, or about to be, for a close that is not over.
    Only a chat the open list would show counts, so any other stays an unknown id."""
    from kiro_crew.dashboard.snapshot_commit import slots_with_a_close_in_flight

    for _name, slot in slots_with_a_close_in_flight(state):
        row = state.serialize_slot(slot)
        if not crew_api_chat_rows.listed(row, slot, ctx.is_owner(), shared=ctx.shared):
            continue
        made = crew_api_chat_rows.chat_id(ctx.key, row["history_key"])
        if hmac.compare_digest(made.encode(), chat.encode()):
            return True
    return False


async def _look(state: Any, chat: str) -> tuple[Any, ClosedChat | None, bool]:
    """The open chat *chat* as the stream route finds it, else the closed one, and whether
    a close of it is not over, which outranks the closed one. Raises when the chats cannot
    be read, or *chat* is not found and may be one that could not be read."""
    from kiro_crew.dashboard.crew_api_chat_stream_route import _find
    from kiro_crew.dashboard.crew_api_chats import _Context
    from kiro_crew.dashboard.crew_api_closed_chats import find_closed

    if state is None:
        raise RuntimeError("no dashboard state")
    found = await _find(state, chat)
    if found is not None:
        return found, None, False
    ctx = await asyncio.to_thread(_Context, None, str(getattr(state, "owner_id", "") or ""))
    closing = _being_closed(state, chat, ctx)
    closed, complete = await find_closed(state, chat, ctx)
    # No await between the lookup and this, so no close can start unseen in between. One that
    # ended during the lookup may have saved after its line was read, so it counts as well.
    busy = _being_closed(state, chat, ctx) or (closing and closed is None)
    if closed is None and not busy:
        # Opened again during the lookup, by a reopen or by a close that could not save.
        found = await _find(state, chat)
        busy = found is None and _being_closed(state, chat, ctx)
        if found is None and not busy and not complete:
            raise RuntimeError("a saved chat that may have this id could not be read")
    return found, closed, busy


async def _still_coming(request: web.Request, state: Any, chat: str) -> web.Response | None:
    """The answer while the start has not brought back every chat *chat* could name."""
    from kiro_crew.dashboard.crew_api_chat_stream_route import _find

    if state is None or owed_tabs.over(state):
        return None
    _found, loading = await tab_waits.crew_api_find(request, lambda: _find(state, chat))
    return loading


def _end_streams(records: Iterable[Any]) -> None:
    """End the stream of each closed chat's turn that has not ended by itself: a turn the
    close cancelled as ``cancelled``, a scheduler's run, which goes on, as ``incomplete``.
    That run's record stays open: the chat can be opened again before the run ends."""
    for record in records:
        if record is None or record.result is not None:
            continue
        if record.elsewhere:
            record.let_go()
        else:
            record.end("cancelled")


def _closed(chat: str, *, already: bool, **more: Any) -> web.Response:
    return web.json_response(
        {
            "object": "chat.closed",
            "id": chat,
            "already_closed": already,
            "closed_workers": [],
            "failed_workers": [],
            **more,
        }
    )


async def _close(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.chat_handlers import (
        SlotCloseError,
        _whole_conductor_line,
        close_as_person,
    )
    from kiro_crew.dashboard.crew_api_app_chats import caller_grant, close
    from kiro_crew.dashboard.crew_api_chat_stream_route import _still_listed
    from kiro_crew.dashboard.crew_api_conversations import audit
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal

    if grant := caller_grant(request):
        return await close(request, grant)
    if (denied := await _host_owner_refusal(request, CLOSE_OPERATION)) is not None:
        return denied
    state = request.app.get("state")
    chat = request.match_info["chat_id"]
    try:
        if (loading := await _still_coming(request, state, chat)) is not None:
            return loading
        found, closed, busy = await _look(state, chat)
        if found is not None:
            # The answer names the workers the close takes along, so they must be back.
            await _whole_conductor_line(state, found[1].key)
    except owed_tabs.ChatStillLoading:
        raise
    except Exception as exc:
        logger.warning("Crew API chat close read failed: %s", type(exc).__name__)
        return _unavailable(request, "the chat is unavailable")
    if busy:
        await audit(request, CLOSE_OPERATION, f"chat={chat} found=closing")
        return _busy(request)
    if found is None:
        await audit(request, CLOSE_OPERATION, "found=no" if closed is None else "found=closed")
        return _not_found(request) if closed is None else _closed(chat, already=True)
    row, slot, ctx = found
    await audit(request, CLOSE_OPERATION, f"chat={chat} found=yes")
    named = cast(Any, SimpleNamespace(key=slot.key, history_key=row["history_key"]))

    def still_listed() -> None:
        # Runs in the step that takes the chat out of the open ones: a chat made
        # incognito, or linked to a channel, while the close waited is not this API's.
        if state._slots.get(slot.key) is not slot or not _still_listed(state, named, ctx):
            raise SlotCloseError("no chat has that id", code="not_found", status=404)

    ids: dict[str, str] = {}
    records: dict[str, Any] = {}
    held: list[Any] = []

    def hold(chat_slot: Any) -> str | None:
        # A chat's turn takes its record away as it ends, so mark the record before that.
        row = state.serialize_slot(chat_slot)
        if not crew_api_chat_rows.listed(row, chat_slot, ctx.is_owner(), shared=ctx.shared):
            return None
        record = crew_api_chat_stream.running(state, chat_slot.key)
        if record is not None and record is not records.get(chat_slot.key):
            record.closing += 1
            held.append(record)
            records[chat_slot.key] = record
        return row["history_key"]

    def before_worker(worker: Any) -> None:
        # Asked as each one closes: a worker can open another while the close runs.
        try:
            history_key = hold(worker)
        except Exception as exc:
            # The worker still closes: a retry would find its chat closed and pass it by.
            logger.warning("Crew API chat close names no worker: %s", type(exc).__name__)
            return
        if history_key is not None:
            ids[worker.key] = crew_api_chat_rows.chat_id(ctx.key, history_key)

    try:
        # The turn of a worker that is open now can end by itself before the close reaches it.
        for open_slot in crew_api_chat_stream.slots_with_a_turn(state):
            hold(open_slot)
        closed_keys, failed_keys = await close_as_person(
            state, slot, slot.key, pre_pop_check=still_listed, before_worker=before_worker
        )
        _end_streams(records.get(key) for key in (slot.key, *closed_keys))
    except SlotCloseError as exc:
        if exc.status == 404:
            return _not_found(request)
        if exc.status == 409:
            # Another close took the chat first.
            return await _after_a_lost_close(request, state, chat)
        logger.warning("Crew API chat not closed: %s", exc.code)
        if state._slots.get(slot.key) is not slot:
            # Its history did not save, and another chat took its place.
            return _unavailable(request, _UNKNOWN)
        return _unavailable(request, _STILL_OPEN)
    except owed_tabs.ChatStillLoading:
        raise
    except Exception as exc:
        logger.warning("Crew API chat close failed: %s", type(exc).__name__, exc_info=True)
        still_open = state._slots.get(slot.key) is slot
        return _unavailable(request, _STILL_OPEN if still_open else _UNKNOWN)
    finally:
        # An ended record stays marked: a slow reader is still owed its end. One that
        # goes on must again be cut when its chat leaves the list some other way.
        for record in held:
            if record.result is None:
                record.closing -= 1
    return _closed(
        chat,
        already=False,
        # A worker the list does not show has no id here and is not named.
        closed_workers=[ids[key] for key in closed_keys if key in ids],
        failed_workers=[ids[key] for key in failed_keys if key in ids],
    )


async def _after_a_lost_close(request: web.Request, state: Any, chat: str) -> web.Response:
    try:
        found, closed, busy = await _look(state, chat)
    except Exception as exc:
        logger.warning("Crew API chat close read failed: %s", type(exc).__name__)
        return _unavailable(request, "the chat is unavailable")
    if found is None and closed is not None and not busy:
        return _closed(chat, already=True)
    return _busy(request)


def _refused(request: web.Request, refusal: ResumeRefusal) -> web.Response:
    """The dashboard's refusal of a reopen, under this contract's codes."""
    if refusal.status == 404 or refusal.code in _GONE_CODES:
        return _not_found(request)
    if refusal.code in _BUSY_CODES:
        return _busy(request)
    logger.warning("Crew API chat not reopened: %s", refusal.code)
    if refusal.status == 409:
        return contract_error(409, "chat_not_reopenable", refusal.error, request_id_for(request))
    return _unavailable(request, "the chat could not be reopened; try again")


async def _read_failed(state: Any, closed: ClosedChat, code: str) -> bool:
    """Whether the refusal *code* of *closed*'s reopen comes from a line that could not be
    read: it still cannot, or it names the transcript the refusal says it does not."""
    try:
        meta, readable = await asyncio.to_thread(
            state.conversation_log.get_metadata_status, closed.stem
        )
    except Exception:
        return True
    return not readable or (
        code == "resume_identity_mismatch" and meta.get("created_at") == closed.created_at
    )


def _reopened(chat: str, *, already: bool) -> web.Response:
    return web.json_response({"object": "chat.reopened", "id": chat, "already_open": already})


async def _reopen(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.chat_handlers import ResumeRefusal, resume_slot_from_history
    from kiro_crew.dashboard.crew_api_chats import _Context
    from kiro_crew.dashboard.crew_api_closed_chats import listable
    from kiro_crew.dashboard.crew_api_conversations import audit
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal

    if (denied := await _host_owner_refusal(request, REOPEN_OPERATION)) is not None:
        return denied
    state = request.app.get("state")
    chat = request.match_info["chat_id"]
    try:
        if (loading := await _still_coming(request, state, chat)) is not None:
            return loading
        found, closed, busy = await _look(state, chat)
        ctx = await asyncio.to_thread(_Context, None, str(getattr(state, "owner_id", "") or ""))
    except Exception as exc:
        logger.warning("Crew API chat reopen read failed: %s", type(exc).__name__)
        return _unavailable(request, "the chat is unavailable")
    if found is not None:
        await audit(request, REOPEN_OPERATION, f"chat={chat} found=open")
        return _busy(request) if found[1].is_closing else _reopened(chat, already=True)
    if busy:
        await audit(request, REOPEN_OPERATION, f"chat={chat} found=closing")
        return _busy(request)
    if closed is None:
        await audit(request, REOPEN_OPERATION, "found=no")
        return _not_found(request)
    await audit(request, REOPEN_OPERATION, f"chat={chat} found=closed")
    name, history_key = closed.identity
    gone = ResumeRefusal("no chat has that id", "slot_not_found", 404)
    unread = ResumeRefusal("the saved chat could not be read", "saved_chat_unreadable", 503)

    async def line_still_listed(_slot: Any) -> ResumeRefusal | None:
        meta, readable = await asyncio.to_thread(
            state.conversation_log.get_metadata_status, closed.stem
        )
        if not readable:
            return unread
        line = {**meta, "closed": closed.marked}
        kept = bool(meta) and listable(closed.stem, line, ctx) == closed.identity
        return None if kept else gone

    def built_as_listed(slot: Any) -> ResumeRefusal | None:
        row = state.serialize_slot(slot)
        kept = row.get("history_key") == history_key and crew_api_chat_rows.listed(
            row, slot, ctx.is_owner(), shared=ctx.shared
        )
        return None if kept else gone

    try:
        outcome = await resume_slot_from_history(
            state,
            name=name,
            history_key=history_key,
            caller_label=request.remote or "",
            expected_created_at=closed.created_at,
            containment=line_still_listed,
            final_check=built_as_listed,
        )
    except owed_tabs.ChatStillLoading:
        raise
    except Exception as exc:
        logger.warning("Crew API chat reopen failed: %s", type(exc).__name__, exc_info=True)
        return _unavailable(request, "the chat could not be reopened; try again")
    if (refusal := outcome.refusal) is not None:
        if refusal.code in _REREAD_CODES and await _read_failed(state, closed, refusal.code):
            refusal = unread
        return _refused(request, refusal)
    shown: Any = outcome.slot
    if outcome.already_live and built_as_listed(shown) is not None:
        if crew_api_chat_rows.is_result_tab(shown.key, shown):
            return _busy(
                request, "an open workflow result tab shows this chat; close that tab and try again"
            )
        # Another tab shows this transcript, under a rule or an id of its own.
        return _not_found(request)
    return _reopened(chat, already=outcome.already_live)


#: The machine owner only: no app credential reaches either.
api_chat_close = owner_route(_close, CLOSE_OPERATION, app_route=("POST", CLOSE_PATH))
api_chat_reopen = owner_route(_reopen, REOPEN_OPERATION)
