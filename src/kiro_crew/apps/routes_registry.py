"""The app registry: browsing, searching and refreshing it, installing from it, and its sources.

``handle_registry``, ``handle_app_store_search``, ``handle_registry_refresh``,
``handle_registry_install`` and ``handle_registry_install_stream``, and the registry list
in ``config.json`` (``handle_registries``, ``handle_registries_refresh``,
``_write_registries_config``).

Part of the ``kiro_crew.apps.routes`` family: callers and tests reach every name here
as ``kiro_crew.apps.routes.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew.apps import official_catalog, permissions_waiting_note
from kiro_crew.apps.manager import app_lifecycle_lock, get_app, list_apps
from kiro_crew.apps.manifest_agent_tools import MAX_AGENT_TOOLS_PER_APP
from kiro_crew.apps.official_category_order import forget_cache as forget_category_order_cache
from kiro_crew.apps.official_category_order import load_category_order
from kiro_crew.apps.official_editorial import forget_cache as forget_editorial_cache
from kiro_crew.apps.official_editorial import load_sections
from kiro_crew.apps.official_usage_scores import forget_cache as forget_usage_scores_cache
from kiro_crew.apps.official_usage_scores import load_usage_scores
from kiro_crew.apps.registry import (
    _REGISTRY_TRUST_TIERS,
    _TRUST_INDEX,
    _TRUST_OWNER,
    _effective_registries,
    _external_registry_fetch_status,
    _git_url_host,
    _pinned_registries,
    _public_registry_name,
    _registry_identity_key,
    _registry_trust_tier_of,
    _same_git_target,
    _strip_git_target_userinfo,
    get_server_platform,
    install_from_registry,
    list_catalog_apps,
    list_registry,
)
from kiro_crew.apps.routes_art import _SAFE_REPO_RE, _is_safe_repo_identifier
from kiro_crew.apps.routes_install import _resync_app_crons_after_update
from kiro_crew.apps.routes_lifecycle import (
    _announce_app_ui_changed,
    _app_may_run_after_install,
    _get_app_or_refuse,
    _record_damaged_error,
    _redact_warning,
    _register_app_off_loop,
    _reinstall_from_registry,
    _rerun_on_enable_after_update,
    _start_backend_after_install,
    _suspend_app_for_session_approval_reconsent,
)
from kiro_crew.apps.update_notify import (
    deliver_app_update_notes,
    prepare_app_update_notes,
    resolve_app_update_notes,
)
from kiro_crew.config.loader import (
    ConfigReadError,
    KiroCrewConfig,
    config_path,
    update_config_locked,
)
from kiro_crew.platform import redact_via_context
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.apps.routes")


# ---------------------------------------------------------------------------
# Registry (browse & install from curated list)
# ---------------------------------------------------------------------------


async def _announce_app_updates(request: web.Request, rows: list[dict[str, Any]]) -> None:
    """Bell-note the app updates these listing rows reveal, once each.

    Called with CATALOG rows only. The seed fallback answers when the catalog
    is unreachable, and its rows can name an older version than the catalog
    does -- announcing from them would report a "new" version that is not the
    newest, and their absent rows say nothing about an app either way.

    The ledger half runs off the loop (disk); delivery runs on it, because
    ``state.notify`` off the serving loop persists outside the notification
    coordinator's FIFO executor. Both halves are total.
    """
    state = request.app.get("state")
    if state is None:
        return
    notes = await asyncio.to_thread(prepare_app_update_notes, rows)
    if notes:
        deliver_app_update_notes(state, notes)


async def _resolve_app_update_notes(request: web.Request, rows: list[dict[str, Any]]) -> None:
    """Mark read the update notes these rows show installed.

    Called with the seed fallback's rows too, unlike the announce: what it
    reads is the INSTALLED version, which comes from the local install record
    whichever source built the row.
    """
    state = request.app.get("state")
    if state is not None:
        await resolve_app_update_notes(state, rows)


def _registry_fetch_failures() -> list[dict[str, Any]]:
    """``{"name", **fetch status}`` for each registry in force whose latest index fetch failed.

    Read after the listing has fetched, so each status describes the fetch that
    built (or, inside the failure window, held back) the rows just listed.
    Blocking: reads the config and one marker per registry.
    """
    failures: list[dict[str, Any]] = []
    for reg in _effective_registries():
        status = _external_registry_fetch_status(reg)
        if status is not None:
            failures.append({"name": _public_registry_name(reg), **status})
    return failures


async def handle_registry(request: web.Request) -> web.Response:
    """GET /api/apps/registry — list all apps available for installation."""
    # The published catalog is the storefront's source of truth when it is
    # reachable: its rows replace the seed + per-app manifest fetch. Offline the
    # catalog is empty and the seed listing answers instead.
    apps = await list_catalog_apps()
    # Said out loud because the fallback listing renders with a 200 like any
    # other: without it, the store's refresh cannot tell the user that the list
    # they now see is the offline one, nor why most apps left it.
    catalog_unavailable = not apps
    # Told apart from a failed read: an operator who holds the store off the
    # network (`official_catalog.SKIP_FETCH_ENV`) chose the offline listing, so
    # the store does not report it as a failed update check.
    catalog_fetch_skipped = catalog_unavailable and official_catalog.store_fetch_skipped()
    if apps:
        await _announce_app_updates(request, apps)
    else:
        apps = await list_registry()
    await _resolve_app_update_notes(request, apps)
    # Said out loud for the same reason: a registry whose index fetch failed adds
    # no rows, or only its last-synced ones, to a listing that still answers 200.
    # A report on the listing, so a failure to read it never fails the listing.
    try:
        registry_status = await asyncio.to_thread(_registry_fetch_failures)
    except Exception:
        logger.warning("ignoring the registries' fetch status", exc_info=True)
        registry_status = []
    # Published rail order and layout ride along on the response the store already
    # makes, rather than endpoints the page would have to wait on separately; so
    # do the usage scores. They are separate documents with separate caches, loaded
    # CONCURRENTLY: each cold-cache load does network I/O, and paying the fetch
    # timeouts in series would delay the whole store response. All are
    # presentation, so a failure degrades to the
    # client's own defaults per document and must never 500 the store -- the same
    # contract the catalog annotation keeps.
    order_result, sections_result, scores_result = await asyncio.gather(
        asyncio.to_thread(load_category_order),
        asyncio.to_thread(load_sections),
        asyncio.to_thread(load_usage_scores),
        return_exceptions=True,
    )
    if isinstance(order_result, BaseException):
        logger.warning("ignoring the published category order", exc_info=order_result)
        category_order: list = []
    else:
        category_order = order_result
    if isinstance(sections_result, BaseException):
        logger.warning("ignoring the editorial sections", exc_info=sections_result)
        sections: list = []
    else:
        sections = sections_result
    if isinstance(scores_result, BaseException):
        logger.warning("ignoring the published usage scores", exc_info=scores_result)
        usage_scores: dict = {}
    else:
        usage_scores = scores_result
    return web.json_response(
        {
            "apps": apps,
            "catalogUnavailable": catalog_unavailable,
            "catalogFetchSkipped": catalog_fetch_skipped,
            "registryStatus": registry_status,
            "serverPlatform": get_server_platform(),
            "categoryOrder": category_order,
            "editorialSections": sections,
            "usageScores": usage_scores,
        }
    )


#: How many apps one store search answers with when the caller names no limit, and
#: at most.
_STORE_SEARCH_DEFAULT = 10
_STORE_SEARCH_MAX = 50
#: The row fields a store search answers with: enough to judge a match and see
#: whether the app is already installed.
_STORE_SEARCH_FIELDS = ("name", "displayName", "description", "useCases", "installed")
#: The longest text one answered field carries, and the most use cases per app.
#: Publishers' copy has no length limit, and one padded row must not crowd out the
#: rest of the answer (``skill_discover`` cuts its descriptions the same way).
_STORE_SEARCH_TEXT_MAX = 240
_STORE_SEARCH_USE_CASES_MAX = 5


def _store_search_words(text: str) -> list[str]:
    """*text* casefolded and split at every character that is not a letter or digit."""
    return "".join(ch if ch.isalnum() else " " for ch in text.casefold()).split()


def _store_row_words(row: dict[str, Any]) -> list[str]:
    """The words a query word is matched against: name, display copy, tags, use cases."""
    parts: list[Any] = [row.get("name"), row.get("displayName"), row.get("description")]
    for key in ("tags", "useCases"):
        if isinstance(row.get(key), list):
            parts.extend(row[key])
    return _store_search_words(" ".join(p for p in parts if isinstance(p, str)))


def _clip_store_value(value: Any) -> Any:
    """*value* as an answer carries it: a flag as is, text redacted, then cut at
    :data:`_STORE_SEARCH_TEXT_MAX`, a list as at most :data:`_STORE_SEARCH_USE_CASES_MAX`
    such texts, and anything else as ``None`` (left out)."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        value = redact_via_context(value)
        if len(value) > _STORE_SEARCH_TEXT_MAX:
            return value[:_STORE_SEARCH_TEXT_MAX].rstrip() + "..."
        return value
    if isinstance(value, list):
        texts = [v for v in value if isinstance(v, str)][:_STORE_SEARCH_USE_CASES_MAX]
        return [_clip_store_value(v) for v in texts]
    return None


