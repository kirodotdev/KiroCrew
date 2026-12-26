"""The owner's routes for event watches, under ``/api/watches``.

Every route takes the owner check, which a Shared Crew teammate passes: a watch may hold a
command the gateway runs and decides what an agent is told. What a watch looks at is
:mod:`kiro_crew.event_watch`;
where its message goes is :mod:`kiro_crew.dashboard.webhook_delivery`, with the same
targets as a webhook connection.
"""

from __future__ import annotations

import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from aiohttp import web

from kiro_crew import webhook_connections as connections
from kiro_crew import webhooks
from kiro_crew.dashboard.handlers import hooks
from kiro_crew.dashboard.handlers.webhook_connections import (
    commit_to_target,
    name_bots,
    with_live_labels,
)
from kiro_crew.dashboard.webhook_queue import drop_connections

if TYPE_CHECKING:  # pragma: no cover - typing only
    from kiro_crew.event_watch.sources import WatchItem, WatchSource

_PARAM_MAX_CHARS = 8000
_PARAMS_MAX = 40
_PREVIEW_ITEMS_MAX = 10
_DAMAGED = "What this watch remembers cannot be read. Delete it and make a new one"

_Handler = Callable[[web.Request], Awaitable[web.Response]]


def _owner_route(operation: str) -> Callable[[_Handler], _Handler]:
    """The owner check before anything is read, and the store's failures as a 503."""

    def wrap(handler: _Handler) -> _Handler:
        @functools.wraps(handler)
        async def gated(request: web.Request) -> web.Response:
            from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

            denied = await require_owner_dashboard_request(request, operation)
            if denied is not None:
                return denied
            answer: web.Response = await hooks._store_failure_guard(handler)(request)
            return answer

        return gated

    return wrap


def _bad(reason: str, code: str, status: int = 400) -> web.Response:
    return web.json_response({"error": reason, "code": code}, status=status)


def _not_found() -> web.Response:
    return _bad("no such watch", "not_found", 404)


def _audit(request: web.Request, operation: str, resources: str) -> None:
    hooks._sel().log_api_access(
        caller=request.get("user", "dashboard"),
        operation=operation,
        outcome="success",
        source="dashboard",
        resources=resources,
    )


def _source_row(source: WatchSource) -> dict[str, Any]:
    choices = getattr(source, "choices", {})
    return {
        "kind": source.kind,
        "label": source.label,
        "min_interval_seconds": source.min_interval_seconds,
        "fields": [
            {
                "name": field.name,
                "label": field.label,
                "required": field.required,
                "help": field.help,
                "choices": list(choices.get(field.name, ())),
            }
            for field in source.fields
        ],
    }


def _interval(raw: Any, source: WatchSource) -> int:
    from kiro_crew.event_watch.engine import DEFAULT_INTERVAL_SECONDS, MAX_INTERVAL_SECONDS

    low = source.min_interval_seconds
    if raw is None:
        return max(low, DEFAULT_INTERVAL_SECONDS)
    if isinstance(raw, bool) or not isinstance(raw, int) or not low <= raw <= MAX_INTERVAL_SECONDS:
        raise webhooks.WebhookError(
            f"interval_seconds must be a whole number from {low} to {MAX_INTERVAL_SECONDS}"
        )
    return raw


async def _source_and_params(body: dict[str, Any]) -> tuple[WatchSource, dict[str, str]]:
    """The body's source and its checked settings, or ``WatchError("invalid")``."""
    from kiro_crew.event_watch.sources import WatchError, watch_source

    kind = body.get("source")
    source = watch_source(kind) if isinstance(kind, str) else None
    if source is None:
        raise WatchError("invalid", "unknown source")
    params = body.get("params")
    if (
        not isinstance(params, dict)
        or len(params) > _PARAMS_MAX
        or not all(isinstance(v, str) and len(v) <= _PARAM_MAX_CHARS for v in params.values())
    ):
        raise WatchError("invalid", "params must be an object of short texts")
    # Off the loop: a source may look at the disk or the config.
    return source, await asyncio.to_thread(source.validate, params)


