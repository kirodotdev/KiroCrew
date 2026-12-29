"""Whether a socket or stream an app opened has outlived its app's token cutoff.

An HTTP request with an app credential is judged on every call: it is refused once the
app's ``appTokensNotBefore`` is not before its issue time (``_app_token_live`` in
``token_auth_tokens``). The cutoff moves on every write that leaves the app disabled and
on the write that creates its record, so a token from before a disable, or from an
earlier install of the same name, stays dead after the app is on again.

A ``/api/ws`` socket and the ``/api/stream`` and ``/api/logs`` streams are authenticated
once, when they open. This module keeps the issue time of the credential they opened
with and judges it against the cutoff that ``ws_event_scope`` caches beside the app's
enablement, by the same comparison. The cache is read through its module at call time,
because tests rebind it.
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from aiohttp import WSCloseCode, web

from kiro_crew.dashboard import ws_event_scope
from kiro_crew.dashboard.token_auth_tokens import (
    _app_issued_at,
    _b64url_decode,
    issued_after_cutoff,
)
from kiro_crew.dashboard.ws_close_log import close_from_server

logger = logging.getLogger(__name__)

#: Set on an app's socket only when it opened with that app's credential. Absent for
#: every other socket, which no app cutoff judges.
APP_CREDENTIAL_WS_KEY = "_app_credential"


@dataclass(frozen=True)
class _OpenedWith:
    """The issue time an app socket's credential is judged by."""

    issued_at: object


def app_credential_issued_at(token: str, app_name: str) -> tuple[bool, object]:
    """Whether *token* is *app_name*'s app credential, and the issue time its cutoff judges.

    Reads the payload alone: the caller holds a token the auth middleware already
    validated. Any other credential (a dashboard session, or none) answers False and
    is never judged by an app's cutoff.
    """
    try:
        data = json.loads(_b64url_decode(token.split(".")[0]))
    except Exception:
        return False, None
    if not app_name or not isinstance(data, dict) or data.get("app") != app_name:
        return False, None
    return True, _app_issued_at(data)


def app_credential_lapsed(app: str, issued_at: object) -> bool:
    """Whether *app*'s credential issued at *issued_at* has outlived the app's token
    cutoff. Never blocks.

    Only an ENABLED app is judged: while it is off, ``app_events_revoked`` narrows
    its socket to Tier 0 and nothing is closed. A cold miss judges nothing, and nor
    does an entry with no cutoff to judge by. A cold miss or a stale entry schedules
    the refresh.
    """
    cached = ws_event_scope._declared_cache.get(app)
    if cached is None:
        ws_event_scope._schedule_declared_refresh(app)
        return False
    if (time.monotonic() - cached[0]) >= ws_event_scope._MANIFEST_EXPOSE_TTL_SECS:
        ws_event_scope._schedule_declared_refresh(app)
    not_before = cached[4]
    return cached[1] and not_before is not None and not issued_after_cutoff(issued_at, not_before)


def remember_socket_credential(ws: web.WebSocketResponse, request: web.Request, app: str) -> None:
    """Keep the issue time of the app credential *ws* opened with, when it is *app*'s."""
    is_app_credential, issued_at = app_credential_issued_at(
        str(request.get("auth_token", "") or ""), app
    )
    if is_app_credential:
        ws[APP_CREDENTIAL_WS_KEY] = _OpenedWith(issued_at)


def socket_credential_lapsed(ws: Any) -> bool:
    """Whether *ws* opened with an app credential its app's cutoff has since passed."""
    opened_with = ws.get(APP_CREDENTIAL_WS_KEY)
    if not isinstance(opened_with, _OpenedWith):
        return False
    return app_credential_lapsed(ws.get("_app", ""), opened_with.issued_at)


async def closed_for_lapsed_credential(ws: web.WebSocketResponse) -> bool:
    """Close *ws* when :func:`socket_credential_lapsed`; True when it is (or was) closed so.

    For the sends that skip the broadcast chokepoint: the status tick and the replies
    to the client's own messages. The close is audited as that chokepoint audits its
    refusals; a failing audit never keeps the socket open.
    """
    if not socket_credential_lapsed(ws):
        return False
    if not ws.closed:
        app = ws["_app"]
        try:
            ws_event_scope._audit_deny(app, "ws", "app_token_revoked")
        except Exception:
            logger.debug("ws: audit for the app token cutoff close failed", exc_info=True)
        logger.info("ws: closing /api/ws for app %r: its token predates the cutoff", app)
        await close_from_server(ws, WSCloseCode.POLICY_VIOLATION, b"app token revoked")
    return True
