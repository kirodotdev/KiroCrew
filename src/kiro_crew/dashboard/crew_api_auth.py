"""How a Crew API request (``/v1/``) carries its credential, and who verifies it.

A Crew API request names its caller in ``Authorization: Bearer <credential>``. A
``?token=`` on these paths is refused: a URL is kept in access logs, shell history and
proxies, and a credential there would be kept with it. The dashboard's own page calls
``/v1/`` routes with its session cookie, and keeps doing so when it sends no
``Authorization`` header.

:func:`verify_bearer` is the one place a bearer credential is judged. Token auth calls
it for every ``/v1/`` request that sends the header, then runs the same pin check,
app-scope check and audit as for a cookie. A new credential kind is added here.

:func:`judge_app_credential` recognises the second kind, the access token local
authorization issues to an app, and judges it by the matched route's row in
:mod:`kiro_crew.dashboard.crew_api_scopes`. It admits the credential on the routes
:data:`APP_SERVED_ROUTES` names and refuses it on every other. While the owner has
paused its grant it is refused ``grant_paused`` there too, except on
:data:`PAUSED_SERVED_ROUTES`. One grant gets :data:`REQUESTS_PER_MINUTE` requests a
minute across those routes, or fewer when the owner lowered it (:func:`request_limit`),
outside :data:`OWN_LIMIT_ROUTES`, and ``429 rate_limited`` past them.

:func:`app_credential_refusal_for` judges an admitted app credential again, for a
request that stays open (an event stream, a wait): the 401 or 403 the credential
would get now, or ``None`` while it still holds. :func:`route_refusal_now` asks the
same by a route's own row: ``crew_api_owner.owner_route`` calls it for the app routes it
serves once a request's body is read, and again before an answer that
``crew_api_owner.judged_answer`` names leaves.

:data:`OWNER_ONLY_PUBLIC_ROUTES` names the Public routes (``/v1/models``,
``/v1/responses``, the two that read a response back and the one that cancels it,
the two conversation routes, the event stream, the two read-only approval routes,
``/v1/crew/capabilities``, ``/v1/crew/info``, the Bot and artifact routes, the chat
list, one chat's items, the change of one chat, the knowledge search, the memory recall, the notification
send, the two file routes, the schedules and the inbound webhooks) served through
:func:`kiro_crew.dashboard.crew_api_owner.owner_route`.

The frozen ``/v1/chat/completions`` is outside this module: it keeps the credentials
it has always read.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import math
import time
from collections import deque
from collections.abc import Callable, Collection
from typing import Final

from aiohttp import web

from kiro_crew.dashboard import (
    crew_api_chat_names,
    crew_api_owner_remote,
    crew_api_scopes,
    local_authorization,
)
from kiro_crew.dashboard.crew_api_app_turn import LOCAL_GRANT_APP_PREFIX
from kiro_crew.dashboard.crew_api_errors import contract_error, is_crew_api_path, request_id_for
from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller
from kiro_crew.dashboard.origin import is_direct_local_request, is_entry_request, is_proxied_request
from kiro_crew.dashboard.refresh_tokens import ACCESS_COOKIE_PREFIX, REFRESH_COOKIE_PREFIX
from kiro_crew.dashboard.token_auth_paths import ENTRY_TOKEN_PATH
from kiro_crew.dashboard.token_auth_tokens import validate_token_with_app_off_loop
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

_SCHEME = "bearer"

#: What an app credential's request carries as ``request["user"]`` and
#: ``request["app"]``, each followed by the grant id. The ``:`` keeps either from
#: being an installed app's name, which holds no ``:``.
APP_CREDENTIAL_USER_PREFIX = "app:"
APP_CREDENTIAL_APP_PREFIX = LOCAL_GRANT_APP_PREFIX
APP_CREDENTIAL_OPERATION = "crew_api.app_credential"
APP_CREDENTIAL_REFUSED = crew_api_scopes.APP_REFUSED
#: The audit word for a route whose row admits the credential and which serves no app.
NO_APP_ROUTE = "no-app-route"
#: The 401 for each reason ``LocalAuthorization.refused_as`` gives: the error code, the
#: message and the audit row's error.
_APP_CREDENTIAL_REFUSALS: Final = {
    local_authorization.EXPIRED: (
        "invalid_token",
        "The access token has expired.",
        "token-expired",
    ),
    local_authorization.REVOKED: ("token_revoked", "The grant was revoked.", "token-revoked"),
}
_AUDIT_TEXT_MAX = 64

#: The refusal a ``?token=`` gets on a Crew API path.
QUERY_TOKEN_REFUSED = "Send the credential in the Authorization header, not in ?token="

#: Public routes served by the owner gate, mapped to their audit operations.
#: The route registers through owner_route with this operation, and the app-scope
#: refusal reads the same map.
OWNER_ONLY_PUBLIC_ROUTES = {
    "/v1/models": "crew_api.models.list",
    "/v1/responses": "crew_api.responses.create",
    # Not ``.read`` / ``.list``: a read removes a record whose retention is over and
    # moves a damaged file aside.
    "/v1/responses/{response_id}": "crew_api.responses.resolve",
    "/v1/responses/{response_id}/input_items": "crew_api.responses.input_items.resolve",
    "/v1/responses/{response_id}/cancel": "crew_api.responses.cancel",
    "/v1/conversations": "crew_api.conversations.create",
    # Not a ``.read``, for the same reason as a response's.
    "/v1/conversations/{conversation_id}": "crew_api.conversations.resolve",
    "/v1/conversations/{conversation_id}/items": "crew_api.conversations.items.resolve",
    # Not a ``.read``, for the same reason as a conversation's.
    "/v1/crew/events": "crew_api.events.resolve",
    # Not a ``.read``: a turn's record is read to find its conversation, which
    # removes one whose retention is over and moves a damaged file aside.
    "/v1/crew/approvals": "crew_api.public_approvals.list.resolve",
    "/v1/crew/approvals/{approval_id}": "crew_api.public_approvals.resolve",
    "/v1/crew/capabilities": "crew_api.capabilities.read",
    # Not a ``.read``: the first call on a data home makes and keeps the instance id.
    "/v1/crew/info": "crew_api.info.resolve",
    "/v1/crew/bots": "crew_api.bots.list",
    "/v1/crew/bots/{bot_id}/goals": "crew_api.bots.goals.read",
    # Not a ``.read``: the handler opens a report through ``ArtifactStore.get``,
    # which can write to the artifact's record.
    "/v1/crew/bots/{bot_id}/reports": "crew_api.bots.reports.resolve",
    "/v1/crew/bots/{bot_id}/wake": "crew_api.bots.wake",
    crew_api_chat_names.PATH: "crew_api.chats.list",
    # The machine owner, a Shared Crew teammate (crew_api_teammate), and an app on its own
    # chats (crew_api_app_chats).
    crew_api_chat_names.ITEMS_PATH: "crew_api.chats.items.list",
    # One change to one chat (crew_api_chat_edit), the owner only.
    crew_api_chat_names.CHAT_PATH: "crew_api.chats.update",
    # The running turn of one chat (crew_api_chat_stream_route).
    crew_api_chat_names.PATH + "/{chat_id}/stream": "crew_api.chats.stream.read",
    # Sends a message to one chat (crew_api_chat_send).
    crew_api_chat_names.MESSAGES_PATH: "crew_api.chats.messages.create",
    # Close a chat and open a closed one again (crew_api_chat_close); the owner alone reopens.
    crew_api_chat_names.CLOSE_PATH: "crew_api.chats.close",
    crew_api_chat_names.REOPEN_PATH: "crew_api.chats.reopen",
    # Stops one chat's running turn (crew_api_chat_cancel).
    crew_api_chat_names.CANCEL_PATH: "crew_api.chats.turn.cancel",
    # Continues one chat (crew_api_chat_continue), the owner only.
    crew_api_chat_names.CONTINUE_PATH: "crew_api.chats.continue",
    # The messages that wait in one chat (crew_api_chat_queue).
    crew_api_chat_names.QUEUE_PATH: "crew_api.chats.queue.list",
    crew_api_chat_names.QUEUED_PATH: "crew_api.chats.queue.delete",
    crew_api_chat_names.RUN_QUEUED_PATH: "crew_api.chats.queue.run",
    # Bot messaging for the Bot page (crew_api_bot_messaging): owner only, never an app.
    # Each path's handlers audit under their own names (crew_api_bot_messaging.OPERATIONS).
    "/v1/crew/bot-messaging/users": "crew_api.bot_messaging.users.list",
    "/v1/crew/bot-messaging/conversations": "crew_api.bot_messaging.conversations.list",
    "/v1/crew/bot-messaging/conversations/{conversation_id}/messages": "crew_api.bot_messaging.messages.create",
    "/v1/crew/bot-messaging/conversations/{conversation_id}/read": "crew_api.bot_messaging.read.mark",
    "/v1/crew/bot-messaging/conversations/{conversation_id}/messages/{message_id}/reactions/{name}": (
        "crew_api.bot_messaging.reactions.add"
    ),
    "/v1/crew/bot-messaging/channels": "crew_api.bot_messaging.channels.create",
    "/v1/crew/bot-messaging/conversations/{conversation_id}/members/{member}": (
        "crew_api.bot_messaging.members.add"
    ),
    "/v1/crew/bot-messaging/conversations/{conversation_id}/bots/{bot}/listen": "crew_api.bot_messaging.listen.set",
    "/v1/crew/bot-messaging/status": "crew_api.bot_messaging.status.read",
    "/v1/crew/bot-messaging/bots/{bot}/home": "crew_api.bot_messaging.home.open",
    # The path's GET lists, under its own name (crew_api_artifacts.LIST_OPERATION).
    "/v1/crew/artifacts": "crew_api.artifacts.create",
    # Not a ``.read``: ``ArtifactStore.get`` can write to the artifact's record.
    "/v1/crew/artifacts/{artifact_id}": "crew_api.artifacts.resolve",
    "/v1/crew/artifacts/{artifact_id}/versions": "crew_api.artifacts.versions.list",
    # The path's GET lists, under its own name (crew_api_artifact_comments.LIST_OPERATION).
    "/v1/crew/artifacts/{artifact_id}/comments": "crew_api.artifacts.comments.create",
    # The path's POST creates, under its own name (crew_api_inbound_webhooks): owner only,
    # never an app, as its two other paths.
    "/v1/crew/inbound-webhooks": "crew_api.inbound_webhooks.list",
    "/v1/crew/inbound-webhooks/{webhook_id}": "crew_api.inbound_webhooks.delete",
    "/v1/crew/inbound-webhooks/{webhook_id}/rotate": "crew_api.inbound_webhooks.rotate",
    "/v1/crew/knowledge/search": "crew_api.knowledge.search",
    "/v1/crew/memory/recall": "crew_api.memory.recall",
    "/v1/crew/notifications": "crew_api.notifications.send",
    # The path's DELETE deletes, under its own name (crew_api_files.DELETE_OPERATION).
    "/v1/files": "crew_api.files.create",
    "/v1/files/{file_id}": "crew_api.files.delete",
    # The path's GET lists, under its own name (crew_api_workflows.LIST_OPERATION).
    "/v1/crew/workflows/runs": "crew_api.workflows.runs.start",
    "/v1/crew/workflows/runs/{run_id}": "crew_api.workflows.runs.read",
    "/v1/crew/workflows/runs/{run_id}/cancel": "crew_api.workflows.runs.cancel",
    # The path's GET lists, under its own name (crew_api_schedules.LIST_OPERATION).
    "/v1/crew/schedules": "crew_api.schedules.create",
    # The path's DELETE removes, under its own name (crew_api_schedules.DELETE_OPERATION).
    "/v1/crew/schedules/{schedule_id}": "crew_api.schedules.update",
    "/v1/crew/schedules/{schedule_id}/run": "crew_api.schedules.run",
}

#: The routes that serve an app credential, by their ``crew_api_scopes.ROUTES`` key.
#: A route joins this set in the change that makes its handler call
#: ``crew_api_scopes.require_scope``. On every other route a credential its row
#: admits is still refused.
APP_SERVED_ROUTES: Final = frozenset(
    {
        ("GET", "/v1/models"),
        ("POST", "/v1/responses"),
        ("GET", "/v1/responses/{response_id}"),
        ("GET", "/v1/responses/{response_id}/input_items"),
        ("POST", "/v1/responses/{response_id}/cancel"),
        ("POST", "/v1/conversations"),
        ("GET", "/v1/conversations"),
        ("GET", "/v1/conversations/{conversation_id}"),
        ("POST", "/v1/conversations/{conversation_id}"),
        ("DELETE", "/v1/conversations/{conversation_id}"),
        ("GET", "/v1/conversations/{conversation_id}/items"),
        ("GET", "/v1/crew/events"),
        ("GET", "/v1/crew/approvals"),
        ("GET", "/v1/crew/approvals/{approval_id}"),
        ("GET", "/v1/crew/grant"),
        ("GET", "/v1/crew/bots"),
        ("GET", "/v1/crew/bots/{bot_id}/goals"),
        ("GET", "/v1/crew/bots/{bot_id}/reports"),
        ("POST", "/v1/crew/bots/{bot_id}/wake"),
        ("GET", crew_api_chat_names.PATH),
        # An app's own chats (``crew_api_app_chats``), for a grant holding chats:write.
        ("POST", crew_api_chat_names.PATH),
        ("GET", crew_api_chat_names.ITEMS_PATH),
        ("GET", crew_api_chat_names.PATH + "/{chat_id}/stream"),
        ("POST", crew_api_chat_names.MESSAGES_PATH),
        ("POST", crew_api_chat_names.CANCEL_PATH),
        ("POST", crew_api_chat_names.CLOSE_PATH),
        ("GET", crew_api_chat_names.QUEUE_PATH),
        ("DELETE", crew_api_chat_names.QUEUED_PATH),
        ("POST", crew_api_chat_names.RUN_QUEUED_PATH),
        ("GET", "/v1/crew/capabilities"),
        ("GET", "/v1/crew/info"),
        ("GET", "/v1/crew/artifacts"),
        ("POST", "/v1/crew/artifacts"),
        ("GET", "/v1/crew/artifacts/{artifact_id}"),
        ("PATCH", "/v1/crew/artifacts/{artifact_id}"),
        ("DELETE", "/v1/crew/artifacts/{artifact_id}"),
        ("GET", "/v1/crew/artifacts/{artifact_id}/versions"),
        ("GET", "/v1/crew/artifacts/{artifact_id}/comments"),
        ("POST", "/v1/crew/artifacts/{artifact_id}/comments"),
        ("POST", "/v1/crew/github/commands/{command_id}"),
        ("POST", "/v1/crew/bots"),
        ("POST", "/v1/crew/knowledge/search"),
        ("POST", "/v1/crew/memory/recall"),
        ("POST", "/v1/crew/notifications"),
        ("POST", "/v1/files"),
        ("DELETE", "/v1/files/{file_id}"),
        ("GET", "/v1/crew/workflows/runs"),
        ("POST", "/v1/crew/workflows/runs"),
        ("GET", "/v1/crew/workflows/runs/{run_id}"),
        ("POST", "/v1/crew/workflows/runs/{run_id}/cancel"),
        ("GET", "/v1/crew/schedules"),
        ("POST", "/v1/crew/schedules"),
        ("PATCH", "/v1/crew/schedules/{schedule_id}"),
        ("DELETE", "/v1/crew/schedules/{schedule_id}"),
        ("POST", "/v1/crew/schedules/{schedule_id}/run"),
    }
)


#: The routes that take no credential, for an app that trades a secret the owner gave it
#: for its first token. They serve no credential of any kind, and only on the entry port
#: (``crew_api_entry_grants``).
SECRET_EXCHANGE_ROUTES: Final = frozenset({("POST", ENTRY_TOKEN_PATH)})

#: The routes that take only the embed credential (``crew_api_embed_decision``). An app
#: credential is refused there by its row (``approval_requires_first_party``), and every
#: other bearer by the handler.
EMBED_ROUTES: Final = frozenset({("POST", "/v1/crew/approvals/{approval_id}/decision")})

#: The routes of an installed App alone that do not exist for any other credential while
#: the ``installed_app_crew_api`` preview is off: ``404 not_found`` there, before the
#: entitlement only an installed App's grant can hold. An installed App's own credential
#: is paused by the preview (:data:`GRANT_PAUSED`).
INSTALLED_PREVIEW_ROUTES: Final = frozenset({("POST", "/v1/crew/bots")})

#: The :data:`APP_SERVED_ROUTES` a paused grant's credential still reaches: the app's
#: own grant, so it can tell the user why it stopped. Every other route answers it
#: ``403 grant_paused``.
PAUSED_SERVED_ROUTES: Final = frozenset({("GET", "/v1/crew/grant")})
GRANT_PAUSED: Final = "grant_paused"

#: The app routes that change nothing though their method is not ``GET``.
_READS_BY_POST: Final = frozenset(
    {("POST", "/v1/crew/memory/recall"), ("POST", "/v1/crew/knowledge/search")}
)


def only_reads(key: tuple[str, str]) -> bool:
    """Whether route *key* only reads. Its answer is judged again before it leaves,
    whatever it says. A route that changes something is judged before the change instead:
    once the change is made its answer says so, or the app would take it as not done and
    send it again."""
    return key[0] == "GET" or key in _READS_BY_POST


_GRANT_PAUSED_MESSAGE = (
    "This grant is paused and the user has to resume it; do not retry automatically."
)

#: How many requests one grant may make across :data:`APP_SERVED_ROUTES` in the last
#: :data:`REQUEST_WINDOW_SECS`, before the next is ``429 rate_limited``. A proposal, not
#: a measured value (RFC section 4.3, request limit): a client reconnects its
#: stream after 3 s or more and waits up to 30 s, so honest use stays far below it,
#: while an app that calls a route in a loop is slowed.
REQUESTS_PER_MINUTE: Final = 600
REQUEST_WINDOW_SECS: Final = 60.0
#: The routes that keep their own, tighter, limits and answers, outside the count.
OWN_LIMIT_ROUTES: Final = frozenset({("POST", "/v1/crew/bots/{bot_id}/wake")})
RATE_LIMITED: Final = "rate_limited"
#: The clock the counts read; tests replace it.
_now = time.monotonic
#: Each grant's admitted requests of the last window, oldest first. In memory: a
#: restart clears them. Keyed by grant id; each count first drops every grant whose
#: newest request has left the window.
_requests: dict[str, deque[float]] = {}


def request_limit(lowered: int | None) -> int:
    """A grant's requests a minute: the number the owner lowered it to, never more than
    :data:`REQUESTS_PER_MINUTE`, which a grant never lowered (*lowered* ``None``) gets."""
    return REQUESTS_PER_MINUTE if lowered is None else min(lowered, REQUESTS_PER_MINUTE)


def _spend_request(grant_id: str, limit: int) -> int | None:
    """Count one request of *grant_id*, or the whole seconds to wait when it has none of
    its *limit* left."""
    now = _now()
    cutoff = now - REQUEST_WINDOW_SECS
    for stale in [key for key, kept in _requests.items() if kept[-1] <= cutoff]:
        del _requests[stale]
    times = _requests.setdefault(grant_id, deque())
    while times and times[0] <= cutoff:
        times.popleft()
    if len(times) >= limit:
        # Until fewer than *limit* are left in the window: after a lowering more may be.
        return max(1, math.ceil(times[len(times) - limit] + REQUEST_WINDOW_SECS - now))
    times.append(now)
    return None


class AppAdmitted:
    """What :func:`judge_app_credential` answers for a credential its route serves."""


ADMITTED: Final = AppAdmitted()


def app_owner_only_routes() -> frozenset[str]:
    """The Public patterns an app credential is refused on by tier.

    Every :data:`OWNER_ONLY_PUBLIC_ROUTES` pattern that no :data:`APP_SERVED_ROUTES`
    key names.
    """
    served = {pattern for _method, pattern in APP_SERVED_ROUTES}
    return frozenset(OWNER_ONLY_PUBLIC_ROUTES) - served


def bearer_credential(request: web.Request) -> str | None:
    """The credential in the ``Authorization`` header.

    ``None`` when the request sends no ``Bearer`` header, so the caller may read the
    session cookie: another scheme (``Basic``, set by a proxy in front of the
    dashboard) is not a credential for this gateway. ``""`` for a ``Bearer`` header
    with nothing after it: the request chose this header, so it is refused on it.
    """
    scheme, _, credential = request.headers.get("Authorization", "").strip().partition(" ")
    if scheme.lower() != _SCHEME:
        return None
    return credential.strip()


def crew_api_bearer(request: web.Request) -> str | None:
    """The :func:`bearer_credential` of a Crew API request, ``None`` on any other path.

    Every token auth branch that asks whether a request carries a credential, or which
    kind, reads the bearer through here, so a bearer meets each check a cookie meets.
    """
    return bearer_credential(request) if is_crew_api_path(request.path) else None


def bearer_without_session_cookie(request: web.Request) -> bool:
    """Whether a Crew API request names its caller by a bearer and sends no session cookie.

    Such a request is not one the CSRF barrier guards against: a page on another site
    cannot set the ``Authorization`` header, and the browser attaches only cookies. So
    the barrier lets it through, and token auth judges it by the bearer alone, as it
    judges every Crew API request that sends the header. A server on another machine
    behind an ingress sends no ``Origin``; without this it is refused before its token
    is read. Any access or refresh cookie, for any port, keeps the Origin check. The
    barrier also keeps it on a listener or relay that admits by its own identity
    (``_make_csrf_middleware``).
    """
    return crew_api_bearer(request) is not None and not any(
        name.startswith((ACCESS_COOKIE_PREFIX, REFRESH_COOKIE_PREFIX)) for name in request.cookies
    )


async def verify_bearer(credential: str) -> tuple[bool, str, str, str]:
    """Judge a bearer credential: ``(valid, user_id, reason, app_name)``.

    Today the one accepted credential is a session token this gateway signed, the
    same one the session cookie carries: its signature (compared in constant time),
    its expiry, the revocation counter and the logout list are all checked, and a
    one-time link is refused as not being a session. Anything else, an empty
    credential included, is invalid.
    """
    if not credential:
        return False, "", "Token required", ""
    return await validate_token_with_app_off_loop(credential, use_session_exp=True)


def _audit_text(value: str, limit: int = _AUDIT_TEXT_MAX) -> str:
    """*value* for an audit row: printable ASCII only, at most *limit* long.

    A stored field passes the limit its own check allows, so a valid value is
    written whole."""
    return "".join(c for c in value if " " <= c <= "~")[:limit]


def _audit_client(found: local_authorization.LocalCredential) -> str:
    return _audit_text(found.client_id, local_authorization.CLIENT_ID_MAX)


def remote_audit(
    request: web.Request, found: local_authorization.LocalCredential
) -> tuple[str, str]:
    """``(caller, resources)`` of an audit row for a use of an ``owner_remote`` credential.

    The identity is written first: the row is clipped, and the path is as long as the caller
    likes."""
    return crew_api_owner_remote.source_of(found), (
        f"client_id={_audit_client(found)}"
        f" name={_audit_text(found.client_name, local_authorization.CLIENT_NAME_MAX)}"
        f" {request.method} {request.path}"
    )


async def _audit_app_credential(
    request: web.Request, caller: str, error: str, resources: str
) -> None:
    """Write the decision's audit row: ``allowed`` when *error* is empty."""
    outcome = "denied" if error else "allowed"

    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=APP_CREDENTIAL_OPERATION,
            outcome=outcome,
            source="token_auth",
            resources=resources,
            error=error,
            forwarded=is_proxied_request(request),
        )

    try:
        await asyncio.to_thread(write)
    except Exception:
        logger.warning(
            "No audit row written for %s (%s, %s) by %s",
            APP_CREDENTIAL_OPERATION,
            outcome,
            error,
            caller,
        )


