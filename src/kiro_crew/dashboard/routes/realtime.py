"""Route registration for websocket, status/system, capability inventory, suggestions and tips.

One contiguous slice of the dashboard's route table, kept in its original
order. aiohttp resolves routes in REGISTRATION order, and several routes here
rely on a literal path being registered before a pattern that would otherwise
swallow it, so neither the lines within this function nor the order in which
``server.start_dashboard`` calls the registrars may be rearranged.
"""

from __future__ import annotations

from aiohttp import web

from kiro_crew.dashboard import handlers, milestones_api, ws
from kiro_crew.feature_videos import (
    api_feature_videos_feedback,
    api_feature_videos_library,
    api_feature_videos_status,
)
from kiro_crew.feature_videos_cache import (
    api_feature_video_file,
    api_feature_videos_fetch_all,
)
from kiro_crew.suggestions import api_suggestions
from kiro_crew.tips import (
    api_tips_all,
    api_tips_exploratory,
    api_tips_feedback,
    api_tips_next,
    api_tips_status,
)


def register(app: web.Application) -> None:
    """Register the realtime routes on *app*."""
    app.router.add_get("/", handlers.index)
    app.router.add_get("/logo.png", handlers.logo)
    # A long tail of clients (bookmark managers, in-app browsers, uptime
    # monitors) never parse <link rel="icon"> and fetch /favicon.ico directly.
    # Without this route the request falls through to the SPA fallback and
    # returns 200 text/html, which fails image decoding downstream.
    app.router.add_get("/favicon.ico", handlers.logo)
    app.router.add_get(
        "/{name:manifest\\.json|sw\\.js|icon-\\d+\\.png|pcm-worklet\\.js}", handlers.pwa_file
    )

    # WebSocket (multiplexed real-time events)
    app.router.add_get("/api/ws", ws.api_ws)

    # Status / system
    app.router.add_get("/api/status", handlers.api_status)
    app.router.add_get("/api/system", handlers.api_system)
    app.router.add_get("/api/system/session-storage", handlers.api_session_storage)
    # The inventory list and its per-row detail. Registered before the {uid} route
    # so the literal path cannot be swallowed by the pattern.
    app.router.add_get("/api/system/session-storage/sessions", handlers.api_session_inventory)
    app.router.add_get(
        "/api/system/session-storage/sessions/{uid}", handlers.api_session_inventory_detail
    )
    app.router.add_post("/api/system/session-storage/trash", handlers.api_session_inventory_trash)
    app.router.add_post("/api/system/session-storage/cleanup", handlers.api_session_storage_cleanup)
    app.router.add_post("/api/system/session-storage/restore", handlers.api_session_storage_restore)
    app.router.add_post("/api/system/session-storage/empty", handlers.api_session_storage_empty)
    # Progress for the empty above. A GET on the same path, because it reports on
    # exactly the operation that POST starts.
    app.router.add_get(
        "/api/system/session-storage/empty", handlers.api_session_storage_empty_status
    )
    app.router.add_get("/api/system/leaked-runtimes", handlers.api_leaked_runtimes)
    app.router.add_post("/api/system/leaked-runtimes/reclaim", handlers.api_leaked_runtimes_reclaim)
    app.router.add_get("/api/stream", handlers.api_stream)
    app.router.add_get("/api/sso-ttl", handlers.api_sso_ttl)
    app.router.add_get("/api/dashboard/branding", handlers.api_branding)
    app.router.add_get("/api/health", handlers.api_health)
    # Authenticated, NOT a probe path: the version-equality gate for remote
    # execution reads it over an instance tunnel with the dashboard cookie.
    app.router.add_get("/api/version", handlers.api_version)
    app.router.add_get("/api/live", handlers.api_live)
    app.router.add_get("/api/ready", handlers.api_ready)
    app.router.add_get("/api/theme/boot", handlers.api_theme_boot)
    app.router.add_get("/api/admin/compliance/yolo-status", handlers.api_compliance_yolo_status)
    app.router.add_get(
        "/api/kiro-prerequisite",
        handlers.api_kiro_prerequisite_status,
    )
    # POST, not a flag on the status GET: csrf_middleware skips check_origin for
    # safe methods and sel_audit_middleware logs only mutating ones, so a spec
    # rewrite reached from the GET would be cross-site triggerable and unaudited.
    app.router.add_post(
        "/api/kiro-prerequisite/repair-specs",
        handlers.api_kiro_prerequisite_repair_specs,
    )
    # POST for the same reason as repair-specs above: it spawns `kiro-cli update`
    # on the host, so it must be origin-checked and audited.
    app.router.add_post(
        "/api/kiro-prerequisite/update-cli",
        handlers.api_kiro_prerequisite_update_cli,
    )

    # KAS-mode interactive login (no kiro-cli): status is a read; the device-code
    # begin/poll/logout mutations are POSTs so they stay origin-checked and audited.
    # The kas_login module (and the auth subsystem behind it) is imported on the
    # FIRST request, never at boot — route registration must add no gateway-boot
    # work for a subsystem most launches never touch. Python caches the module
    # after that first import, so the per-request cost is a dict lookup.
    def _lazy_kas(handler_name: str, module_name: str = "kas_login"):
        async def _dispatch(request):
            import importlib

            module = importlib.import_module(f"kiro_crew.dashboard.handlers.{module_name}")
            return await getattr(module, handler_name)(request)

        return _dispatch

    app.router.add_get("/api/kas-login", _lazy_kas("api_kas_login_status"))
    # A read like the status above, and behind the same dashboard auth: which stored
    # sign-in sessions run as (Kiro Crew's own, or kiro-cli's).
    app.router.add_get(
        "/api/kas-login/sources", _lazy_kas("api_kas_login_sources", "kas_login_sources")
    )
    app.router.add_post("/api/kas-login/device", _lazy_kas("api_kas_login_begin_device"))
    app.router.add_post("/api/kas-login/loopback", _lazy_kas("api_kas_login_begin_loopback"))
    app.router.add_post("/api/kas-login/profiles", _lazy_kas("api_kas_login_begin_profile_choice"))
    app.router.add_post("/api/kas-login/poll", _lazy_kas("api_kas_login_poll"))
    app.router.add_post("/api/kas-login/cancel", _lazy_kas("api_kas_login_cancel"))
    app.router.add_post("/api/kas-login/logout", _lazy_kas("api_kas_login_logout"))
    # Copy kiro-cli's sign-in into Kiro Crew's, once, on the machine owner's press.
    app.router.add_post(
        "/api/kas-login/kiro-cli", _lazy_kas("api_kas_login_kiro_cli", "kas_login_kiro_cli")
    )
    # Save or remove the KIRO_API_KEY the built-in engine signs in with.
    app.router.add_post("/api/kas-login/api-key", _lazy_kas("api_kas_api_key_save", "kas_api_key"))
    app.router.add_post(
        "/api/kas-login/api-key/remove", _lazy_kas("api_kas_api_key_remove", "kas_api_key")
    )

    # Kiro Crew's own KAS engine bundle (agent.kas_bundle). Lazy for the same
    # boot-path reason as kas_login above.
    def _lazy_kas_bundle(handler_name: str):
        async def _dispatch(request):
            from kiro_crew.dashboard.handlers import kas_bundle

            return await getattr(kas_bundle, handler_name)(request)

        return _dispatch

    app.router.add_get("/api/kas-bundle", _lazy_kas_bundle("api_kas_bundle_status"))
    app.router.add_post("/api/kas-bundle/install", _lazy_kas_bundle("api_kas_bundle_install"))
    app.router.add_post(
        "/api/kas-bundle/kiro-cli-notice/dismiss",
        _lazy_kas_bundle("api_kiro_cli_removed_notice_dismiss"),
    )
    app.router.add_get("/api/governance/channels", handlers.api_governance_channels)

    # Suggestions (pre-computed contextual prompts)
    app.router.add_get("/api/suggestions", api_suggestions)

    # Tips (feature discovery)
    app.router.add_get("/api/tips/next", api_tips_next)
    app.router.add_get("/api/tips/status", api_tips_status)
    app.router.add_get("/api/tips/all", api_tips_all)
    app.router.add_get("/api/tips/exploratory", api_tips_exploratory)
    app.router.add_post("/api/tips/feedback", api_tips_feedback)

    # Feature videos (feature-intro clips, sibling of tips above)
    app.router.add_get("/api/feature-videos/library", api_feature_videos_library)
    app.router.add_get("/api/feature-videos/status", api_feature_videos_status)
    app.router.add_post("/api/feature-videos/feedback", api_feature_videos_feedback)
    app.router.add_post("/api/feature-videos/fetch-all", api_feature_videos_fetch_all)
    # The cached-clip reader. A dynamic route rather than ``add_static``: the tree
    # is in the user's data home, so this serves one validated file per request
    # and never a directory listing (``feature_videos_cache``).
    app.router.add_get("/feature-videos/{release}/{name}", api_feature_video_file)

    # Milestones (new-feature and usage milestones, same auth as feature videos)
    milestones_api.register(app)
