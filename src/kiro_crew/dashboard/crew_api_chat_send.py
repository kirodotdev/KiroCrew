"""``POST /v1/crew/chats/{chat_id}/messages``: send a message to one of the user's
dashboard chats, so another client of the owner's own continues a chat the owner opened
in the dashboard.

The machine owner only, with the checks of the chat's stream route: it is not in
``APP_SERVED_ROUTES``, so the owner gate refuses an app credential, and a Shared Crew
teammate gets ``403 owner_only``. Which chats: exactly the ids ``GET /v1/crew/chats``
lists to the machine owner now; any other is ``404 not_found``.

The message takes the path a message typed in the dashboard takes, ``POST /api/chat``
(``chat_send``), called in this process on a clone of the request that keeps the caller's
identity, its peer address included. The chat's own agent, model and approval mode apply,
and what that path refuses is refused here with its status and code. Only the text and the
ids of the files that go with it (``crew_api_chat_files``) come from the caller. As the
dashboard's default does, a message sent while a turn runs joins that turn, which declines
an approval the turn waits on
(``steer_supersedes_approval``); when it cannot join, it waits in the chat's queue. In a
Bot's own chat (``responsive_chat``) it waits when the turn waits on an approval or a
question, and one the running turn does not take stops that turn and starts the next.
``when_busy: "queue"`` asks for the wait instead (``crew_api_chat_when_busy``), and is
``409 chat_busy`` when a scheduled job holds the chat's session as the send starts. That is
looked at once: a job that starts during the send is missed, and the message is sent. While
that job has the session the message's turn waits for it, so the answer can be ``accepted``.

The answer is ``202`` with the message's id and what became of it:

* ``started``: a turn opened for it, named by ``response_id``;
* ``steered``: it joined a running turn, named by ``response_id``;
* ``queued``: it waits. The turn that takes it names it in ``crew.message_ids`` of the
  ``Response`` its chat stream sends (``crew_api_chat_stream``);
* ``no_turn``: it is settled and no turn will ever open for it: the dashboard answered it
  itself (``/clear``), or its turn failed before it started. Only a row the chat holds says
  so (:func:`_settled_without_a_turn`);
* ``accepted``: it was taken and no turn is known for it. One can still open: none opened
  within :data:`OPEN_WAIT_SECS`, or nothing says what became of it.

The status is what was true when the gateway looked, right after the last save
(:func:`_became`, the one place it is picked). What happens later is told by the chat's
stream and items, not by this answer. The answer kept for a key is that same answer.

No chat is ever made here. The live slot found for the id travels with the request
(:data:`_TARGET_KEY`), and ``chat_send`` asks :func:`named_chat_gone` in the same step
that would make a missing slot.

The message's id is stored as the row's ``meta.sendId``, on the queue entry too. A client's
own ``sendId`` of that form is dropped (:func:`sent_meta`).

With an ``Idempotency-Key`` the key and the message's id are on disk before the message is
sent (``crew_api_idempotency.keep_first``). When no answer was kept, a retry sends nothing:
it is ``202 accepted`` with that id when the saved chat holds the message (:func:`_taken`),
else ``404 idempotency_result_gone``: the message may or may not have been sent.
It can still wait in the queue, which the chat's items do not show, so the caller retries
with the same key, not with a new one. A chat that closes once it holds the message, before
the wait, is ``404 not_found``, and a retry with its key sends nothing. All of this holds
for the 24 hours a key is kept; after them the same key sends the message.

The ``202`` comes only once the chat's file holds the message (:func:`_stored`), so an
answer never outlives it. When that cannot be confirmed the answer is ``503``: the message
may or may not reach the agent.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Final, cast

from aiohttp import web

from kiro_crew import history_archive_tail
from kiro_crew.dashboard import (
    crew_api_chat_files,
    crew_api_chat_stream,
    crew_api_idempotency,
    tab_waits,
)
from kiro_crew.dashboard.crew_api_app_chats import GRANT_META_KEY
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_chat_names import MESSAGES_PATH
from kiro_crew.dashboard.crew_api_chat_when_busy import (
    CHOICES,
    FIELD,
    QUEUE,
    STEER,
    cannot_wait,
    delivery_fields,
)
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route

logger = logging.getLogger(__name__)

#: The audit operation, from the map the app-scope refusal reads.
OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[MESSAGES_PATH]
#: The largest body, the bound of a ``POST /v1/responses`` request
#: (``crew_api_response_records.MAX_REQUEST_BYTES``).
BODY_MAX: Final = 1024 * 1024
#: How long the answer waits for the message's turn to open. A number we chose, with no
#: measurement behind it: a chat's first turn starts its agent before the turn opens.
#: Past it the message is still taken, and the answer is ``accepted``.
OPEN_WAIT_SECS: Final = 30.0
#: How long the answer tries to save the chat, so a request does not hang on a slow disk,
#: and the pause between two tries: another writer of the chat can refuse one. Numbers we
#: chose, not measured.
STORE_WAIT_SECS: Final = 5.0
STORE_RETRY_SECS: Final = 0.05

STARTED: Final = "started"
STEERED: Final = "steered"
QUEUED: Final = "queued"
ACCEPTED: Final = "accepted"
NO_TURN: Final = "no_turn"

#: Where the request keeps the chat it may reach (:class:`_Target`).
_TARGET_KEY: Final = "kirocrew.crew_api_chat_target"

#: What became of a message: its status and its turn's ``response_id``.
_Outcome = tuple[str, str | None]


@dataclass(frozen=True, eq=False)
class _Target:
    """The listed chat a request names: its live slot, the history key of its id and the
    chat list's context."""

    state: Any
    slot: Any
    history_key: str
    ctx: Any

    @property
    def key(self) -> str:
        return self.slot.key

    def gone(self) -> bool:
        from kiro_crew.dashboard.crew_api_chat_stream_route import _still_listed
        from kiro_crew.dashboard.state import _normalize_slot_key

        slot = self.slot
        return (
            # Under the name chat_send looks up: another name would make a new chat.
            self.state._slots.get(_normalize_slot_key(slot.key)) is not slot
            or slot.is_closing
            or not _still_listed(self.state, cast(Any, self), self.ctx)
        )