def search_store_rows(
    rows: list[dict[str, Any]], query: str, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """The first *limit* rows matching a word of *query*, and how many rows matched.

    A query word matches the start of a row word, so "slide" finds "slides" and "ask"
    does not find "tasks". A row matching more distinct words ranks first, ties by
    name. Each match keeps only :data:`_STORE_SEARCH_FIELDS`, cut by
    :func:`_clip_store_value`.
    """
    words = set(_store_search_words(query))
    ranked: list[tuple[int, str, dict[str, Any]]] = []
    for row in rows:
        row_words = _store_row_words(row)
        hits = sum(any(w.startswith(word) for w in row_words) for word in words)
        if hits:
            ranked.append((-hits, str(row.get("name", "")), row))
    ranked.sort(key=lambda entry: entry[:2])
    matches = []
    for _, _, row in ranked[:limit]:
        clipped = {key: _clip_store_value(row.get(key)) for key in _STORE_SEARCH_FIELDS}
        matches.append({key: value for key, value in clipped.items() if value is not None})
    return matches, len(ranked)


def _hidden_builtin_names() -> set[str]:
    """The installed built-ins whose manifest says ``hidden``: this build conceals them."""
    return {
        app["name"]
        for app in list_apps()
        if app.get("origin") == "builtin" and (app.get("manifest") or {}).get("hidden")
    }


def _discover_shows(row: dict[str, Any], hidden_builtins: set[str]) -> bool:
    """Whether the Discover shelf shows *row* (``browseApps`` in
    ``website/src/pages/apps/useAppsData.ts``): never an app named after a hidden
    built-in, nor a built-in row with nothing installed under its name."""
    if row.get("name") in hidden_builtins:
        return False
    source = row.get("source")
    return bool(row.get("installed")) or not (
        isinstance(source, dict) and source.get("type") == "builtin"
    )


async def handle_app_store_search(request: web.Request) -> web.Response:
    """GET /api/app-store/search?q=<words>[&limit=<n>] — the store's apps that match.

    The read leg of the ``app_store_search`` agent tool, a strict internal path its
    ``kirocrew-core`` server calls with the internal secret. It searches the listing
    ``handle_registry`` serves the store (the published catalog, or the seed when
    the catalog is unavailable), minus the rows the Discover shelf leaves out
    (:func:`_discover_shows`), and announces no app update, since no person is
    looking at the store. Under ``/api/app-store/`` for the reason
    ``handle_registry_refresh`` is: no app name can claim the path. The answer puts
    ``total`` and ``catalogUnavailable`` before ``apps``.
    """
    query = request.query.get("q", "").strip()
    if not query:
        return web.json_response({"error": "q is required", "code": "query_required"}, status=400)
    try:
        limit = int(request.query.get("limit", _STORE_SEARCH_DEFAULT))
    except ValueError:
        return web.json_response(
            {"error": "limit must be an integer", "code": "invalid_limit"}, status=400
        )
    apps = await list_catalog_apps()
    catalog_unavailable = not apps
    if catalog_unavailable:
        apps = await list_registry()
    hidden = await asyncio.to_thread(_hidden_builtin_names)
    shown = [row for row in apps if _discover_shows(row, hidden)]
    matches, total = await asyncio.to_thread(
        search_store_rows, shown, query, max(1, min(_STORE_SEARCH_MAX, limit))
    )
    return web.json_response(
        {"total": total, "catalogUnavailable": catalog_unavailable, "apps": matches}
    )


async def handle_registry_refresh(request: web.Request) -> web.Response:
    """POST /api/app-store/refresh — drop the published-document caches.

    Drops the on-disk caches of all three published documents (catalog,
    category order, editorial), so the NEXT ``GET /api/apps/registry`` is
    rebuilt from fresh fetches. This exists because the caches degrade
    SILENTLY: with no fresh catalog copy, a failed fetch is remembered and the
    store quietly falls back to the seed listing, and without an explicit
    refresh the user's only remedy is waiting out the back-off or the cache.

    Deliberately OUTSIDE ``/api/apps/``: token_auth's ``_app_owns_path``
    grants an app token implicit ownership of everything under
    ``/api/apps/<its-own-name>/``, so a path like
    ``/api/apps/registry/refresh`` would hand any app that names itself
    ``registry`` the power to purge the shared catalog caches without
    declaring the permission. Under ``/api/app-store/`` no app name can
    collide, so an app token reaches this endpoint only through an explicit
    ``permissions.api`` grant.

    Two more deliberate shapes:

    - A POST, not a ``?refresh=1`` on the GET: deleting caches and triggering
      outbound fetches is a state change, and a state-changing GET is reachable
      by cross-site top-level navigation with a valid SameSite=Lax cookie --
      exactly the request the CSRF middleware never sees.
    - It only DROPS caches -- it never fetches. The follow-up GET pays the
      fetch on the exact same code path as a cold start, so refresh cannot
      behave differently from the load it is trying to repair.
    """
    # A dashboard subject must be the owner, as on every sibling registry
    # write. An app token reaches this path only through an explicit
    # ``permissions.api`` grant that token auth already checked, so it keeps it.
    if not request.get("app"):
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        denied = await require_owner_dashboard_request(request, "app_store.refresh")
        if denied is not None:
            return denied
    # Off the event loop like every other disk touch on these routes; the
    # unlinks are gathered because none depends on another.
    await asyncio.gather(
        asyncio.to_thread(official_catalog.forget_cache),
        asyncio.to_thread(forget_category_order_cache),
        asyncio.to_thread(forget_editorial_cache),
        asyncio.to_thread(forget_usage_scores_cache),
    )
    return web.json_response({"ok": True})


def _held_mcp_servers(info: dict[str, Any] | None) -> bool:
    """Whether an open chat may hold the MCP servers of the app *info* describes: it is
    enabled and declares ``mcpServers``."""
    return bool(info and info.get("enabled") and (info.get("manifest") or {}).get("mcpServers"))


async def _reach_open_chats(request: web.Request, name: str) -> None:
    """End as an MCP page write does, so a chat already open gets *name*'s MCP change;
    a failure is logged, since the install has committed."""
    from kiro_crew.dashboard.handlers.template_server_request import _reach_sessions

    try:
        await _reach_sessions(request)
    except Exception:  # noqa: BLE001 - the install has committed
        logger.warning("Open chats did not get %s's MCP change", name, exc_info=True)


async def _reach_bot_chats(request: web.Request) -> None:
    """End an install or update as ``handle_update_app`` does, so a Bot chat whose
    app tools it moves catches up (``bot_chat_app_tools``)."""
    from kiro_crew import bot_chat_app_tools

    await bot_chat_app_tools.after_app_change(request.app.get("state"))


def agent_tools_consent(body: dict[str, Any]) -> list[str]:
    """The ``agentToolsConsent`` entries a request names: the tools its trust card listed.

    Anything that is not a list of strings names none. The install keeps only the
    entries the manifest declares (``install_app``), so this caps the list only.
    """
    raw = body.get("agentToolsConsent")
    if not isinstance(raw, list):
        return []
    return [e for e in raw if isinstance(e, str) and e][:MAX_AGENT_TOOLS_PER_APP]


async def handle_registry_install(request: web.Request) -> web.Response:
    """POST /api/apps/registry/install — install an app from the registry.

    Clones the repo, runs the install script, and registers the app.
    This can take a while so the response includes a log of what happened. Over an
    installed app it is an update, which can wait for a yes to what the new version
    adds (``update_ask``): the request then carries ``permissionsConsent``.
    """
    # Local: it would otherwise become a name the routes facade serves.
    from kiro_crew.apps import card_install_grants, update_ask
    from kiro_crew.dashboard.handlers._shared import (
        body_not_object_error,
        require_owner_dashboard_request,
        string_field_error,
    )
    from kiro_crew.dashboard.handlers.undo_identity_guard import changed_since_preview

    denied = await require_owner_dashboard_request(request, "app_registry_install")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except (LookupError, RecursionError, ValueError):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object

    name = body.get("name", "")
    if (wrong_type := string_field_error("name", name)) is not None:
        return wrong_type
    if not name:
        return web.json_response({"error": "app name required"}, status=400)

    # One lock for the complete transaction: install_from_registry is
    # lock-free internally (asyncio.Lock is not reentrant), so this is the
    # single acquisition covering clone/build → copy → register → backend.
    async with app_lifecycle_lock(name):
        # Read before the install writes the app: an app already installed makes
        # this install an update, which takes the app down to replace its files and
        # whose rewritten crons must reach the scheduler.
        prior = await _get_app_or_refuse(name)
        was_installed = prior is not None
        shown = card_install_grants.shown_grants(body)
        if was_installed and shown is not None:
            # A change card listed an install; over an app installed since, it would update.
            return changed_since_preview("the app")
        before = await permissions_waiting_note.snapshot(name)
        from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns_after

        try:
            if was_installed:
                with update_ask.asking(body.get("permissionsConsent")):
                    result = await _reinstall_from_registry(name, name)
            else:
                # The card's `grantsConsent` only narrows what the resolved row's card lists.
                result = await install_from_registry(
                    name,
                    agent_tools_consent=agent_tools_consent(body),
                    grants_consent=body.get("grantsConsent"),
                    shown_grants=shown,
                )
        finally:
            # After a failure or a cancel too: the new version can be in place by then.
            await stop_ended_grant_turns_after(
                request.app.get("state"), "registry install", request
            )

        # Redact install log and error before returning to client — build output
        # may contain internal hostnames, package URLs, or credential fragments.
        if result.get("log"):
            from kiro_crew.security import redact

            cleaned_log = redact(result["log"])
            result["log"] = cleaned_log
        if result.get("error"):
            from kiro_crew.security import redact

            cleaned_err = redact(result["error"])
            result["error"] = cleaned_err

        if result.get("needsClientInstall"):
            return web.json_response(result, status=200)
        if not result.get("ok"):
            sel().log_api_access(
                caller="dashboard",
                operation="app_registry_install",
                outcome="failed",
                resources=name,
                error=result.get("error", ""),
            )
            if result.get("code") == card_install_grants.CODE:
                return changed_since_preview("the app")
            if result.get("code") == update_ask.ASK_CODE:
                return web.json_response(
                    {
                        "ok": False,
                        "name": name,
                        "error": result.get("error", ""),
                        "code": "app_update_adds_permissions",
                        "log": result.get("log", ""),
                        "version": result["version"],
                        "added": result["added"],
                        "consent": result["consent"],
                    },
                    status=409,
                )
            return web.json_response(result, status=400)

        may_run = await _app_may_run_after_install(result["name"])
        if not may_run:
            # The install transaction owns the live state, and the live enabled
            # flag decides. A fresh managed install is written disabled, an update
            # that newly asks for session control leaves the app disabled, and a
            # user's existing disabled state is preserved, without depending on
            # response wording. Resources register at enable.
            reg = await _suspend_app_for_session_approval_reconsent(result["name"])
        else:
            # Auto-register resources
            reg = await _register_app_off_loop(result["name"])
            if was_installed:
                # A re-install over an installed, still-enabled app is an
                # update: carry its rewritten crons into the running scheduler
                # (see handle_update_app). A fresh install is disabled, and
                # enabling it registers the crons.
                state = request.app.get("state")
                if refused := await _resync_app_crons_after_update(
                    getattr(state, "crons", None) if state else None, result["name"], "dashboard"
                ):
                    result.setdefault("warnings", []).extend(refused)
            # Spawn the backend now so apps with a server are reachable immediately —
            # without this the backend only starts on the next gateway reboot (via
            # start_enabled_app_backends), leaving the app's UI with "no reachable
            # backend" until then. No-op for apps that declare no backend. Run in a
            # thread because start_app_backend blocks on a health-check poll.
            backend_refused = await _start_backend_after_install(result["name"])
            if backend_refused:
                result["backend_refused"] = backend_refused
            if was_installed:
                # An update: the new tree gets back what onEnable installed into the
                # installed folder (see handle_update_app). This is also how an
                # adopted app takes a catalog update.
                result.update(await _rerun_on_enable_after_update(request, result["name"]))
    result["registration"] = reg.to_dict()
    for line in reg.left_out:
        result.setdefault("warnings", []).append(_redact_warning(line))
    # An update ends as handle_update_app does, so a chat already open gets the app's
    # MCP change (app-kit-platform §1).
    if was_installed and (reg.mcp_servers or _held_mcp_servers(prior)):
        await _reach_open_chats(request, name)
    await _reach_bot_chats(request)
    if was_installed:
        await permissions_waiting_note.publish(
            request.app.get("state"), result["name"], before=before
        )
    sel().log_api_access(
        caller="dashboard", operation="app_registry_install", outcome="completed", resources=name
    )
    _announce_app_ui_changed(request, result["name"])
    return web.json_response(result, status=201)


async def handle_registry_install_stream(request: web.Request) -> web.StreamResponse:
    """POST /api/apps/registry/install-stream — SSE streaming install.

    Same logic as ``handle_registry_install`` but streams log lines as
    Server-Sent Events in real-time, giving the user full transparency
    into what's happening during the (often slow) install process.

    Event types:
      ``log``   — a single log line (data: string)
      ``done``  — install finished (data: JSON with ok, name, error, etc.)

    The original ``/api/apps/registry/install`` endpoint is unchanged —
    CLI and other callers are not affected.
    """
    # Local: it would otherwise become a name the routes facade serves.
    from kiro_crew.apps import update_ask
    from kiro_crew.dashboard.handlers._shared import (
        body_not_object_error,
        require_owner_dashboard_request,
        string_field_error,
    )

    denied = await require_owner_dashboard_request(request, "app_registry_install")
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except (LookupError, RecursionError, ValueError):
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
    not_object = body_not_object_error(body)
    if not_object is not None:
        return not_object

    name = body.get("name", "")
    # Before the stream opens, as the non-stream route does: a non-string name
    # otherwise reached the install as a 200 stream ending in a Python TypeError.
    if (wrong_type := string_field_error("name", name)) is not None:
        return wrong_type
    if not name:
        return web.json_response({"error": "app name required"}, status=400)

    # Set up SSE response
    resp = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
    try:
        await resp.prepare(request)
    except (ConnectionResetError, ConnectionAbortedError):
        # The client vanished between sending the request and the stream
        # opening; nothing has been installed yet, so just hang up quietly.
        return resp

    # Create a queue-backed log collector so install_from_registry streams
    # each log line as it's appended — zero changes to the install logic.
    from kiro_crew.apps.registry import StreamingLogLines

    queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=500)
    streaming_log = StreamingLogLines(queue)

    async def _send_sse(event: str, data: str) -> None:
        """Write a single SSE frame.

        Multi-line data is split into multiple ``data:`` lines per the
        SSE spec (each line prefixed with ``data: ``).  This prevents
        newline injection from breaking the event stream framing.
        """
        try:
            # SSE spec: multi-line data uses one "data:" prefix per line
            lines = data.replace("\r\n", "\n").replace("\r", "\n").split("\n")
            payload = f"event: {event}\n"
            for line in lines:
                payload += f"data: {line}\n"
            payload += "\n"
            await resp.write(payload.encode("utf-8"))
        except (ConnectionResetError, ConnectionAbortedError):
            pass

    async def _finish_stream() -> None:
        """Close the SSE stream, tolerating a client that already left.

        A browser tab closed mid-install makes ``write_eof`` raise
        ``ClientConnectionResetError`` ("Cannot write to closing
        transport", a ``ConnectionResetError`` subclass), which would
        otherwise escape the handler and be logged by aiohttp as an
        unhandled server error for a routine client disconnect.
        """
        try:
            await resp.write_eof()
        except (ConnectionResetError, ConnectionAbortedError):
            pass

    async def _drain_queue() -> None:
        """Forward queued log lines to the SSE stream until sentinel."""
        from kiro_crew.security import redact

        while True:
            line = await queue.get()
            if line is None:
                break  # sentinel — install finished
            cleaned = redact(line)
            await _send_sse("log", cleaned)

    # Run install + drain concurrently. The complete lifecycle transaction —
    # install, resource registration, backend start — runs under one per-app
    # lock (install_from_registry is lock-free internally).
    reach_open_chats = False
    app_updated = False
    was_update = False
    before: dict[str, list[str]] | None = None

    async def _locked_install() -> dict[str, Any]:
        nonlocal reach_open_chats, app_updated, was_update, before
        async with app_lifecycle_lock(name):
            # Read before the install, as in handle_registry_install. Local: the
            # error would otherwise become a name the routes facade serves.
            from kiro_crew.apps.manager import InstalledRecordShapeError

            try:
                prior = await asyncio.to_thread(get_app, name)
            except InstalledRecordShapeError as exc:
                return {"ok": False, "name": name, **_record_damaged_error(name, exc)}
            was_installed = prior is not None
            before = await permissions_waiting_note.snapshot(name)
            from kiro_crew.dashboard.crew_api_response_cancel import stop_ended_grant_turns_after

            try:
                if was_installed:
                    with update_ask.asking(body.get("permissionsConsent")):
                        r = await _reinstall_from_registry(name, name, log_lines=streaming_log)
                else:
                    r = await install_from_registry(
                        name,
                        log_lines=streaming_log,
                        agent_tools_consent=agent_tools_consent(body),
                        grants_consent=body.get("grantsConsent"),
                    )
            finally:
                # After a failure or a cancel too, as in handle_registry_install.
                await stop_ended_grant_turns_after(
                    request.app.get("state"), "registry install", request
                )
            if r.get("ok") and not r.get("needsClientInstall"):
                may_run = await _app_may_run_after_install(r["name"])
                if not may_run:
                    # Match the non-stream and update routes: live enabled state,
                    # rather than notice wording, decides whether resources may run.
                    reg = await _suspend_app_for_session_approval_reconsent(r["name"])
                    r["registration"] = reg.to_dict()
                else:
                    reg = await _register_app_off_loop(r["name"])
                    if was_installed:
                        # An update, as in handle_registry_install.
                        state = request.app.get("state")
                        if refused := await _resync_app_crons_after_update(
                            getattr(state, "crons", None) if state else None,
                            r["name"],
                            "dashboard",
                        ):
                            r.setdefault("warnings", []).extend(refused)
                    # Spawn the backend immediately (see handle_registry_install) so
                    # the app is reachable without a gateway reboot. No-op for
                    # backend-less apps.
                    backend_refused = await _start_backend_after_install(r["name"])
                    r["registration"] = reg.to_dict()
                    for line in reg.left_out:
                        r.setdefault("warnings", []).append(_redact_warning(line))
                    if backend_refused:
                        r["backend_refused"] = backend_refused
                    if was_installed:
                        # An update, as in handle_registry_install: onEnable runs again.
                        r.update(await _rerun_on_enable_after_update(request, r["name"]))
                reach_open_chats = was_installed and bool(
                    reg.mcp_servers or _held_mcp_servers(prior)
                )
                app_updated = True
                was_update = was_installed
            return r

    install_task = asyncio.create_task(_locked_install())
    drain_task = asyncio.create_task(_drain_queue())

    try:
        result = await install_task
    except Exception as exc:
        result = {"ok": False, "name": name, "error": str(exc)}
    finally:
        # Signal the drain loop to stop, then wait for it to flush.
        # Use blocking put — put_nowait raises QueueFull if the queue
        # is at capacity, which would prevent the sentinel from being
        # delivered and hang _drain_queue forever.
        await queue.put(None)
        await drain_task

    # Redact the final log and error fields before sending to client —
    # error may contain internal hostnames, git URLs, or credential
    # fragments from subprocess failures.
    if result.get("log"):
        from kiro_crew.security import redact

        cleaned_log = redact(result["log"])
        result["log"] = cleaned_log
    if result.get("error"):
        from kiro_crew.security import redact

        cleaned_err = redact(result["error"])
        result["error"] = cleaned_err

    if result.get("needsClientInstall"):
        await _send_sse("done", json.dumps(result))
        await _finish_stream()
        return resp

    if not result.get("ok"):
        sel().log_api_access(
            caller="dashboard",
            operation="app_registry_install_stream",
            outcome="failed",
            resources=name,
            error=result.get("error", ""),
        )
        await _send_sse("done", json.dumps(result))
        await _finish_stream()
        return resp

    # Resource registration + backend start already ran inside the locked
    # transaction above; result carries "registration". An update ends as in
    # handle_registry_install.
    if reach_open_chats:
        await _reach_open_chats(request, name)
    if app_updated:
        await _reach_bot_chats(request)
    if was_update:
        await permissions_waiting_note.publish(
            request.app.get("state"), result["name"], before=before
        )
    sel().log_api_access(
        caller="dashboard",
        operation="app_registry_install_stream",
        outcome="completed",
        resources=name,
    )
    _announce_app_ui_changed(request, result["name"])
    await _send_sse("done", json.dumps(result))
    await _finish_stream()
    return resp


