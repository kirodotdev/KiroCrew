"""Serve model-authored HTML to a sandboxed iframe from a real URL.

Dashboard surfaces that render HTML the model wrote — saved artifacts
(``ArtifactBody``) and inline chat widgets (``WidgetFrame``) — may not hand the
frame a ``blob:`` URL built in the browser: that works in Chromium and
fails in some WebKit-based in-app browsers, which refuse the load outright
("invalid url or response") and can take the whole page down with it. ``srcdoc``
is not the way out either: a sandboxed ``srcdoc`` frame blank-renders on WebKit.
A plain ``https`` document is the only form observed to load everywhere.

An MCP App's document (``McpAppFrame``) is stashed here too, for a different
reason: an inline document would inherit the dashboard's own policy and URL, so
it is served under a header of its own (``McpAppPolicy``).

The bytes are already in the browser, so this is deliberately a STASH rather than
a per-source reader: the caller POSTs the html it already holds and gets back a
short-lived URL. One mechanism then covers both surfaces — and the inline-widget
case, whose bytes are not persisted anywhere and so have no other URL to give.

Security posture, mirroring the webapp-preview channel next door:

* The GET route is on the auth-middleware bypass list, and the **HMAC path token
  IS the credential**. It is bound to the requesting client address, because the
  token rides in the frame's own location where model-authored script can read
  it — an exfiltrated token is useless from another connection.
* ``Content-Security-Policy: sandbox`` makes the response an opaque origin
  **even when opened top-level**, so the URL existing on the dashboard's own
  origin does not turn model HTML into same-origin script. The sandbox flags
  match what the embedding iframes already grant, so nothing the frame could do
  before is newly permitted or newly denied. ``frame-ancestors`` on the same
  response is ``'self'`` plus the ancestors ``'self'`` cannot express — see
  ``origin.frame_ancestors_value`` for why both halves are load-bearing.
* Every authorization decision is SEL-audited, rejected probes included. The
  token itself is never logged.
* Entries expire, are capped in count and size, and are evicted oldest-first, so
  a long dashboard session cannot grow the stash without bound.
"""

from __future__ import annotations

import logging
import re
import secrets as _secrets
import threading
import time
from collections import OrderedDict
from typing import NamedTuple

from aiohttp import web

from kiro_crew.constants import ARTIFACT_MAX_CONTENT_BYTES
from kiro_crew.dashboard.instance_pane_body_redaction import SCAN_MAX_BYTES
from kiro_crew.dashboard.instance_pane_marker import relayed_by_pane
from kiro_crew.dashboard.origin import frame_ancestors_value
from kiro_crew.sel import sel

from .path_token import PathTokenSigner

logger = logging.getLogger(__name__)

#: Path prefix of the serving route. Mirrored in the auth middleware's bypass
#: list — the token is the credential, so a session cookie is not required (and a
#: sandboxed frame in some engines does not send one).
SANDBOX_DOC_PREFIX = "/sandbox-doc/"

#: Long enough for a frame to load and reload on a theme change, short enough
#: that a leaked URL is stale before it is useful.
_TOKEN_TTL_SECS = 900

#: Bounds on the stash. A widget is typically a few KB; the cap is generous
#: enough for a large artifact and small enough that the ceiling is bounded.
#:
#: ``_MAX_BYTES`` is the most ONE document may be. It is sized for the largest
#: artifact the store keeps (``ARTIFACT_MAX_CONTENT_BYTES``, 25 MiB) plus room for
#: what the host adds around it (theme, height reporter, link bridge: tens of KB),
#: the same margin ``artifact_download`` gives the HTML export. Anything the store
#: accepted therefore opens in the viewer. A composed document over it is refused
#: outright (413 ``too_large``), and a retry cannot change that, so the viewer
#: offers Download instead.
#:
#: ``_MAX_TOTAL_BYTES`` is the most ALL documents not yet served may be together.
#: Every MCP App mints here, and one can be several MB (the PDF viewer's is 4.3 MB),
#: so two apps mounting at once (two transcript rows in view, or side-panel app tabs)
#: would overflow one document's worth and refuse the second. ``_IN_FLIGHT_BUDGET``
#: is that budget: four large dashboard documents (a 3 MiB page and a 4 MiB data
#: island each). One maximum-size artifact fits beside it, and each document
#: leaves the stash when it is served.
_MAX_ENTRIES = 64
_MAX_BYTES = ARTIFACT_MAX_CONTENT_BYTES + 2 * 1024 * 1024
_IN_FLIGHT_BUDGET = 4 * 8 * 1024 * 1024
_MAX_TOTAL_BYTES = _IN_FLIGHT_BUDGET + _MAX_BYTES