def named_chat_gone(request: web.Request) -> bool:
    """Whether *request* names a chat (:data:`_TARGET_KEY`) that has stopped being the open
    chat it was found as. ``False`` for every request but this route's own."""
    target = request.get(_TARGET_KEY)
    return isinstance(target, _Target) and target.gone()


def sent_meta(request: web.Request, meta: dict[str, Any]) -> dict[str, Any]:
    """The *meta* of the send *request*: a message id counts only on this route's own, and
    the grant mark (``crew_api_app_chats``) is the one of the app this route found the chat
    for, never a caller's."""
    target = request.get(_TARGET_KEY)
    kept = {key: value for key, value in meta.items() if key != GRANT_META_KEY}
    if not isinstance(target, _Target):
        return crew_api_chat_stream.without_message_ids(kept)
    grant = getattr(target.ctx, "door_grant", "")
    return {**kept, GRANT_META_KEY: grant} if grant else kept


def _bad(request: web.Request, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id_for(request))


def _not_found(request: web.Request) -> web.Response:
    return contract_error(404, "not_found", "no chat has that id", request_id_for(request))


def _unavailable(request: web.Request) -> web.Response:
    return contract_error(
        503, "instance_unavailable", "the chat is unavailable", request_id_for(request)
    )


def _busy(request: web.Request, message: str) -> web.Response:
    from kiro_crew.dashboard.crew_api_chat_items import BUSY_RETRY_AFTER_SECS

    return contract_error(
        409,
        "chat_busy",
        message,
        request_id_for(request),
        headers={"Retry-After": str(BUSY_RETRY_AFTER_SECS)},
        extra={"retry_after": BUSY_RETRY_AFTER_SECS},
    )