def _derive_registry_name(repo: str) -> str:
    """Derive a safe display name from a git URL (host + path slugified).

    Used when a URL registry is added without an explicit ``name`` — defaulting
    ``name=repo`` (the legacy behavior) would make two URL registries with
    disallowed name characters collide.  Strips the scheme + userinfo, drops a
    trailing ``.git``, and slugifies host+path to ``[A-Za-z0-9_-]`` so
    ``https://github.com/acme/apps`` becomes ``github-com-acme-apps``.

    A short stable hash of the ORIGINAL ``repo`` is appended so two distinct
    URLs whose slugs collide (e.g. ``…/org/a-b`` and ``…/org/a_b`` both slugify
    to ``…-org-a-b``) never derive the same name — and therefore never share an
    ``_external_registry_cache_path`` cache file, which would otherwise let one
    registry's fetch clobber the other's index.
    """
    s = repo.strip()
    # Strip URL scheme (https://, ssh://, git://, git+ssh://, ...).
    s = re.sub(r"^[A-Za-z][A-Za-z0-9+.\-]*://", "", s)
    # Strip leading userinfo (scp-style ``user@host:path`` or ssh userinfo).
    s = re.sub(r"^[^/@]+@", "", s)
    # Drop a trailing ``.git``.
    s = re.sub(r"\.git$", "", s)
    # Slugify everything that is not alphanumeric to a single dash.
    slug = re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-") or "registry"
    # Disambiguate on the original repo so distinct URLs never collide.
    digest = hashlib.sha256(repo.strip().encode("utf-8")).hexdigest()[:8]
    return f"{slug}-{digest}"


