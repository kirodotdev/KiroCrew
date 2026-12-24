"""The embed page and the embed credential: the user answers an app's tool approvals
in a frame of Kiro Crew's own inside the app's page.

An app on this machine shows ``GET /embed?approval=<apr_ id>`` in a frame. The frame
has no credential at first, so it opens a small top-level window,
``GET /embed/sign-in?approval=<apr_ id>``. That page is static. There the host owner
lets the frame answer the approvals of that one conversation: its
``POST /embed/sign-in``, made with the dashboard's own sign-in, gives a one-time code,
and asks the owner to sign in to the dashboard when there is no sign-in. The window
follows the owner's session host and passes the code to the frame with ``postMessage``
aimed at the target the server picks from ``from``: the window's own origin, or a
loopback alias with the same scheme and port only when this gateway holds that alias.
The app's page never receives it. The frame trades the code for the embed credential at
``POST /embed/session`` and keeps it in its own memory, never in a cookie: a cookie
of a loopback host is sent to every port of it, an app's own server included. The
frame reads the approval through ``GET /embed/approval`` and sends a Deny itself.
An Allow is confirmed in another small top-level window, ``GET /embed/confirm``,
which the app cannot frame or cover; the frame hands it the credential the same way.
Both answer at ``POST /v1/crew/approvals/{approval_id}/decision``
(``crew_api_embed_decision``), with the credential in the ``X-Crew-Embed-Credential``
header.

The embed credential stands for the host owner, bound to one conversation of one
grant, for :data:`CREDENTIAL_SECS`. It is a random value the gateway keeps only as
its SHA-256, in memory: a gateway restart ends every one, as it ends the approvals
they could answer. It also stops working when its grant stops working: when the grant
is revoked, paused or ends, or its installed App is turned off.

Who may do what:

* Only the host owner, through the dashboard's sign-in, can make one
  (``_host_owner_refusal``): a Shared Crew teammate, an app token and an internal
  caller such as a Bot's tools are refused. The sign-in window cannot be framed.
* Every route here, and the decision route's embed path, admits only a direct
  request from this machine, as local authorization does.
* ``POST /embed/session``, ``GET /embed/approval`` and the decision take a request
  only from this gateway's own origin.
* ``GET /embed`` may be framed only by a page on this machine's loopback addresses;
  the sign-in and confirm windows by none.
* Token auth does not judge ``POST /embed/session`` or ``GET /embed/approval``, so each
  of their refusals writes a ``denied`` audit row (:func:`refused`).
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any, Final
from urllib.parse import urlsplit

from aiohttp import web

from kiro_crew.apps.app_web_origin import APP_WEB_ORIGIN_CSP_SOURCE
from kiro_crew.dashboard import crew_api_embed_page as page
from kiro_crew.dashboard.crew_api_app_turn import grant_of
from kiro_crew.dashboard.crew_api_approvals import _file_step, _records, gateway_approval_index
from kiro_crew.dashboard.crew_api_conversations import Caller
from kiro_crew.dashboard.crew_api_grant_requests import _host_owner_refusal
from kiro_crew.dashboard.crew_api_public_approvals import _approvals, _turn_of
from kiro_crew.dashboard.crew_api_response_records import STORE_KEY as RESPONSES_KEY
from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller
from kiro_crew.dashboard.origin import is_direct_local_request
from kiro_crew.dashboard.token_auth_paths import EMBED_CREDENTIAL_HEADER
from kiro_crew.dashboard.urls import _CANONICALIZABLE_LOOPBACK_HOSTS

logger = logging.getLogger(__name__)

PAGE_PATH: Final = "/embed"
SIGN_IN_PATH: Final = "/embed/sign-in"
SESSION_PATH: Final = "/embed/session"
APPROVAL_PATH: Final = "/embed/approval"
CONFIRM_PATH: Final = "/embed/confirm"
#: The page's own files, and what each is.
ASSETS: Final = {
    "/embed/embed.js": (page.EMBED_JS, "text/javascript"),
    "/embed/sign-in.js": (page.SIGN_IN_JS, "text/javascript"),
    "/embed/confirm.js": (page.CONFIRM_JS, "text/javascript"),
    "/embed/embed.css": (page.EMBED_CSS, "text/css"),
}

#: The header the embed credential travels in; token auth reads the same name.
HEADER: Final = EMBED_CREDENTIAL_HEADER
#: How long the one-time code lives: the window hands it to the frame at once.
CODE_SECS: Final = 60
#: How long an embed credential lives. A proposal: the approval window is 600 seconds
#: unless set (``agent.tool_approval_timeout_secs``), so one sign-in outlasts one
#: approval and covers the next few. It bounds how long a copied credential answers for
#: the owner; past it the frame shows its sign-in again.
CREDENTIAL_SECS: Final = 15 * 60
#: The pages on this machine that may frame ``GET /embed``: an app of local
#: authorization runs here, on a loopback port or on an installed app's own web origin
#: (``<app>.apps.localhost``).
FRAME_ANCESTORS: Final = (
    "'self' http://127.0.0.1:* http://localhost:* http://[::1]:* http://kirocrew.localhost:*"
    + APP_WEB_ORIGIN_CSP_SOURCE
)
_CSP: Final = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors {}"
)
_NO_STORE: Final = {"Cache-Control": "no-store"}
_BODY_MAX: Final = 1024


@dataclass(frozen=True)
class Binding:
    """What one code or credential stands for, and until when."""

    principal: str
    grant_id: str
    conversation_id: str
    expires_at: float


def _digest(value: str) -> str:
    # A header's raw byte or a JSON escape can be a lone surrogate, which a strict
    # encode raises on: it must miss the lookup and be refused like any wrong value.
    return hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()


@dataclass
class EmbedStore:
    """The one-time codes and embed credentials of one gateway, kept as their digests."""

    clock: Callable[[], float] = time.time
    _codes: dict[str, Binding] = field(default_factory=dict)
    _credentials: dict[str, Binding] = field(default_factory=dict)

    def _drop_expired(self) -> float:
        now = self.clock()
        for kept in (self._codes, self._credentials):
            for key in [key for key, binding in kept.items() if binding.expires_at <= now]:
                del kept[key]
        return now

    def issue_code(self, principal: str, grant_id: str, conversation_id: str) -> str:
        """A new one-time code for the owner *principal*, bound to the conversation."""
        now = self._drop_expired()
        code = secrets.token_urlsafe(32)
        self._codes[_digest(code)] = Binding(principal, grant_id, conversation_id, now + CODE_SECS)
        return code

    def redeem(self, code: str) -> tuple[str, Binding] | None:
        """The new credential for *code* and what it stands for; a code works once."""
        now = self._drop_expired()
        binding = self._codes.pop(_digest(code), None)
        if binding is None:
            return None
        value = secrets.token_urlsafe(32)
        credential = replace(binding, expires_at=now + CREDENTIAL_SECS)
        self._credentials[_digest(value)] = credential
        return value, credential

    def verify(self, value: str) -> Binding | None:
        """What the credential *value* stands for, or ``None`` when it is not one now."""
        if not value:
            return None
        self._drop_expired()
        return self._credentials.get(_digest(value))


STORE_KEY: Final = web.AppKey("crew_api_embed_store", EmbedStore)


def from_this_machine(request: web.Request) -> bool:
    """A request made straight from this machine, that the relay did not deliver: the
    local authorization routes' own test."""
    return is_direct_local_request(request) and published_relay_caller(request) is None