def _names(row: Any, message_id: str) -> bool:
    meta = row.get("meta") if isinstance(row, dict) else None
    return message_id in crew_api_chat_stream.meta_message_ids(meta)


def _waits(slot: Any, message_id: str) -> bool:
    return any(_names(entry, message_id) for entry in slot._queue)


def _holds(slot: Any, message_id: str) -> bool:
    """Whether the chat has the message, among its rows in memory or in its queue."""
    return _waits(slot, message_id) or any(
        _names(row, message_id) for row in slot.loaded_messages()
    )


def _settled_without_a_turn(slot: Any, message_id: str) -> bool:
    """Whether the chat's rows say the message is settled and no turn will open for it.

    Each of these rows is written where the message's run ends for good, with nothing put
    back in the queue: a command's reply the dashboard wrote itself, the error of a run that
    failed before its turn started, and the refusal of a chat that cannot run. Any other end
    (a sign-in, a pause, a Stop, an engine error) may still be sent again, so it says
    nothing. Only the rows of the message's own run count: the read stops at the first row
    that a run which opens no turn does not write."""
    from kiro_crew.context_assembly.cancelled_turn_rows import is_local_command_reply
    from kiro_crew.dashboard import gateway_notice as gn
    from kiro_crew.dashboard.chat_runner import TURN_FAILED_META

    refusals = (
        gn.GATEWAY_NOTICE_CREW_NAME_UNDISPATCHABLE,
        gn.GATEWAY_NOTICE_CODE_CHANNEL_WORKTREE_NOT_READY,
    )
    rows = slot.loaded_messages()
    own = next((n for n in reversed(range(len(rows))) if _names(rows[n], message_id)), None)
    if own is None:
        return False
    for row in rows[own + 1 :]:
        if row.get("role") not in ("assistant", "error", "system", "notice"):
            return False
        meta = row.get("meta") or {}
        if is_local_command_reply(row) or (
            row["role"] == "error"
            and (
                meta.get(TURN_FAILED_META) is True
                or meta.get(gn.GATEWAY_NOTICE_META_KEY) in refusals
            )
        ):
            return True
    return False


def _in_file(state: Any, history_key: str, message_id: str) -> bool:
    """Whether the saved chat holds the message, as a row, archived ones included, or as a
    waiting entry. Reads the disk, so never on the event loop."""
    log = state.conversation_log
    waiting = log.get_metadata(history_key).get("queued_prompts") or ()
    return any(
        _names(entry, message_id) for entry in waiting
    ) or history_archive_tail.read_newest_first(
        log, history_key, lambda rows: any(_names(row, message_id) for row in rows), chained=True
    )


async def _stored(target: _Target, message_id: str) -> bool:
    """Save the chat; whether its file now holds the message, as a row or as a queue entry.
    Never ``True`` for a message no file holds, whatever took it out of the chat. ``False``
    too once the chat is gone. A save past the deadline goes on in its thread."""

    def _save() -> tuple[bool, bool]:
        # A chat that owes no save answers ``True`` too, and one whose deleted file the
        # writer refused to make again owes none: only the file says it holds the message.
        flushed = target.state.flush_slot_now(slot)
        return flushed, flushed and _in_file(target.state, target.history_key, message_id)

    slot = target.slot
    loop = asyncio.get_running_loop()
    deadline = loop.time() + STORE_WAIT_SECS
    while not target.gone():
        save = loop.run_in_executor(None, _save)
        done, _late = await asyncio.wait({save}, timeout=max(0.0, deadline - loop.time()))
        flushed, in_file = save.result() if done and save.exception() is None else (False, False)
        if in_file:
            return True
        if flushed and _waits(slot, message_id):
            if not any(_names(entry, message_id) for entry in slot.durable_queue_entries()):
                # The save leaves out a queue entry past the queue's durable bounds.
                return False
        # Else save again. A message that left the queue during the save can be in the file
        # neither as the entry nor as the row a turn made of it, and one steered into a turn
        # whose engine has not answered is in memory only.
        if loop.time() >= deadline:
            break
        await asyncio.sleep(STORE_RETRY_SECS)
    return False