async def _refused_app_credential(request: web.Request, credential: str) -> web.Response | None:
    """The 401 for an app credential that failed for a reason the app may be told.

    Only a token this gateway signed gets one: ``invalid_token`` with a message that
    names the expiry, or ``token_revoked`` when the token is still in date and its
    grant's record says revoked. A token with any other signature, a grant with no
    record and a record that cannot be read get ``None``, so the caller's own 401
    answers them exactly as it answers a credential that is no app credential.

    Through any forwarder this returns ``None`` as well, as it does for a credential
    that verifies: the forwarded answer never shows which of these the token was.
    That is decided first, so such a request does not have the token looked at here.
    """
    if not is_direct_local_request(request) or published_relay_caller(request) is not None:
        return None
    try:
        reason, grant_id = await asyncio.to_thread(
            lambda: local_authorization.gateway_local_authorization().refused_as(credential)
        )
    except Exception:
        logger.warning("Crew API app credential check failed")
        return None
    refusal = _APP_CREDENTIAL_REFUSALS.get(reason)
    if refusal is None:
        return None
    code, message, audit = refusal
    await _audit_app_credential(
        request, f"{APP_CREDENTIAL_USER_PREFIX}{_audit_text(grant_id)}", audit, request.path
    )
    return contract_error(401, code, message, request_id_for(request), {"X-Auth-Required": "true"})