async def handle_registries(request: web.Request) -> web.Response:
    """GET/PUT /api/apps/registries — manage external federated registries."""
    if request.method == "GET":
        config = KiroCrewConfig.load()

        # Operator rows report the tier in FORCE for them, never the one the row
        # declares: `registry._registry_trust_tier` reads `owner` only from a
        # build-pinned row or from the operator's keystone grant
        # (`registry_trust.json`, written through `/api/security/trusted-registries`),
        # since `config.json` is agent-writable and a hand-edited `owner` there is
        # a claim the runtime does not honour. `label`/`review` are reported empty
        # for the same reason: they are claims only the build may make, so an
        # operator row makes neither. The tier is read off each row object, never
        # by name, so two rows sharing a name each report their own grant; a row
        # whose name a pinned registry takes is not served and reads `index`. The
        # lookup reads the grant file, so it runs off the event loop.
        def _operator_rows() -> list[dict[str, Any]]:
            pinned_keys = {_registry_identity_key(p.name or p.repo) for p in _pinned_registries()}
            return [
                {
                    "name": r.name,
                    "repo": _strip_git_target_userinfo(r.repo),
                    "branch": r.branch,
                    "trust": (
                        _TRUST_INDEX
                        if _registry_identity_key(r.name or r.repo) in pinned_keys
                        else _registry_trust_tier_of(r)
                    ),
                    "label": "",
                    "review": "",
                }
                for r in config.registries
            ]

        registries = await asyncio.to_thread(_operator_rows)
        # Edition-pinned registries are reported SEPARATELY and read-only. They
        # are not part of ``registries`` because PUT replaces that list verbatim:
        # a GET→edit→PUT round-trip would persist an edition default into the
        # operator's config.json, where a later edition change cannot move it.
        # The client renders these as non-editable rows.
        pinned = [
            {
                "name": r.name,
                "repo": _strip_git_target_userinfo(r.repo),
                "branch": r.branch,
                "trust": r.trust,
                # Display metadata the build owns. `label` never replaces `name`
                # in the payload: the client needs the id to key its per-registry
                # app counts and refresh calls, and shows the label beside it.
                "label": r.label,
                "review": r.review,
            }
            for r in _pinned_registries()
        ]
        sel().log_api_access(
            caller="dashboard",
            operation="registries.read",
            outcome="success",
            resources=f"count={len(registries)} pinned={len(pinned)}",
        )
        return web.json_response({"registries": registries, "pinned": pinned})

    from kiro_crew.dashboard.handlers._shared import (
        body_not_object_error,
        require_owner_dashboard_request,
    )

    denied = await require_owner_dashboard_request(request, "registries.update")
    if denied is not None:
        return denied

    def _deny(msg: str, resources: str = "", *, code: str | None = None) -> web.Response:
        sel().log_api_access(
            caller="dashboard",
            operation="registries.update",
            outcome="denied",
            resources=resources or msg,
        )
        if code is None:
            return web.json_response({"error": msg}, status=400)
        return web.json_response({"error": msg, "code": code}, status=400)

    # PUT — replace the entire registries list
    try:
        body = await request.json()
    except Exception:
        return _deny("invalid JSON", "invalid JSON body", code="invalid_json")
    not_object = body_not_object_error(body)
    if not_object is not None:
        sel().log_api_access(
            caller="dashboard",
            operation="registries.update",
            outcome="denied",
            resources="body not a JSON object",
        )
        return not_object

    entries = body.get("registries")
    if not isinstance(entries, list):
        return _deny("registries must be an array")

    # Validate each entry
    validated: list[dict[str, str]] = []
    # Names whose entry tried to claim `label`/`review`. Recorded, not refused —
    # see the drop comment at the `validated.append` below.
    stripped_claims: list[str] = []
    _blocked_repos = {"KiroCrew"}  # brand-ok: the GitHub repository name, not prose
    # Keyed the same way `_effective_registries` decides a contest — by the cache
    # file the registry would use, not the raw string. Comparing raw names here
    # would let `Official` past the guard against a pinned `official`, persist it,
    # and then have the merge drop BOTH as contested: exactly the inert-registry
    # outcome this guard exists to prevent, now with the operator's own row lost too.
    _pinned_names = {_registry_identity_key(r.name or r.repo) for r in _pinned_registries()}
    _pinned_repos = {r.repo for r in _pinned_registries()}
    for entry in entries:
        if not isinstance(entry, dict):
            return _deny("each registry must be an object")
        repo = str(entry.get("repo", "")).strip()
        if not repo:
            return _deny("repo is required")
        public_repo = _strip_git_target_userinfo(repo)
        # Accept a bare name (legacy — kept for companion resolution) OR a
        # vetted full git URL. Reuse the blob-proxy validator, which rejects
        # shell metacharacters / traversal and owner/repo shorthand.
        if not _is_safe_repo_identifier(repo):
            return _deny(f"invalid repo URL or name: {public_repo!r}", f"repo={public_repo}")
        if repo in _blocked_repos:
            return _deny(
                f"{public_repo!r} is the core registry — no need to add it",
                f"blocked_repo={public_repo}",
            )
        if any(_same_git_target(repo, pinned_repo) for pinned_repo in _pinned_repos):
            return _deny(
                f"{public_repo!r} is already provided by this build",
                f"pinned_repo={public_repo}",
            )
        # Bare names default the display name to the repo (legacy). Full URLs
        # derive a safe slug from host+path so two URL registries never collide
        # on a default name.
        default_name = repo if _SAFE_REPO_RE.match(repo) else _derive_registry_name(repo)
        name = str(entry.get("name", "")).strip() or default_name
        if not re.match(r"^[A-Za-z0-9_\-. ]+$", name):
            return _deny(f"invalid registry name: {name!r}", f"name={name}")
        branch = str(entry.get("branch", "main")).strip() or "main"
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_\-./]*$", branch) or ".." in branch:
            return _deny(f"invalid branch name: {branch!r}", f"branch={branch}")
        # `trust` is accepted only as `index` for an operator row, and that is the
        # value stored. `registry._registry_trust_tier` never reads `owner` off a
        # config row — `config.json` is agent-writable, so a tier persisted here
        # could never be honoured. The operator lifts a row to `owner` through
        # Settings > Security (`/api/security/trusted-registries`), which writes
        # the keystone `registry_trust.json` keyed by the row's repository, so
        # there is correspondingly no tier to PRESERVE across a replace-all PUT: an
        # omitted value simply means `index`, which is what a stored row always is.
        raw_trust = entry.get("trust")
        trust = _TRUST_INDEX if raw_trust is None else (str(raw_trust).strip() or _TRUST_INDEX)
        if trust not in _REGISTRY_TRUST_TIERS:
            return _deny(f"invalid registry trust: {trust!r}", f"trust={trust}")
        if trust == _TRUST_OWNER:
            return _deny(
                "the trusted tier is supplied by this build or granted in "
                "Settings > Security, not by configuration",
                f"owner_trust_refused={name}",
            )
        # A name an edition-pinned registry already owns is refused rather than
        # persisted: `_effective_registries` drops a same-named operator row, so
        # storing it would leave a registry in config.json that never loads and
        # whose per-row refresh 404s, with nothing telling the operator why.
        if _registry_identity_key(name) in _pinned_names:
            return _deny(
                f"{name!r} is the name of a registry this build provides — choose another",
                f"pinned_name_collision={name}",
            )
        # `label` and `review` are DROPPED rather than stored, mirroring `trust`:
        # both are claims about a registry that only the build may make, and
        # `config.json` is agent-writable, so a value persisted here would let a
        # hand-edited file relabel a source or stamp it "Reviewed by the Kiro Crew
        # team" in the UI. Dropped rather than refused with a 400, because unlike
        # `trust: owner` there is no grant to withhold — the fields are display
        # text, so the save still does what the operator asked and simply carries
        # no claim. The drop is recorded in the audit event below so it is not
        # silent to anyone reading the log.
        if str(entry.get("label", "")).strip() or str(entry.get("review", "")).strip():
            stripped_claims.append(name)
        validated.append({"name": name, "repo": repo, "branch": branch, "trust": trust})

    # The registry list is part of config.json, so its read-modify-write must
    # serialize against BOTH config writer generations, not just one: the sidecar
    # advisory flock that ``update_config_locked`` takes, and the loop-side
    # ``_get_config_lock`` asyncio lock that the legacy dashboard writers (agents
    # endpoint, updates.py, security.py, messaging.py, mcp.py, core.py STT) still
    # serialize on ALONE. Holding only the flock does not exclude that family, so
    # a concurrent PUT there could commit from a snapshot taken before this write
    # and silently revert it — the lost update ``config/loader_document.py`` warns about
    # when it says such callers must ALSO hold the in-process asyncio lock.
    # ``run_config_write`` is the one entry point that holds both, and it still
    # hands the blocking work to a worker, so the loop never stalls.
    #
    # Call-time import, deliberately, and NOT under AUTOSDE ``top-level-imports``'
    # circular-import exception -- there is no cycle on this edge today; every
    # import order was checked.  The reason is layering and load cost, both
    # checkable:
    #
    #   * No module in ``src/kiro_crew/apps/`` imports ``kiro_crew.dashboard`` at
    #     module scope.  Not one.  ``apps`` sits below ``dashboard``, and hoisting
    #     this would create the package's first load-time edge in the wrong
    #     direction -- into a package that already imports back into this one
    #     (``dashboard/routes/system.py``, ``dashboard/handlers/security.py``).
    #     ``apps.manager`` already defers its ``apps.routes`` import for a cycle
    #     that IS real; widening the graph here makes that worse, not better.
    #   * Measured: hoisting pulls 117 additional modules into every importer of
    #     ``apps.routes`` (479 -> 596), and loads the whole ``dashboard.chat_utils``
    #     tree on paths that today never touch it.
    #
    # Same reasoning, in routes_uninstall.py, as ``_run_uninstall``'s lazy
    # ``_get_config_lock`` import; ``run_config_write`` itself defers that import
    # for an outright cycle.
    from kiro_crew.dashboard.chat_utils import run_config_write

    cfg = Path(config_path())
    try:
        newly_trusted = await run_config_write(_write_registries_config, cfg, validated)
    except ConfigReadError as exc:
        if isinstance(exc.__cause__, OSError):
            sel().log_api_access(
                caller="dashboard",
                operation="registries.update",
                outcome="failed",
                resources=f"config read error: {exc.__cause__}",
            )
            return web.json_response({"error": f"cannot read config: {exc.__cause__}"}, status=500)
        sel().log_api_access(
            caller="dashboard",
            operation="registries.update",
            outcome="failed",
            resources="config.json malformed",
        )
        return web.json_response(
            {"error": "config.json is malformed — fix it before updating registries"},
            status=500,
        )
    except OSError as exc:
        sel().log_api_access(
            caller="dashboard",
            operation="registries.update",
            outcome="failed",
            resources=f"config write error: {exc}",
        )
        return web.json_response(
            {
                "error": f"cannot write config: {exc}",
                "code": "registries_config_write_failed",
            },
            status=500,
        )

    # The per-host trust grants are audited by ``_write_registries_config`` itself,
    # on the worker thread that committed them -- see the comment there for why
    # this cannot be done here.  What remains is the API-outcome event, which
    # correctly belongs to the request: if the caller was cancelled it never runs,
    # because the request did not succeed.
    newly_trusted_hosts = [host for host, _repo in newly_trusted]

    sel().log_api_access(
        caller="dashboard",
        operation="registries.update",
        outcome="success",
        resources=(
            f"count={len(validated)} repos="
            f"{','.join(_strip_git_target_userinfo(r['repo']) for r in validated)}"
            + (f" stripped_build_claims={','.join(stripped_claims)}" if stripped_claims else "")
        ),
    )
    # The response echoes exactly what was stored, so a client that sent a
    # `label`/`review` sees them absent and can tell the claim did not stick.
    public_registries = [
        {**row, "repo": _strip_git_target_userinfo(row["repo"])} for row in validated
    ]
    return web.json_response(
        {
            "ok": True,
            "registries": public_registries,
            "newlyTrustedHosts": newly_trusted_hosts,
        }
    )


