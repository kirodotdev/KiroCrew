"""``GET /v1/crew/approvals`` and ``GET /v1/crew/approvals/{approval_id}``: the tool
approvals of the turns ``POST /v1/responses`` runs, read only.

Both read the records the Owner approval routes keep (``crew_api_approvals``) and
answer no approval. Like the Owner list, a call brings those records up to date
and writes them: a request that waits now gets its ``apr_`` id, a request that
stopped waiting gets its ending, and the oldest ended records past the cap are
dropped. Reading a turn's record to find its conversation removes a
record whose retention is over and moves a damaged file aside, as a read of the
turn does.

What these routes serve:

* The machine owner alone, as the conversation routes do. A Shared Crew teammate, an
  app credential and an internal caller get ``403 owner_only`` before anything is
  read.
* Only the tool prompt a turn itself raised, for a turn that runs, or ran, in a
  Crew API conversation. Its ``conversation`` is that conversation's ``conv_`` id
  and its ``response`` the turn's ``resp_`` id. The turn is found from the session
  the prompt was raised in, which the turn route names after the turn; the
  conversation is read from the running turn, else from the turn's kept record. An
  approval raised anywhere else (a dashboard chat, a cron job, a subagent, also one
  a turn started) is not listed and reads ``404 not_found`` here; the owner reads
  those from ``GET /v1/crew/owner/approvals``.
* An approval whose turn has no kept record is not listed either and reads ``404``:
  the turn is not kept.
* An approval from before a gateway restart is not listed and reads ``404``: the
  record on disk does not say what kind of request it was. The Owner routes still
  read it, and one that was pending at the restart reads ``expired`` with reason
  ``gateway_restart`` there.
* ``answerable_by_you`` is true while the approval is pending: the owner can answer
  it, through ``POST /v1/crew/owner/approvals/{approval_id}/decision``. No route of
  this pair answers one.
* ``decided_by`` carries ``kind`` alone. ``expires_at`` and ``approval_url`` are not
  given, and there is no approval page.
* An approval nobody answers is refused after the approval window, at most
  ``agent.tool_approval_timeout_secs`` (600 seconds unless set), and then reads
  ``expired`` with reason ``timeout``.

A query value outside what the contract allows is ``400 invalid_request``, and so is
an ``after`` that names no approval of the list.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Final

from aiohttp import web

from kiro_crew.dashboard.crew_api_approvals import (
    _STATES,
    LIMIT_DEFAULT,
    LIMIT_MAX,
    _file_step,
    _records,
    gateway_approval_index,
)
from kiro_crew.dashboard.crew_api_auth import OWNER_ONLY_PUBLIC_ROUTES
from kiro_crew.dashboard.crew_api_conversations import CONVERSATIONS_KEY, OWNER, ConversationStore
from kiro_crew.dashboard.crew_api_errors import contract_error, request_id_for
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_owner import owner_route
from kiro_crew.dashboard.crew_api_response_records import (
    STORE_KEY,
    ResponseStore,
    is_conversation_id,
    is_response_id,
)

logger = logging.getLogger(__name__)

LIST_PATH: Final = "/v1/crew/approvals"
READ_PATH: Final = "/v1/crew/approvals/{approval_id}"

#: What the turn route names a turn's session: ``resp-`` and the hex of its ``resp_`` id.
_SESSION_PREFIX: Final = "resp-"


def _unavailable(request: web.Request) -> web.Response:
    return contract_error(
        503,
        "instance_unavailable",
        "the approval records cannot be read right now",
        request_id_for(request),
    )


def _bad(request: web.Request, message: str) -> web.Response:
    return contract_error(400, "invalid_request", message, request_id_for(request))


def _turn_of(record: dict[str, Any]) -> str | None:
    """The ``resp_`` id of the turn that raised *record* as its own tool prompt, or
    ``None``.

    The session name alone does not say so: a background request (a subagent's)
    is shown in its parent's session and carries that session's name. Only a
    request the session's own turn raised counts, and what kind a request was is
    known for this gateway process's requests alone.
    """
    slot = record["slot"]
    if record["origin"] != "native" or not slot.startswith(_SESSION_PREFIX):
        return None
    response_id = "resp_" + slot.removeprefix(_SESSION_PREFIX)
    return response_id if is_response_id(response_id) else None


def _approval(record: dict[str, Any], response_id: str, conversation_id: str) -> dict[str, Any]:
    """A stored record in the contract's ``Approval`` shape."""
    return {
        "id": record["id"],
        "object": "approval",
        "conversation": conversation_id,
        "response": response_id,
        "tool": record["tool"],
        "reason": record["reason"],
        "state": record["state"],
        "created_at": record["created_at"],
        "decided_at": record["decided_at"],
        "expired_reason": record["expired_reason"],
        # Who answered is the Owner routes' to say; here only that a person did.
        "decided_by": {"kind": "owner"} if record["decided_by"] else None,
        "answerable_by_you": record["state"] == "pending",
    }


async def _approvals(request: web.Request, wanted: Any) -> list[dict[str, Any]] | web.Response:
    """The approvals of Crew API conversations among the records *wanted* accepts,
    oldest first, or the response that says the records cannot be read."""
    state = request.app["state"]
    index = gateway_approval_index(state)
    if not await _file_step(index.load, "read"):
        return _unavailable(request)
    _, records = _records(state)
    # Copied in this step, with the running turns: both change while the disk is read.
    turns = [
        (dict(record), response_id)
        for record in records.values()
        if wanted(record) and (response_id := _turn_of(record)) is not None
    ]
    store: ResponseStore = request.app[STORE_KEY]
    running = {
        response_id: turn["response"].get("conversation")
        for response_id, turn in store.live.items()
    }
    if not await _file_step(index.store, "write"):
        return _unavailable(request)
    conversations: ConversationStore = request.app[CONVERSATIONS_KEY]

    def found() -> list[dict[str, Any]]:
        approvals = []
        for record, response_id in turns:
            named = running.get(response_id)
            if named is None:
                kept = conversations.kept_turn(store, response_id, OWNER)
                named = kept["response"].get("conversation") if kept is not None else None
            if named is not None and is_conversation_id(named.get("id")):
                approvals.append(_approval(record, response_id, named["id"]))
        return approvals

    try:
        # Off the loop: one read of a turn's record and its conversation's per approval.
        return await asyncio.to_thread(found)
    except OSError as exc:
        logger.warning(
            "Crew API approvals: a turn's record could not be read: %s", type(exc).__name__
        )
        return _unavailable(request)


async def _list(request: web.Request) -> web.Response:
    denied = await _host_owner_refusal(request, OWNER_ONLY_PUBLIC_ROUTES[LIST_PATH])
    if denied is not None:
        return denied
    query = request.query
    state = query.get("state", "pending")
    raw_limit = query.get("limit", str(LIMIT_DEFAULT))
    if state not in _STATES:
        return _bad(request, "state must be pending, allowed, denied or expired")
    if len(raw_limit) > len(str(LIMIT_MAX)) or not (
        raw_limit.isascii() and raw_limit.isdigit() and 1 <= int(raw_limit) <= LIMIT_MAX
    ):
        return _bad(request, f"limit must be 1 to {LIMIT_MAX}")
    rows = await _approvals(request, lambda record: record["state"] == state)
    if isinstance(rows, web.Response):
        return rows
    if "conversation" in query:
        rows = [row for row in rows if row["conversation"] == query["conversation"]]
    if "after" in query:
        ids = [row["id"] for row in rows]
        if query["after"] not in ids:
            return _bad(request, "after names no approval in this list")
        rows = rows[ids.index(query["after"]) + 1 :]
    data = rows[: int(raw_limit)]
    return web.json_response(
        {
            "object": "list",
            "data": data,
            "first_id": data[0]["id"] if data else None,
            "last_id": data[-1]["id"] if data else None,
            "has_more": len(rows) > len(data),
        }
    )


async def _read(request: web.Request) -> web.Response:
    denied = await _host_owner_refusal(request, OWNER_ONLY_PUBLIC_ROUTES[READ_PATH])
    if denied is not None:
        return denied
    approval_id = request.match_info["approval_id"]
    rows = await _approvals(request, lambda record: record["id"] == approval_id)
    if isinstance(rows, web.Response):
        return rows
    if not rows:
        # One answer for an id nobody was given and an approval that is not a
        # conversation's.
        return contract_error(404, "not_found", "no such approval", request_id_for(request))
    return web.json_response(rows[0])


#: GET /v1/crew/approvals. Served by the owner gate, then by the machine-owner check
#: in the handler.
api_approval_list = owner_route(_list, OWNER_ONLY_PUBLIC_ROUTES[LIST_PATH])

#: GET /v1/crew/approvals/{approval_id}. The same two checks.
api_approval_read = owner_route(_read, OWNER_ONLY_PUBLIC_ROUTES[READ_PATH])