@_owner_route("watches.list")
async def api_watches(request: web.Request) -> web.Response:
    """GET /api/watches — the watches, how each is doing, and what a new one can look at."""
    from kiro_crew.event_watch import engine, presets, service, store
    from kiro_crew.event_watch.mcp_source import connected_servers
    from kiro_crew.event_watch.sources import watch_sources

    watches = service.service(request.app["state"])

    def _read() -> dict[str, Any]:
        rows = []
        for row in watches.store.watches():
            try:
                saved = watches.store.load_state(row["id"])
            except webhooks.WebhookStoreUnreadable:
                # Only this row: the others still need their switches.
                saved = engine.WatchState(failures=1, error_code="invalid", error=_DAMAGED)
            stopped = row.get("paused_reason") not in ("", None, store.PAUSED_BY_OWNER)
            health = {
                "baseline": saved.baseline,
                "partial": saved.partial,
                "failures": saved.failures,
                "error_code": saved.error_code,
                "error": saved.error,
                # A quiet check is not on disk, so after a restart only a watch that
                # stopped itself has a time: the failure that stopped it was saved.
                "last_checked_at": watches.checked.get(row["id"])
                or (saved.checked_at if stopped else None),
                "last_woke_at": saved.last_woke_at,
            }
            rows.append({**row, "state": health})
        return {
            "watches": name_bots(rows),
            "sources": [_source_row(source) for source in watch_sources()],
            "presets": list(presets.PRESETS),
            "servers": connected_servers(),
            "switch_enabled": webhooks.token_store().is_switch_on(),
            "max_watches": store.MAX_WATCHES,
            "default_interval_seconds": engine.DEFAULT_INTERVAL_SECONDS,
            "max_interval_seconds": engine.MAX_INTERVAL_SECONDS,
        }

    payload = await asyncio.to_thread(_read)
    with_live_labels(request.app["state"], payload["watches"])
    return web.json_response(payload)


@_owner_route("watches.create")
async def api_watch_create(request: web.Request) -> web.Response:
    """POST /api/watches — ``{label, source, params, target, instruction, interval_seconds}``."""
    from kiro_crew.dashboard import webhook_delivery
    from kiro_crew.event_watch import service
    from kiro_crew.event_watch.sources import WatchError

    body, body_error = await hooks._json_object(request)
    if body_error is not None or body is None:
        return body_error or _bad("invalid body", "invalid_json")
    try:
        source, params = await _source_and_params(body)
        interval = _interval(body.get("interval_seconds"), source)
        target = connections.parse_target(body.get("target"))
        instruction = connections.clean_instruction(body.get("instruction"))
        about = next((params[f.name] for f in source.fields if params.get(f.name)), "")
        label = body.get("label") or (f"{source.label}: {about}"[:60] if about else source.label)
        label = webhooks.sanitize_label(label)
    except (WatchError, webhooks.WebhookError) as exc:
        return _bad(str(exc), "invalid_watch")
    named = await webhook_delivery.describe_target(request.app["state"], target)
    if named.refused:
        status = 503 if named.refused == webhook_delivery.NOT_NOW else 400
        return _bad(webhook_delivery.REASONS[named.refused], named.refused, status)
    watches = service.service(request.app["state"])
    try:
        row = await asyncio.to_thread(
            commit_to_target,
            target,
            lambda: watches.store.create(
                label=label,
                source=source.kind,
                params=params,
                target={**target, "label": named.label},
                instruction=instruction,
                interval=interval,
            ),
        )
    except hooks._DestinationAgentGone:
        code = webhook_delivery.AGENT_UNAVAILABLE
        return _bad(webhook_delivery.REASONS[code], code)
    except webhooks.WebhookStoreUnreadable:
        raise
    except webhooks.WebhookError as exc:
        return _bad(str(exc), "limit_reached")
    _audit(request, "watches.create", f"watch:{row['id']}:{source.kind}:{target['kind']}")
    watches.changed(row["id"])
    return web.json_response({"ok": True, "watch": row}, status=201)


def _item_row(item: WatchItem) -> dict[str, str]:
    from kiro_crew.security import redact

    return {
        "id": redact(item.id)[:200],
        "title": redact(item.title)[:300],
        "status": redact(item.status)[:100],
        "url": redact(item.url)[:1000],
    }


@_owner_route("watches.test")
async def api_watch_test(request: web.Request) -> web.Response:
    """POST /api/watches/test — what a poll finds now, for ``{id}`` or ``{source, params}``.

    Wakes nobody and saves nothing. A source that cannot be read is an answer, not an
    error: ``{"ok": false, "code", "error"}``.
    """
    from kiro_crew.event_watch import service
    from kiro_crew.event_watch.sources import WatchError

    body, body_error = await hooks._json_object(request)
    if body_error is not None or body is None:
        return body_error or _bad("invalid body", "invalid_json")
    watches = service.service(request.app["state"])
    watch_id = body.get("id", "")
    if watch_id:
        row = await asyncio.to_thread(watches.store.get, str(watch_id))
        if row is None:
            return _not_found()
        kind, params = row["source"], row["params"]
    else:
        try:
            source, params = await _source_and_params(body)
        except WatchError as exc:
            return _bad(str(exc), "invalid_watch")
        kind = source.kind
    _audit(request, "watches.test", f"source:{kind}")
    try:
        found = await watches.preview(kind, params, str(watch_id))
    except WatchError as exc:
        from kiro_crew.security import redact

        return web.json_response({"ok": False, "code": exc.code, "error": redact(str(exc))[:300]})
    limit = (found.limit,) if found.limit else ()
    shown = (*limit, *(found.fresh or found.items))[:_PREVIEW_ITEMS_MAX]
    return web.json_response(
        {
            "ok": True,
            "count": len(found.items),
            "new": len(found.fresh),
            "baseline": found.baseline,
            "partial": found.partial,
            "items": [_item_row(item) for item in shown],
        }
    )


