"""Reading installed apps: the list, one app, its manifest and config, and the publish providers.

``handle_list_apps``, ``handle_get_app`` and ``handle_get_manifest`` with the trust
repository each listed app is stamped with, ``handle_app_config`` (an app's own
``config.json``, written only by its owner or within an app token's scope), and
``handle_publish_providers`` over ``collect_publish_providers``.

Part of the ``kiro_crew.apps.routes`` family: callers and tests reach every name here
as ``kiro_crew.apps.routes.<name>``, and a patch there reaches this module too
(:mod:`kiro_crew._facade_mirror`). This module never imports the facade.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.apps import permissions_waiting_note
from kiro_crew.apps.backend import list_app_processes
from kiro_crew.apps.hooks_integration import get_all_hook_health
from kiro_crew.apps.manager import (
    _credential_free_source_metadata,
    apps_dir,
    get_app_manifest,
    list_apps,
)
from kiro_crew.apps.manifest import app_endpoint_allowed
from kiro_crew.apps.registry import _strip_git_target_userinfo, resolve_installed_trust_repository
from kiro_crew.apps.routes_lifecycle import _get_app_or_refuse, _redact_warning
from kiro_crew.apps.update_status import attach_update, attach_updates
from kiro_crew.publish_governance import DEPLOY_WEB_PROVIDER_ID, publish_denied_reason
from kiro_crew.sel import sel

logger = logging.getLogger("kiro_crew.apps.routes")


def _read_config_bytes(path: Path) -> bytes:
    """The config file's bytes, ``b""`` when it is missing."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def _stamp_installed_trust_repository(app: dict[str, Any]) -> dict[str, Any]:
    """Overwrite the consent target from server-resolved provenance."""
    app.pop("trustRepository", None)
    try:
        resolved, repository = resolve_installed_trust_repository(app)
    except Exception:
        # Catalog failure or corrupt registry state must not make the app list
        # fail. Omitting the proof leaves the grant handler fail-closed.
        logger.warning(
            "could not resolve trust repository for installed app %r",
            app.get("name", ""),
            exc_info=True,
        )
        resolved, repository = False, ""
    if resolved and repository:
        app["trustRepository"] = repository
    # Installed provenance and manifest metadata are also returned by the apps
    # API. Keep clone credentials server-side even when an old install record
    # persisted a credential-bearing source URL.
    source = app.get("source")
    if isinstance(source, str):
        app["source"] = _credential_free_source_metadata(source)
    for coordinate_key in ("sourceUrl", "repo", "gitUrl"):
        coordinate = app.get(coordinate_key)
        if isinstance(coordinate, str):
            app[coordinate_key] = _strip_git_target_userinfo(coordinate)
    source_registry = app.get("sourceRegistry")
    if isinstance(source_registry, str):
        app["sourceRegistry"] = _credential_free_source_metadata(source_registry)
    manifest = app.get("manifest")
    if isinstance(manifest, dict):
        manifest_repo = manifest.get("repo")
        if isinstance(manifest_repo, str):
            manifest["repo"] = _strip_git_target_userinfo(manifest_repo)
    return app


def _installed_app_detail(name: str, app: dict[str, Any]) -> dict[str, Any]:
    """One installed app's row: trust stamp, then its cached update state.

    Blocking (both halves touch disk), so async handlers offload the whole
    helper. What ``update`` means, and why it is absent rather than false when
    nothing is known: :func:`~kiro_crew.apps.update_status.attach_update`.
    """
    return attach_update(name, _stamp_installed_trust_repository(app))


def _listed_apps_with_trust() -> list[dict[str, Any]]:
    """Read installed apps and resolve their consent coordinates synchronously.

    Both halves may touch disk (and the legacy provenance resolver may consult
    registry/catalog state), so async handlers must offload this whole helper
    rather than moving only :func:`list_apps` off the event loop.
    """
    installed = list_apps()
    for app in installed:
        _stamp_installed_trust_repository(app)
        # For a script listing the apps, as `kirocrew app list` prints it; absent
        # when its read raises, or when nothing is found while a record cannot be
        # read. The dashboard's own marks read the grant rows.
        waiting = permissions_waiting_note.has_permissions_waiting(app["name"])
        if waiting is not None:
            app["permissionsWaiting"] = waiting
    # Same ``update`` field the single-app route carries, and for a reason that
    # is not symmetry for its own sake: a side-panel tab reads its row from this
    # endpoint while a routed page reads the other, so an app's own
    # "new version" banner would appear on one surface and silently never on the
    # other. Batched, so the caches are read once rather than once per app.
    return attach_updates(installed)