async def _through_the_dashboard(
    template: web.Request,
    target: _Target,
    text: str,
    message_id: str,
    meta: dict[str, Any] | None = None,
    when_busy: str = STEER,
) -> web.StreamResponse:
    """Send *text* as ``POST /api/chat?ws=1`` does, on a clone of the caller's request."""
    from kiro_crew.dashboard.chat_handlers import api_chat
    from kiro_crew.dashboard.handlers.change_cards import _replay_payload

    slot = target.slot
    sent: dict[str, Any] = {
        "message": text,
        "slot": slot.key,
        "meta": {**(meta or {}), "sendId": message_id},
        **delivery_fields(slot, when_busy),
    }
    raw = json.dumps(sent).encode()
    # This route settles the key itself. Passed on, it would also name the send in the
    # dashboard path's own replay tables, which keep a key past the time this API does.
    dropped = {"content-length", "content-type", crew_api_idempotency.HEADER.lower()}
    sub = template.clone(
        rel_url="/api/chat?ws=1",
        headers={
            **{k: v for k, v in template.headers.items() if k.lower() not in dropped},
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
        },
        # aiohttp's clone reads the peer address off the socket again, which would make a
        # caller the relay named look like this computer's own.
        remote=template.remote or "",
    )
    sub[_TARGET_KEY] = target
    _replay_payload(sub, raw)
    return await api_chat(sub)


def _receipt(response: web.StreamResponse) -> dict[str, Any]:
    try:
        parsed = json.loads(getattr(response, "body", b"") or b"")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def _until_known(
    slot: Any,
    message_id: str,
    receipt: dict[str, Any],
    opened: asyncio.Future[crew_api_chat_stream._Turn],
) -> None:
    """Wait, at most :data:`OPEN_WAIT_SECS`, for the turn of the message *receipt* took to
    open; at once for a message that waits in the queue. *opened* resolves to the record of
    that turn. Picks no status: :func:`_became` does, after the last save."""
    if _waits(slot, message_id):
        return
    # A message that has left the queue was taken by a turn that starts now: a Bot's
    # chat starts an idle turn through its queue, and a turn can end during the send.
    task = slot.task
    if opened.done() or receipt.get("stopped") is True or task is None:
        return
    # The turn's task ends with no turn opened when the message opens none.
    await asyncio.wait({opened, task}, timeout=OPEN_WAIT_SECS, return_when=asyncio.FIRST_COMPLETED)


def _became(
    slot: Any,
    message_id: str,
    receipt: dict[str, Any],
    joined: crew_api_chat_stream._Turn | None,
    opened: asyncio.Future[crew_api_chat_stream._Turn],
) -> _Outcome:
    """What became of the message *receipt* took, as the chat shows it now: the one place a
    send's status is picked. *joined* is the record of the turn it was steered into;
    *opened* resolves to that of the turn that answers it. Synchronous, so nothing moves the
    message while it looks."""
    if receipt.get("steered") is True:
        return STEERED, joined.response_id if joined is not None else None
    # Its turn opened, also when that turn has since put it back in the queue to retry it.
    if opened.done():
        return STARTED, opened.result().response_id
    if _waits(slot, message_id):
        return QUEUED, None
    if _settled_without_a_turn(slot, message_id):
        return NO_TURN, None
    return ACCEPTED, None


def _not_stored(request: web.Request, target: _Target) -> web.Response:
    """The answer for a message whose save with the chat is not confirmed."""
    crew_api_idempotency.leave_unfinished(request)
    if target.gone():
        return _not_found(request)
    logger.warning("Crew API chat message not confirmed as saved")
    return contract_error(
        503,
        "instance_unavailable",
        "it is not known whether the message will reach the agent: it can still wait in the"
        " chat, so do not send it as a new message; within 24 hours a retry with the same"
        " Idempotency-Key sends nothing",
        request_id_for(request),
    )