#: Per-process, so tokens do not survive a restart. That is intentional: the
#: stash does not either, and the frame re-mints on mount.
# Its own signer, hence its own independent secret. See path_token for why a
# shared key across channels would be the wrong shape.
_signer = PathTokenSigner("sandbox-doc", _TOKEN_TTL_SECS)

_lock = threading.Lock()
#: doc id -> (expiry, utf-8 encoded document, MCP App policy or None). Ordered
#: so eviction is oldest-first.
#: Bytes, not str: encoding happens at the mint so serving cannot fail, and the
#: byte cap then measures what is actually held rather than a character count.
_stash: OrderedDict[str, tuple[float, bytes, McpAppPolicy | None]] = OrderedDict()


class McpAppPolicy(NamedTuple):
    """What an MCP App's inline frame grants that a plain stashed document does
    not: its declared connect and base-uri origins (`connectDomains`,
    `baseUriDomains`) and form submission (the frame's `allow-forms`, with
    `form-action 'none'` still binding every target)."""

    connect: tuple[str, ...]
    base_uri: tuple[str, ...]

    def size(self) -> int:
        return sum(len(s) for s in self.connect + self.base_uri)


#: A source an MCP App may name: an https origin with an optional `*.` wildcard
#: label and port, nothing else -- the grammar the MCP App frame's own CSP
#: admits (`sanitizeCspDomain`, lib/mcpAppSrcdoc.ts), so a token can never
#: close the directive or open another.
_APP_SOURCE_RE = re.compile(
    r"^https://(\*\.)?[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*(?::[0-9]{1,5})?",
    re.IGNORECASE | re.ASCII,
)
_MAX_APP_SOURCES = 32
#: A DNS name is at most 253 characters; scheme, wildcard and port add the rest.
_MAX_APP_SOURCE_CHARS = 300


#: How long a freshly minted document counts as IN FLIGHT and must not be
#: evicted to make room for a newer one. A frame issues its GET immediately
#: after the mint resolves, so this only has to cover that round trip.
_IN_FLIGHT_GRACE_SECS = 10


def _prune(now: float) -> bool:
    """Drop what is safe to drop; report whether the stash is inside its caps.

    Eviction never touches an entry that is still IN FLIGHT. An entry is removed
    when it is SERVED, so every live entry is one nobody has fetched yet, and
    dropping the oldest to make room for a newer one would silently invalidate a
    URL some frame is about to load — the mint succeeded, so the frontend has no
    failure to show and the frame just renders blank. That is reachable without
    an attacker: a gallery of image-bearing artifacts can push several MB of
    pending documents through here at once.

    So a caller that cannot be given room is REFUSED instead, which surfaces as
    a visible retry rather than a silent blank frame.
    """
    for doc_id in [k for k, (exp, _, _) in _stash.items() if exp < now]:
        _stash.pop(doc_id, None)

    def _evictable() -> str | None:
        for doc_id, (exp, _, _) in _stash.items():  # oldest first
            if (exp - _TOKEN_TTL_SECS) + _IN_FLIGHT_GRACE_SECS <= now:
                return doc_id
        return None

    def _over() -> bool:
        return (
            len(_stash) > _MAX_ENTRIES
            or sum(len(html) + (p.size() if p else 0) for _, html, p in _stash.values())
            > _MAX_TOTAL_BYTES
        )

    while _over():
        stale = _evictable()
        if stale is None:
            return False
        _stash.pop(stale, None)
    return True