async def handle_list_apps(request: web.Request) -> web.Response:
    """GET /api/apps — list all installed apps."""
    from kiro_crew.dashboard.origin import is_ssm_request
    from kiro_crew.shared_crew.teammate_access import is_ssm_guest_request

    # An app frame loads without cookies and its web origin is served only to a
    # direct local request, so no app's own pages run over the Session Manager
    # listener. An SSM invite guest still manages apps as the owner does
    # (create, install, update, enable), so they get the list; any other SSM
    # request gets the empty list that hides every app action.
    if is_ssm_request(request) and not is_ssm_guest_request(request):
        return web.json_response([])
    # list_apps() walks the apps dir and reads two files per installed app, and
    # this endpoint re-runs it on every dashboard refresh — so the walk goes off
    # the loop (its cost scales with installed app count).
    apps = await asyncio.to_thread(_listed_apps_with_trust)
    # Each app's `ui.startup` state, recomputed on every read (apps.startup_modules).
    from kiro_crew.apps.startup_modules import stamp_startup
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

    try:
        owner = is_owner_dashboard_request(request)
    except KeyError:  # an application with no dashboard state has no owner to match
        owner = False
    await asyncio.to_thread(stamp_startup, apps, owner=owner)
    # Enrich with backend process status
    procs = {p["app_name"]: p for p in list_app_processes()}
    # ...and with in-process hook wiring health, which has no process to inspect:
    # an app whose route hook failed to import has no route-table entry, so the
    # dispatcher answers 404 exactly like an app that was never installed. This is
    # the only place that failure becomes visible to an operator.
    #
    # Reported under the same "hooks" envelope and the same "health_status" key the
    # enable response already uses, so one record has ONE public spelling rather
    # than a second flat name to maintain. The envelope also keeps the subsystem
    # explicit: this is hook-wiring health, not the subprocess backend_status.
    hook_health = get_all_hook_health()
    # Derived from the restart supervisor's existing attempt counter + the tracked
    # process state — no second copy of state is kept. This is the one fact that
    # lets the app page's backend-unavailable banner say "repeatedly failing to
    # restart" with the disable/re-enable hint instead of the generic "unavailable".
    #
    # The boundary is subtle because `_restart_attempts` is bumped to
    # `previous_attempts + 1` just BEFORE each spawn (`_restart_exited_backend`),
    # while `steady_state` is `previous_attempts >= ceiling`:
    #   - attempts > ceiling: the fast ramp is unambiguously spent — at least
    #     `ceiling` restarts have failed and the loop is on its slow cadence.
    #     The record may be absent in the brief spawn window; still exhausted.
    #   - attempts == ceiling AND the backend has EXITED: the ceiling-th attempt
    #     already failed and the loop is inside its first slow wait (the record is
    #     kept, exited, through `shutdown_event.wait`). Exhausted — this is the
    #     300s window the banner must cover.
    #   - attempts == ceiling AND the backend is LIVE/in-flight: the ceiling-th
    #     replacement is still running, only `ceiling - 1` have failed. NOT
    #     exhausted — the count would not have been measured yet.
    # The counter is cleared on stop, sustained recovery, and a policy denial that
    # ends supervision, so the state clears exactly when retrying does.
    #
    # Imported inside the handler rather than at module scope: the counter, its lock
    # and the ceiling live in the backend module, and binding them here as this
    # module's own names would make the ``kiro_crew.apps.routes`` facade forward
    # names it does not own.
    from kiro_crew.apps import backend as _backend
    from kiro_crew.apps import boot_start

    ceiling = _backend._RESTART_ON_EXIT_FAST_ATTEMPTS
    with _backend._lock:
        attempts_by_app = dict(_backend._restart_attempts)

    def _is_exhausted(name: str, proc_row: dict[str, Any] | None) -> bool:
        attempts = attempts_by_app.get(name, 0)
        if attempts > ceiling:
            return True
        if attempts == ceiling:
            # Only once the ceiling-th replacement has exited (the slow-wait
            # window). A still-running record means it is the in-flight attempt.
            return proc_row is not None and not proc_row["running"]
        return False

    for app in apps:
        proc = procs.get(app["name"])
        # Only an app the operator still has enabled is being retried: disabling a
        # crash-looping app persists enabled=False and ends supervision without
        # clearing the attempt counter, so gating on the persisted flag keeps the
        # "will keep retrying" banner off an app whose retry loop has stopped.
        exhausted = bool(app.get("enabled")) and _is_exhausted(app["name"], proc)
        # Enabling a self-managed app starts no server.
        has_own_server = bool(
            app.get("enabled")
            and app.get("resources", "gateway") == "gateway"
            and app.get("manifest", {}).get("backend", {}).get("entryPoint")
        )
        if proc:
            app["backend_status"] = {
                # Both flags come from the tracking record rather than being asserted
                # from its mere presence: a tracked backend can have exited (running) or
                # stopped answering its health endpoint (healthy) since it was started.
                "running": proc["running"],
                "port": proc["port"],
                "healthy": proc["healthy"],
                "pid": proc["pid"],
            }
            if exhausted:
                app["backend_status"]["restart_exhausted"] = {
                    "attempts": ceiling,
                }
        elif exhausted:
            # Only in the brief spawn window after the dead record is popped and
            # before its replacement publishes is `proc` absent while the supervisor
            # is still retrying; report the failure on its own so the banner is not
            # generic.
            app["backend_status"] = {
                "restart_exhausted": {"attempts": ceiling},
            }
        elif has_own_server:
            # A start in flight and an adopted server have a record, so none runs here: the
            # gateway has not come to its start yet (``starting`` below), the start failed or
            # was refused, or an update has stopped it for the moment. An enable that has not
            # begun its start reads the same: that is true at that moment, and the next read
            # after the start takes it away.
            app["backend_status"] = {"running": False}
        if has_own_server and boot_start.is_starting(app["name"], backend=True):
            # The gateway's own start of it is not over: it waits for its turn, spawns, or
            # has not answered its first health check. A reader asks again until this is
            # gone, and what the row says then is how the start ended.
            app["backend_status"]["starting"] = True
        health = hook_health.get(app["name"])
        if health:
            if health.get("issues"):
                health["issues"] = [_redact_warning(i) for i in health["issues"]]
            app["hooks"] = {"health_status": health}
    from kiro_crew.apps.desktop_manifest import (
        WINDOW_LEVEL_PARAM,
        announced_window_level,
        leave_out_newer_desktop,
    )
    from kiro_crew.dashboard.conditional_get import conditional_json_response

    # A desktop shell older than a row's window declaration refuses it whole.
    level = announced_window_level(request.query.getall(WINDOW_LEVEL_PARAM, []))
    leave_out_newer_desktop(apps, level)
    # The dashboard re-reads this list on every load, tab return and reconnect, and
    # each row carries its app's whole manifest: an unchanged list answers 304.
    return await conditional_json_response(request, json.dumps(apps).encode())


