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
``perform`` call and did not answer it in time, raised, was cancelled, redirected, or
answered a body core cannot read, answers ``outcome_unknown``: it may still do the action,
so nobody is told that it was not done. An answer whose status arrived and whose body broke
off is that status with no body. The same ``check`` call is refused instead, so nothing is
asked on facts core did not read.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Optional

from kiro_crew.apps.route_registry import ROUTE_FAILED, RouteFailed
from kiro_crew.change_card_owner_action import OUTCOME_UNKNOWN

logger = logging.getLogger(__name__)

Answer = tuple[int, dict[str, Any]]

OWNER_ACTION_CALL_KEY = "owner_action_call"
APP_NOT_ENABLED = "app_not_enabled"
APP_ROUTE_UNAVAILABLE = "app_route_unavailable"
APP_ANSWER_TOO_LARGE = "app_answer_too_large"
APP_ANSWER_UNREADABLE = "app_answer_unreadable"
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


def _not_known(error: str) -> Answer:
    return 504, {"code": OUTCOME_UNKNOWN, "error": error}


def _parse(status: int, raw: bytes, *, performed: bool = False) -> Answer:
    """The app's answer; facts over the cap are refused, on both paths. For an action that
    was *performed* only the answer's text is dropped: it was done. A redirect after
    ``perform`` is no answer: the action may have been done before it."""
    if performed and 300 <= status < 400:
        return _not_known("the app redirected after it was asked to do this")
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


async def _body_bytes(response: Any) -> Optional[bytes]:
    """The bytes of an in-gateway *response*'s body, ``None`` for a body core cannot read."""
    from aiohttp.payload import BytesPayload

    raw = getattr(response, "body", None)
    if raw is None:
        return b""
    if isinstance(raw, (bytes, bytearray, memoryview)):
        return bytes(raw)
    reader = getattr(raw, "as_bytes", None)
    if isinstance(raw, BytesPayload) and reader is not None:
        # In memory and sized: ``web.Response(body=memoryview(...))``, a JSON payload.
        data = await reader()
        return bytes(data) if isinstance(data, (bytes, bytearray, memoryview)) else None
    return None


async def _in_gateway(registry: Any, app: str, route: str, payload: dict[str, Any]) -> Answer:
    from aiohttp import web

    performed = _performs(payload)
    # A task of its own, so a ``CancelledError`` the handler let out of itself is told
    # apart from this call being cancelled: only the second one is this caller's to raise.
    task = asyncio.ensure_future(
        registry.call_owner_action(app, route, OwnerActionCall(app, route, payload))
    )
    try:
        await asyncio.wait({task})
    except asyncio.CancelledError:
        task.cancel()
        raise
    if task.cancelled():
        logger.info("owner action route of %s was cancelled by itself", app)
        if performed:
            return _not_known("the app was cancelled while it did this")
        return 502, {"code": ROUTE_FAILED, "error": "the app was cancelled"}
    try:
        response = task.result()
    except web.HTTPException as exc:
        # A route that answers by raising (``HTTPConflict``) answers like one that returns.
        response = exc
    if performed and isinstance(response, RouteFailed):
        # Core's own answer for a handler that raised, which may be after the action.
        return _not_known("the app failed while it did this")
    raw = await _body_bytes(response)
    if raw is None:
        if performed:
            return _not_known("the app's answer could not be read")
        return 502, {"code": APP_ANSWER_UNREADABLE, "error": "the app's answer could not be read"}
    return _parse(int(response.status), raw, performed=performed)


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
    performed = _performs(payload)
    try:
        async with aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar()) as session:
            async with session.post(
                url, data=body, headers=headers, timeout=timeout, allow_redirects=False
            ) as resp:
                try:
                    raw = await _read_capped(resp.content)
                except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    if not performed:
                        raise
                    # The status arrived: it is the app's answer, without its body.
                    logger.info("owner action answer of %s broke off: %s", app, type(exc).__name__)
                    return _parse(resp.status, b"", performed=True)
                return _parse(resp.status, raw, performed=performed)
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        logger.info("owner action call to %s failed: %s", app, type(exc).__name__)
        if performed and not isinstance(exc, aiohttp.ClientConnectorError):
            # The app has the call and may still do it.
            return _not_known("the app did not answer in time")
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
    "APP_ANSWER_UNREADABLE",
    "APP_NOT_ENABLED",
    "APP_ROUTE_UNAVAILABLE",
    "CALL_TIMEOUT_SECS",
    "OWNER_ACTION_CALL_KEY",
    "OwnerActionCall",
    "call",
    "is_owner_action_call",
]
