"""The Crew API side of an App's token exchange (``POST /api/apps/{name}/token``).

An App backend that sends ``{"audience": "crew-api"}`` with its secret gets a 5-minute
access token of its installed grant (:mod:`local_authorization_installed`) instead of
an App Kit token. The route checks the secret first, as for every exchange; this module
reads the body and answers. It sits behind the ``installed_app_crew_api`` feature preview: while it is off
the route reads no body and answers the App Kit token exactly as before, whatever the body says.
The preview is on by default. With it on, only a body that is a JSON object whose
``audience`` is exactly ``"crew-api"`` changes the answer: every other body (empty, too
long, not JSON, not an object, no ``audience``, another value) gets the App Kit token
exactly as before the preview existed, which is what that App could get with an empty
body anyway. An App with no live grant, or a paused one, that asks for the Crew API
audience is refused with no token. Neither the answer nor any log line carries the
secret or a token.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Final

from aiohttp import web

logger = logging.getLogger(__name__)

#: The one ``audience`` value besides leaving it out.
CREW_API_AUDIENCE: Final = "crew-api"
#: The refusal code of the Crew API audience while the feature preview is off.
PREVIEW_OFF: Final = "crew_api_preview_off"
#: The most of a body the exchange reads.
_BODY_MAX: Final = 1024


async def requested_audience(request: web.Request) -> str:
    """:data:`CREW_API_AUDIENCE` when the body asks for a Crew API token, else ``""``.

    Asking is a JSON object of at most :data:`_BODY_MAX` bytes whose ``audience`` is
    exactly :data:`CREW_API_AUDIENCE`. Anything else, an empty body (the one every
    client before this sends) included, asks for the App Kit token, so an App that does
    not use the Crew API gets the answer it got before. Never raises for the body."""
    if request.content_length is not None and request.content_length > _BODY_MAX:
        return ""
    # One read returns what has arrived, not the whole body: read to its end.
    raw = b""
    while len(raw) <= _BODY_MAX:
        chunk = await request.content.read(_BODY_MAX + 1 - len(raw))
        if not chunk:
            break
        raw += chunk
    if len(raw) > _BODY_MAX or not raw.strip():
        return ""
    try:
        body = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return ""
    if isinstance(body, dict) and body.get("audience") == CREW_API_AUDIENCE:
        return CREW_API_AUDIENCE
    return ""


def still_this_install(app_name: str, presented_install: str) -> bool:
    """Whether *app_name* is still on and still the install whose secret had the
    identity *presented_install*: the check an exchange makes after its body read, which
    the client paces, and before it mints. Reads two small sealed records."""
    from kiro_crew.apps.crew_api_grant import install_of, same_install_digest
    from kiro_crew.dashboard.token_auth_tokens import app_token_mintable

    return app_token_mintable(app_name) and same_install_digest(
        presented_install, install_of(app_name)
    )


async def crew_api_token_response(
    request: web.Request, app_name: str, *, presented_install: str
) -> web.Response:
    """The answer to an exchange whose secret was checked and that asked for a Crew API
    token: the token of *app_name*'s installed grant, or 403 with none."""
    from kiro_crew import edition_locks
    from kiro_crew.apps.crew_api_grant import PREVIEW_NAME
    from kiro_crew.dashboard import local_authorization_installed as installed
    from kiro_crew.dashboard.local_authorization import gateway_local_authorization
    from kiro_crew.sel import sel

    if not await asyncio.to_thread(edition_locks.preview_on, PREVIEW_NAME):
        sel().log_api_access(
            caller=app_name,
            operation="app_token_exchange",
            outcome="denied",
            source="app_auth",
            resources=f"audience={CREW_API_AUDIENCE}",
            error=PREVIEW_OFF,
        )
        return web.json_response(
            {
                "error": f"the {PREVIEW_NAME} feature preview is off",
                "code": PREVIEW_OFF,
            },
            status=403,
        )
    issuer = str(request.url.origin())
    try:
        token = await asyncio.to_thread(
            lambda: installed.access_token(
                gateway_local_authorization(),
                app_name,
                issuer,
                presented_install=presented_install,
            )
        )
    except installed.NoInstalledGrant as exc:
        reason = exc.reason
        token = None
    except Exception as exc:  # noqa: BLE001 - no token when the record cannot be read
        # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs the app name and the exception type only, never a token or secret
        logger.warning("Crew API token for %s failed (%s)", app_name, type(exc).__name__)
        reason = "unavailable"
        token = None
    if token:
        # A token is minted, so the App's refusal streaks end and their counts are
        # written before the grant's row. A paused or missing grant ends none.
        from kiro_crew.dashboard import app_token_denials

        app_token_denials.release(app_name)
    sel().log_api_access(
        caller=app_name,
        operation="app_token_exchange",
        outcome="granted" if token else "denied",
        source="app_auth",
        resources=f"audience={CREW_API_AUDIENCE}"
        + (f" grant={token['grant_id']}" if token else ""),
        error="" if token else reason,
    )
    if token is not None:
        return web.json_response(token)
    if reason == installed.PAUSED:
        return web.json_response(
            {"error": "the App's Crew API grant is paused", "code": "grant_paused"}, status=403
        )
    if reason == installed.NO_GRANT:
        return web.json_response(
            {
                "error": "the App has no Crew API grant",
                "code": "crew_api_grant_missing",
                # The one way to get one: the owner's enable.
                "hint": "The owner must turn the App off and on once.",
            },
            status=403,
        )
    return web.json_response(
        {"error": "local authorization is unavailable", "code": "instance_unavailable"},
        status=503,
    )