def _refused(request: web.Request, response: web.StreamResponse) -> web.StreamResponse:
    """The dashboard path's refusal *response*, under this route's own code for the two
    this contract names; ``owner_route`` writes the others in the contract shape."""
    from kiro_crew.dashboard.relay_archive import CRON_RUN_READ_ONLY_CODE, RELAY_ARCHIVE_CODE

    fields = _receipt(response)
    code = fields.get("code")
    # The last two: a Bot's chat, and any chat, closed during the send.
    if code in ("slot_not_found", "member_slot_reserved", "slot_closed"):
        return _not_found(request)
    if code in (CRON_RUN_READ_ONLY_CODE, RELAY_ARCHIVE_CODE):
        return contract_error(
            409, "chat_read_only", str(fields.get("error") or ""), request_id_for(request)
        )
    return response


async def _sent(
    request: web.Request,
    template: web.Request,
    chat: str,
    text: str,
    files: list[str],
    when_busy: str,
    grant: str = "",
) -> web.StreamResponse:
    from kiro_crew.dashboard.crew_api_app_chats import chat_closed
    from kiro_crew.dashboard.crew_api_chat_stream_route import _find
    from kiro_crew.dashboard.crew_api_closed_chats import closed_own
    from kiro_crew.dashboard.crew_api_conversations import audit
    from kiro_crew.dashboard.relay_archive import relay_archive_refusal

    state = request.app.get("state")
    message_id = "msg_" + uuid.uuid4().hex
    try:
        if state is None:
            raise RuntimeError("no dashboard state")
        found, loading = await tab_waits.crew_api_find(request, lambda: _find(state, chat, grant))
        closed = bool(grant) and found is None and await closed_own(state, chat, grant)
    except Exception as exc:
        logger.warning("Crew API chat message not sent: %s", type(exc).__name__)
        return _unavailable(request)
    if loading is not None:
        return loading
    if found is None:
        await audit(request, OPERATION, "found=closed" if closed else "found=no")
        return chat_closed(request) if closed else _not_found(request)
    row, slot, ctx = found
    await audit(request, OPERATION, "found=yes" + (f" files={len(files)}" if files else ""))
    # Before the send: a busy read-only chat would queue the message first.
    if (read_only := relay_archive_refusal(slot)) is not None:
        return _refused(request, read_only)
    try:
        attached = await crew_api_chat_files.attach(request, files)
    except crew_api_chat_files.FilesRefused as refusal:
        return refusal.answer(request)
    try:
        await crew_api_idempotency.keep_first(request, message_id)
    except Exception as exc:
        logger.warning("Crew API chat message not sent: %s", type(exc).__name__)
        await attached.drop()
        return _unavailable(request)
    except asyncio.CancelledError:
        await attached.drop()
        raise
    # Looked at last, with no wait before the send starts. The key is free again after it.
    if cannot_wait(slot, when_busy):
        await attached.drop()
        return _busy(request, "a scheduled job holds the chat's session; the message was not sent")
    target = _Target(state, slot, row["history_key"], ctx)
    opened = crew_api_chat_stream.expect(state, slot.key, message_id)
    try:
        try:
            whole, meta = attached.message(text)
            response = await _through_the_dashboard(
                template, target, whole, message_id, meta, when_busy
            )
        except BaseException:  # a cancelled send too
            if not _holds(slot, message_id):
                await attached.drop()
            raise
        joined = crew_api_chat_stream.joined(state, message_id)
        if response.status >= 300:
            # A chat closed once it held the message: sent again, it would be there twice.
            if _holds(slot, message_id):
                crew_api_idempotency.leave_unfinished(request)
            else:
                await attached.drop()
            return _refused(request, response)
        if not await _stored(target, message_id):
            return _not_stored(request, target)
        receipt = _receipt(response)
        if receipt.get("steered") is not True:
            await _until_known(slot, message_id, receipt, opened)
            # It can have moved since: from the queue to a turn's row, or back to the queue.
            if not await _stored(target, message_id):
                return _not_stored(request, target)
        # No await between the last save, this look and the answer.
        outcome = _became(slot, message_id, receipt, joined, opened)
    finally:
        crew_api_chat_stream.forget(state, message_id)
    return _answer(chat, message_id, *outcome)


