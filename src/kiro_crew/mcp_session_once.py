"""Post a session-control call once per tool call, across lost replies.

Used by every session tool whose call opens a session, delivers something or re-runs
a turn: ``session_create``, ``session_send`` (both also with ``crew``), ``session_fork``,
``session_broadcast``, ``session_continue``, ``session_retry``, ``session_set_note`` and
``work_dispatch``'s create and seed. The gateway can finish such a call after the
client stopped waiting for its reply. Each call therefore carries one request id,
the post is repeated under that id while the reply is lost, and the gateway answers
a repeat with the first post's reply (``dashboard.session_control_replay``).
``session_broadcast`` posts once: its one wait fills the MCP call, so its lost reply
is reported without a resend. ``session_close`` is not replayed and posts once, but
its lost reply is reported the same way, because the close can still finish.
:mod:`kiro_crew.mcp_dashboard_session_runs` calls these helpers.
"""

from __future__ import annotations

import time
import uuid
from typing import Any, NamedTuple

from kiro_crew.mcp_caller import current_tool_call_received_at
from kiro_crew.mcp_tools.dashboard_client import DashboardError
from kiro_crew.mcp_tools.table import ToolContext
from kiro_crew.validation_parts.input_bounds import (
    BROADCAST_RESPONSE_MARGIN_SECS,
    KIRO_CLI_MCP_TIMEOUT_MS,
)

#: The body field these tools carry their per-call id in,
#: the gateway's ``session_control_replay.REQUEST_ID_FIELD`` (a test pins the two).
#: Spelled out here because importing the gateway module would load aiohttp into
#: every chat's tool server.
_REQUEST_ID_FIELD = "request_id"

#: Posts each of these tools makes while its reply is lost
#: (``transport_error``: the gateway may have done the work). Each repeat carries the
#: same id, so the gateway answers it with the first post's reply instead of doing
#: the work again. ``ask_question`` resends its open on the same terms.
LOST_REPLY_ATTEMPTS = 3

#: Seconds between those posts.
LOST_REPLY_PAUSE_SECS = 1.0

#: Seconds all the posts of one tool call share. The create and send routes have no
#: bound of their own (60 to 200 s on a busy host), and a resend of a running request
#: waits on the first post's reply, so one call waits as long as kiro-cli lets it run
#: less one response margin for the tool's answer, as ``session_broadcast`` does.
CALL_BUDGET_SECS = KIRO_CLI_MCP_TIMEOUT_MS / 1000 - BROADCAST_RESPONSE_MARGIN_SECS

#: Least wait a post is given. A resend goes out only while this much is left.
MIN_POST_SECS = 5.0

#: The field of a lost reply's error that says how many posts went out.
_POSTS_FIELD = "posts_made"

#: The refusal for a post the call has no time left to wait for. Nothing is sent.
_NO_TIME_LEFT = {
    "error": "this tool call has no time left to wait for a reply, so nothing was sent",
    "code": "call_budget_spent",
}


def call_deadline() -> float:
    """The moment every post of this tool call must finish by.

    A stdio-dispatched call starts when its frame was received, including time
    spent in the pending-call queue. Direct table calls start now.
    """
    received_at = current_tool_call_received_at()
    return (received_at if received_at is not None else time.monotonic()) + CALL_BUDGET_SECS


def refuse_if_spent(deadline: float) -> None:
    """Raise the ``call_budget_spent`` refusal when *deadline* leaves under :data:`MIN_POST_SECS`.

    Called before a call's first write, so a call whose time was spent (waiting in
    the dispatcher's queue, or by earlier steps) changes nothing: a write now would
    be answered after kiro-cli ended the call, and the caller would learn nothing.
    """
    if deadline - time.monotonic() < MIN_POST_SECS:
        raise DashboardError(_NO_TIME_LEFT)


def wait_left(deadline: float, cap: float = 30.0) -> float:
    """Seconds a plain post of the call may wait: what is left of *deadline*, at most *cap*.

    shortcut: at least 1 s, so a cleanup still goes out past the deadline; a few such
    posts fit in the response margin :data:`CALL_BUDGET_SECS` leaves before kiro-cli's end.
    """
    return max(min(cap, deadline - time.monotonic()), 1.0)


