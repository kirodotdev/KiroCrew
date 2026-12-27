"""Core's call to an app's own owner action route, as the owner, once the owner said yes.

An app performs its own owner action kinds (``ownerActions.own`` in its manifest,
``owner_actions.app_kinds``) at the route it declared. Core calls that route itself, with
``POST`` and the JSON body ``{"owner_action": {"phase", "kind", "args", ...}}``: phase
``check`` to read the facts the card shows, phase ``perform`` after the owner's yes,
whether the yes came while the tool waited or later. The app tells this call from a page
calling the same route by a marker only core can set:

* an app whose routes run in the gateway (``ctx.register_route``) receives a request
  object core built (:class:`OwnerActionCall`), never a network request; its
  ``request.get(OWNER_ACTION_CALL_KEY)`` is ``True`` and
  ``ctx.owner_actions.call_of(request)`` returns the ``owner_action`` body. A network
  request never carries that key: only middleware writes request keys, and none writes
  this one;
* an app with a backend process receives the call signed like every proxied request,
  plus an ``X-KiroCrew-Principal`` claim of kind ``owner-action``
  (``proxy_auth.PRINCIPAL_OWNER_ACTION``), signed with the app's secret whether or not
  the app opted in to ``backend.signedPrincipal``. The proxy never signs that kind for a
  request that reached it from outside.

A disabled app is never called (``app_not_enabled``); an app with neither a registered
route nor a reachable backend answers ``app_route_unavailable``. An app that took the
``perform`` call and did not answer it in time, or raised, answers ``outcome_unknown``: it may still do
the action, so nobody is told that it was not done.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from kiro_crew.apps.route_registry import ROUTE_FAILED
from kiro_crew.change_card_owner_action import OUTCOME_UNKNOWN

logger = logging.getLogger(__name__)

Answer = tuple[int, dict[str, Any]]

OWNER_ACTION_CALL_KEY = "owner_action_call"
APP_NOT_ENABLED = "app_not_enabled"
APP_ROUTE_UNAVAILABLE = "app_route_unavailable"
APP_ANSWER_TOO_LARGE = "app_answer_too_large"
#: Seconds core waits for an app's owner action route.
CALL_TIMEOUT_SECS = 60.0
_MAX_ANSWER_BYTES = 64 * 1024


class OwnerActionCall:
    """The request object an in-gateway app route receives for core's owner action call."""

    method = "POST"
    content_type = "application/json"
    can_read_body = True
    body_exists = True

    def __init__(self, app: str, path: str, payload: dict[str, Any]) -> None:
        self._body = json.dumps(payload).encode("utf-8")
        self.path = f"/api/apps/{app}{path}"
        self.match_info = {"app_name": app, "path": path.lstrip("/")}
        self.headers = {"Content-Type": self.content_type}
        self.query: dict[str, str] = {}
        self._items: dict[str, Any] = {OWNER_ACTION_CALL_KEY: True}

    async def read(self) -> bytes:
        return self._body

    async def text(self) -> str:
        return self._body.decode("utf-8")

    async def json(self) -> Any:
        return json.loads(self._body)

    def get(self, key: str, default: Any = None) -> Any:
        return self._items.get(key, default)

    def __getitem__(self, key: str) -> Any:
        return self._items[key]

    def __contains__(self, key: object) -> bool:
        return key in self._items


def is_owner_action_call(request: Any) -> bool:
    """Whether *request* is core's owner action call (an in-gateway route's view)."""
    return isinstance(request, OwnerActionCall) and request.get(OWNER_ACTION_CALL_KEY) is True


def _performs(payload: dict[str, Any]) -> bool:
    """Whether *payload* asks the app to do the action, and not only for its facts."""
    body = payload.get("owner_action")
    return isinstance(body, dict) and body.get("phase") == "perform"


def _parse(status: int, raw: bytes, *, performed: bool = False) -> Answer:
    """The app's answer; facts over the cap are refused, on both paths. For an action that
    was *performed* only the answer's text is dropped: it was done."""
    if len(raw) > _MAX_ANSWER_BYTES:
        if performed and 200 <= status < 300:
            return status, {"truncated": True}
        return 502, {"code": APP_ANSWER_TOO_LARGE, "error": "the app answered too much"}
    try:
        body = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, ValueError):
        body = {}
    if not isinstance(body, dict):
        body = {}
    return status, body