def _provider_is_configured(app_name: str, pp: dict[str, Any]) -> bool:
    """Resolve a provider's configured-state by reading the app's persisted config.

    Core never imports app code: it reads ``<apps_dir>/<app>/data/<configFile>`` and
    checks that ``configuredField`` is non-empty. When no ``configuredField`` is
    declared, the provider is considered configured as soon as the app is enabled.
    """
    field_name = str(pp.get("configuredField", "")).strip()
    if not field_name:
        return True
    config_file = str(pp.get("configFile", "config.json")) or "config.json"
    if ".." in config_file or "/" in config_file or "\\" in config_file:
        return False  # defensive: no path traversal in the declared config filename
    cfg_path = apps_dir() / app_name / "data" / config_file
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return bool(isinstance(cfg, dict) and str(cfg.get(field_name, "")).strip())


def collect_publish_providers(
    apps: list[dict[str, Any]],
    configured_resolver: Any = None,
) -> list[dict[str, Any]]:
    """Aggregate **enabled** apps that declare a publishProvider (design §1.3, Route B).

    Pure and testable — pass ``configured_resolver(app_name, pp_dict) -> bool`` to avoid
    touching the filesystem in tests. Each returned provider carries a ``configured``
    flag so the artifact page can render the publish action when configured or a
    "set it up" link otherwise. Built-in providers (e.g. the internal registry) are registered
    on the frontend; this function contributes only the app-declared ones.

    Endpoint allowlist (§9.3 security): app-declared provider endpoints MUST match
    ``/api/apps/<that-app>/`` — an app cannot declare an endpoint that routes to
    another app's namespace or to a core API. Non-conforming endpoints are dropped
    with a warning log.
    """
    resolver = configured_resolver or _provider_is_configured
    providers: list[dict[str, Any]] = []
    for app in apps:
        if not app.get("enabled"):
            continue
        manifest = app.get("manifest") or {}
        pp = manifest.get("publishProvider") or {}
        if not isinstance(pp, dict) or not pp.get("id") or not pp.get("endpoint"):
            continue
        app_name = str(app.get("name", ""))
        endpoint = str(pp["endpoint"])
        # Endpoint allowlist: must route within the app's own namespace. The check lives
        # in `manifest.app_endpoint_allowed` because more than one contribution type
        # declares an endpoint, and two copies of one security control drift apart
        # invisibly -- the traversal and sibling-prefix guards are documented there.
        if not app_endpoint_allowed(app_name, endpoint):
            logger.warning(
                "publish provider for app %r declares non-conforming endpoint %r "
                "(must start with %r, no traversal) — dropping",
                app_name,
                endpoint,
                f"/api/apps/{app_name}/",
            )
            continue
        providers.append(
            {
                "id": str(pp["id"]),
                "label": str(pp.get("label", pp["id"])),
                "icon": str(pp.get("icon", "")),
                "endpoint": endpoint,
                "kinds": [str(k) for k in pp.get("kinds", []) if k],
                "setupRoute": str(pp.get("setupRoute", "")),
                "app": app_name,
                "origin": "app",
                "configured": bool(resolver(app_name, pp)),
            }
        )
    return providers


