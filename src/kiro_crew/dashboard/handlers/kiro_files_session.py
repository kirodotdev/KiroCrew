"""``POST /api/kiro-files/session``: a Kiro Files session from Kiro Crew's Kiro sign-in.

The gateway half of the Kiro Files credential helper (:mod:`kiro_crew.kiro_files_helper`).
The exchange runs here, in the gateway, so the Kiro token never leaves this process:

1. the credential is the gateway's own Kiro sign-in,
   ``KasAuthProvider(default_token_store(), allow_env_api_key=False)``, the same read
   ``apps.kiro_calls`` makes. It is renewed inside its refresh margin and never
   includes the refresh token;
2. it is sent ONLY to the production Files edge
   (:data:`kiro_crew.kiro_files_helper.FILES_API`), ``POST {api}/v1/session``, with no
   redirect followed and at most :data:`_MAX_BODY_BYTES` of the answer read;
3. the answer is ONLY ``{"files_session", "expires_at"}``.

Who may call: the local owner, and nobody acting for an app. Three checks, all of them
the gateway's existing ones:

* ``request["internal_auth"]``, which ``token_auth`` sets after it verified the
  internal secret on a loopback or unix-socket request (the path is in
  ``_STRICT_INTERNAL_API_PATHS``);
* no ``request["app"]``, the app claim ``token_auth`` derives for a caller acting for
  an app-owned session;
* the kernel-identified peer is an ordinary host process, the same provenance gate
  ``/api/token/local`` mints an owner token behind
  (``member_memory_auth.local_owner_bootstrap_provenance``). A process in an agent's
  sandbox, or an app backend the gateway spawned, holds the secret too, and is refused
  here because the session is the owner's.

Neither token is logged, put in an error, or written anywhere. Failures map to a fixed
code, and exceptions are logged by type only.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from typing import Any

import aiohttp
from aiohttp import web

from kiro_crew.dashboard.handlers._shared import read_bounded_json
from kiro_crew.kiro_files_helper import FILES_API

logger = logging.getLogger(__name__)

#: The route's whole budget, sign-in read plus mint. It fits inside the helper's 12 s.
ROUTE_BUDGET_SECS = 9.0
_MINT_TIMEOUT = aiohttp.ClientTimeout(total=8)
#: The most of the Files edge's answer that is read. A longer answer is a refusal.
_MAX_BODY_BYTES = 4096


def _provider() -> Any:
    """The credential source. A seam for tests."""
    from kiro_crew.auth.bridge import default_token_store  # noqa: PLC0415
    from kiro_crew.auth.provider import KasAuthProvider  # noqa: PLC0415

    return KasAuthProvider(default_token_store(), allow_env_api_key=False)


def _answer(body: dict) -> web.Response:
    """The issued session, never cached."""
    return web.json_response(body, status=200, headers={"Cache-Control": "no-store"})


def _error(code: str, status: int) -> web.Response:
    """A refusal: ``{"error": <code>, "code": <code>}``, one fixed lower_snake id."""
    return web.json_response(
        {"error": code, "code": code}, status=status, headers={"Cache-Control": "no-store"}
    )


def _forbidden() -> web.Response:
    return _error("forbidden", 403)


def _retrieve(task: asyncio.Future[Any]) -> None:
    """Read a finished sign-in task's outcome, so an unawaited failure is not reported."""
    if not task.cancelled():
        task.exception()


def session_expiry(session: str) -> int | None:
    """The ``exp`` (unix seconds) in a Files session's claims, or None.

    Two shapes: ``v1.<b64 claims>.<mac>`` and ``v2.<kid>.<b64 claims>.<sig>``. Nothing
    is verified here: the value only tells the client when to ask again.
    """
    parts = session.split(".")
    if len(parts) == 3 and parts[0] == "v1":
        claims = parts[1]
    elif len(parts) == 4 and parts[0] == "v2":
        claims = parts[2]
    else:
        return None
    try:
        exp = json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4))).get("exp")
    except (ValueError, AttributeError):
        return None
    if isinstance(exp, int) and not isinstance(exp, bool) and exp > 0:
        return exp
    return None


async def _read_capped(content: aiohttp.StreamReader) -> bytes | None:
    """The whole answer body, or None when it is longer than :data:`_MAX_BODY_BYTES`."""
    raw = bytearray()
    while len(raw) <= _MAX_BODY_BYTES:
        chunk = await content.read(_MAX_BODY_BYTES + 1 - len(raw))
        if not chunk:
            return bytes(raw)
        raw += chunk
    return None


async def _mint(access_token: str, profile_arn: str, token_type: str) -> tuple[str | None, int]:
    """``POST {FILES_API}/v1/session``: ``(session, http_status)``, session None on refusal.

    *token_type* is sent as the ``tokentype`` header only when it is not empty.
    """
    from kiro_crew.http_proxy import resolve_proxy  # noqa: PLC0415

    url = f"{FILES_API}/v1/session"
    headers = {
        "authorization": f"Bearer {access_token}",
        "x-kiro-profile-arn": profile_arn,
        "user-agent": "kirocrew-kiro-files-helper",
    }
    if token_type:
        headers["tokentype"] = token_type
    async with aiohttp.ClientSession(timeout=_MINT_TIMEOUT) as http:
        async with http.post(
            url, headers=headers, allow_redirects=False, proxy=resolve_proxy(url)
        ) as res:
            if res.status != 200:
                return None, res.status
            raw = await _read_capped(res.content)
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                body = {}
            session = body.get("session_token") if isinstance(body, dict) else None
            if not isinstance(session, str) or not session:
                return None, res.status
            return session, 200