@_owner_route("watches.update")
async def api_watch_update(request: web.Request) -> web.Response:
    """PATCH /api/watches/{watch_id} — any of ``enabled, label, instruction, interval_seconds``.

    What a watch looks at and where its message goes do not change: make a new one.
    """
    from kiro_crew.event_watch import service
    from kiro_crew.event_watch.sources import watch_source

    body, body_error = await hooks._json_object(request)
    if body_error is not None or body is None:
        return body_error or _bad("invalid body", "invalid_json")
    unknown = sorted(set(body) - {"enabled", "label", "instruction", "interval_seconds"})
    if unknown or not body:
        return _bad(f"cannot change: {', '.join(unknown)[:200]}", "invalid_watch")
    watches = service.service(request.app["state"])
    watch_id = request.match_info["watch_id"]
    row = await asyncio.to_thread(watches.store.get, watch_id)
    if row is None:
        return _not_found()
    changes: dict[str, Any] = {}
    try:
        if "label" in body:
            changes["label"] = webhooks.sanitize_label(body["label"])
        if "instruction" in body:
            changes["instruction"] = connections.clean_instruction(body["instruction"])
        if "interval_seconds" in body:
            source = watch_source(row["source"])
            if source is None:
                raise webhooks.WebhookError("this version has no such source")
            changes["interval_seconds"] = _interval(body["interval_seconds"], source)
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise webhooks.WebhookError("enabled must be a boolean")
            changes["enabled"] = body["enabled"]
            changes["paused_reason"] = "" if body["enabled"] else service.PAUSED_BY_OWNER
    except webhooks.WebhookError as exc:
        return _bad(str(exc), "invalid_watch")
    if changes.get("enabled") and row.get("enabled") is not True:
        await watches.resume(row)
    updated = await asyncio.to_thread(lambda: watches.store.update(watch_id, **changes))
    if updated is None:
        return _not_found()
    _audit(request, "watches.update", f"watch:{watch_id}:{','.join(sorted(changes))}")
    if changes.get("enabled") is False:
        # Not for another edit: a watch its failures paused keeps what it has queued.
        drop_connections(request.app["state"], {watch_id})
    watches.changed(watch_id if updated["enabled"] else "")
    return web.json_response({"ok": True, "watch": updated})


@_owner_route("watches.delete")
async def api_watch_delete(request: web.Request) -> web.Response:
    """DELETE /api/watches/{watch_id} — the watch and what it has seen."""
    from kiro_crew.event_watch import service

    watch_id = request.match_info["watch_id"]
    watches = service.service(request.app["state"])
    if not await asyncio.to_thread(watches.store.delete, watch_id):
        return _not_found()
    watches.forget(watch_id)
    drop_connections(request.app["state"], {watch_id})
    _audit(request, "watches.delete", f"watch:{watch_id}")
    watches.changed()
    return web.json_response({"ok": True})


@_owner_route("watches.tools")
async def api_watch_tools(request: web.Request) -> web.Response:
    """GET /api/watches/tools?server=NAME — the tools of that server a watch may call."""
    from kiro_crew.event_watch.executor import run_blocking
    from kiro_crew.event_watch.mcp_source import read_only_tools
    from kiro_crew.event_watch.sources import WatchError

    tokens = webhooks.token_store()
    off_at = await asyncio.to_thread(tokens.switched_off_at)

    def _ask() -> tuple[list[dict[str, str]], bool]:
        # On the worker: it may have waited for one while the owner turned webhooks off.
        if not tokens.is_switch_on() or tokens.switched_off_at() != off_at:
            raise WatchError("webhooks_off", "Webhooks are turned off, so nothing is checked")
        return read_only_tools(server)

    server = request.query.get("server", "").strip()
    if not server or len(server) > 200:
        return _bad("server required", "server_required")
    _audit(request, "watches.tools", f"server:{server}")
    try:
        tools, complete = await run_blocking(_ask)
    except WatchError as exc:
        return web.json_response({"ok": False, "code": exc.code, "error": str(exc)})
    note = "" if complete else f"{server} has more tools than fit here, so this list is cut"
    return web.json_response({"ok": True, "tools": tools, "error": note})