def credential_holds(
    request: web.Request, needs: Collection[str], entitlements: Collection[str] = ()
) -> bool:
    """Whether the app credential *request* was let in with still works and holds every
    scope of *needs* and all of *entitlements*, its token's expiry aside. Blocks; writes
    no audit row."""
    admitted = request[crew_api_scopes.CREDENTIAL_KEY]
    found = local_authorization.gateway_local_authorization().verify(
        crew_api_bearer(request) or "", expired_ok=True
    )
    return (
        found is not None
        and found.grant_id == admitted.grant_id
        and not found.paused
        and set(needs) <= found.scopes
        and set(entitlements) <= found.entitlements
    )


#: The key, on a refusal of an open request, that says the request was just judged.
_JUST_JUDGED: Final = "crew_api_just_judged"


def _just_judged(refusal: web.Response) -> web.Response:
    refusal[_JUST_JUDGED] = True
    return refusal


def mark_judged(answer: web.StreamResponse) -> web.StreamResponse:
    """*answer*, marked as one the open request's judgement just let stand."""
    answer[_JUST_JUDGED] = True
    return answer


def says_refused(answer: web.StreamResponse) -> bool:
    """Whether *answer* is the refusal a judgement of the open request gave, or an answer
    it let stand: judging it again would judge twice, and may write a second ``denied``
    row."""
    return bool(answer.get(_JUST_JUDGED))