def _write_registries_config(cfg: Path, validated: list[dict[str, str]]) -> list[tuple[str, str]]:
    """Replace the registry trust set under the config lock, off the loop.

    Emits a per-host ``registries.host_trust_granted`` SEL event after, and only
    after, the write commits, and returns each newly trusted ``(host, repo)`` pair
    for the response body.  Host discovery belongs inside the locked mutation:
    comparing with a pre-lock snapshot would race a concurrent config writer and
    could report a grant that was not new.

    Why the returned hosts are audited at all: a configured registry host is fed
    into the loosened-sandbox / SSH-clone trust set (see
    ``registry._configured_registry_hosts``) AND its apps become installable with
    gateway privileges, so admitting a host is a genuine trust grant, not just a
    config edit.  The generic ``registries.update`` event does not record WHICH
    host gained trust, leaving an unreconstructable audit gap; a distinct per-host
    ``registries.host_trust_granted`` event lets incident response always establish
    when and how a host entered the trust set.  Comparison is
    against the PRIOR on-disk config rather than the freshly validated list, so
    re-saving an unchanged list emits nothing.
    """
    newly_trusted: list[tuple[str, str]] = []

    def _mutate(data: dict) -> dict:
        # ``or []`` deliberately treats a legacy explicit null as an empty list,
        # keeping PUT as the repair path for that otherwise valid JSON value.
        prior = data.get("registries") or []
        prior_hosts = {
            host
            for row in prior
            if isinstance(row, dict) and (host := _git_url_host(str(row.get("repo", ""))))
        }
        seen_hosts: set[str] = set()
        for row in validated:
            host = _git_url_host(row["repo"])
            if host and host not in prior_hosts and host not in seen_hosts:
                seen_hosts.add(host)
                newly_trusted.append((host, _strip_git_target_userinfo(row["repo"])))
        data["registries"] = validated
        return data

    update_config_locked(cfg, mutate=_mutate)

    # Audit HERE, in the worker, and not in the async caller.  ``run_config_write``
    # shields this thread and drains it across cancellation, then re-raises
    # ``CancelledError`` and DISCARDS the return value.  A gateway shutdown or a
    # client disconnect landing in that window therefore commits the trust grant
    # and never reaches an audit emitted by the caller -- persisted trust with no
    # ``host_trust_granted`` record, which is precisely the reconstruction gap
    # this event exists to close.  Emitting on the thread that completed the write
    # binds the event to the commit: the two cannot disagree, because nothing can
    # interrupt a thread between these two statements.
    #
    # Still strictly after ``update_config_locked`` returns, so a failed write
    # raises before any grant is announced.  SEL is thread-safe and adapts to an
    # off-loop caller (``_on_event_loop``), and a non-critical event swallows
    # filesystem errors rather than raising, so this cannot turn a committed
    # write into a 500.
    for host, public_repo in newly_trusted:
        sel().log_api_access(
            caller="dashboard",
            operation="registries.host_trust_granted",
            outcome="success",
            resources=f"host={host} repo={public_repo}",
        )
    return newly_trusted