def presented(request: web.Request) -> str:
    """The embed credential the request carries, in its header."""
    return request.headers.get(HEADER, "")


def own_origin(request: web.Request) -> str:
    """This gateway's origin as the browser named it. ``Host`` was checked by the
    gateway's host check before any handler runs."""
    return f"{request.scheme}://{request.host}"


def _holds_every_family(request: web.Request) -> bool:
    """Whether this gateway holds every loopback family, read through the server
    module: the one import path to the server's owners."""
    from kiro_crew.dashboard import server

    return bool(server._holds_every_loopback_family(request.app["state"]))


def _sign_in_target(request: web.Request) -> str:
    """Choose the code's target here: another process may hold the other loopback family."""
    # shortcut: the family check sees this machine's sockets, not a browser on the far
    # end of a port forward; the canonical-host redirect makes the same assumption with
    # the session cookie. Revisit both together if forwarded loopback gets its own check.
    own = own_origin(request)
    from_ = request.query.get("from", "")
    if from_ == own:
        return from_
    try:
        origin = urlsplit(from_)
        host = origin.hostname
        port = origin.port
        authority = f"[{host}]" if host and ":" in host else host
        if port is not None:
            authority = f"{authority}:{port}"
        if (
            f"{origin.scheme}://{authority}" == from_
            and not origin.username
            and not origin.password
            and not origin.path
            and not origin.query
            and not origin.fragment
            and origin.scheme == request.scheme
            and (port if port is not None else (443 if origin.scheme == "https" else 80))
            == request.url.port
            and host in _CANONICALIZABLE_LOOPBACK_HOSTS
            and request.url.host in _CANONICALIZABLE_LOOPBACK_HOSTS
            and _holds_every_family(request)
        ):
            return from_
    except ValueError:
        pass
    return own