def _audit(outcome: str, resources: str) -> None:
    """SEL-audit an authorization decision (sanitized: never the token)."""
    try:
        sel().log_api_access(
            caller="dashboard:sandbox-doc",
            operation="sandbox_doc.serve",
            outcome=outcome,
            source="dashboard",
            resources=resources[:512],
        )
    except Exception:  # pragma: no cover - auditing must never break serving
        logger.debug("sandbox-doc: audit failed", exc_info=True)


def _app_sources(value: object) -> tuple[str, ...] | None:
    """A validated, de-duplicated source list, or None when any entry fails."""
    if not isinstance(value, list) or len(value) > _MAX_APP_SOURCES:
        return None
    for item in value:
        if (
            not isinstance(item, str)
            or len(item) > _MAX_APP_SOURCE_CHARS
            or not _APP_SOURCE_RE.fullmatch(item)
        ):
            return None
    return tuple(dict.fromkeys(value))


#: The second policy a served MCP App carries, the cap on what its own frame grants:
#: the dashboard's CSP as an inline MCP App frame inherited it, without
#: ``frame-ancestors`` (the first policy names those) and with no loopback sources.
#: A copy, not a reading of ``server._BASE_CSP``: the dashboard's ``script-src`` no
#: longer allows inline script or any script host, and an app needs both for its
#: bridge guard, its own inline modules and the runtime it imports from esm.sh. The
#: app document is an opaque ``sandbox`` origin, so what it may run reaches no
#: dashboard document.
_MCP_APP_CAP_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval' https://cdn.tailwindcss.com "
    "https://cdn.jsdelivr.net https://cdnjs.cloudflare.com https://esm.sh; "
    "style-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://cdn.jsdelivr.net "
    "https://esm.sh; "
    "img-src 'self' data: blob: https:; "
    "font-src 'self' data: https://esm.sh; "
    "connect-src 'self' ws://localhost:* ws://127.0.0.1:* https://esm.sh; "
    "media-src 'self' blob:; "
    "worker-src 'self' blob:; "
    "frame-src 'self' blob: https://*.cloudfront.net; "
    "object-src 'none'; base-uri 'self'; form-action 'self'"
)


def _mcp_app_policy(value: object) -> McpAppPolicy | None:
    if not isinstance(value, dict) or set(value) - {"connect", "base_uri"}:
        return None
    connect = _app_sources(value.get("connect", []))
    base_uri = _app_sources(value.get("base_uri", []))
    if connect is None or base_uri is None:
        return None
    return McpAppPolicy(connect, base_uri)