#: The ``operation`` of every security-event row this route writes.
SEL_OPERATION = "kiro_files.session"


def _audit(request: web.Request, outcome: str, resources: str) -> None:
    """One security-event row, as ``/api/token/local`` writes its own. No secret in it.

    *resources* is a fixed word, a ``key=value`` from a fixed vocabulary, or an app
    registry name, which is kebab-case and cannot carry a space or ``=``.
    """
    from kiro_crew.dashboard.handlers.core_security import _sel  # noqa: PLC0415

    _sel().log_api_access(
        caller=request.remote or "local-process",
        operation=SEL_OPERATION,
        outcome=outcome,
        source="kiro-files-helper",
        resources=resources,
    )


async def _owner_basis(request: web.Request) -> str | None:
    """The provenance basis of a local owner caller, or None after a denial row.

    The caller holds the internal secret, acts for no app, and is a host process.
    """
    from kiro_crew.executors import local_auth_executor  # noqa: PLC0415
    from kiro_crew.member_memory_auth import local_owner_bootstrap_provenance  # noqa: PLC0415

    if request.get("internal_auth") is not True:
        _audit(request, "denied", "no-internal-secret")
        return None
    if request.get("app"):
        _audit(request, "denied", f"app-claim app={request.get('app')}")
        return None
    provenance = await asyncio.get_running_loop().run_in_executor(
        local_auth_executor(), local_owner_bootstrap_provenance, request
    )
    if provenance is None:
        _audit(request, "denied", "unverified-owner-process")
        return None
    if provenance.app:
        _audit(request, "denied", f"app-backend app={provenance.app}")
        return None
    return provenance.basis or "unknown"


async def api_kiro_files_session(request: web.Request) -> web.Response:
    """Mint a Kiro Files session for the local owner's credential helper."""
    from kiro_crew.apps.kiro_calls import _KIRO_TOKEN_TYPE  # noqa: PLC0415
    from kiro_crew.auth.provider import NotAuthenticated, kas_profile_arn  # noqa: PLC0415

    basis = await _owner_basis(request)
    if basis is None:
        return _forbidden()
    body, error = await read_bounded_json(request, allow_absent=True)
    if error is not None:
        return error
    # The helper names the edge the client will send the session to: only production.
    asked = (body or {}).get("api")
    if isinstance(asked, str) and asked.endswith("/"):
        asked = asked[:-1]
    if asked not in (None, "", FILES_API):
        _audit(request, "denied", "edge-not-served")
        return _error("edge_not_served", 409)

    loop = asyncio.get_running_loop()
    deadline = loop.time() + ROUTE_BUDGET_SECS
    signin = asyncio.ensure_future(_provider().current())
    try:
        # shield: the budget cancels only this wait, never a vault refresh under way.
        token = await asyncio.wait_for(asyncio.shield(signin), ROUTE_BUDGET_SECS)
    except NotAuthenticated:
        return _error("not_signed_in", 409)
    except Exception as exc:  # noqa: BLE001 - a refresh error can quote response bytes
        logger.warning("kiro files session: Kiro sign-in unavailable (%s)", type(exc).__name__)
        return _error("signin_unavailable", 503)
    finally:
        if not signin.done():
            signin.add_done_callback(_retrieve)
    access = getattr(token, "access_token", None)
    if not isinstance(access, str) or not access:
        return _error("not_signed_in", 409)
    # The profile the engine is given for this sign-in: a Builder ID sign-in stores
    # none and is served under the fixed Builder ID profile, as ``apps.kiro_calls`` does.
    arn = kas_profile_arn(token)
    if not isinstance(arn, str) or not arn:
        return _error("no_profile", 409)
    # The same TokenType the Kiro call path sends for each stored sign-in kind.
    token_type = _KIRO_TOKEN_TYPE.get(getattr(token, "auth_method", None) or "", "")

    try:
        session, status = await asyncio.wait_for(
            _mint(access, arn, token_type), max(deadline - loop.time(), 0.1)
        )
    except Exception as exc:  # noqa: BLE001 - transport, proxy or timeout: the type only
        logger.warning("kiro files session: Files sign-in unreachable (%s)", type(exc).__name__)
        return _error("files_unreachable", 502)
    if session is None:
        logger.warning("kiro files session: Files sign-in refused (HTTP %s)", status)
        return _error("files_refused", 502)
    # A session whose claims name no expiry ends no later than the Kiro token it was
    # minted from, so that expiry is the latest time the client must ask again by.
    expires_at = session_expiry(session) or int(token.expires_at.timestamp())
    _audit(request, "success", f"session-issued basis={basis}")
    return _answer({"files_session": session, "expires_at": expires_at})