async def handle_publish_providers(request: web.Request) -> web.Response:
    """GET /api/publish-providers — publish destinations (app-declared + core deploy).

    Returns enabled apps' publish providers plus the core deploy provider (folded
    from the former deploy_web app), each with a ``configured`` flag. Built-in
    providers (the internal registry) are registered frontend-side and are not returned here.

    The core deploy row is omitted when EITHER control closes the public-web
    path, and the two are independent:

    * the platform's ``external_access`` policy withholds cloud deployment; or
    * the publish-governance chokepoint denies its destination id (governance
      ceiling ∩ ``publish.allowed_destinations``), so an operator who has closed
      the path never sees the button.

    Because this list is what the Publish panel renders, that single omission is
    also what makes the panel correct — a deployment that registers only an
    internal destination shows only that one, with no frontend change. Omission is
    presentation only: ``/api/deploy/deploy`` consults the same chokepoint itself,
    because a filtered list is not a control.

    On EITHER closed path, rows carrying ``DEPLOY_WEB_PROVIDER_ID`` are dropped
    from the app-declared list too — the platform withhold and the governance
    denial share one closed path for exactly this reason.
    ``collect_publish_providers`` validates
    a declared *endpoint* (it must sit under the app's own namespace) but not the
    declared *id*, so an enabled app may publish a row under the core
    destination's id — and ``PublishHub`` routes a click at
    ``selected.app.endpoint``, which this chokepoint does not cover. Serving that
    row after the operator closed the destination would hand back the path they
    closed.

    On the PERMITTED path such a row is left alone. An app shadowing this id is
    pre-existing, reachable behaviour that ``test_publish_providers`` documents
    (its fixture app declares this very id and the test asserts the APP's endpoint
    is the one resolved for it, first-match order). Whether the core provider
    should own the id outright is a behaviour change worth making on its own
    merits, not a side effect of closing a denial hole.
    """
    # Both the apps-dir walk (list_apps) and the per-provider configured-state
    # probe (_provider_is_configured reads each app's persisted config file)
    # touch disk, so the whole collection runs off the loop — same shape as the
    # deploy registry read below.
    providers = await asyncio.to_thread(lambda: collect_publish_providers(list_apps()))
    # Two independent controls can close this destination, and BOTH must land on
    # the same closed path — an early return for one of them is how a closed
    # destination stays reachable (an app-declared row carrying the core id
    # publishes at its OWN endpoint, which this chokepoint does not cover).
    # circular import: apps.routes is imported by the dashboard handler layer, so
    # reaching back into it must be a function-local downward import.
    from kiro_crew.dashboard.handlers._shared import admits_cloud_deployment

    # Gate 1 — platform: advertising a destination whose every mutating route
    # refuses is worse than not advertising it. In a worker thread with the
    # registry read below: the admission path can initialize the SEL audit log,
    # which is blocking file IO on a fresh gateway.
    admits_cloud = await asyncio.to_thread(admits_cloud_deployment, "aws")

    # Gate 2 — operator: governance ceiling ∩ publish.allowed_destinations. Only
    # consulted when gate 1 admits, because the row is dropped either way and this
    # one reads policy + config off disk. A PlatformCompositionError propagates —
    # fail-closed CPP, same as every other publish surface.
    deploy_denied = None
    if admits_cloud:
        # The core row's endpoint is ``/api/deploy/deploy``, which checks the
        # publish lists itself.
        deploy_denied = await asyncio.to_thread(
            lambda: publish_denied_reason(
                request, DEPLOY_WEB_PROVIDER_ID, lists_checked_by_caller=True
            )
        )

    if not admits_cloud or deploy_denied:
        reason = deploy_denied or "the platform withholds cloud deployment"
        logger.info(
            "publish provider %r omitted from the registry: %s",
            DEPLOY_WEB_PROVIDER_ID,
            reason,
        )
        for squatter in [p for p in providers if p.get("id") == DEPLOY_WEB_PROVIDER_ID]:
            logger.warning(
                "app %r declares the closed publish destination id %r — dropping its "
                "row too, or the operator's shutdown would be undone by an install",
                squatter.get("app", "?"),
                DEPLOY_WEB_PROVIDER_ID,
            )
        return web.json_response(
            {
                "providers": [p for p in providers if p.get("id") != DEPLOY_WEB_PROVIDER_ID],
            }
        )
    # An app row under the core id publishes at the app's own endpoint, which does
    # not check the publish lists, so it is dropped whenever they restrict.
    if any(p.get("id") == DEPLOY_WEB_PROVIDER_ID for p in providers):
        squat_denied = await asyncio.to_thread(
            lambda: publish_denied_reason(request, DEPLOY_WEB_PROVIDER_ID)
        )
        if squat_denied:
            providers = [p for p in providers if p.get("id") != DEPLOY_WEB_PROVIDER_ID]
    try:
        from kiro_crew.deploy import profiles as _deploy_profiles

        # Align with deploy/handlers.py: registry reads go through to_thread.
        reg = await asyncio.to_thread(_deploy_profiles.load_registry)
        configured = bool(reg["profiles"])
    except Exception:
        configured = False
    providers.append(
        {
            "id": DEPLOY_WEB_PROVIDER_ID,
            "label": "Publish to public web (your AWS)",
            "icon": "Globe",
            "endpoint": "/api/deploy/deploy",
            "kinds": ["widget", "html", "markdown"],
            "setupRoute": "/artifacts/deploy",
            "app": "",
            "origin": "core",
            "configured": configured,
        }
    )
    return web.json_response({"providers": providers})