async def refused_again(request: web.Request, status: int, code: str, message: str) -> web.Response:
    """The refusal of an open request for a reason the credential does not carry (a Bot or
    a folder taken away), with its ``denied`` row. A grant that was paused, or a scope that
    went, reads as nothing given: the route's own row is asked first, by the judgement the
    shell left on the request or else by the row of the route it matched, and is the
    answer when it refuses."""
    judge = request.get(crew_api_scopes.JUDGE_AGAIN_KEY) or functools.partial(
        route_refusal_now, request, crew_api_scopes.route_key(request)
    )
    if (denied := await judge(expired_ok=True)) is not None:
        return denied
    admitted = request[crew_api_scopes.CREDENTIAL_KEY]
    await _audit_app_credential(
        request, f"{APP_CREDENTIAL_USER_PREFIX}{admitted.grant_id}", code, request.path
    )
    return _just_judged(contract_error(status, code, message, request_id_for(request)))


async def app_credential_refusal_for(
    request: web.Request, needs: Collection[str], *, expired_ok: bool = False
) -> web.Response | None:
    """The answer an admitted app credential's request would get now, or ``None``.

    For a request that stays open after :func:`judge_app_credential` admitted it.
    The same judgement, taken again: a token past its expiry is ``401 invalid_token``,
    a revoked grant ``401 token_revoked``, a paused grant ``403 grant_paused``, and a
    credential that fails to verify for any other reason the plain 401. *needs* names
    the scopes the open request still uses: a credential that lost any of them, as an
    App update or the owner may take one away while the token stays good, is
    ``403 insufficient_scope``. A request
    that carries no app credential is ``None``: its own admission judges it. With
    *expired_ok* the token's own expiry refuses nothing.
    """

    def lost(found: local_authorization.LocalCredential) -> crew_api_scopes.Refusal | None:
        gone = sorted(set(needs) - found.scopes)
        if not gone:
            return None
        return crew_api_scopes.Refusal(
            "insufficient_scope", f"needs {' and '.join(gone)}", "insufficient_scope"
        )

    return await credential_refusal(request, lost, expired_ok=expired_ok)