async def api_stash_sandbox_doc(request: web.Request) -> web.Response:
    """``POST /api/sandbox-doc`` — stash html, return the URL a frame can load.

    Ordinary session auth applies here: this is the authenticated dashboard
    asking for a URL for bytes it already has.
    """
    try:
        body = await request.json()
    except web.HTTPRequestEntityTooLarge:
        # Past the app's client_max_size: the same document is refused on every
        # retry, so it is answered like any other oversize document.
        return web.json_response({"error": "document too large", "code": "too_large"}, status=413)
    except Exception:
        return web.json_response({"error": "invalid json", "code": "bad_body"}, status=400)
    html = body.get("html") if isinstance(body, dict) else None
    if not isinstance(html, str) or not html:
        return web.json_response({"error": "html required", "code": "bad_html"}, status=400)
    if len(html) > _MAX_BYTES:
        return web.json_response({"error": "document too large", "code": "too_large"}, status=413)

    # Encode HERE, not at serve time. A document carrying a lone surrogate is
    # representable in JSON and in a Python str but NOT in UTF-8, and encoding it
    # after the single-use pop would turn that into a 500 plus a document that
    # could never be fetched again. Rejecting at the mint is the honest place: the
    # caller still holds the bytes and gets a reason.
    try:
        raw = html.encode("utf-8")
    except UnicodeEncodeError:
        return web.json_response(
            {"error": "document is not encodable", "code": "bad_encoding"}, status=400
        )
    # A frame in a relayed pane fetches the document through the hub's doc relay,
    # which reads a text body whole to scan it and answers one past
    # SCAN_MAX_BYTES with a bare 502 inside the frame. Refuse it here instead, so
    # the viewer gets the too-large notice and its Download.
    if relayed_by_pane(request) and len(raw) > SCAN_MAX_BYTES:
        return web.json_response({"error": "document too large", "code": "too_large"}, status=413)

    # An MCP App keeps what its frame grants (see McpAppPolicy). A malformed
    # policy refuses the mint rather than being trimmed, so the caller learns its
    # policy did not hold.
    policy: McpAppPolicy | None = None
    if "mcp_app" in body:
        policy = _mcp_app_policy(body["mcp_app"])
        if policy is None:
            return web.json_response(
                {"error": "invalid mcp_app policy", "code": "bad_mcp_app_policy"}, status=400
            )
        if len(raw) + policy.size() > _MAX_BYTES:
            return web.json_response(
                {"error": "document too large", "code": "too_large"}, status=413
            )

    doc_id = _secrets.token_urlsafe(16)
    now = time.time()
    with _lock:
        _stash[doc_id] = (now + _TOKEN_TTL_SECS, raw, policy)
        if not _prune(now):
            # Everything in the stash is still in flight, so there is no room
            # that can be taken without invalidating a URL another frame is
            # about to load. Refusing here is the visible failure; evicting
            # would be a silent blank frame somewhere else on the page.
            _stash.pop(doc_id, None)
            return web.json_response(
                {"error": "too many documents in flight", "code": "stash_full"},
                status=503,
            )
    token = _signer.mint(doc_id, request.remote or "")
    return web.json_response({"url": f"{SANDBOX_DOC_PREFIX}{doc_id}/{token}"})


#: What a refused address answers with. It is drawn inside a card, a widget or an
#: artifact until the frame has a new address, so it says nothing and paints
#: nothing. Not empty: Chromium puts an error page of its own over an empty 404.
_GONE_PAGE = "<!doctype html><title></title>"


def _gone() -> web.HTTPNotFound:
    """The one answer for every address that opens nothing."""
    return web.HTTPNotFound(
        text=_GONE_PAGE, content_type="text/html", headers={"Cache-Control": "no-store"}
    )


