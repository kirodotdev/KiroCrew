"""The files a dashboard page is made of, and what it reads before anybody signs in.

The page shell, the logo, the files at the build's root (the service worker, the manifest,
the icons) and ``/api/theme/boot``. The hashed build files are
``server_runtime/static_assets.py``.

Served through :mod:`kiro_crew.dashboard.handlers.core`, which callers and tests import and
patch; this module never imports it, and the handlers package only for a logo of the
person's own, so it can answer before that is loaded.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from aiohttp import web

from kiro_crew import served_dist
from kiro_crew.config.loader import KiroCrewConfig
from kiro_crew.dashboard.dist_file_response import DistFileResponse
from kiro_crew.dashboard.inline_script_hashes import INLINE_SCRIPT_HASHES, inline_script_hashes
from kiro_crew.dashboard.urls import DASHBOARD_HTML_NOT_FOUND_MARKER
from kiro_crew.edition_locks import preview_on
from kiro_crew.executors import discovery_executor

_STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
_DIST_DIR = served_dist.dist_dir()
_DIST_INDEX = _DIST_DIR / "index.html"
# mtime-keyed cache of the SPA shell HTML.  Each request stat()s _DIST_INDEX
# (cheap) and re-reads the file only when its mtime_ns differs from the cached
# key, so a Vite rebuild that rewrites index.html (new hashed asset refs) is
# picked up on the very next request WITHOUT a gateway restart — the cache
# never pins a pre-rebuild shell.  A missing-then-present bundle also self-heals
# because a FileNotFoundError is never cached.  The stat replaces a full
# read_text of the bundle on the hot path, which is the win.
# SECURITY CONTRACT: the cached value must stay ``None`` or equal the static,
# secret-free bundle — never inject per-request/dynamic data.  Pinned by
# test_served_shell_is_auth_independent.
_INDEX_HTML_CACHE: tuple[int, str] | None = None


# Static, secret-free fallback served when the dashboard's static bundle cannot
# be read. Most commonly this is a stale install after an update: the
# long-running gateway process keeps executing the old install path (it does
# not hot-swap to the freshly-installed version), where index.html is gone.
# It can also mean the web assets were never built (dev / first-run).
# MUST stay static and secret-free -- index() serves it
# UNAUTHENTICATED on the cold-start path (see the SECURITY CONTRACT on index());
# no server/user/session state may be injected.
#
# The marker phrase embedded in the fallback body is defined in
# `kiro_crew.dashboard.urls` (imported above) so out-of-process probes (e.g.
# `kirocrew token`'s stale-dashboard warning) can detect that the gateway is
# serving the fallback without importing this module or duplicating the wording.
_DASHBOARD_HTML_NOT_FOUND = (
    f"<h1>{DASHBOARD_HTML_NOT_FOUND_MARKER}</h1>"
    "<p>The gateway is running but could not read the dashboard's"
    " static files.</p>"
    "<p>This most commonly happens after an update leaves a stale install:"
    " the long-running gateway keeps executing the old install path and"
    " cannot read the dashboard bundle (the process does not hot-swap to the"
    " newly-installed version). It can also mean the web assets were never"
    " built (dev / first-run) &mdash; build the frontend and stage it into"
    " the package before starting the gateway.</p>"
    "<p><strong>Try restarting Kiro Crew.</strong> The exact restart step"
    " depends on your environment: if you installed it as a service use"
    " <code>kirocrew restart</code> (systemd / launchd); otherwise"
    " stop the running <code>kirocrew gateway</code> process and start it"
    " again.</p>"
)


def _page_names() -> Any:
    """Where the static folder and the config class are read from: the handlers package,
    where tests replace them, once something has loaded it, else this module."""
    return sys.modules.get("kiro_crew.dashboard.handlers", sys.modules[__name__])


def _resolve_index_html() -> str:
    """Return the SPA shell HTML, using the mtime-keyed cache.

    Runs entirely in a worker thread (see ``index``): performs the blocking
    ``stat()`` and, only on first load or after a rebuild changed the mtime, the
    blocking ``read_text()``. A ``FileNotFoundError`` returns the static fallback
    and is never cached, so a transiently-absent dist self-heals on the next
    request (e.g. after a dev build). SECURITY CONTRACT: the cached value is
    solely the on-disk bundle — never per-request/dynamic data.
    """
    global _INDEX_HTML_CACHE
    try:
        mtime = _DIST_INDEX.stat().st_mtime_ns
        cached = _INDEX_HTML_CACHE
        if cached is not None and cached[0] == mtime:
            return cached[1]
        html = _DIST_INDEX.read_text(encoding="utf-8")
        _INDEX_HTML_CACHE = (mtime, html)
        return html
    except FileNotFoundError:
        return _DASHBOARD_HTML_NOT_FOUND


async def index(request: web.Request) -> web.Response:
    """Serve the React dashboard SPA shell (``static/dist/index.html``).

    When the built SPA bundle is absent/unreadable, serve the static
    ``_DASHBOARD_HTML_NOT_FOUND`` guidance page (restart/rebuild instructions).
    The React SPA is the only shell; there is no server-rendered HTML fallback,
    which would ship an incomplete ``esc()`` and a permissive inline-script
    surface.

    SECURITY CONTRACT — DO NOT inject server/user/session state into this
    response. The auth middleware serves this handler UNAUTHENTICATED on the
    cold-start path (no/expired token, GET/HEAD), including to remote clients
    in non-local mode, so the SPA can boot and self-refresh. That bypass is
    only safe while the body is a static, secret-free bundle. Inlining
    bootstrap JSON, feature flags, a username, or any per-request state here
    would leak it across the auth boundary. Keep dynamic data behind gated
    ``/api/*`` routes. Pinned by test_served_shell_is_auth_independent.
    """
    # Resolve the shell entirely off the event loop: the stat() + conditional
    # read_text() are the only blocking calls, and even a bare stat() can stall
    # the loop on slow/network-backed storage. Route through the dedicated
    # discovery_executor rather than the shared default thread pool: index() is
    # served UNAUTHENTICATED on the cold-start path, so a remote SPA GET flood on
    # slow storage must not be able to saturate the pool other gateway work
    # (DNS, etc.) depends on. The mtime cache still serves repeat requests
    # without a read.
    loop = asyncio.get_running_loop()
    html, hashes = await loop.run_in_executor(discovery_executor(), _resolve_shell)
    resp = web.Response(text=html, content_type="text/html")
    # The policy names the shell's inline scripts by hash, computed from this text.
    resp[INLINE_SCRIPT_HASHES] = hashes
    return resp


def _resolve_shell() -> tuple[str, tuple[str, ...]]:
    """The shell HTML and the hashes of its inline scripts (cached per text)."""
    html = _resolve_index_html()
    return html, inline_script_hashes(html)


async def logo(request: web.Request) -> web.StreamResponse:
    """Serve the logo — prefer custom avatar from config, fall back to default."""
    cfg = _page_names().KiroCrewConfig.load()
    if cfg.dashboard.avatar:
        # deferred: the checks a person's own picture needs load most of the gateway.
        import kiro_crew.dashboard.handlers as _h
        from kiro_crew.hooks import validate_file_path

        if _h.is_sensitive_path(cfg.dashboard.avatar):
            return web.Response(status=404)
        validated = validate_file_path(cfg.dashboard.avatar)
        # Two ifs, not `validated and await ...`: mypy infers the right operand of
        # `and` in the left operand's type (str | None), which rejects is_file's bool.
        if validated:
            if await asyncio.to_thread(Path(validated).is_file):
                return DistFileResponse(Path(validated))
    # The DEFAULT logo is channel-aware: nightly builds serve the night-sky
    # variant so the whole in-app surface -- sidebar logo, browser favicon,
    # and native-notification avatar all resolve through /logo.png -- matches
    # the nightly app's Dock/tray identity. Stamp check mirrors the desktop
    # shell's channelForVersion ("-nightly." marks nightly); a user-configured
    # avatar above always wins over channel branding.
    from kiro_crew import __version__

    names = ["kirocrew-logo.png"]
    if "-nightly." in __version__:
        names.insert(0, "kirocrew-logo-nightly.png")
    for name in names:
        path = _page_names()._STATIC_DIR / name
        if await asyncio.to_thread(path.is_file):
            return DistFileResponse(path)
    return web.Response(status=404)


def _theme_payload(cfg: KiroCrewConfig) -> dict[str, object]:
    """Workspace display preferences shared by the boot + config endpoints.

    One builder for all four response sites so a newly-added preference cannot
    be surfaced by some of them and silently omitted by the rest.
    """
    return {
        "mode": cfg.dashboard.theme_mode or "",
        "schedule_light": cfg.dashboard.theme_schedule_light or "",
        "schedule_dark": cfg.dashboard.theme_schedule_dark or "",
        "color": cfg.dashboard.theme_color or "",
        "language": cfg.dashboard.language or "",
        "translucent_panels": cfg.dashboard.translucent_panels or "",
        "onboarded": cfg.dashboard.onboarded,
        "import_onboarded": cfg.dashboard.import_onboarded,
        "crewmates_onboarded": cfg.dashboard.crewmates_onboarded,
        # On, the dashboard ends first run without its screens.
        "first_run_cards": preview_on("first_run_cards", cfg),
    }


async def api_theme_boot(request: web.Request) -> web.Response:
    """GET /api/theme/boot — workspace display config for frontend boot.

    Unauthenticated (same boundary as /api/health) so the SPA can read the
    workspace theme and UI language before the token flow completes. Contains
    no secrets — only workspace-level display preferences and onboarding flags.
    """
    # Off the loop: the payload reads config files and the policy profiles.
    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    return web.json_response(await asyncio.to_thread(_theme_payload, cfg))


async def pwa_file(request: web.Request) -> web.StreamResponse:
    """Serve PWA root files (manifest, service worker, icons) from dist/."""
    name = request.match_info["name"]
    path = _DIST_DIR / name
    # Resolve both sides so a symlinked _DIST_DIR (dev-backend.sh points it
    # at KiroCrewWebsite/dist) still passes the traversal guard.
    if (
        await asyncio.to_thread(path.is_file)
        and await asyncio.to_thread(_DIST_DIR.resolve)
        in (await asyncio.to_thread(path.resolve)).parents
    ):
        return DistFileResponse(path)
    raise web.HTTPNotFound()