#: The reply field and value the gateway sets when it answered a repeat from the
#: first post (``session_control_replay.REPLAY_FIELD`` / ``REPLAY_REPLAYED``; a test
#: pins them). Only that answer proves a repeat did not run the work again.
_REPLAY_FIELD = "replay"
_REPLAYED = "replayed"

#: The body field naming which post of the call this is, and the reply field naming
#: the post a replay came from (``ATTEMPT_FIELD`` / ``REPLAY_ATTEMPT_FIELD``). Only a
#: replay of the FIRST post proves no post ran the work twice: when the first and a
#: later post both lose their replies, a replay of the later one says nothing about
#: whether the first ran too.
_ATTEMPT_FIELD = "request_attempt"
_REPLAY_ATTEMPT_FIELD = "replay_attempt"


class _OnceReply(NamedTuple):
    """The reply to a post made once per id, and what the caller must be told about it.

    ``resent_unprotected`` is set when the reply came from a repeat post that the
    gateway did not answer from the first post: it ran the repeat as new work (an
    older gateway, a restart that lost the kept reply, or a full replay table), so
    the work may have happened twice.
    """

    resp: Any
    resent_unprotected: bool


#: Codes the gateway's replay answers a resend with when it cannot show the first
#: post's outcome (``session_control_replay.OUTCOME_UNKNOWN_CODE`` and
#: ``REPLY_TOO_LARGE_CODE``; a test pins them).
_REPLAY_UNKNOWN_CODES = frozenset({"replay_outcome_unknown", "replay_reply_too_large"})

#: The replay table's words for a route that raised (``_FIRST_ATTEMPT_FAILED``; test-pinned).
_ROUTE_RAISED = (
    "the first attempt of this request failed on the gateway, so whether it took effect "
    "is unknown; it was not run again"
)


def _is_replay(reply: Any, request_id: str, first: int = 0) -> bool:
    """Whether *reply* is the gateway answering a repeat from the first post.

    *first* is the first post that may have reached the gateway; posts before it were
    never sent.
    """
    return (
        isinstance(reply, dict)
        and reply.get(_REQUEST_ID_FIELD) == request_id
        and reply.get(_REPLAY_FIELD) == _REPLAYED
        and reply.get(_REPLAY_ATTEMPT_FIELD) == first
    )


def _replays_first_outcome(refused: DashboardError, request_id: str, first: int = 0) -> bool:
    """Whether a refused resend is the gateway replaying the first post's own refusal."""
    return _is_replay(refused.body, request_id, first) and refused.code not in _REPLAY_UNKNOWN_CODES