#: The ``code`` of a ``GET /api/apps/{name}`` 404 for a name with no record whose
#: wheel copy is released (``builtin_adoption.builtin_released``).
APP_RELEASED_CODE = "app_released"


async def handle_get_app(request: web.Request) -> web.Response:
    """GET /api/apps/{name} — get single app details."""
    name = request.match_info["name"]
    info = await _get_app_or_refuse(name)
    if not info:
        # Compat: migrated deploy-web requests hit this generic handler before
        # the deploy module's /api/apps/deploy-web/{tail} redirect (aiohttp
        # matches in registration order). Redirect to the canonical endpoint.
        if name == "deploy-web":
            raise web.HTTPTemporaryRedirect(location="/api/deploy/list")
        # Imported here, not at module level, so the ``routes`` facade does not
        # serve the helper as one of its own names.
        from kiro_crew.apps.manager import _wheel_copy_released

        if await asyncio.to_thread(_wheel_copy_released, name):
            # A former built-in uninstalled after adoption: the wheel copy serves
            # nothing, so its legacy dashboard route shows the not-installed state
            # rather than a compiled page with no backend behind it.
            return web.json_response(
                {"error": f"app {name!r} not installed", "code": APP_RELEASED_CODE}, status=404
            )
        return web.json_response({"error": f"app {name!r} not installed"}, status=404)
    detail = await asyncio.to_thread(_installed_app_detail, name, info)
    # Imported here, as above, so the ``routes`` facade serves none of these names.
    from kiro_crew.apps.crew_api_grant import holds_own_bots, with_own_bots_named
    from kiro_crew.dashboard.handlers.source_providers import is_owner_dashboard_request

    # The names go to who may approve the Bots' part, by the same owner
    # check those routes use. No app token gets them, the App's own included.
    if holds_own_bots(detail) and is_owner_dashboard_request(request):
        detail = await asyncio.to_thread(with_own_bots_named, name, detail)
    return web.json_response(detail)