async def route_refusal_now(
    request: web.Request, key: tuple[str, str], *, expired_ok: bool = False
) -> web.Response | None:
    """The refusal route *key*'s own row gives the request's app credential now, or
    ``None``: any one of the row's scopes is enough, as when it was let in. *expired_ok*
    is for work already done, which may outlast the token."""

    def refused(found: local_authorization.LocalCredential) -> crew_api_scopes.Refusal | None:
        return crew_api_scopes.refusal_for(
            key, found.scopes, app_owner_only_routes(), found.entitlements
        )

    return await credential_refusal(
        request, refused, expired_ok=expired_ok, paused_ok=key in PAUSED_SERVED_ROUTES
    )


async def credential_refusal(
    request: web.Request,
    judge: Callable[[local_authorization.LocalCredential], crew_api_scopes.Refusal | None],
    *,
    expired_ok: bool,
    paused_ok: bool = False,
) -> web.Response | None:
    """The refusal of an open request whose app credential does not work now, whose grant is
    paused, or that *judge* refuses as the credential reads now; else ``None``. An update of
    an installed App in flight is waited out (``holds_once_settled``)."""
    from kiro_crew.dashboard import crew_api_response_background as backgrounds

    admitted = request.get(crew_api_scopes.CREDENTIAL_KEY)
    if admitted is None:
        return None
    credential = crew_api_bearer(request) or ""
    found: local_authorization.LocalCredential | None = None
    refusal: crew_api_scopes.Refusal | None = None

    def holds() -> bool:
        nonlocal found, refusal
        refusal = None
        found = local_authorization.gateway_local_authorization().verify(
            credential, expired_ok=expired_ok
        )
        if found is None or found.grant_id != admitted.grant_id:
            return False
        # The order of a fresh admission: what the credential lacks first, a pause last.
        refusal = judge(found)
        if refusal is None and found.paused and not paused_ok:
            refusal = crew_api_scopes.Refusal(GRANT_PAUSED, _GRANT_PAUSED_MESSAGE, GRANT_PAUSED)
        return refusal is None

    def ask() -> bool | None:
        if holds():
            return True
        if found is None or found.paused or found.kind != local_authorization.KIND_INSTALLED:
            return False
        return backgrounds.told_once_settled(holds, admitted.grant_id)

    try:
        if await backgrounds.holds_once_settled(ask):
            return None
    except Exception:
        logger.warning("Crew API app credential check failed")
        found = None
    if found is not None and found.grant_id == admitted.grant_id and refusal is not None:
        await _audit_app_credential(
            request,
            f"{APP_CREDENTIAL_USER_PREFIX}{admitted.grant_id}",
            refusal.audit,
            request.path,
        )
        return _just_judged(refusal.response(request))
    refused = await _refused_app_credential(request, credential)
    if refused is not None:
        return _just_judged(refused)
    await _audit_app_credential(
        request, f"{APP_CREDENTIAL_USER_PREFIX}{admitted.grant_id}", "token-invalid", request.path
    )
    return _just_judged(
        contract_error(
            401,
            "invalid_token",
            "The access token is not valid.",
            request_id_for(request),
            {"X-Auth-Required": "true"},
        )
    )


