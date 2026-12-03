"""``/api/gateway-key``: the organization's model gateway, and the user's gateway key.

* ``GET`` returns :func:`kas_gateway_key.snapshot`: KAS's gateway state and URL,
  whether a key is stored and who wrote it, and ``canEnterKey`` (a live local KAS
  takes ``setKey``). It never carries a key, and only the dashboard owner reads it.
* ``PUT`` ``{url, key}`` hands KAS the key for *url*; ``DELETE`` ``{url}`` asks KAS to
  remove it. Both are the machine owner's only (a Shared Crew teammate is refused:
  ``teammate_access.GATEWAY_KEY_PATHS``), and refuse:

  - a request the Kiro relay delivered, 403 ``enter_key_on_this_computer``: the key
    is entered on the computer whose KAS stores it;
  - a *url* other than the one KAS reported last, 409 ``url_changed``, so a key never
    goes to a gateway the owner was not shown;
  - a gateway URL that is not ``https://``, 409 ``insecure_url``: KAS would send the
    key over the network in the clear.

Every write is audited with a digest of the URL. The key appears in no log, audit
record or response.

Spec: acp-client.md, "KAS model-gateway key".
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew.agent_sdk import kas_gateway_key

logger = logging.getLogger(__name__)

GATEWAY_KEY_PATH = "/api/gateway-key"

#: A key and a URL with room to spare; a larger body is refused before parsing.
_MAX_JSON_BYTES = 16 * 1024
_MAX_KEY_CHARS = 8 * 1024

_CODE_INVALID_BODY = "invalid_body"
_CODE_URL_CHANGED = "url_changed"
_CODE_INSECURE_URL = "insecure_url"
_CODE_RELAYED = "enter_key_on_this_computer"
_STATUS_BY_REASON = {
    kas_gateway_key.REASON_NO_AGENT: 503,
    kas_gateway_key.REASON_KEY_FILE_UNREADABLE: 409,
    kas_gateway_key.REASON_KEY_FILE_UNWRITABLE: 409,
    kas_gateway_key.REASON_REFUSED: 502,
    kas_gateway_key.REASON_FAILED: 504,
}


def _error(status: int, code: str) -> web.Response:
    return web.json_response({"error": code, "code": code}, status=status)


def _relayed(request: web.Request) -> bool:
    from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller

    return published_relay_caller(request) is not None


def _has_control_character(text: str) -> bool:
    """Whether *text* holds a character no HTTP header can carry, as KAS refuses it."""
    return any((ord(ch) < 0x20 and ch != "\t") or ord(ch) == 0x7F or ord(ch) > 0xFF for ch in text)


def _audit(request: web.Request, operation: str, url: str, outcome: str) -> None:
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=str(request.get("user") or "owner"),
            operation=operation,
            outcome=outcome,
            source="gateway_key",
            resources=f"url_digest={kas_gateway_key.url_digest(url)}",
            critical=True,
        )
    except Exception:  # noqa: BLE001 - the audit record never changes the outcome
        logger.debug("gateway key audit failed", exc_info=True)


async def _checked_write(
    request: web.Request, operation: str, *, with_key: bool
) -> tuple[str, str] | web.Response:
    """The ``(url, key)`` of a write, or the refusal to answer with."""
    from kiro_crew.dashboard.handlers._shared_access import require_owner_dashboard_request
    from kiro_crew.dashboard.handlers._shared_request_body import read_bounded_json

    refused = await require_owner_dashboard_request(request, operation)
    if refused is not None:
        return refused
    if _relayed(request):
        return _error(403, _CODE_RELAYED)
    body, body_err = await read_bounded_json(request, max_bytes=_MAX_JSON_BYTES)
    if body_err is not None:
        return body_err
    url = body.get("url") if isinstance(body, dict) else None
    if not isinstance(url, str) or not url:
        return _error(400, _CODE_INVALID_BODY)
    key = ""
    if with_key:
        raw_key = body.get("key") if isinstance(body, dict) else None
        key = raw_key.strip() if isinstance(raw_key, str) else ""
        if not key or len(key) > _MAX_KEY_CHARS or _has_control_character(key):
            return _error(400, _CODE_INVALID_BODY)
    status = kas_gateway_key.current_status()
    if status is None or not status.uses_gateway or url != status.url:
        return _error(409, _CODE_URL_CHANGED)
    if not kas_gateway_key.is_secure_url(url):
        return _error(409, _CODE_INSECURE_URL)
    return url, key


async def _write(request: web.Request, operation: str, *, with_key: bool) -> web.Response:
    checked = await _checked_write(request, operation, with_key=with_key)
    if isinstance(checked, web.Response):
        return checked
    url, key = checked
    audit_operation = "gateway.key.set" if with_key else "gateway.key.remove"
    try:
        if with_key:
            await kas_gateway_key.set_key(url, key)
        else:
            await kas_gateway_key.remove_key(url)
    except asyncio.CancelledError:
        # The caller went away mid-write; some KAS processes may already hold it.
        _audit(request, audit_operation, url, "cancelled")
        raise
    except kas_gateway_key.KeyWriteError as exc:
        await asyncio.to_thread(_audit, request, audit_operation, url, exc.reason)
        return _error(_STATUS_BY_REASON.get(exc.reason, 500), exc.reason)
    await asyncio.to_thread(_audit, request, audit_operation, url, "allowed")
    return web.json_response(_body())


def _body() -> dict[str, Any]:
    return kas_gateway_key.snapshot()


async def api_get_gateway_key(request: web.Request) -> web.Response:
    """The gateway and key state, for the dashboard owner. It holds no key.

    Through the relay ``canEnterKey`` is False and ``relayed`` True, so the dashboard
    asks for the key on this computer before one is typed and crosses the relay.
    """
    from kiro_crew.dashboard.handlers._shared_access import require_owner_dashboard_request

    refused = await require_owner_dashboard_request(request, "gateway_key_read")
    if refused is not None:
        return refused
    body = _body()
    relayed = _relayed(request)
    if relayed:
        body["canEnterKey"] = False
    body["relayed"] = relayed
    return web.json_response(body)


async def api_put_gateway_key(request: web.Request) -> web.Response:
    """Hand KAS the owner's gateway key for the gateway it reported."""
    return await _write(request, "gateway_key_set", with_key=True)


async def api_delete_gateway_key(request: web.Request) -> web.Response:
    """Ask every local KAS to remove the key for the gateway it reported."""
    return await _write(request, "gateway_key_remove", with_key=False)


def register(app: web.Application) -> None:
    """Mount the routes (``routes/system.py``)."""
    app.router.add_get(GATEWAY_KEY_PATH, api_get_gateway_key)
    app.router.add_put(GATEWAY_KEY_PATH, api_put_gateway_key)
    app.router.add_delete(GATEWAY_KEY_PATH, api_delete_gateway_key)
