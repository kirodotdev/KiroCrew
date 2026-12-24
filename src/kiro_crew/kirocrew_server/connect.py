"""Connect a Kiro Crew client: the person signs in here, and the client gets an API token.

A Kiro Crew gateway (the desktop app, a dashboard in a browser, a phone's browser
on a remote gateway) uses this server's runner pools as the person with a member
API token (``pcs_pat_...``), the bearer ``/api/v1`` accepts. This
module is how the client gets one without the person copying a secret: an
authorization code with PKCE (RFC 7636, ``S256`` only), the shape every native
app sign-in has.

1. The client opens ``GET /connect?client=<name>&redirect_uri=<uri>&state=<s>
   &code_challenge=<c>&code_challenge_method=S256[&platform=<os>]`` in the
   person's browser (:mod:`.connect_page`). Signed out, the page offers this server's own ways to
   sign in and comes back; signed in, it asks "Allow <client> to use your
   account?".
2. Allow (``POST /connect/approve``, the session's CSRF value and this server's
   ``Origin``) makes a one-time code bound to the member, the client name, the
   ``redirect_uri`` and the challenge, for :data:`CODE_TTL_SECONDS`. The browser
   is sent to ``redirect_uri?code=...&state=...``; with
   :data:`OOB_REDIRECT_URI` the page shows a short code to paste into the client
   instead (a gateway on another machine, a phone).
3. The client calls ``POST /api/v1/connect/token`` with the code, the PKCE
   verifier and the same ``redirect_uri``, and gets a token named after the
   client (and marked as a connected client, with its ``platform``), listed and
   revocable under the person's tokens.

``redirect_uri`` is a loopback ``http(s)`` address (the gateway on the person's
own machine), the paste-a-code value, or an address ``connect.redirect_uris``
lists exactly; anything else is refused before the person is asked, and the
browser is never sent to an address this check did not pass. A code is stored
as a digest only, works once (a wrong verifier spends it too), and dies after
:data:`CODE_TTL_SECONDS`. Every approval, refusal and exchange is an audit row.
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional
from urllib.parse import urlsplit

from aiohttp import web

from kiro_crew.kirocrew_server import ids
from kiro_crew.kirocrew_server.api_common import (
    ACCESS_PUBLIC,
    ApiError,
    Route,
    call,
    ctx_of,
    json_ok,
    read_body,
)
from kiro_crew.kirocrew_server.api_openapi import ref
from kiro_crew.kirocrew_server.config import ServerConfig
from kiro_crew.kirocrew_server.context import ServerContext
from kiro_crew.kirocrew_server.store import TOKEN_SOURCE_CONNECT
from kiro_crew.relay_client.protocol import is_loopback_host

#: The paste-a-code answer: the page shows the code instead of redirecting.
OOB_REDIRECT_URI = "urn:ietf:wg:oauth:2.0:oob"
CODE_TTL_SECONDS = 300
MAX_PENDING_CODES = 2000
MAX_CLIENT_CHARS = 64
MAX_STATE_CHARS = 512
MAX_REDIRECT_URI_CHARS = 512
#: The operating systems a client may say it runs on; shown beside its token.
PLATFORMS = frozenset({"windows", "macos", "linux"})
#: A pasted code: 12 characters a person can read aloud, about 60 bits. The PKCE
#: verifier the client holds is what makes it worth anything.
_PASTE_ALPHABET = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
_PASTE_LENGTH = 12
_STATE_RE = re.compile(r"[A-Za-z0-9._~-]{8,%d}" % MAX_STATE_CHARS)
_CHALLENGE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
_VERIFIER_RE = re.compile(r"[A-Za-z0-9._~-]{43,128}")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
EXTRA_KEY = "connect_codes"
#: The ``/api/v1`` path anyone may call: the exchange carries its own proof.
TOKEN_PATH = "/connect/token"


class ConnectRefused(Exception):
    """A connect request this server will not act on; ``message`` is for a person."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ConnectRequest:
    """The checked query of ``GET /connect``, carried through the approval form."""

    client: str
    redirect_uri: str
    state: str = field(repr=False)
    code_challenge: str = field(repr=False)
    #: The client's operating system (:data:`PLATFORMS`), or "" when it named none.
    platform: str = ""

    @property
    def is_oob(self) -> bool:
        return self.redirect_uri == OOB_REDIRECT_URI

    def fields(self) -> dict[str, str]:
        out = {
            "client": self.client,
            "redirect_uri": self.redirect_uri,
            "state": self.state,
            "code_challenge": self.code_challenge,
            "code_challenge_method": "S256",
        }
        if self.platform:
            out["platform"] = self.platform
        return out