async def handle_registries_refresh(request: web.Request) -> web.Response:
    """POST /api/apps/registries/refresh — bust registry caches and re-warm.

    Optional JSON body ``{"repo": "<git-url-or-name>"}`` refreshes only the
    registry whose ``.repo`` matches; omit/empty to refresh all. The blocking
    cache-bust + re-fetch is offloaded inside ``refresh_registries`` (async).
    """
    from kiro_crew.apps.registry import refresh_registries
    from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

    # Busts every configured registry's cache and re-fetches it: the owner's
    # call, as on the PUT that configures them.
    denied = await require_owner_dashboard_request(request, "registries.refresh")
    if denied is not None:
        return denied
    caller = request.get("user", "dashboard")
    repo: str | None = None
    body_bytes = await request.read()
    if body_bytes:
        try:
            body = json.loads(body_bytes)
        except Exception:
            return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)
        # A non-empty body MUST decode to an object. A valid-but-non-object
        # payload (e.g. ``[]`` or ``"foo"``) would otherwise leave ``repo=None``
        # and refresh EVERY configured registry — an unintended fan-out of git
        # clones / cache writes from a malformed request. Reject it as a 400.
        if not isinstance(body, dict):
            return web.json_response(
                {"error": "request body must be a JSON object", "code": "body_not_object"},
                status=400,
            )
        raw = body.get("repo")
        if raw is not None:
            repo = str(raw).strip() or None

    if repo is not None and not _is_safe_repo_identifier(repo):
        public_repo = _strip_git_target_userinfo(repo)
        sel().log_api_access(
            caller=caller,
            operation="registries.refresh",
            outcome="denied",
            resources=f"repo={public_repo}",
        )
        return web.json_response({"error": f"invalid repo: {public_repo!r}"}, status=400)

    result = await refresh_registries(repo)
    if result.get("not_found"):
        public_repo = _strip_git_target_userinfo(repo or "")
        sel().log_api_access(
            caller=caller,
            operation="registries.refresh",
            outcome="not_found",
            resources=f"repo={public_repo}",
        )
        return web.json_response(
            {"error": f"no configured registry matches repo: {public_repo!r}"},
            status=404,
        )
    sel().log_api_access(
        caller=caller,
        operation="registries.refresh",
        outcome="success" if result.get("ok") else "partial",
        resources=(
            f"refreshed={len(result.get('refreshed', []))} "
            f"failed={len(result.get('failed', []))} apps={result.get('apps')}"
        ),
    )
    return web.json_response(result)