async def recheck_app_credential(request: web.Request) -> web.Response | None:
    """Reapply token auth once after a command body read, publishing the fresh credential.

    Return the refusal a fresh request would get, or ``None`` when admitted. The
    handler checks its installed kind and App against this same verified credential.
    """
    answer = await judge_app_credential(request, crew_api_bearer(request) or "")
    if answer is ADMITTED:
        return None
    if isinstance(answer, web.Response):
        return _just_judged(answer)
    caller = f"{APP_CREDENTIAL_USER_PREFIX}{request[crew_api_scopes.CREDENTIAL_KEY].grant_id}"
    await _audit_app_credential(request, caller, "token-invalid", request.path)
    return _just_judged(
        contract_error(
            401,
            "invalid_token",
            "The access token is not valid.",
            request_id_for(request),
            {"X-Auth-Required": "true"},
        )
    )


def _installed_preview_off() -> bool:
    """Whether the ``installed_app_crew_api`` feature preview is off. File IO."""
    from kiro_crew import edition_locks
    from kiro_crew.apps.crew_api_grant import PREVIEW_NAME

    return not edition_locks.preview_on(PREVIEW_NAME)


def _wrong_path(request: web.Request, found: local_authorization.LocalCredential) -> str | None:
    """Why *found* is not honoured on the way *request* reached the gateway, else ``None``.

    An entry or ``owner_remote`` token is honoured only on a request that arrived on the entry port;
    every other app credential only on a request made directly from this machine. No app
    credential is honoured on a request the relay delivered.
    """
    relayed = published_relay_caller(request) is not None
    if found.kind in (local_authorization.KIND_ENTRY, local_authorization.KIND_OWNER_REMOTE):
        return None if is_entry_request(request) and not relayed else "not-entry-port"
    return None if is_direct_local_request(request) and not relayed else "not-direct-local"