def issue_in_process_crew_api_token(app_name: str, issuer: str) -> str:
    """A Crew API access token for code *app_name* runs in the gateway, or ``""``.

    ``AppContext.crew_api_token`` calls this: the gateway built that context for this
    App alone, so the context is the proof of identity, as for
    ``token_auth.issue_in_process_app_token``. The gate is the same owner-enable marker
    first, then a live, active installed grant. Reads the grant record, so never call
    it on the event loop.
    """
    from kiro_crew import edition_locks
    from kiro_crew.apps.crew_api_grant import PREVIEW_NAME
    from kiro_crew.apps.host_exec_grants import host_exec_granted
    from kiro_crew.dashboard import local_authorization_installed as installed
    from kiro_crew.dashboard.local_authorization import gateway_local_authorization
    from kiro_crew.sel import sel
    from kiro_crew.shared_crew.owner import LOCAL_BOOTSTRAP_SUBJECTS

    token: dict[str, str] | None = None
    reason = "app not enabled by the owner"
    if not edition_locks.preview_on(PREVIEW_NAME):
        reason = PREVIEW_OFF
    elif app_name and app_name not in LOCAL_BOOTSTRAP_SUBJECTS and host_exec_granted(app_name):
        try:
            token = installed.access_token(gateway_local_authorization(), app_name, issuer)
        except installed.NoInstalledGrant as exc:
            reason = exc.reason
        except Exception as exc:  # noqa: BLE001 - no token when the record cannot be read
            # nosemgrep: python.lang.security.audit.logging.logger-credential-leak.python-logger-credential-disclosure -- logs the app name and the exception type only, never a token or secret
            logger.warning("Crew API token for %s failed (%s)", app_name, type(exc).__name__)
            reason = "unavailable"
    sel().log_api_access(
        caller=app_name or "unknown",
        operation="app_token_exchange",
        outcome="granted" if token else "denied",
        source="app_context",
        resources=f"audience={CREW_API_AUDIENCE}"
        + (f" grant={token['grant_id']}" if token else ""),
        error="" if token else reason,
    )
    return str(token["access_token"]) if token else ""


__all__ = [
    "CREW_API_AUDIENCE",
    "PREVIEW_OFF",
    "crew_api_token_response",
    "issue_in_process_crew_api_token",
]
