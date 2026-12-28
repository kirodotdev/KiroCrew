"""Post a ``kirocrew-work`` write once per tool call, across lost replies.

A work-ledger write can outlast the 30 s the client waits for its reply: a slower
write ahead of it holds the board lock, and the route records this one after the
client stopped waiting. Each write therefore carries one request id, the post is
repeated under that id while the reply is lost, and the gateway answers a repeat
with the first post's reply (``dashboard.session_control_replay``), so the write
lands once and the caller is told it did. :mod:`kiro_crew.mcp_work` calls
:func:`post_once` with its own post, so each call site still names its route.

The ``session_send`` and ``session_create`` twin is :mod:`kiro_crew.mcp_session_once`.
This one takes and returns the plain dicts ``gateway._post`` answers with, and
imports nothing of Kiro Crew's, so the work server stays light.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from typing import Any, NamedTuple

#: The body fields and reply fields of the gateway's replay: ``REQUEST_ID_FIELD``,
#: ``ATTEMPT_FIELD``, ``REPLAY_FIELD``, ``REPLAY_REPLAYED``, ``REPLAY_ATTEMPT_FIELD``,
#: ``OUTCOME_UNKNOWN_CODE`` and ``REPLY_TOO_LARGE_CODE`` in
#: ``dashboard.session_control_replay`` (a test pins them). Spelled here because
#: importing that module would load aiohttp into every chat's tool server.
REQUEST_ID_FIELD = "request_id"
ATTEMPT_FIELD = "request_attempt"
_REPLAY_FIELD = "replay"
_REPLAYED = "replayed"
_REPLAY_ATTEMPT_FIELD = "replay_attempt"
_REPLAY_UNKNOWN_CODES = frozenset({"replay_outcome_unknown", "replay_reply_too_large"})

#: The replay table's words for a route that raised (``_FIRST_ATTEMPT_FAILED``; test-pinned).
_ROUTE_RAISED = (
    "the first attempt of this request failed on the gateway, so whether it took effect "
    "is unknown; it was not run again"
)

#: Seconds one post waits for its reply: ``gateway._post``'s default.
POST_TIMEOUT_S = 30.0

#: Seconds all the posts of ONE tool call share, a verdict and its close included.
#: kiro-cli gives a whole MCP call 120 s (``acp.kas_settings_mcp.KIRO_CLI_MCP_TIMEOUT_MS``),
#: so this leaves the harness most of a minute to deliver the answer. Two full posts
#: and the pause between them fit, which covers the 30 to 60 s a report took to land
#: on a stalled board.
CALL_BUDGET_S = 65.0

#: Most posts one write makes.
MAX_ATTEMPTS = 3

#: Seconds between two posts of one write.
PAUSE_S = 1.0

#: Least wait a resend is given. With less time left in the call, the write stops and
#: reports the lost reply: the resend would give up before the first post finished.
MIN_RESEND_S = 5.0

#: One post: the body to send and the seconds to wait for its reply.
Send = Callable[[dict[str, Any], float], dict[str, Any]]


class Sent(NamedTuple):
    """The reply to a write posted once per id, and what the caller must be told.

    ``tries`` counts the posts made. ``resent_unprotected`` is set when the reply came
    from a resend the gateway did not answer from the first post: it ran the resend as
    a new write (a restart that lost the kept reply, a full replay table, or an older
    gateway), so the write may be recorded twice.
    """

    resp: dict[str, Any]
    tries: int
    resent_unprotected: bool


def call_deadline() -> float:
    """The moment every post of a tool call starting now must finish by."""
    return time.monotonic() + CALL_BUDGET_S


def _is_replay(reply: dict[str, Any], request_id: str, first: int = 0) -> bool:
    """Whether *reply* is the gateway answering a resend from the FIRST post.

    *first* is the first post that may have reached the gateway; posts before it were
    never sent. A replay of a later post proves nothing about the earlier ones, whose
    replies were also lost.
    """
    return (
        reply.get(REQUEST_ID_FIELD) == request_id
        and reply.get(_REPLAY_FIELD) == _REPLAYED
        and reply.get(_REPLAY_ATTEMPT_FIELD) == first
    )


def _predates_replay(resp: dict[str, Any]) -> bool:
    """Whether *resp* is a gateway without the replay refusing the id as an unknown field.

    The work-ledger routes refuse an unknown body key, so a tool server newer than a
    gateway that has not restarted yet would otherwise lose every write.
    """
    field, _, rest = str(resp.get("error") or "").partition(":")
    return (
        resp.get("code") == "invalid_value"
        and field in (REQUEST_ID_FIELD, ATTEMPT_FIELD)
        and rest.lstrip().startswith("unknown field")
    )


def post_once(send: Send, body: dict[str, Any], deadline: float) -> Sent:
    """Post *body* under one fresh id, repeating it only while the reply is lost.

    Every post waits at most :data:`POST_TIMEOUT_S`, and a resend goes out only while
    at least :data:`MIN_RESEND_S` is left before *deadline*. A refusal comes back at
    once. A refused resend that is not the first post's own refusal replayed says
    nothing about the first post, so it comes back marked ``transport_error``, and so
    does a first post whose route raised instead of answering (``server_fault``), at
    once and in the replay table's words: a resend could run it again. A post that
    was never sent (``not_sent``) is sent again like a lost reply, and says nothing
    about an earlier post that may have reached the gateway, so after one it counts
    as a lost reply; posts that were all never sent leave nothing unknown. A
    gateway that predates the replay refused the first post before doing anything, so
    *body* goes once more without the id, as it did before the replay existed.
    """
    request_id = uuid.uuid4().hex
    attempt = 0
    first: int | None = None  # the first post that may have reached the gateway
    while True:
        wait = max(min(POST_TIMEOUT_S, deadline - time.monotonic()), MIN_RESEND_S)
        resp = send({**body, REQUEST_ID_FIELD: request_id, ATTEMPT_FIELD: attempt}, wait)
        tries = attempt + 1
        if first is None and _predates_replay(resp):
            return Sent(send(body, wait), 1, False)
        if not resp.get("error"):
            reached = first is not None
            return Sent(resp, tries, reached and not _is_replay(resp, request_id, first or 0))
        never_sent = bool(resp.get("not_sent"))
        reached = first is not None
        if reached and never_sent:
            resp = {**resp, "transport_error": True}
        lost = bool(resp.get("transport_error")) or never_sent
        replayed = (
            _is_replay(resp, request_id, first or 0)
            and resp.get("code") not in _REPLAY_UNKNOWN_CODES
        )
        if reached and not lost and not replayed:
            return Sent({**resp, "transport_error": True}, tries, False)
        if resp.get("server_fault"):
            return Sent({**resp, "error": _ROUTE_RAISED, "transport_error": True}, tries, False)
        left = deadline - time.monotonic() - PAUSE_S
        if not lost or tries >= MAX_ATTEMPTS or left < MIN_RESEND_S:
            return Sent(resp, tries, False)
        time.sleep(PAUSE_S)
        if first is None and not never_sent:
            first = attempt
        attempt += 1