async def handle_get_manifest(request: web.Request) -> web.Response:
    """GET /api/apps/{name}/manifest — get app manifest."""
    name = request.match_info["name"]
    manifest = await asyncio.to_thread(get_app_manifest, name)
    if not manifest:
        # Compat: migrated deploy-web — redirect to canonical endpoint.
        if name == "deploy-web":
            raise web.HTTPTemporaryRedirect(location="/api/deploy/config")
        return web.json_response({"error": f"app {name!r} not installed"}, status=404)
    return web.json_response(manifest.to_dict())


async def handle_app_config(request: web.Request) -> web.Response:
    """GET/PUT /api/apps/{name}/config — read or write app config.json.

    Reads/writes ``~/.kiro/crew/apps/{name}/data/config.json``.
    GET returns the current config (empty ``{}`` if none exists).
    PUT replaces the config with the request body. A dashboard subject must be
    the owner to PUT; an app token reaches this handler only inside the scope
    ``token_auth`` already granted it (its own app, or a manifest grant).
    A GET carries the file's ``ETag``; a PUT with ``If-Match`` writes only while the
    file still has that tag, else 412 ``config_changed``.
    """
    name = request.match_info["name"]
    info = await _get_app_or_refuse(name)
    if not info:
        # Compat: migrated deploy-web — redirect to canonical deploy config endpoint.
        if name == "deploy-web":
            raise web.HTTPTemporaryRedirect(location="/api/deploy/config")
        return web.json_response({"error": f"app {name!r} not installed"}, status=404)

    from kiro_crew.apps.manager import app_data_dir
    from kiro_crew.atomic_write import atomic_write
    from kiro_crew.dashboard.conditional_get import strong_content_etag

    data_dir = app_data_dir(name)
    config_path = data_dir / "config.json"
    # Every write below holds the app's own lock file, which an app backend holds across
    # its own config read-modify-write; it runs off the event loop, so the acquire waits.
    lock_path = data_dir / "config.json.lock"

    if request.method == "GET":
        if not await asyncio.to_thread(config_path.is_file):
            # Missing config (e.g. data dir wiped by an app update) — seed an
            # empty config so the app gets a valid response instead of hanging
            # on a perpetual "loading" state. The app repopulates it on first use.
            # The read below then answers from the bytes on disk, so the body and its
            # tag stay one snapshot even when a PUT lands before the seed.
            def _seed() -> None:
                with platform_compat.open_lock_file(lock_path) as fd:
                    with platform_compat.file_lock(fd, exclusive=True):
                        if not config_path.exists():
                            atomic_write(config_path, "{}\n")

            try:
                await asyncio.to_thread(_seed)
            except OSError:
                return web.json_response({}, headers={"ETag": strong_content_etag(b"")})
        try:
            raw = await asyncio.to_thread(config_path.read_bytes)
            headers = {"ETag": strong_content_etag(raw)}
            return web.json_response(json.loads(raw.decode("utf-8")), headers=headers)
        except (json.JSONDecodeError, UnicodeDecodeError, OSError) as exc:
            return web.json_response({"error": f"failed to read config: {exc}"}, status=500)

    # PUT — write config.
    # An app token was already scoped by token_auth's _enforce_app_scope (its own
    # app via _app_owns_path, a foreign app only with a manifest grant), so only a
    # dashboard subject (an empty or missing app claim) needs the owner check.
    if not request.get("app"):
        from kiro_crew.dashboard.handlers._shared import require_owner_dashboard_request

        denied = await require_owner_dashboard_request(request, "app_config_write")
        if denied is not None:
            return denied

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON", "code": "invalid_json"}, status=400)

    if not isinstance(body, dict):
        return web.json_response(
            {"error": "config must be a JSON object", "code": "body_not_object"}, status=400
        )

    if_match = request.headers.get("If-Match")
    content = json.dumps(body, indent=2) + "\n"

    def _write() -> bool:
        with platform_compat.open_lock_file(lock_path) as fd:
            with platform_compat.file_lock(fd, exclusive=True):
                if (
                    if_match is not None
                    and strong_content_etag(_read_config_bytes(config_path)) != if_match
                ):
                    return False
                atomic_write(config_path, content)
                return True

    try:
        written = await asyncio.to_thread(_write)
    except OSError as exc:
        return web.json_response({"error": f"failed to write config: {exc}"}, status=500)
    if not written:
        return web.json_response(
            {
                "error": "the app's config changed since it was read; nothing was written",
                "code": "config_changed",
            },
            status=412,
        )

    sel().log_api_access(
        caller="dashboard",
        operation="app_config_write",
        outcome="completed",
        resources=name,
    )
    return web.json_response({"ok": True, "name": name})