def _post_once(
    ctx: ToolContext,
    path: str,
    body: dict[str, Any],
    *,
    timeout: float | None = None,
    attempts: int = LOST_REPLY_ATTEMPTS,
    deadline: float | None = None,
) -> _OnceReply:
    """POST *body* under one fresh id, repeating it only while the reply is lost.

    *timeout* is each post's own wait, for a route that needs longer than the default.
    *attempts* caps the posts, for a route whose one wait already fills the tool call.
    Without *timeout* the posts share *deadline* (:func:`call_deadline` when none is
    given, the moment the tool call must answer by): each waits for what is left of
    it, and a post goes out only while at least :data:`MIN_POST_SECS` is left. With
    less than that before the first post, nothing is sent and ``call_budget_spent``
    is raised as a refusal.

    Raises the last :class:`DashboardError`: a refusal at once, a lost reply only
    after *attempts* posts or once the deadline leaves no room for another. A post that was never sent (``not_sent``) is posted again
    like a lost reply; only a post that may have reached the gateway makes a later
    answer an unknown outcome or a possible double. A resend's refusal that cannot show the first post's
    outcome is raised as a lost reply too, and so is a first post whose route raised
    instead of answering (``server_fault``), at once: a resend could run it again.
    A lost reply's error carries how many posts went out, for :func:`lost_reply_error`.
    """
    if deadline is None:
        deadline = call_deadline()
    if timeout is None:
        refuse_if_spent(deadline)
    request_id = uuid.uuid4().hex
    first: int | None = None  # the first post that may have reached the gateway
    for attempt in range(attempts):
        keyed = {**body, _REQUEST_ID_FIELD: request_id, _ATTEMPT_FIELD: attempt}
        wait = timeout
        if wait is None:
            wait = max(deadline - time.monotonic(), MIN_POST_SECS)
        try:
            resp = ctx.client.post(path, keyed, session_key=ctx.caller_key, timeout=wait)
        except DashboardError as failed:
            refused = failed
            posts = {_POSTS_FIELD: attempt + 1}
            never_sent = bool(refused.body.get("not_sent"))
            reached = first is not None
            if reached and never_sent:
                # A resend that never left says nothing about an earlier post either.
                refused = DashboardError({**refused.body, "transport_error": True})
            lost = bool(refused.body.get("transport_error")) or never_sent
            if reached and not lost and not _replays_first_outcome(refused, request_id, first or 0):
                # A refused resend says nothing about the first post, whose reply was
                # lost: it may have done the work. Keep it an unknown outcome.
                raise DashboardError(
                    {**refused.body, "transport_error": True, **posts}
                ) from refused
            if refused.body.get("server_fault"):
                fault = {**refused.body, "error": _ROUTE_RAISED, "transport_error": True, **posts}
                raise DashboardError(fault) from refused
            left = deadline - time.monotonic() - LOST_REPLY_PAUSE_SECS
            out_of_time = timeout is None and left < MIN_POST_SECS
            if not lost:
                if refused is failed:
                    raise
                raise refused from failed
            if attempt + 1 == attempts or out_of_time:
                raise DashboardError({**refused.body, **posts}) from failed
            time.sleep(LOST_REPLY_PAUSE_SECS)
            if first is None and not never_sent:
                first = attempt
            continue
        reached = first is not None
        return _OnceReply(
            resp, resent_unprotected=reached and not _is_replay(resp, request_id, first or 0)
        )
    raise AssertionError("unreachable: the last attempt returns or raises")


def lost_reply_error(
    verb: str,
    outcome: str,
    check: str,
    refused: DashboardError,
    *,
    again: str = "",
    tries: int | None = None,
) -> str:
    """The reply when every post's reply was lost: the work may still have happened.

    *again* is the verb of the "Do NOT ... it again" line when *verb* is a noun.
    *tries* is how many posts went out; by default the count :func:`_post_once` put
    on *refused*.
    """
    if tries is None:
        counted = refused.body.get(_POSTS_FIELD)
        tries = counted if isinstance(counted, int) and counted > 0 else LOST_REPLY_ATTEMPTS
    posts = "1 try" if tries == 1 else f"{tries} tries"
    return (
        f"Error: no reply from the gateway to this {verb} after {posts} "
        f"({refused.error}). The {outcome}. Do NOT {again or verb} it again: "
        f"{check} first."
    )


#: The outcome :func:`lost_reply_error` names for a ``session_close`` whose reply was
#: lost. The close route is not replayed: its repeat answers ``target_not_found``
#: once the first close lands, which reads as a failure of a close that worked.
CLOSE_MAY_STILL_LAND = (
    "close may still finish, and once it does a repeat answers that no open session matches"
)

#: The same outcome for a crew close. A landed crew close drops the hub's record of
#: the dispatch (``remote_dispatch_routes._close``), so a repeat or a read of the
#: target is refused by the hub's fence, or by the crew when an item still binds it.
CREW_CLOSE_MAY_STILL_LAND = (
    "close may still finish, and once it does a repeat or a read of the target answers "
    "crew_target_not_dispatched or crew_slot_not_found"
)


def possible_double(what: str) -> str:
    """The warning for a resend the gateway ran as new work instead of replaying."""
    return (
        "the first reply was lost and the gateway could not answer the resend from it "
        f"(an older gateway, a restart, or a full replay table), so {what}"
    )