def same_origin(request: web.Request, *, required: bool) -> bool:
    """Whether the request came from a page on this gateway's own origin.

    A browser sends ``Origin`` on every POST, so a POST must carry it (*required*).
    A same-origin GET carries none; one that names another origin is refused.
    """
    origin = request.headers.get("Origin")
    if origin is None:
        return not required
    return origin == own_origin(request)


def _html(text: str, status: int = 200, frame_ancestors: str = "'none'") -> web.Response:
    return web.Response(
        text=text,
        status=status,
        content_type="text/html",
        headers={**_NO_STORE, "Content-Security-Policy": _CSP.format(frame_ancestors)},
    )


def _json(body: dict[str, Any]) -> web.Response:
    return web.json_response(body, headers=_NO_STORE)


def _refusal(status: int, code: str, message: str) -> web.Response:
    return web.json_response({"error": message, "code": code}, status=status, headers=_NO_STORE)


_NOT_HERE: Final = "the embed page answers only on this machine"
#: The operations the refusals of ``POST /embed/session`` and ``GET /embed/approval``
#: are audited under.
SESSION_OPERATION: Final = "crew_api.embed.session"
APPROVAL_OPERATION: Final = "crew_api.embed.approval"


def _not_here() -> web.Response:
    return _refusal(403, "local_only", _NOT_HERE)


async def _read_json(request: web.Request) -> dict[str, Any] | None:
    """The request's JSON object, or ``None`` for any other body."""
    if request.content_type != "application/json" or (
        request.content_length is None or request.content_length > _BODY_MAX
    ):
        return None
    try:
        body = await request.json()
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


async def app_turn_approval(
    request: web.Request, approval_id: str, grant_id: str | None = None
) -> tuple[str, str, dict[str, Any]] | None | web.Response:
    """``(grant id, conversation id, record)`` of the approval *approval_id* that an
    app's own turn raised in one of its Crew API conversations.

    ``None`` when there is no such approval: one nobody raised, the owner's own turn's,
    a dashboard chat's, a background job's. With *grant_id* the approval must be that
    grant's; without it, the turn must be running, which a pending approval's is. The
    conversation is found as ``GET /v1/crew/approvals/{approval_id}`` finds it for that
    grant. A response is the 503 for records that cannot be read.
    """
    state = request.app["state"]
    if grant_id is None:
        if not await _file_step(gateway_approval_index(state).load, "read"):
            return _refusal(503, "instance_unavailable", "the approval records cannot be read")
        _, records = _records(state)
        record = records.get(approval_id)
        response_id = _turn_of(record) if record is not None else None
        running = request.app[RESPONSES_KEY].live.get(response_id) if response_id else None
        grant_id = grant_of(running["slot"]) if running is not None else ""
        if not grant_id:
            return None
    rows = await _approvals(request, lambda r: r["id"] == approval_id, Caller(grant_id))
    if isinstance(rows, web.Response):
        return rows
    if not rows:
        return None
    _, records = _records(state)
    record = records.get(approval_id)
    if record is None:
        return None
    return grant_id, str(rows[0]["conversation"]), dict(record)