async def judge_app_credential(
    request: web.Request, credential: str
) -> web.Response | AppAdmitted | None:
    """The answer for a bearer that is an app credential, ``None`` when it is not one.

    An app credential is the access token local authorization issued for a grant the
    owner approved (:mod:`kiro_crew.dashboard.local_authorization`). It is verified
    there: signature, expiry, and that its grant is still active. A credential that
    fails is not an app credential, so the caller's own 401 answers it. The two
    exceptions are in :func:`_refused_app_credential`: a token this gateway signed
    that is past its expiry, or whose grant is revoked, gets a 401 that says so.

    A verified one is a known caller, and :func:`crew_api_scopes.refusal_for` says why it may
    not call the route it matched: the tier, the entitlement or the scope. A route whose
    row admits it answers :data:`ADMITTED` only when :data:`APP_SERVED_ROUTES` names the
    route, after the ``allowed`` audit row. On any other route it is
    refused ``403 owner_only`` with :data:`NO_APP_ROUTE` on the audit row, and the
    request never reaches a handler. A credential of a paused grant that would be let
    in is refused ``403 grant_paused`` instead, on every route but
    :data:`PAUSED_SERVED_ROUTES`: a new app route is covered by joining
    :data:`APP_SERVED_ROUTES`. On :data:`INSTALLED_PREVIEW_ROUTES` any credential but an
    installed App's is ``404 not_found`` while the preview is off. A request let in is counted for its grant, once, off
    :data:`OWN_LIMIT_ROUTES`; past the grant's :func:`request_limit` it is
    ``429 rate_limited`` with ``Retry-After``. It is accepted only from this machine, like the
    routes that issued it, except an entry grant's token, which is accepted only on the
    entry port (:func:`_wrong_path`): anywhere else this returns ``None`` as well, so the
    answer is byte for byte the 401 of a credential that does not verify.

    The caller's identity is published on the request before the answer, for the handler
    and for the audit middleware outside token auth. It is built from the gateway's own
    grant id. The ``client_id`` is the calling program's choice, so it is recorded as
    audit text only and never becomes part of an identity.

    An ``owner_remote`` credential is judged by its own route list
    (:mod:`crew_api_owner_remote`) in place of the scope table and of the preview's 404.
    """
    if credential.count(".") != 2:
        return None
    try:
        found = await asyncio.to_thread(
            lambda: local_authorization.gateway_local_authorization().verify(credential)
        )
    except Exception:
        logger.warning("Crew API app credential check failed")
        return None
    if found is None:
        return await _refused_app_credential(request, credential)
    remote = found.kind == local_authorization.KIND_OWNER_REMOTE
    if remote:
        caller, resources = remote_audit(request, found)
    else:
        caller = f"{APP_CREDENTIAL_USER_PREFIX}{found.grant_id}"
        resources = f"{request.path} client_id={_audit_client(found)}"
    if (wrong_path := _wrong_path(request, found)) is not None:
        # Answered as any credential that does not verify: only the audit row says why.
        await _audit_app_credential(request, caller, wrong_path, resources)
        return None
    # A second judgement of this same request (recheck_app_credential) is not counted.
    first = crew_api_scopes.CREDENTIAL_KEY not in request
    request["user"] = caller
    # Never an app's, so never taken for one: its own prefix and its own request key.
    request["app"] = caller if remote else f"{APP_CREDENTIAL_APP_PREFIX}{found.grant_id}"
    request["is_dashboard_user"] = False
    key = crew_api_scopes.route_key(request)
    if remote:
        refusal = crew_api_owner_remote.refusal_for(key, found.scopes)
    else:
        request[crew_api_scopes.CREDENTIAL_KEY] = found
        if (
            key in INSTALLED_PREVIEW_ROUTES
            and found.kind != local_authorization.KIND_INSTALLED
            and await asyncio.to_thread(_installed_preview_off)
        ):
            await _audit_app_credential(request, caller, "preview_off", resources)
            return contract_error(404, "not_found", "not found", request_id_for(request))
        refusal = crew_api_scopes.refusal_for(
            key, found.scopes, app_owner_only_routes(), found.entitlements
        )
        if refusal is None and key not in APP_SERVED_ROUTES:
            refusal = crew_api_scopes.Refusal("owner_only", APP_CREDENTIAL_REFUSED, NO_APP_ROUTE)
    # After every refusal, so a paused grant is told grant_paused only where it would be
    # let in, and before any handler reads the path: the answer is the same for every
    # resource.
    if refusal is None and found.paused and key not in PAUSED_SERVED_ROUTES:
        refusal = crew_api_scopes.Refusal(GRANT_PAUSED, _GRANT_PAUSED_MESSAGE, GRANT_PAUSED)
    wait = None
    limit = request_limit(found.rate_limit_per_minute)
    if refusal is None and first and key not in OWN_LIMIT_ROUTES:
        wait = _spend_request(found.grant_id, limit)
    audit = RATE_LIMITED if wait is not None else "" if refusal is None else refusal.audit
    await _audit_app_credential(request, caller, audit, resources)
    if wait is not None:
        return contract_error(
            429,
            RATE_LIMITED,
            f"This grant's request limit ({limit} a minute) is reached; "
            "retry after Retry-After seconds.",
            request_id_for(request),
            {"Retry-After": str(wait)},
            {"retry_after": wait},
        )
    if refusal is None:
        if remote:
            # Set on a request that is let in alone: the owner checks read it.
            request[crew_api_owner_remote.REMOTE_KEY] = found
        return ADMITTED
    # Signing in again cures no missing scope or entitlement, so only the tier
    # refusal carries the header every other token auth refusal has.
    return refusal.response(
        request, {"X-Auth-Required": "true"} if refusal.code == "owner_only" else None
    )
