"""Entry grants: the owner makes one, and an app on another machine trades it for a token.

Two handlers:

* ``POST /v1/crew/owner/grants`` (:func:`create_entry_grant`), an Owner route served
  through :func:`kiro_crew.dashboard.crew_api_owner.owner_route` and for the host owner
  alone. It answers the grant, its ``client_id`` and its ``client_secret`` once.
* ``POST /v1/crew/token`` (:func:`api_token`), which takes no bearer: the entry gate and
  token auth let it through without one (``token_auth_paths.ENTRY_TOKEN_PATH``). It
  answers only a request that arrived on the entry port. On the gateway's own port token
  auth answers it 401 first, as any Crew API route called without a credential; past
  token auth, anything but the entry port is 404, the answer of a path nothing serves.

The token route is the attack surface. It reads a body of at most :data:`_FORM_MAX`
bytes, compares the secret in constant time (``local_authorization_entry``) and answers
the same 401 for every failure with the reason only in the audit row. The shared
creation limiter (:mod:`kiro_crew.dashboard.create_rate_limit`) counts failures: once a
client id has spent its ``ENTRY_TOKEN_CLIENT_FAILURE`` budget in the window, or the
connection's peer its ``ENTRY_TOKEN_PEER_FAILURE`` budget, a failure is answered 429
instead. The peer is the socket's, never a header, and an unknown client id is counted
like a known one, so the limit says nothing about which ids exist. A client id without
the shape this gateway makes is counted and audited as one placeholder, never as its
text, which may be the secret sent in the wrong field.

A correct secret is served even while its client id or peer waits. The secret is 32
random bytes the gateway made (256 bits; nobody chooses it), so guessing it is not a
threat a lockout must slow, and a client id is not secret: refusing the right secret on
a count would let anyone who knows a client id keep that app out by failing on purpose.
The limit answers a failing caller 429 and stops counting a key at its limit; it does not
make a failure cheaper. A wrong or rate-limited attempt still costs one digest, one read
of the grant record and one audit row.

The form's other fields are ignored, as RFC 6749 section 3.2 asks of a token endpoint, so
an OAuth client library that adds one (``scope``, say) is served like any other caller.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Final
from urllib.parse import parse_qsl

from aiohttp import web

from kiro_crew.dashboard import create_rate_limit as limits
from kiro_crew.dashboard import local_authorization as la
from kiro_crew.dashboard import local_authorization_entry as entry
from kiro_crew.dashboard.crew_api_errors import (
    CREW_API_VERSION,
    REQUEST_ID_HEADER,
    VERSION_HEADER,
    contract_error,
    request_id_for,
)
from kiro_crew.dashboard.crew_api_grant_requests import (
    _UNAVAILABLE,
    _error,
    _existing_bots,
    _grant,
    _host_owner_refusal,
)
from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller
from kiro_crew.dashboard.origin import is_entry_request
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

CREATE_OPERATION: Final = "crew_api.grants.create"
TOKEN_OPERATION: Final = "crew_api.token"

_BODY_MAX: Final = 4 * 1024
#: The ``CreateEntryGrantRequest`` fields; the contract refuses any other.
CREATE_FIELDS: Final = frozenset(
    {"kind", "client_name", "scopes", "bots", "chat_titles", "expires_in_days"}
)
#: The token form's three fields fit with room.
_FORM_MAX: Final = 1024
_FORM_TYPE: Final = "application/x-www-form-urlencoded"
_NO_STORE: Final = {"Cache-Control": "no-store", "Pragma": "no-cache"}
#: The audit caller and failure key of every client id this gateway could not have
#: made. Such text may be the secret sent in the wrong field, so none of it is kept.
_MALFORMED_CLIENT: Final = "client:malformed"
#: The clock the failure budgets read; tests move it.
_now = time.monotonic


def _client_key(client_id: str) -> str:
    """The audit caller and failure key of *client_id*: the id itself only when it has
    the shape of one this gateway makes, else :data:`_MALFORMED_CLIENT`."""
    return f"client:{client_id}" if entry.CLIENT_ID_RE.match(client_id) else _MALFORMED_CLIENT


async def _audit(caller: str, outcome: str, error: str, resources: str) -> None:
    def write() -> None:
        sel().log_api_access(
            caller=caller,
            operation=TOKEN_OPERATION,
            outcome=outcome,
            source="crew_api",
            resources=resources,
            error=error,
            forwarded=True,
        )

    try:
        await asyncio.to_thread(write)
    except Exception:
        logger.warning("No audit row written for %s (%s, %s)", TOKEN_OPERATION, outcome, error)


def _days(body: dict[str, Any]) -> int | None:
    value = body.get("expires_in_days", entry.DEFAULT_DAYS)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


async def create_entry_grant(request: web.Request) -> web.Response:
    """Make an entry grant for an app on another machine; answer its secret once."""
    if (denied := await _host_owner_refusal(request, CREATE_OPERATION)) is not None:
        return denied
    if request.content_length is None or request.content_length > _BODY_MAX:
        return _error(400, "invalid_request", "the body is missing its length or too large")
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or body.get("kind") != la.KIND_ENTRY:
        return _error(400, "invalid_request", "kind must be entry")
    # A misspelt field would otherwise make a grant on the defaults it meant to change.
    if unknown := set(body) - CREATE_FIELDS:
        return _error(400, "invalid_request", f"unknown field: {sorted(unknown)[0]}")
    name, scopes, bots = body.get("client_name"), body.get("scopes"), body.get("bots", [])
    titles = body.get("chat_titles")
    days = _days(body)
    if not isinstance(name, str):
        return _error(400, "invalid_request", "client_name must be a string")
    if not (isinstance(scopes, list) and all(isinstance(s, str) for s in scopes)):
        return _error(400, "invalid_request", "scopes must be a list of strings")
    if not (isinstance(bots, list) and all(isinstance(b, str) for b in bots)):
        return _error(400, "invalid_request", "bots must be a list of strings")
    if titles is not None and not isinstance(titles, bool):
        return _error(400, "invalid_request", "chat_titles must be true or false")
    if days is None:
        return _error(400, "invalid_request", "expires_in_days must be a whole number")
    try:
        la.validate_bots(bots)
    except la.AuthError as exc:
        return _error(400, exc.error, exc.description)
    identities: dict[str, str | None] = {}
    if bots:
        # A Bot is given only while this Kiro Crew has it; an unreadable roster gives none.
        try:
            identities = await _existing_bots()
        except Exception:
            return _error(*_UNAVAILABLE)
    terms = entry.EntryTerms(name, scopes, bots, identities, titles, days)
    # Token auth set this subject; _host_owner_refusal proved it is the host owner's.
    subject = str(request["user"])
    try:
        view, client_id, secret = await asyncio.to_thread(
            lambda: entry.create(la.gateway_local_authorization(), terms, caller=subject)
        )
    except (entry.TermsRefused, la.AuthError) as exc:
        message = exc.description if isinstance(exc, la.AuthError) else str(exc)
        return _error(400, "invalid_request", message)
    except Exception:
        # The record cannot be read or written, or the audit row failed.
        return _error(*_UNAVAILABLE)
    answer = {"grant": _grant(view), "client_id": client_id, "client_secret": secret}
    return web.json_response(answer, status=201, headers=_NO_STORE)


async def _read_form(request: web.Request) -> dict[str, str] | None:
    """The urlencoded form, at most :data:`_FORM_MAX` bytes, each field once; else ``None``."""
    length = request.content_length
    if request.content_type != _FORM_TYPE or (length is not None and length > _FORM_MAX):
        return None
    raw = bytearray()
    # Read in pieces and stop as soon as it passes the cap: the rest is never read.
    while chunk := await request.content.read(_FORM_MAX + 1 - len(raw)):
        raw += chunk
        if len(raw) > _FORM_MAX:
            return None
    try:
        pairs = parse_qsl(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=True)
    except (UnicodeDecodeError, ValueError):
        return None
    form = dict(pairs)
    return form if len(form) == len(pairs) else None


def _refusal(
    request: web.Request, status: int, code: str, message: str, **headers: str
) -> web.Response:
    return contract_error(status, code, message, request_id_for(request), {**_NO_STORE, **headers})


async def api_token(request: web.Request) -> web.Response:
    """Trade an entry grant's client id and secret for a 5-minute access token."""
    if not is_entry_request(request) or published_relay_caller(request) is not None:
        return _refusal(request, 404, "not_found", "This route is served on the entry port only.")
    form = await _read_form(request)
    if form is None or form.get("grant_type") != "client_credentials":
        return _refusal(
            request,
            400,
            "invalid_request",
            "Send grant_type=client_credentials, client_id and client_secret as a form.",
        )
    client_id = form.get("client_id", "")
    secret = form.get("client_secret", "")
    # Only a well-formed client id reaches the audit row or a key; any other text, the
    # secret in the wrong field included, is the one placeholder. A real app always
    # sends a well-formed id, and a correct secret is never refused on a count, so the
    # shared placeholder budget cannot keep a real app out.
    caller = _client_key(client_id)
    # The socket's peer, never a header: every caller behind the proxy shares it. The
    # prefixes keep each key non-empty, which the limiter needs to count it at all.
    budgets = [
        (limits.ENTRY_TOKEN_CLIENT_FAILURE, caller),
        (limits.ENTRY_TOKEN_PEER_FAILURE, f"peer:{request.remote or ''}"),
    ]
    issuer = str(request.url.origin())
    try:
        grant_id, token = await asyncio.to_thread(
            lambda: entry.access_token(la.gateway_local_authorization(), client_id, secret, issuer)
        )
    except entry.Refused as exc:
        # Checked after the secret, so a correct one is never refused on a count. Read
        # first and spent only when every key has room: a key at its limit counts no more.
        # No await between the two, so no other request sees the budgets in between.
        now = _now()
        if not all(limits.has_create_budget(verb, key, now=now) for verb, key in budgets):
            await _audit(caller, "denied", "rate_limited", request.path)
            # shortcut: the limiter does not say when its oldest failure leaves the
            # window, so this is the whole window; name the real wait if apps need it.
            return _refusal(
                request,
                429,
                "rate_limited",
                "Too many failed attempts.",
                **{"Retry-After": str(int(limits.WINDOW_SECS))},
            )
        for verb, key in budgets:
            limits.allow_create(verb, key, now=now)
        await _audit(caller, "denied", exc.reason, request.path)
        return _refusal(request, 401, "invalid_client", "The client credentials are not valid.")
    except Exception:
        logger.warning("Crew API entry token exchange failed")
        return _refusal(request, 503, "instance_unavailable", "The token cannot be issued now.")
    await _audit(caller, "allowed", "", f"{request.path} grant={grant_id}")
    return web.json_response(
        token,
        headers={
            **_NO_STORE,
            REQUEST_ID_HEADER: request_id_for(request),
            VERSION_HEADER: CREW_API_VERSION,
        },
    )


__all__ = [
    "CREATE_OPERATION",
    "TOKEN_OPERATION",
    "api_token",
    "create_entry_grant",
]