async def serve_sandbox_doc(request: web.Request) -> web.Response:
    """``GET /sandbox-doc/{doc_id}/{token}`` — the document itself, ONCE.

    Auth = the HMAC path token (this route is on the middleware bypass list).
    Fails closed as 404 for every invalid condition, so the route is not an
    oracle for which ids exist.

    **Single use.** The entry is popped before the body is written, so a URL that
    leaks is already spent: the frame it was minted for consumed it. This is the
    load-bearing control rather than the client binding below, because
    ``request.remote`` is the PROXY's address whenever the dashboard is reached
    through one (a tunnel, a reverse proxy), and every client then shares it — the
    binding is worth nothing in exactly the deployments where a URL is most
    reachable. The binding stays as a second, cheap layer for the direct case.

    The cost is that a frame the BROWSER reloads on its own (rather than a page
    reload, which remounts the app and mints again) finds its document spent and
    gets this blank 404 inside the frame. The parent cannot read the GET: the
    document is served with an opaque origin. Every visible frame that runs
    script detects it anyway: its document carries a host script that answers a ping
    the parent sends on every frame ``load``, and a load with no answer before
    a deadline makes the frame mint a new URL (``useFrameAliveRecovery``). A
    frame that grants no script (the command-center session card) cannot
    answer, so a spent URL there still needs a page reload.
    """
    doc_id = request.match_info.get("doc_id", "")
    token = request.match_info.get("token", "")
    client = request.remote or ""
    if not _signer.verify(token, doc_id, client):
        _audit("denied", doc_id[:8])
        raise _gone()
    now = time.time()
    with _lock:
        entry = _stash.pop(doc_id, None)
        if entry is not None and entry[0] < now:
            entry = None
    if entry is None:
        _audit("denied", doc_id[:8])
        raise _gone()
    _audit("allowed", doc_id[:8])

    # Already bytes: the encode happens at MINT time, so serving cannot raise.
    # Encoding here instead would let a document carrying a lone surrogate
    # (JSON accepts "\ud800", Python holds it in a str, UTF-8 cannot represent it)
    # pop the entry and THEN raise — a 500 for the frame and a document lost to
    # the single-use pop, with no way to ask for it again.
    resp = web.Response(body=entry[1], content_type="text/html", charset="utf-8")
    # Serving from a real URL must not raise the trust level. `sandbox` gives the
    # document an opaque origin even opened top-level, and the flags are exactly
    # those the embedding frames grant — no more: `allow-scripts`, the
    # `AGENT_PAGE_SANDBOX` grant in `website/src/lib/widgetSrcdoc.ts`. No
    # `allow-popups`: links in these documents open through the host's link
    # bridge (`useFrameLinkBridge`), which opens one only on a real click, so the
    # document never opens a window of its own. `allow-forms` is not granted either: no
    # embedding frame allows it, so including it here would let a document opened
    # top-level submit forms that the same document cannot submit inside the frame.
    #
    # The fetch directives close the CONNECT-class channels a model-authored
    # document could use to send what it holds to another host: `connect-src`
    # (fetch, XHR, WebSocket, EventSource, sendBeacon, <a ping>), plus
    # `object-src` (plugins), `base-uri` (re-pointing relative URLs) and
    # `form-action`. Shipped callers already wrap their html in a `<meta>` CSP
    # that blocks these (lib/widgetSrcdoc.ts, dashboardDocument.ts), so this
    # header changes nothing they render; it makes the property hold for any
    # document minted here, meta or not, except an MCP App minted with its own
    # policy (below), which gets what its inline frame gets and no more. A meta
    # policy can only add restrictions on top of this header, never lift them.
    #
    # This is NOT complete exfiltration protection. `default-src` is deliberately
    # unset, so script/style/img/font/frame/media requests to another host stay
    # as the document's own meta CSP decides (widgets load CDN libraries that
    # way), and CSP does not govern in-frame navigation (`location`) or WebRTC.
    #
    # `frame-ancestors` is `'self'` PLUS the ancestors `'self'` cannot express.
    # `'self'` is resolved by the browser against the frame's real URL, so it stays
    # correct behind a TLS-terminating tunnel that rewrites Host — a server-derived
    # origin does not, and naming one instead blanked every frame on that path. But
    # `'self'` alone is not enough either: the directive is matched against EVERY
    # ancestor, and the Instances embed nests a remote dashboard inside the local one,
    # so a widget three levels down has a grandparent on another origin.
    # `_extra_frame_ancestors` supplies that parent from a validly-signed token claim;
    # it is imported here rather than at module scope because `server` imports this
    # handler to register its routes.
    from kiro_crew.dashboard.server import _extra_frame_ancestors

    # An MCP App keeps its own frame's grants (validated at the mint); any
    # other document reaches nothing and has no base and no forms.
    app = entry[2]
    sandbox_flags = "allow-scripts allow-forms" if app else "allow-scripts"
    connect_sources = (" ".join(app.connect) if app else "") or "'none'"
    base_sources = " ".join(("'self'", *app.base_uri)) if app else "'none'"
    policy = (
        f"sandbox {sandbox_flags}; "
        f"connect-src {connect_sources}; "
        f"object-src 'none'; base-uri {base_sources}; form-action 'none'; "
        f"frame-ancestors {frame_ancestors_value(_extra_frame_ancestors(request, request.app))}"
    )
    # Two policies are enforced together and the stricter wins per directive, so an
    # MCP App's declared origins are capped by _MCP_APP_CAP_POLICY, as they were
    # when the app ran inline under the dashboard's own policy.
    if app:
        policy += ", " + _MCP_APP_CAP_POLICY
    resp.headers["Content-Security-Policy"] = policy
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


def register_sandbox_doc_routes(app: web.Application) -> None:
    app.router.add_post("/api/sandbox-doc", api_stash_sandbox_doc)
    app.router.add_get(
        SANDBOX_DOC_PREFIX + "{doc_id}/{token}",
        serve_sandbox_doc,
    )
