"""``POST /v1/crew/chats/{chat_id}/cancel``: stop the running turn of one of the user's
dashboard chats, named by its ``response_id``.

The machine owner only and exactly the listed chats, with the checks of the chat's message
route (``crew_api_chat_send``).

It is the dashboard's own Stop (``turn_stop.stop_slot_turn_for_person``): an approval or a
question the turn waits on is closed, the queue is kept and its next message then starts,
the turn's sub-agents keep running, and a Bot's chat holds its next wake. A stop the agent
does not confirm restarts the session, which ends the sub-agents that share its process.
What differs:

* ``response_id`` must be the running turn's. It is compared in the step that stops the
  turn, so a turn that opened meanwhile is never stopped by a call meant for another. For
  the same reason a send that waits for admission is left waiting (``turn_opened``).
* A second call is never the dashboard's second press, which resets the session and drops
  the queue (``escalate=False``): a client that repeats a call may only have lost the answer.
  Once a stop was taken, a repeat is answered the same and asks nobody again, also when the
  turn hangs while it finishes up. The chat's stream says whether the turn ended. A call
  that met the dashboard's own stop took none, so a repeat asks again.
* A scheduled run is ended by the scheduler alone when a message already waits for it.

The answer is ``200`` with ``cancelling`` once the stop was taken. How the turn ended is on
its stream: one that ended by itself at that moment reads ``completed``. Refused, and the
turn runs on: ``410 response_ended`` when the id is not the running turn's, as the stream
route answers it, and ``409 chat_busy`` while the chat compacts, a typed ``/compact``
included, or its turn cannot take a stop yet. A stop that was tried before that ``409`` (a
compaction that starts meanwhile, a provider that holds no turn) has closed the turn's
approvals and questions, left its card in the chat and held a Bot's next wake, as the
dashboard's does.

A scheduled run whose engine process died can start again under a new ``response_id``:
between the two its first id is ``410``, and the caller reads the stream for the new one.

A turn whose record passed the stream's text bound (``crew_api_chat_stream``) has left the
book: it is ``response_ended`` here, and Stop in the dashboard reaches it.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard import crew_api_chat_stream
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_chat_items import BUSY_RETRY_AFTER_SECS
from kiro_crew.dashboard.crew_api_chat_names import CANCEL_PATH
from kiro_crew.dashboard.crew_api_chat_send import (
    BODY_MAX,
    _bad,
    _not_found,
    _receipt,
    _Target,
    _unavailable,
)
from kiro_crew.dashboard.crew_api_chat_stream_route import _RESPONSE_ID, _find
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_owner import owner_route

logger = logging.getLogger(__name__)

#: The audit operation, from the map the app-scope refusal reads.
OPERATION: Final = OWNER_ONLY_PUBLIC_ROUTES[CANCEL_PATH]


def _busy(request: web.Request, message: str) -> web.Response:
    return contract_error(
        409,
        "chat_busy",
        message,
        request_id_for(request),
        headers={"Retry-After": str(BUSY_RETRY_AFTER_SECS)},
        extra={"retry_after": BUSY_RETRY_AFTER_SECS},
    )


async def _stopped(
    request: web.Request, chat: str, response_id: str, grant: str = ""
) -> web.StreamResponse:
    from kiro_crew.cron import CronPauseNotSaved
    from kiro_crew.dashboard.chat_handlers import (
        _cancel_cron_run,
        _cancel_target,
        _compaction_in_flight,
        _may_cancel_cron_run,
        stop_slot_turn_for_person,
    )
    from kiro_crew.dashboard.crew_api_conversations import audit

    state: Any = request.app.get("state")
    try:
        if state is None:
            raise RuntimeError("no dashboard state")
        found = await _find(state, chat, grant)
    except Exception as exc:
        logger.warning("Crew API chat turn not stopped: %s", type(exc).__name__)
        return _unavailable(request)
    if found is None:
        await audit(request, OPERATION, "found=no")
        return _not_found(request)
    row, slot, ctx = found
    await audit(request, OPERATION, "found=yes")
    cancel_key = _cancel_target(slot)
    cron_cancel = await _may_cancel_cron_run(request, state, cancel_key)
    # From here to the stop nothing awaits: the turn compared is the turn stopped.
    if _Target(state, slot, row["history_key"], ctx).gone():
        return _not_found(request)
    record = crew_api_chat_stream.running(state, slot.key)
    cancelling = {
        "object": "chat.cancel",
        "chat": chat,
        "response_id": response_id,
        "status": "cancelling",
    }
    if record is not None and (
        record.response_id != response_id
        or record.result is not None
        or record.history_key != row["history_key"]
        # An app stops only a turn it started, and none an owner's steer is being sent to.
        or (grant and (record.starter != grant or record.steering))
    ):
        record = None
    if record is not None and record.stopping:
        # A stop of this turn was taken, or is on its way. The turn can have lost its session
        # already, or be saving its reply: a second stop would reach past it or cut that short.
        return web.json_response(cancelling)
    if (
        record is None
        or not (slot.running or slot.linked_turn_running)
        # A turn that only finishes up has given its session back.
        or not (record.elsewhere or slot._active_turn_session_key)
    ):
        return contract_error(
            410,
            "response_ended",
            "that response is not this chat's running turn; nothing was stopped",
            request_id_for(request),
        )
    holder = record.holder
    if holder is None or crew_api_chat_stream.session_holder(state, cancel_key) is not holder:
        # The turn is between two sessions, or ends by resetting its own: a stop would
        # reach the session's next holder, such as a scheduled run. ``stop_turn`` asks
        # again before it cancels and, under the session lock, before it resets.
        return _busy(request, "the turn cannot take a stop now; nothing was stopped")
    # Asked before the stop, whose own refusal leaves a card in the chat: a client that
    # follows Retry-After would leave one per call. A typed /compact is no compaction of
    # Kiro Crew's own, but its stop can outlast the soft-stop budget, which resets the session.
    if slot._stop_state == "idle" and (
        _compaction_in_flight(state, cancel_key)
        or (not record.elsewhere and slot._compact_command_turn)
    ):
        return _busy(request, "the chat is compacting; nothing was stopped")
    if record.elsewhere and slot.running:
        # A message sent meanwhile waits for the run with a task of its own, and a stop of
        # the slot would end that later turn: only the scheduler is asked.
        if not cron_cancel:
            return _busy(request, "the scheduled run cannot take a stop now; it still runs")
        record.stopping = True
        try:
            taken = await _cancel_cron_run(state, cancel_key)
        except CronPauseNotSaved as exc:
            return web.json_response(
                {"error": str(exc), "code": "cron_pause_not_saved"}, status=409
            )
        if not taken and record.result is None:
            record.stopping = False
            return _busy(request, "the scheduled run cannot take a stop now; it still runs")
        return web.json_response(cancelling)
    record.stopping = True
    try:
        answer = await stop_slot_turn_for_person(
            state,
            slot,
            person=True,
            escalate=False,
            cron_cancel=cron_cancel,
            cancel_key=cancel_key,
            turn_opened=True,
            holder=holder,
            source="crew_api",
        )
    except Exception:
        # Nothing says the stop was taken: the next call asks again.
        record.stopping = False
        raise
    if answer.get("ok") is not True:
        # The dashboard's own answer; owner_route writes it in the contract shape. Of these
        # only cron_pause_not_saved ended the run.
        record.stopping = answer["code"] == "cron_pause_not_saved"
        return web.json_response({"error": answer["error"], "code": answer["code"]}, status=409)
    if answer.get("compacting"):
        record.stopping = False
        return _busy(request, "the chat is compacting; the turn still runs")
    if answer.get("info") == "no active turn" and record.result is None:
        record.stopping = False
        return _busy(request, "the turn cannot take a stop now; it still runs")
    if answer.get("info") == "stop already in progress":
        # The dashboard's stop or interrupt holds the turn, and an interrupt can still be
        # refused and let the turn run on: the next call asks again.
        record.stopping = False
    return web.json_response(cancelling)


async def _cancel(request: web.Request) -> web.StreamResponse:
    from kiro_crew.dashboard.crew_api_app_chats import caller_grant
    from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
    from kiro_crew.dashboard.handlers._shared import read_bounded_json

    grant = caller_grant(request)
    if not grant and (denied := await _host_owner_refusal(request, OPERATION)) is not None:
        return denied
    # Read as the chat's message route reads its own.
    body, error = await read_bounded_json(request, max_bytes=BODY_MAX)
    if body is None:
        if error is not None and error.status != 400:
            return error
        if error is not None and _receipt(error).get("code") == "body_not_object":
            return _bad(request, "the body must be a JSON object")
        return _bad(request, "the body is not JSON")
    if set(body) != {"response_id"}:
        return _bad(request, "the body must be a JSON object with response_id and nothing else")
    response_id = body["response_id"]
    if not isinstance(response_id, str) or not _RESPONSE_ID.fullmatch(response_id):
        return _bad(request, "response_id is not a response id")
    return await _stopped(request, request.match_info["chat_id"], response_id, grant)


#: The machine owner, and an app on a turn it started in its own chat.
api_chat_turn_cancel = owner_route(_cancel, OPERATION, app_route=("POST", CANCEL_PATH))