def _loopback_redirect(parts: Any) -> bool:
    return is_loopback_host(parts.hostname or "")


def redirect_uri_problem(config: ServerConfig, uri: str) -> Optional[str]:
    """Why a code must not go to *uri*, or ``None`` when it may."""
    if uri == OOB_REDIRECT_URI:
        return None
    if not uri or len(uri) > MAX_REDIRECT_URI_CHARS or _CONTROL_RE.search(uri):
        return "The client's return address is missing or too long."
    if uri in config.connect.redirect_uris:
        return None
    try:
        parts = urlsplit(uri)
        parts.port  # raises ValueError for a port that is not a number
    except ValueError:
        return "The client's return address does not parse."
    if (
        parts.scheme not in ("http", "https")
        or parts.username is not None
        or parts.fragment
        or not _loopback_redirect(parts)
    ):
        return (
            "The client's return address must be on the person's own computer (loopback) "
            "or one this server's connect.redirect_uris lists."
        )
    return None


def check_request(config: ServerConfig, query: Mapping[str, str]) -> ConnectRequest:
    """The connect request in *query*, or :class:`ConnectRefused` saying what is wrong."""
    client = (query.get("client") or "").strip()
    if not client or len(client) > MAX_CLIENT_CHARS or _CONTROL_RE.search(client):
        raise ConnectRefused(
            "invalid_client", f"The client must name itself in 1 to {MAX_CLIENT_CHARS} characters."
        )
    redirect_uri = query.get("redirect_uri") or ""
    problem = redirect_uri_problem(config, redirect_uri)
    if problem:
        raise ConnectRefused("invalid_redirect_uri", problem)
    state = query.get("state") or ""
    if not _STATE_RE.fullmatch(state):
        raise ConnectRefused("invalid_request", "The client sent no usable state value.")
    if query.get("code_challenge_method") != "S256" or not _CHALLENGE_RE.fullmatch(
        query.get("code_challenge") or ""
    ):
        raise ConnectRefused(
            "invalid_request", "The client must send an S256 code_challenge (PKCE)."
        )
    # A platform this server does not know is dropped, not refused: it only labels
    # the token.
    platform = query.get("platform") or ""
    return ConnectRequest(
        client,
        redirect_uri,
        state,
        query["code_challenge"],
        platform if platform in PLATFORMS else "",
    )