def _answer(chat: str, message_id: str, status: str, response_id: str | None) -> web.Response:
    return web.json_response(
        {
            "object": "chat.message",
            "id": message_id,
            "chat": chat,
            "status": status,
            "response_id": response_id,
        },
        status=202,
    )


async def _taken(
    request: web.Request, chat: str, message_id: str, grant: str = ""
) -> web.StreamResponse | None:
    """The answer to a retry whose first request kept none: ``accepted`` when the saved chat
    holds *message_id*, else ``None``. Never ``no_turn``: whether a run was cut short is not
    known here. Sends nothing."""
    from kiro_crew.dashboard.crew_api_chat_stream_route import _find
    from kiro_crew.dashboard.state import load_window_off_loop

    state = request.app.get("state")
    try:
        found, loading = await tab_waits.crew_api_find(request, lambda: _find(state, chat, grant))
        if loading is not None:
            raise RuntimeError("the saved chats are still loading")
        if found is None:
            return None
        row, slot, ctx = found
        saved = await asyncio.to_thread(_in_file, state, row["history_key"], message_id)
        if not saved:
            # After a restart the chat's rows are not in memory yet.
            await load_window_off_loop(slot)
    except Exception as exc:
        raise crew_api_idempotency.ResultUnreadable from exc
    target = _Target(state, slot, row["history_key"], ctx)
    if saved:
        if target.gone():
            return None
    # The chat can hold it in memory and not have saved it yet.
    elif not _holds(slot, message_id) or not await _stored(target, message_id):
        return None
    return _answer(chat, message_id, ACCEPTED, None)


async def _send(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.crew_api_app_chats import caller_grant
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    grant = caller_grant(request)
    if not grant and (denied := await _host_owner_refusal(request, OPERATION)) is not None:
        return denied
    # Made before the body is read: aiohttp clones only a request whose body is unread.
    template = request.clone(remote=request.remote or "")
    # Read as ``POST /api/chat`` reads it: a body not labelled JSON is 415.
    body, error = await read_bounded_json(request, max_bytes=BODY_MAX)
    if body is None:
        # The 413 and the 415 keep their code, and ``owner_route`` writes them in the
        # contract shape. A 400 is this route's own.
        if error is not None and error.status != 400:
            return error
        if error is not None and _receipt(error).get("code") == "body_not_object":
            return _bad(request, "the body must be a JSON object")
        return _bad(request, "the body is not JSON")
    if not {"text"} <= set(body) <= {"text", "files", FIELD}:
        return _bad(
            request, f"the body must hold text, may hold files and {FIELD}, and nothing else"
        )
    try:
        files = crew_api_chat_files.named(body)
    except ValueError as exc:
        return _bad(request, str(exc))
    if grant and ("files" in body or body.get(FIELD, QUEUE) != QUEUE):
        # An app's message waits its turn: it never steers one, and takes no file.
        return _bad(request, f"an app sends text only, and {FIELD} may only be queue")
    when_busy = body.get(FIELD, QUEUE if grant else STEER)
    if when_busy not in CHOICES:
        return _bad(request, f"{FIELD} must be steer or queue")
    text = body["text"]
    if not isinstance(text, str) or not (text.strip() or files):
        return _bad(request, "text must be a string, and not empty when no file goes with it")
    chat = request.match_info["chat_id"]
    return await crew_api_idempotency.run_once(
        request,
        body,
        lambda: _sent(request, template, chat, text, files, when_busy, grant),
        replay=lambda again, message_id, _stream: _taken(again, chat, message_id, grant),
    )


#: The machine owner, and an app on its own chats (``crew_api_app_chats``).
api_chat_message_send = owner_route(_send, OPERATION, app_route=("POST", MESSAGES_PATH))