async def _in_gateway(registry: Any, app: str, route: str, payload: dict[str, Any]) -> Answer:
    from aiohttp import web

    try:
        response = await registry.call_owner_action(
            app, route, OwnerActionCall(app, route, payload)
        )
    except web.HTTPException as exc:
        # A route that answers by raising (``HTTPConflict``) answers like one that returns.
        response = exc
    raw = getattr(response, "body", b"") or b""
    performed = _performs(payload)
    status, body = _parse(
        int(response.status), raw if isinstance(raw, bytes) else b"", performed=performed
    )
    if performed and body.get("code") == ROUTE_FAILED:
        # Core's own answer for a handler that raised, which may be after the action.
        return 504, {"code": OUTCOME_UNKNOWN, "error": "the app failed while it did this"}
    return status, body


async def _read_capped(stream: Any) -> bytes:
    """The whole body up to one byte past the cap: ``read(n)`` returns only what is
    buffered now, so a body that arrives in several chunks is read until EOF."""
    raw = b""
    while len(raw) <= _MAX_ANSWER_BYTES:
        chunk = await stream.read(_MAX_ANSWER_BYTES + 1 - len(raw))
        if not chunk:
            break
        raw += chunk
    return raw


async def _to_backend(app: str, route: str, payload: dict[str, Any]) -> Answer:
    import aiohttp
    import yarl

    from kiro_crew.apps.proxy_auth import (
        PRINCIPAL_OWNER_ACTION,
        PROXY_PRINCIPAL_HEADER,
        sign_proxy_principal_claim,
        signed_proxy_headers,
    )
    from kiro_crew.apps.routes import _get_app_secret, _resolve_app_backend_url

    backend = await asyncio.to_thread(_resolve_app_backend_url, app)
    secret = await asyncio.to_thread(_get_app_secret, app) if backend else ""
    if not backend or not secret:
        return 502, {"code": APP_ROUTE_UNAVAILABLE, "error": "the app has no reachable backend"}
    url = yarl.URL(f"{backend}/api{route}", encoded=False)
    target = url.raw_path_qs
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    headers.update(signed_proxy_headers(secret=secret, method="POST", target=target, body=body))
    headers[PROXY_PRINCIPAL_HEADER] = sign_proxy_principal_claim(
        kind=PRINCIPAL_OWNER_ACTION,
        owner_id="",
        method="POST",
        target=target,
        body=body,
        secret=secret,
    )
    timeout = aiohttp.ClientTimeout(total=CALL_TIMEOUT_SECS)
    try:
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
            async with session.post(
                url, data=body, headers=headers, timeout=timeout, allow_redirects=False
            ) as resp:
                return _parse(
                    resp.status, await _read_capped(resp.content), performed=_performs(payload)
                )
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        logger.info("owner action call to %s failed: %s", app, type(exc).__name__)
        if _performs(payload) and not isinstance(exc, aiohttp.ClientConnectorError):
            # The app has the call and may still do it.
            return 504, {"code": OUTCOME_UNKNOWN, "error": "the app did not answer in time"}
        return 502, {"code": APP_ROUTE_UNAVAILABLE, "error": "the app did not answer"}


async def call(app: str, route: str, payload: dict[str, Any]) -> Answer:
    """``POST`` *payload* to app *app*'s own *route* as core's owner action call."""
    from kiro_crew.apps.hooks_integration import get_route_registry
    from kiro_crew.apps.manager import is_app_enabled

    if not await asyncio.to_thread(is_app_enabled, app):
        return 403, {"code": APP_NOT_ENABLED, "error": "the app is not enabled"}
    registry = get_route_registry()
    if registry is not None and registry.serves(app, "POST", route):
        return await _in_gateway(registry, app, route, payload)
    return await _to_backend(app, route, payload)


__all__ = [
    "APP_NOT_ENABLED",
    "APP_ROUTE_UNAVAILABLE",
    "CALL_TIMEOUT_SECS",
    "OWNER_ACTION_CALL_KEY",
    "OwnerActionCall",
    "call",
    "is_owner_action_call",
]