#: What the grant reads say when the grant record cannot be read.
UNREADABLE: Final = None


def _arguments(record: dict[str, Any]) -> dict[str, Any]:
    """The record's arguments as the Owner read gives them (``crew_api_approvals._approval``):
    the input kept, its whole length, and whether the input was cut."""
    return {
        "input": record["arguments"],
        "length": record["arguments_length"],
        "truncated": len(record["arguments"]) < record["arguments_length"],
    }


async def _app_name(grant_id: str) -> str:
    """The name the app gave when it asked for its grant, read off the loop."""
    from kiro_crew.dashboard import local_authorization as la

    try:
        grant = await asyncio.to_thread(lambda: la.gateway_local_authorization().grant(grant_id))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        grant = None
    return str(grant["client_name"]) if grant else "this app"


async def grant_works(grant_id: str) -> bool | None:
    """Whether the grant is active, has not run out and its App is not turned off, read
    off the loop: a revoked, paused or ended grant's embed credential answers nothing.
    ``None`` when the grant record cannot be read."""
    from kiro_crew.dashboard import local_authorization as la

    try:
        return await asyncio.to_thread(
            lambda: la.gateway_local_authorization().active_now(grant_id)
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return UNREADABLE


async def _audit(
    caller: str, operation: str, outcome: str, resources: str, error: str = ""
) -> None:
    def write() -> None:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome=outcome,
            source="crew-api",
            resources=resources,
            error=error,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:
        logger.warning("Embed page audit failed")


async def refused(
    operation: str,
    binding: Binding | None,
    resources: str,
    status: int,
    code: str,
    message: str,
    respond: Callable[[int, str, str], web.Response] = _refusal,
) -> web.Response:
    """The refusal *respond* makes, after its ``denied`` audit row. The row names the
    owner the credential stands for, or ``unknown``; never the credential or a code."""
    caller = binding.principal if binding is not None else "unknown"
    if binding is not None:
        resources = f"{resources} grant={binding.grant_id}".strip()
    await _audit(caller, operation, "denied", resources, error=code)
    return respond(status, code, message)


async def embed_page(request: web.Request) -> web.Response:
    """``GET /embed``: the frame. It reads nothing until it holds a credential."""
    if not from_this_machine(request):
        return _not_here()
    return _html(page.PAGE_HTML, frame_ancestors=FRAME_ANCESTORS)


async def embed_asset(request: web.Request) -> web.Response:
    """The page's script and style."""
    if not from_this_machine(request):
        return _not_here()
    text, content_type = ASSETS[request.path]
    return web.Response(text=text, content_type=content_type, headers=_NO_STORE)


async def confirm_page(request: web.Request) -> web.Response:
    """``GET /embed/confirm``: the window the frame opens to confirm an Allow. It
    cannot be framed, so the app cannot cover or hide it. It reads nothing until the
    frame that opened it hands it the credential."""
    if not from_this_machine(request):
        return _not_here()
    return _html(page.CONFIRM_HTML)


async def sign_in_page(request: web.Request) -> web.Response:
    """``GET /embed/sign-in``: the window where the host owner lets the frame answer for
    15 minutes. A static page that cannot be framed; it names neither the app nor the
    tool, so it reads nothing."""
    if not from_this_machine(request):
        return _not_here()
    return _html(
        page.SIGN_IN_HTML.replace(
            "__CREW_EMBED_TARGET__", html.escape(_sign_in_target(request), quote=True)
        )
    )


async def sign_in(request: web.Request) -> web.Response:
    """``POST /embed/sign-in`` ``{"approval": ...}``: a one-time code for the frame."""
    if not from_this_machine(request):
        return _not_here()
    if (denied := await _host_owner_refusal(request, "crew_api.embed.sign_in")) is not None:
        return denied
    body = await _read_json(request)
    if body is None or set(body) != {"approval"} or not isinstance(body["approval"], str):
        return _refusal(400, "invalid_request", 'the body must be {"approval": "apr_..."}')
    found = await app_turn_approval(request, body["approval"])
    if isinstance(found, web.Response):
        return found
    if found is None or found[2]["state"] != "pending":
        return _refusal(404, "not_found", "no such approval waits in an app's conversation")
    grant_id, conversation_id, _record = found
    works = await grant_works(grant_id)
    if works is UNREADABLE:
        return _refusal(503, "instance_unavailable", "the grant record cannot be read")
    if not works:
        # A turn registered before a pause or revoke can still be running.
        return _refusal(404, "not_found", "no such approval waits in an app's conversation")
    # Token auth set this subject; _host_owner_refusal proved it is the host owner's.
    principal = str(request["user"])
    code = request.app[STORE_KEY].issue_code(principal, grant_id, conversation_id)
    await _audit(principal, "crew_api.embed.sign_in", "granted", f"grant={grant_id}")
    return _json({"code": code, "expires_in": CODE_SECS})


async def session(request: web.Request) -> web.Response:
    """``POST /embed/session`` ``{"code": ...}``: the frame trades the code for the
    embed credential, given in the body only. The frame keeps it in memory and sends
    it in the header: no cookie is set, since a loopback host's cookie reaches every
    port of it."""

    async def refuse(status: int, code: str, message: str) -> web.Response:
        return await refused(SESSION_OPERATION, None, "", status, code, message)

    if not from_this_machine(request):
        return await refuse(403, "local_only", _NOT_HERE)
    if not same_origin(request, required=True):
        return await refuse(403, "origin_refused", "only the embed page may sign in")
    body = await _read_json(request)
    if body is None or set(body) != {"code"} or not isinstance(body["code"], str):
        return await refuse(400, "invalid_request", 'the body must be {"code": ...}')
    redeemed = request.app[STORE_KEY].redeem(body["code"])
    if redeemed is None:
        return await refuse(401, "invalid_code", "the code is not one, or was used or ran out")
    value, binding = redeemed
    return _json(
        {
            "credential": value,
            "conversation": binding.conversation_id,
            "expires_at": int(binding.expires_at),
        }
    )


async def embed_approval(request: web.Request) -> web.Response:
    """``GET /embed/approval?id=<apr_ id>``: what the frame shows before the owner
    answers. The embed credential reads the approvals of its own conversation only."""
    approval_id = request.query.get("id", "")
    binding: Binding | None = None

    async def refuse(status: int, code: str, message: str) -> web.Response:
        resources = f"approval={approval_id}"
        return await refused(APPROVAL_OPERATION, binding, resources, status, code, message)

    if not from_this_machine(request):
        return await refuse(403, "local_only", _NOT_HERE)
    if not same_origin(request, required=False):
        return await refuse(403, "origin_refused", "only the embed page may read this")
    binding = request.app[STORE_KEY].verify(presented(request))
    works = False if binding is None else await grant_works(binding.grant_id)
    if works is UNREADABLE:
        return await refuse(503, "instance_unavailable", "the grant record cannot be read")
    if binding is None or not works:
        return await refuse(401, "invalid_token", "sign in on the embed page")
    found = await app_turn_approval(request, approval_id, binding.grant_id)
    if isinstance(found, web.Response):
        return await refuse(503, "instance_unavailable", "the approval records cannot be read")
    if found is None or found[1] != binding.conversation_id:
        return await refuse(404, "not_found", "no such approval")
    _grant, _conversation, record = found
    return _json(
        {
            "id": record["id"],
            "state": record["state"],
            "app": await _app_name(binding.grant_id),
            "tool": record.get("tool_name") or record.get("tool") or "",
            "reason": record.get("reason") or "",
            "arguments": _arguments(record),
        }
    )
