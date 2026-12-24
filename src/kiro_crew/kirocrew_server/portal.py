"""The Kiro Crew Server's portal page.

The page is the Kiro Crew web app's second Vite entry, ``kirocrew-server.html``,
built into ``kiro_crew/static/dist`` beside the dashboard's own ``index.html``
and sharing its hashed ``/assets`` chunks. ``install`` answers ``/`` and every
portal address (:data:`SPA_PATHS`) with that page, and serves the build's
``/assets``, ``/fonts`` and icons. With no build on disk the page is a short
plain notice saying to build the frontend.

Build files are resolved per request inside the build directory, so a rebuild is
visible on the next load and no request path leaves the directory.
"""

from __future__ import annotations

from pathlib import Path, PureWindowsPath
from typing import Awaitable, Callable, Optional

from aiohttp import web

from kiro_crew.kirocrew_server.context import ServerContext

#: The web app's build output; ``static/dist`` is a link on a source checkout.
DIST_DIR = Path(__file__).resolve().parent.parent / "static" / "dist"
#: The portal's page in that build: the web app's second Vite entry.
ENTRY = "kirocrew-server.html"
#: The packaged product logo, the page's favicon.
LOGO_FILE = Path(__file__).resolve().parent.parent / "static" / "kirocrew-logo.png"

#: The addresses the portal page answers; the app routes among them in the
#: browser. ``{tail}`` addresses are the admin sections.
SPA_PATHS = (
    "/",
    "/sign-in",
    "/setup",
    "/set-password",
    "/keys",
    "/secrets",
    "/admin",
    "/admin/{tail:.+}",
)

#: The page, fonts and icons carry no content hash in their name, so a browser
#: revalidates every load and a deploy is visible on the next reload.
CACHE_CONTROL = "no-cache"
#: Build chunks carry a content hash in their name, so they never change.
IMMUTABLE = "public, max-age=31536000, immutable"

BUILD_MISSING_PAGE = (
    '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
    "<title>Kiro Crew Server</title></head><body>"
    "<h1>The portal is not built</h1>"
    "<p>This server serves the Kiro Crew web app's portal page, and no build of it "
    "was found. Build the frontend (<code>cd website &amp;&amp; npm run build</code>) "
    "or install a packaged release, then reload.</p>"
    "<p>The API at <code>/api/v1</code> works without it.</p></body></html>\n"
)


def resolve_build_file(dist_dir: Path, subdir: str, tail: str) -> Optional[Path]:
    """The file ``tail`` names under ``dist_dir/subdir``, or ``None``.

    Resolved per request, confined like aiohttp's static handler with
    ``follow_symlinks=False``: the resolved file must sit inside the resolved
    directory, so ``..`` and a link that points out of the build answer ``None``,
    and an absolute, drive or UNC tail is refused before any filesystem call.
    """
    if tail.startswith(("/", "\\")) or PureWindowsPath(tail).anchor:
        return None
    try:
        root = (dist_dir / subdir).resolve(strict=True)
        path = (root / tail).resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        return None
    if root not in path.parents or not path.is_file():
        return None
    return path


def page_policy() -> str:
    """The portal page's Content-Security-Policy.

    Scripts and connections stay same-origin with no inline script. Styles allow
    inline: the app's motion and overlay libraries set element styles and may
    insert a ``<style>`` element. Images allow ``blob:`` for pasted pictures.
    """
    return (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; "
        "frame-ancestors 'self'"
    )


def _page_handler(dist_dir: Path) -> Callable[[web.Request], Awaitable[web.Response]]:
    async def portal_page(_request: web.Request) -> web.Response:
        headers = {
            "Cache-Control": CACHE_CONTROL,
            "Content-Security-Policy": page_policy(),
            "X-Content-Type-Options": "nosniff",
        }
        entry = resolve_build_file(dist_dir, "", ENTRY)
        if entry is None:
            return web.Response(
                text=BUILD_MISSING_PAGE,
                content_type="text/html",
                charset="utf-8",
                headers=headers,
            )
        body = entry.read_text(encoding="utf-8")
        return web.Response(text=body, content_type="text/html", charset="utf-8", headers=headers)

    return portal_page


def _build_file_handler(
    dist_dir: Path, subdir: str, cache_control: str
) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    async def build_file(request: web.Request) -> web.StreamResponse:
        path = resolve_build_file(dist_dir, subdir, request.match_info["tail"])
        if path is None:
            raise web.HTTPNotFound()
        return web.FileResponse(
            path,
            headers={"Cache-Control": cache_control, "X-Content-Type-Options": "nosniff"},
        )

    return build_file


def _fixed_file_handler(
    path: Path, dist_dir: Optional[Path] = None
) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    async def fixed_file(_request: web.Request) -> web.StreamResponse:
        found = resolve_build_file(dist_dir, "", path.name) if dist_dir else path
        if found is None or not found.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(
            found, headers={"Cache-Control": CACHE_CONTROL, "X-Content-Type-Options": "nosniff"}
        )

    return fixed_file


def install(app: web.Application, _ctx: ServerContext, dist_dir: Path = DIST_DIR) -> None:
    """Serve the portal page at :data:`SPA_PATHS` and the build files it loads."""
    page = _page_handler(dist_dir)
    for path in SPA_PATHS:
        app.router.add_get(path, page)
    app.router.add_get("/assets/{tail:.+}", _build_file_handler(dist_dir, "assets", IMMUTABLE))
    app.router.add_get("/fonts/{tail:.+}", _build_file_handler(dist_dir, "fonts", CACHE_CONTROL))
    for icon in ("icon-192.png", "icon-512.png"):
        app.router.add_get("/" + icon, _fixed_file_handler(Path(icon), dist_dir))
    app.router.add_get("/logo.png", _fixed_file_handler(LOGO_FILE))
