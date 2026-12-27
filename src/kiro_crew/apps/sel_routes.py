"""``POST /api/apps/{name}/_sel``: the gateway writes an app backend's audit rows.

A spawned app backend must not hold the SEL MAC key (``trust/sel_hmac.key``), so
it asks the gateway to sign and append. The caller proves who it is with the
app-scoped token from ``POST /api/apps/{name}/token`` (the App Kit exchange every
backend already has the secret for); the middleware stamps ``request["app"]`` and
the route adds no perimeter exemption.

What the body can and cannot say:

* The actor is ``app:<request["app"]>``, set here. A body that names ``caller``,
  ``caller_identity``, ``source``, ``session_key``, ``agent`` or any field outside
  the allowlist is a 400, so there is no way to name another actor.
* One event kind only: ``api_access`` (``sel.py`` ``log_api_access``). The gateway's
  security kinds -- ``governance_decision`` (``sel.py:893``), ``governance_degraded``
  (``sel.py:945``), ``tool_invocation`` (``sel.py:820``, approvals and credential
  use) and ``sel_rotation`` (``sel.py:698``) -- are refused as methods. A backend's
  governance decision or degraded event arrives as an ordinary ``api_access`` row
  (operation ``governance.decision`` / ``governance.degraded``): the app's own claim,
  not gateway policy evidence.
* The operation is kept under the app's own namespace (``<app>.<operation>``), so
  an app cannot reuse a gateway operation name such as ``internal_auth``.
* ``source`` is ``app``, so a reader shows the row as app-sourced.
* The operation is normalized (``sel_client.normalize_operation``) and the row is kept,
  so no newline or control character reaches a text view of the log. A tool use is the
  ordinary row with the operation
  ``tool.<name>``. ``critical`` stays a flag on that one row (it makes ``sel.py``'s
  write synchronous; nothing else reacts to it).

Responses never echo the body. A refused write is a status code and a fixed string.

shortcut: the limiter is per process and per app, in memory; upgrade to a shared
budget if the gateway ever runs more than one process.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections import OrderedDict
from typing import Any

from aiohttp import web

from kiro_crew.apps.sel_client import normalize_operation
from kiro_crew.sel import sel

logger = logging.getLogger(__name__)

#: Largest request body accepted, in bytes. ``log_api_access`` clips ``outcome``,
#: ``resources`` and ``error`` to 500 characters (``sel.py:111``) but stores
#: ``operation`` as given, so ``operation`` is capped here and normalized in ``_write``.
_MAX_BODY = 16 * 1024
#: Longest ``operation`` accepted, as sent and before the ``<app>.`` prefix is added. A
#: longer one is a 400. What is stored is the normalized form, clipped to 64 characters.
_MAX_OPERATION = 200
#: Sustained rows per second and burst, per app. A refused call never reaches the
#: log, so the limiter cannot grow or rotate the segment.
_RATE = 50.0
_BURST = 200
_DENY_LOG_EVERY = 60.0

#: method -> (required kwargs, optional kwargs). Everything else is a 400.
_ALLOWED: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "log_api_access": (
        frozenset({"operation", "outcome"}),
        frozenset({"resources", "error", "critical"}),
    ),
}

#: app -> [tokens, last refill, last denial row]. Touched only on the event loop.
_buckets: dict[str, list[float]] = {}
#: Row ids a client sent that were written, per app, newest last: a client retries a
#: row whose response was lost, and the retry must not write it twice.
#: shortcut: in memory and bounded, so a retry after a gateway restart, or after more than
#: ``_REMEMBER_IDS`` newer rows, is written again; upgrade to a stored id if that matters.
_written: dict[str, OrderedDict[str, None]] = {}
_REMEMBER_IDS = 1024
#: (app, row id) -> the write in progress for it. Touched only on the event loop.
_inflight: dict[tuple[str, str], asyncio.Future[None]] = {}
_ID = re.compile(r"[0-9a-f]{32}")
#: Writes submitted to the executor and not yet ended, every app together; at most
#: ``_BURST`` (the one burst the limiter already allows). The limiter bounds arrivals, not
#: writes still running, and each one holds its row until it ends. Touched only on the
#: event loop. Over the cap a call is answered 503 and the client retries.
_writes_in_flight = 0


def _now() -> float:
    return time.monotonic()


def _take(app: str) -> tuple[bool, bool]:
    """``(allowed, log_denial)`` for one write by *app*."""
    now = _now()
    b = _buckets.setdefault(app, [float(_BURST), now, -_DENY_LOG_EVERY])
    b[0] = min(float(_BURST), b[0] + (now - b[1]) * _RATE)
    b[1] = now
    if b[0] >= 1.0:
        b[0] -= 1.0
        return True, False
    log = now - b[2] >= _DENY_LOG_EVERY
    if log:
        b[2] = now
    return False, log


def _parse(raw: bytes) -> tuple[str, dict[str, Any], str, bool] | None:
    """``(method, kwargs, id, relative)`` when the body is exactly the allowed shape, else None.

    *id* is the client's per-row id, empty when the body has none. *relative* is True when
    the client says the operation is relative to the app: it is always prefixed.
    """
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):  # RecursionError: a deeply nested body under the cap
        return None
    if not isinstance(body, dict) or not {"method", "kwargs"} <= set(body) <= {
        "method",
        "kwargs",
        "id",
        "relative",
    }:
        return None
    if "relative" in body and not isinstance(body["relative"], bool):
        return None
    if "id" in body and not (isinstance(body["id"], str) and _ID.fullmatch(body["id"])):
        return None
    method, kwargs = body["method"], body["kwargs"]
    if not isinstance(method, str) or method not in _ALLOWED or not isinstance(kwargs, dict):
        return None
    required, optional = _ALLOWED[method]
    if not required <= set(kwargs) or not set(kwargs) <= required | optional:
        return None
    for key, value in kwargs.items():
        if not isinstance(value, bool if key == "critical" else str):
            return None
    if len(kwargs["operation"]) > _MAX_OPERATION:
        return None
    return method, kwargs, body.get("id", ""), body.get("relative", False)


def forget_app(app: str) -> None:
    """Drop what the route kept for *app*: its limiter bucket and its remembered row ids.

    Called when the app is disabled or uninstalled, so the route keeps state only for apps
    that can still write. Never from a refused request: an unauthenticated call naming an
    app must not reset that app's limiter. Safe from any thread.
    """
    _buckets.pop(app, None)
    _written.pop(app, None)


def _seen_before(app: str, row_id: str) -> bool:
    """Whether *row_id* was already written for *app*. Touched only on the event loop."""
    return row_id in _written.get(app, ())


def _remember(ids: OrderedDict[str, None], row_id: str) -> None:
    """Record *row_id* in *ids*, the app's retry ids as read when its write began.

    The object, not the app name: an app removed while its write ran has no entry in
    ``_written`` any more, and a name lookup here would put one back.
    """
    ids[row_id] = None
    while len(ids) > _REMEMBER_IDS:
        ids.popitem(last=False)


def _write(
    app: str, method: str, kwargs: dict[str, Any], *, sync: bool = False, relative: bool = False
) -> None:
    # Always the app's own namespace. A *relative* operation (the shipped client strips the
    # SDK's own ``<app>.`` prefix before sending) is always prefixed, so a verb that itself
    # starts with the app name (``docs.publish`` in app ``docs``) stays distinct from
    # ``publish``. Without the flag a request keeps the rule it always had: an operation
    # that already starts with ``<app>.`` is kept as it is.
    raw = str(kwargs["operation"])
    if not relative and raw.startswith(f"{app}."):
        operation = f"{app}.{normalize_operation(raw.removeprefix(f'{app}.'))}"
    else:
        operation = f"{app}.{normalize_operation(raw)}"
    # *sync*: written before this returns, and a write that fails raises. A row the log
    # could not take is then answered 500, not remembered as written, so its retry writes it.
    extra = {"critical": True} if sync else {}
    getattr(sel(), method)(
        caller=f"app:{app}", source="app", **{**kwargs, "operation": operation, **extra}
    )


def _refuse(error: str, code: str, status: int) -> web.Response:
    return web.json_response({"error": error, "code": code}, status=status)


async def handle_sel(request: web.Request) -> web.Response:
    name = request.match_info["name"]
    app = request.get("app", "")
    if not app or app != name:
        return _refuse("app token required", "app_token_required", 403)
    allowed, log_denial = _take(app)
    if not allowed:
        if log_denial:
            await asyncio.to_thread(_deny_row, app)
        return _refuse("rate limited", "sel_rate_limited", 429)
    from kiro_crew.dashboard.handlers._shared import read_capped_body  # noqa: PLC0415

    raw = await read_capped_body(request, _MAX_BODY)
    if raw is None:
        return _refuse("body too large", "sel_body_too_large", 413)
    parsed = _parse(raw)
    if parsed is None:
        return _refuse("invalid body", "sel_invalid_body", 400)
    method, kwargs, row_id, relative = parsed
    if row_id and _seen_before(app, row_id):
        return web.Response(status=204)
    # A retry that overlaps the first write waits for it instead of writing again. The
    # write is its own task, so a handler cancelled by a client that gave up cannot lose it.
    write = _inflight.get((app, row_id)) if row_id else None
    if write is None:
        global _writes_in_flight
        if _writes_in_flight >= _BURST:
            return web.json_response(
                {"error": "audit writes are backed up", "code": "sel_busy"},
                status=503,
                headers={"Retry-After": "1"},
            )
        write = asyncio.ensure_future(
            asyncio.to_thread(_write, app, method, kwargs, sync=bool(row_id), relative=relative)
        )
        _writes_in_flight += 1
        write.add_done_callback(_write_ended)
        if row_id:
            _inflight[(app, row_id)] = write
            ids = _written.setdefault(app, OrderedDict())
            write.add_done_callback(lambda done: _settle(app, ids, row_id, done))
    try:
        await asyncio.shield(write)
    except Exception:  # noqa: BLE001 - one fixed answer; the cause stays in the gateway log
        logger.warning("app %s: SEL write failed", app, exc_info=True)
        return _refuse("audit write failed", "sel_write_failed", 500)
    return web.Response(status=204)


def _write_ended(_done: asyncio.Future[None]) -> None:
    """A write ended, whatever its handler did: its place in the bound is free again."""
    global _writes_in_flight
    _writes_in_flight -= 1


def _settle(app: str, ids: OrderedDict[str, None], row_id: str, done: asyncio.Future[None]) -> None:
    """A write ended: forget it as in flight, and remember it only if it landed."""
    _inflight.pop((app, row_id), None)
    if not done.cancelled() and done.exception() is None:
        _remember(ids, row_id)


def _deny_row(app: str) -> None:
    try:
        sel().log_api_access(
            caller=f"app:{app}",
            operation="sel_route",
            outcome="denied",
            source="app_auth",
            error="rate limited",
        )
    except Exception:  # noqa: BLE001 - best effort; the 429 already answered
        logger.debug("SEL rate-limit row failed", exc_info=True)


def register_sel_routes(app: web.Application) -> None:
    """Mount ``_sel`` for every app. Call before the Route Registry catch-all."""
    app.router.add_post("/api/apps/{name}/_sel", handle_sel)