def challenge_of(verifier: str) -> str:
    """The ``S256`` challenge of a PKCE verifier."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


@dataclass(frozen=True)
class _Grant:
    member_id: str
    client: str
    redirect_uri: str
    challenge: str = field(repr=False)
    expires_at: float
    platform: str = ""


class ConnectCodes:
    """The codes approved and not yet exchanged, by digest; bounded and short-lived."""

    def __init__(self, clock: Callable[[], float], *, limit: int = MAX_PENDING_CODES) -> None:
        self._clock = clock
        self._limit = limit
        self._grants: OrderedDict[str, _Grant] = OrderedDict()

    def __len__(self) -> int:
        return len(self._grants)

    def issue(self, member_id: str, request: ConnectRequest) -> str:
        """A fresh one-time code for *request*, approved by *member_id*."""
        self._drop_expired()
        if request.is_oob:
            raw = "".join(secrets.choice(_PASTE_ALPHABET) for _ in range(_PASTE_LENGTH))
            code = f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"
        else:
            code = ids.new_secret("pcc_")
        self._grants[ids.secret_digest(normalize_code(code))] = _Grant(
            member_id,
            request.client,
            request.redirect_uri,
            request.code_challenge,
            self._clock() + CODE_TTL_SECONDS,
            request.platform,
        )
        while len(self._grants) > self._limit:
            self._grants.popitem(last=False)
        return code

    def spend(self, code: str) -> Optional[_Grant]:
        """The grant *code* names, removed whether or not it is still valid."""
        grant = self._grants.pop(ids.secret_digest(normalize_code(code)), None)
        if grant is None or grant.expires_at <= self._clock():
            return None
        return grant

    def _drop_expired(self) -> None:
        now = self._clock()
        for key in [k for k, g in self._grants.items() if g.expires_at <= now]:
            del self._grants[key]


def normalize_code(code: str) -> str:
    """A pasted code as typed (any case, spaces or dashes) in its issued spelling."""
    if code.startswith("pcc_"):
        return code
    raw = re.sub(r"[\s-]", "", code).upper()
    if len(raw) != _PASTE_LENGTH:
        return code
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def codes_of(ctx: ServerContext) -> ConnectCodes:
    codes = ctx.extras.get(EXTRA_KEY)
    if not isinstance(codes, ConnectCodes):
        codes = ctx.extras[EXTRA_KEY] = ConnectCodes(ctx.clock)
    return codes


# -- the exchange ----------------------------------------------------------------------

TOKEN_BODY: dict[str, Any] = {
    "type": "object",
    "required": ["code", "code_verifier", "redirect_uri"],
    "additionalProperties": False,
    "properties": {
        "code": {"type": "string", "minLength": 1, "maxLength": 128, "x-trim": True},
        "code_verifier": {"type": "string", "minLength": 43, "maxLength": 128},
        "redirect_uri": {"type": "string", "minLength": 1, "maxLength": MAX_REDIRECT_URI_CHARS},
    },
}


def _invalid_grant() -> ApiError:
    return ApiError(
        400,
        "invalid_grant",
        "This code is wrong, expired or already used. Start connecting again.",
    )


async def exchange(request: web.Request) -> web.Response:
    """``POST /api/v1/connect/token``: a one-time code and its verifier for an API token."""
    from kiro_crew.kirocrew_server.api_account import info_fields

    ctx = ctx_of(request)
    body = await read_body(request, TOKEN_BODY)
    grant = codes_of(ctx).spend(body["code"])
    verifier = body["code_verifier"]
    if (
        grant is None
        or grant.redirect_uri != body["redirect_uri"]
        or not _VERIFIER_RE.fullmatch(verifier)
        or not secrets.compare_digest(challenge_of(verifier), grant.challenge)
    ):
        await call(ctx, ctx.audit, "connect", "connect.refused", reason="invalid_grant")
        raise _invalid_grant()
    member = await call(ctx, ctx.store.member, grant.member_id)
    if member is None or not member.is_active:
        await call(ctx, ctx.audit, "connect", "connect.refused", reason="member_disabled")
        raise ApiError(403, "member_disabled", "Your account on this server is disabled.")
    token, secret = await call(
        ctx,
        ctx.store.create_api_token,
        member.id,
        grant.client,
        source=TOKEN_SOURCE_CONNECT,
        platform=grant.platform,
    )
    await call(ctx, ctx.audit, member, "token.create", token.id, via="connect", client=grant.client)
    return json_ok(
        {
            "token": token.to_public(),
            "secret": secret,
            "member": member.to_public(),
            "server": info_fields(ctx.config),
        }
    )


ROUTES: list[Route] = [
    Route(
        "POST",
        TOKEN_PATH,
        exchange,
        "exchangeConnectCode",
        "Exchange a connect code and its PKCE verifier for an API token",
        description=(
            "The code comes from the /connect page the person approved; it works once and "
            f"for {CODE_TTL_SECONDS} seconds. The token is named after the client and its "
            "secret is in this answer only."
        ),
        access=ACCESS_PUBLIC,
        tag="account",
        body=TOKEN_BODY,
        response={
            "type": "object",
            "properties": {
                "token": ref("Token"),
                "secret": {"type": "string"},
                "member": ref("Member"),
                "server": {"type": "object"},
            },
        },
    ),
]
