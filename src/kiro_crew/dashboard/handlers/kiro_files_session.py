"""``POST /api/kiro-files/session``: a short-lived Kiro Files session from this Kiro Crew's sign-in.

The gateway half of the Kiro Files credential helper (:mod:`kiro_crew.kiro_files_helper`). A Kiro
Files client on this machine (the ``kiro-files`` CLI or MCP server) runs that helper, the helper asks
this route, and the route answers a Files session minted from the Kiro sign-in Kiro Crew keeps in its
vault. The Kiro bearer never leaves this process:

1. the credential is the vault's (:class:`kiro_crew.auth.provider.KasAuthProvider`, with
   ``allow_env_api_key=False`` so an ambient key never stands in for a sign-in);
2. it is sent ONLY to a Kiro Files api edge in :data:`FILES_API_ORIGINS`, as ``POST {api}/v1/session``
   with ``authorization``, ``tokentype`` and ``x-kiro-profile-arn``, with no redirect followed;
3. the answer is ONLY ``{"files_session", "expires_at"}``: the Files session, which only the Files edge
   accepts, and the expiry in its own claims. Nothing is written to disk.

Who may call: an internal-secret caller only (``request["internal_auth"]``, set by the auth middleware
after it verified the secret; the path is strict internal). An app-scoped caller is refused. Failures
map to a fixed code; exceptions are logged by type only, and neither token is ever logged.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from typing import Any, Optional

import aiohttp
from aiohttp import web

from kiro_crew.kiro_files_helper import SESSION_PATH

logger = logging.getLogger(__name__)

__all__ = ["SESSION_PATH", "api_kiro_files_session", "session_expiry"]

#: The Kiro Files api edges a session is minted at: the production edge only. The Kiro token goes to no other host.
FILES_API_ORIGINS = frozenset({"https://kirokura.kiro.dev"})

DEFAULT_TOKEN_TYPE = "SSO_OIDC"
EXTERNAL_IDP_TOKEN_TYPE = "EXTERNAL_IDP"
#: The whole budget, vault read plus mint; it fits inside the helper's own timeout, which fits the client's.
ROUTE_BUDGET_SECS = 9.0
_MINT_TIMEOUT = aiohttp.ClientTimeout(total=8)
_MAX_BODY_BYTES = 4096
#: A refusal code from the edge is echoed only when it looks like one.
_CODE = re.compile(r"[a-z_]{1,64}")


def _auth_provider() -> Any:
    """The vault's credential. A seam for tests. Imported at call time: the vault pulls ``cryptography``."""
    from kiro_crew.auth.bridge import default_token_store
    from kiro_crew.auth.provider import KasAuthProvider

    return KasAuthProvider(default_token_store(), allow_env_api_key=False)


_NO_STORE = {"Cache-Control": "no-store"}


def _refuse(code: str, status: int) -> web.Response:
    """A refusal: the fixed *code* is both the machine-readable ``code`` and the ``error`` the helper reads."""
    return web.json_response({"error": code, "code": code}, status=status, headers=_NO_STORE)


def session_expiry(session: str) -> Optional[int]:
    """The ``exp`` (unix seconds) in a Files session's claims, or None.

    Two shapes: ``v1.<b64 claims>.<mac>`` and ``v2.<kid>.<b64 claims>.<sig>``. Nothing is verified here:
    the value only tells the client when to ask again.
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


async def _mint(api: str, access_token: str, profile_arn: str, token_type: str) -> tuple[Optional[str], int, str]:
    """``POST {api}/v1/session``: ``(session, http_status, code)``, session None on refusal."""
    headers = {
        "authorization": f"Bearer {access_token}",
        "tokentype": token_type,
        "x-kiro-profile-arn": profile_arn,
        "user-agent": "kirocrew-kiro-files-helper",
    }
    async with aiohttp.ClientSession(timeout=_MINT_TIMEOUT) as http:
        async with http.post(f"{api}/v1/session", headers=headers, allow_redirects=False) as res:
            # read(n) returns as soon as any bytes arrive, so read to EOF; past the cap the body is dropped.
            raw = b""
            while len(raw) <= _MAX_BODY_BYTES:
                chunk = await res.content.read(_MAX_BODY_BYTES + 1 - len(raw))
                if not chunk:
                    break
                raw += chunk
            try:
                body = json.loads(raw) if raw and len(raw) <= _MAX_BODY_BYTES else {}
            except ValueError:
                body = {}
            if not isinstance(body, dict):
                body = {}
            if res.status != 200:
                code = body.get("code") or body.get("error")
                return None, res.status, code if isinstance(code, str) and _CODE.fullmatch(code) else ""
            session = body.get("session_token")
            if not isinstance(session, str) or not session:
                return None, res.status, "no_session_token"
            return session, 200, ""


async def api_kiro_files_session(request: web.Request) -> web.Response:
    """Mint a Kiro Files session for the Kiro Files credential helper. Internal callers only."""
    from kiro_crew.auth.provider import NotAuthenticated

    if request.get("internal_auth") is not True or request.get("app"):
        return _refuse("forbidden", 403)
    try:
        body = await request.json() if request.can_read_body else {}
    except ValueError:
        return _refuse("bad_request", 400)
    api = body.get("api") if isinstance(body, dict) else None
    if not isinstance(api, str):
        return _refuse("bad_request", 400)
    # The edge the client will send the session to must be one this route mints for; any other is answered
    # "not served" (the client asks its next source), never minted at.
    if api.rstrip("/") not in FILES_API_ORIGINS:
        return _refuse("stage_not_served", 409)
    api = api.rstrip("/")

    loop = asyncio.get_running_loop()
    deadline = loop.time() + ROUTE_BUDGET_SECS
    try:
        # shield: the budget cancels only this wait, never a vault refresh under way.
        token = await asyncio.wait_for(asyncio.shield(_auth_provider().current()), ROUTE_BUDGET_SECS)
    except NotAuthenticated:
        return _refuse("not_signed_in", 409)
    except Exception as exc:  # noqa: BLE001 - store error, refresh error, timeout: the type only
        logger.warning("kiro files session: Kiro sign-in unavailable (%s)", type(exc).__name__)
        return _refuse("signin_unavailable", 503)
    access = getattr(token, "access_token", None)
    profile_arn = getattr(token, "profile_arn", None)
    if not isinstance(access, str) or not access:
        return _refuse("not_signed_in", 409)
    if not isinstance(profile_arn, str) or not profile_arn:
        return _refuse("no_profile", 409)
    token_type = EXTERNAL_IDP_TOKEN_TYPE if getattr(token, "auth_method", None) == "external_idp" else DEFAULT_TOKEN_TYPE
    try:
        session, status, code = await asyncio.wait_for(
            _mint(api, access, profile_arn, token_type), max(deadline - loop.time(), 0.1)
        )
    except Exception as exc:  # noqa: BLE001 - transport or timeout: the type only
        logger.warning("kiro files session: Files sign-in unreachable (%s)", type(exc).__name__)
        return _refuse("files_unreachable", 502)
    if session is None:
        logger.warning("kiro files session: Files sign-in refused (HTTP %s %s)", status, code)
        return web.json_response(
            {"error": "files_refused", "code": "files_refused", "edge_status": status, "edge_code": code},
            status=502,
            headers=_NO_STORE,
        )
    return web.json_response({"files_session": session, "expires_at": session_expiry(session)}, headers=_NO_STORE)
