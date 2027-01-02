"""App frames: the one sandboxed document model every frame-backed contribution point uses.

A point that draws app UI beside the conversation (``contributes.linkPreviews``,
``contributes.messageActions``)
never runs app code in the dashboard's document. It runs in an iframe that is
``sandbox="allow-scripts"`` with no ``allow-same-origin``, so its origin is opaque:
it cannot read the dashboard's DOM, its cookies or its token, and the dashboard
talks to it only through ``postMessage``. This module serves that frame for every
point, keyed per ``(point, id)``:

``point``
    A registered point name, the manifest key under ``contributes``
    (``linkPreviews``). Registered with :func:`register_frame_point`.
``id``
    The entry's own ``id`` under that key, a storage-safe slug
    (``[a-z][a-z0-9_-]{0,63}``).

Routes:

``POST /api/apps/{name}/frames/{point}/{id}``
    Dashboard sessions only (an app token, an internal caller or a link token is
    refused). Returns the URL of the frame document and the frame's capability: a
    credential that reaches the app's own backend routes and nothing else. With
    ``?frame=<frame id>`` it renews that frame's capability.

``GET /app-frame/{name}/{point}/{id}/{frame_id}/{token}``
    The frame document. On the auth middleware's bypass list because a sandboxed
    frame does not reliably send the session cookie; the HMAC path token is the
    credential. The response's own ``Content-Security-Policy: sandbox
    allow-scripts`` makes it an opaque origin even when opened top-level.

``/app-frame-fetch/{name}/{path}``
    ``ctx.fetch`` from inside the frame. Authenticated by the capability in the
    ``X-KiroCrew-Capability`` header, never by a cookie. It reaches exactly the
    app's own backend: the process backend through the same signed reverse proxy
    as ``/apps/{name}/api/``, or the routes the app registered through
    ``backend.routes``. Core routes under ``/api/apps/{name}/`` (config, update,
    enable, ...) are not reachable. CORS answers only the opaque ``null`` origin,
    without credentials.

Each frame has its own id. Both its tokens are bound to the app, the requesting
client address, that frame id, the point and the point id, are short-lived, and are
per-process: a restart invalidates them and the dashboard mints again. The
capability is read by the fetch route alone; no other route, and not the auth
middleware, accepts it. The mint, the frame and every fetch resolve ``(point, id)``
through the point's resolver, which says whether the entry is still enabled and
granted, so a revoked entry gets no frame, no renewal and no fetch.

The frame document is a shared runtime (``_RUNTIME``: the config island, the
sub-path mount, the capability and its renewal, ``ctx.fetch``, the module load, the
shared messages and the link bridge), the shared invocation contract
(``_INVOCATION``, for click-driven points) and the point's own script, which
defines ``POINT``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets as _secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from aiohttp import web

from kiro_crew.apps.link_preview_grants import link_preview_grant_row
from kiro_crew.apps.manager import get_app_manifest, is_app_enabled, resolve_mcp_backend_url
from kiro_crew.apps.message_action_grants import approved_message_action
from kiro_crew.sel import sel

if TYPE_CHECKING:
    from kiro_crew.dashboard.handlers.path_token import PathTokenSigner

logger = logging.getLogger("kiro_crew.apps.routes")

#: Route prefixes. Mirrored in ``dashboard/token_auth_paths.py`` (auth bypass, SPA
#: exclusion) and, for the fetch route, in the CSRF exemption.
FRAME_PREFIX = "/app-frame/"
FETCH_PREFIX = "/app-frame-fetch/"
#: The header the frame's ``ctx.fetch`` sends its capability in.
CAPABILITY_HEADER = "X-KiroCrew-Capability"

#: A point name: the manifest key under ``contributes`` (lower camel case).
POINT_RE = re.compile(r"^[a-z][A-Za-z]{0,31}$")
#: A point entry's id: the storage-safe slug every point's manifest entry uses.
POINT_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")

#: Long enough to load and reload the frame, short enough that a copied URL is stale.
_FRAME_TTL_SECS = 900
#: Short-lived: the dashboard renews it at half this while the frame lives
#: (``appFrame/sandboxFrame.ts``), and the frame asks again on a refusal.
_CAPABILITY_TTL_SECS = 900
#: Each frame gets its own id, and both its tokens are bound to it.
_FRAME_ID_RE = re.compile(r"^[A-Za-z0-9_-]{12,32}$")

#: ``(entry, process_backed, app name)``: the ESM module relative to the app's
#: ``ui/``, whether ``ctx.fetch`` goes through the process-backend proxy, and the
#: installed manifest's own name.
FrameEntry = tuple[str, bool, str]
#: ``resolve(app_name, point_id)``: the served entry of an enabled, granted point
#: entry, or None. Called on every mint, frame and fetch, off the event loop.
Resolver = Callable[[str, str], "FrameEntry | None"]
#: ``admit(app_name, point_id, query)``: whether THIS mint's request (its query
#: parameters, e.g. the role and format of the one act it is for) is within the
#: live grant. Called on every mint, off the event loop, after ``resolve`` found
#: the entry; a point without one admits every mint its resolver serves.
Admit = Callable[[str, str, Mapping[str, str]], bool]


@dataclass(frozen=True)
class FramePoint:
    """One registered frame-backed point."""

    name: str
    resolve: Resolver
    #: JavaScript that defines ``const POINT = { ctx, accepts, missing, message }``.
    script: str
    admit: Admit | None = None


_POINTS: dict[str, FramePoint] = {}
_signers: dict[str, PathTokenSigner] = {}


def register_frame_point(
    name: str, resolve: Resolver, script: str, admit: Admit | None = None
) -> None:
    """Register a point's resolver, frame script and optional per-mint admission.

    Registering a name again replaces it.
    """
    if not POINT_RE.fullmatch(name):
        raise ValueError(f"not a point name: {name!r}")
    _POINTS[name] = FramePoint(name=name, resolve=resolve, script=script, admit=admit)


def _point_admits(name: str, point: str, point_id: str, query: Mapping[str, str]) -> bool:
    registered = _POINTS.get(point)
    if registered is None or registered.admit is None:
        return True
    return registered.admit(name, point_id, query)


def registered_frame_points() -> tuple[str, ...]:
    return tuple(_POINTS)


def _signer(kind: str) -> PathTokenSigner:
    # Imported here: path_token reaches dashboard.token_auth, which this package's
    # manager imports, so a module-level import would form a cycle.
    from kiro_crew.dashboard.handlers.path_token import PathTokenSigner

    signer = _signers.get(kind)
    if signer is None:
        ttl = _FRAME_TTL_SECS if kind == "frame" else _CAPABILITY_TTL_SECS
        signer = _signers[kind] = PathTokenSigner(f"app-frame-{kind}", ttl)
    return signer


def _audit(operation: str, outcome: str, name: str, error: str = "", point: str = "") -> None:
    """SEL-audit an authorization decision. Never the token."""
    try:
        sel().log_api_access(
            caller=f"app:{name}",
            operation=operation,
            outcome=outcome,
            source="app_frame",
            resources=f"{name}:{point}" if point else name,
            error=error,
        )
    except Exception:
        logger.debug("app-frame: audit failed", exc_info=True)


def clean_entry(raw: str) -> str | None:
    """A manifest ``entry`` as served, or None when it could leave ``ui/``."""
    entry = raw.removeprefix("./")
    if not entry or ".." in entry or entry.startswith("/"):
        return None
    return entry


def process_backed(manifest: object) -> bool:
    """Whether ``ctx.fetch`` for this app goes through the process-backend proxy.

    True when the gateway proxy can reach a backend for it: a spawned
    ``backend.entryPoint`` or a self-managed loopback ``mcpServers`` URL, the same
    two shapes the proxy resolves and the app secret is issued for.
    """
    backend = getattr(manifest, "backend", None)
    return bool(getattr(backend, "entryPoint", "")) or (
        resolve_mcp_backend_url(getattr(manifest, "mcpServers", {})) is not None
    )


def _point_entry(name: str, point: str, point_id: str) -> FrameEntry | None:
    """The served entry of *name*'s ``(point, id)``, or None when it is not granted."""
    if not POINT_RE.fullmatch(point) or not POINT_ID_RE.fullmatch(point_id):
        return None
    registered = _POINTS.get(point)
    if registered is None:
        return None
    return registered.resolve(name, point_id)


def _point_key(point: str, point_id: str) -> str:
    return f"{point}/{point_id}"


# ---------------------------------------------------------------------------
# Mint
# ---------------------------------------------------------------------------


def _mint_frame_token(
    request: web.Request, name: str, client: str, frame_id: str, point: str, point_id: str
) -> str:
    """``<parent port>-<signed token>``: the frame's path credential.

    The frame document is fetched without a cookie (the iframe is credentialless
    and the route is on the auth bypass), so it cannot find the embedding parent
    dashboard the way a dashboard page does. The mint can: it runs on the person's
    session, whose validated ``embed_parent_port`` claim names that parent. The
    port is bound into the signature, so the frame request can trust it; ``0`` means
    the dashboard is not embedded.
    """
    from kiro_crew.dashboard.server import _embed_parent_port

    port = _embed_parent_port(request, request.app) or 0
    signed = _signer("frame").mint(name, client, frame_id, str(port), point, point_id)
    return f"{port}-{signed}"


def _frame_token_parent(
    token: str, name: str, client: str, frame_id: str, point: str, point_id: str
) -> int | None:
    """The parent port a valid frame token was minted with (``0``: none), else ``None``."""
    port_s, sep, signed = token.partition("-")
    if not sep or not port_s.isdigit() or len(port_s) > 5:
        return None
    if not _signer("frame").verify(signed, name, client, frame_id, port_s, point, point_id):
        return None
    return int(port_s)


async def handle_app_frame_mint(request: web.Request) -> web.Response:
    """``POST /api/apps/{name}/frames/{point}/{id}`` — the frame URL and its capability."""
    name = request.match_info["name"]
    point = request.match_info["point"]
    point_id = request.match_info["point_id"]
    key = _point_key(point, point_id)
    # A person's dashboard session, not an app, an agent or a one-time link: the
    # capability acts for the person viewing the frame.
    if (
        request.get("is_dashboard_user") is not True
        or request.get("app")
        or request.get("internal_auth") is True
    ):
        _audit("app_frame_mint", "denied", name, "not a dashboard session", key)
        return web.json_response(
            {"code": "dashboard_session_required", "error": "dashboard session required"},
            status=403,
        )
    found = await asyncio.to_thread(_point_entry, name, point, point_id)
    if found is None:
        _audit("app_frame_mint", "denied", name, "point not enabled or not granted", key)
        return web.json_response(
            {"code": "no_app_frame", "error": f"app {name!r} has no enabled {key!r} frame"},
            status=404,
        )
    # The act this mint is for, checked against the live grant: a tab holding an
    # older grant cannot mint for a reach the owner has since taken back.
    query = {k: v for k, v in request.query.items() if k != "frame"}
    if not await asyncio.to_thread(_point_admits, name, point, point_id, query):
        _audit("app_frame_mint", "denied", name, "request outside the live grant", key)
        return web.json_response(
            {"code": "not_granted", "error": f"app {name!r} is not approved for this request"},
            status=403,
        )
    client = request.remote or ""
    # A renewal names the frame it is for, so the new capability is that frame's.
    frame_id = request.query.get("frame", "")
    if not _FRAME_ID_RE.fullmatch(frame_id):
        frame_id = _secrets.token_urlsafe(12)
    renewal = bool(request.query.get("frame"))
    if not _FRAME_ID_RE.fullmatch(frame_id):
        frame_id = _secrets.token_urlsafe(12)
        renewal = False
    _audit("app_frame_mint", "granted", name, point=key)
    token = _mint_frame_token(request, name, client, frame_id, point, point_id)
    capability = _signer("fetch").mint(name, client, frame_id, point, point_id)
    body: dict[str, object] = {
        "frame": f"{FRAME_PREFIX}{name}/{point}/{point_id}/{frame_id}/{token}",
        "frameId": frame_id,
        "capability": f"{frame_id}~{point}~{point_id}~{capability}",
        "ttl": _CAPABILITY_TTL_SECS,
    }
    if not renewal:
        # The frame document itself, for the dashboard to set as the frame's
        # ``srcdoc``. A sandboxed frame's own requests carry no cookie, so behind an
        # authenticating reverse proxy in front of the dashboard a frame that loads
        # `/app-frame/...` by URL gets the proxy's login answer instead. This
        # response is the dashboard's own request, made on the person's session
        # after the same checks the frame route makes (resolved, granted, admitted).
        registered = _POINTS[point]
        body["document"] = _frame_html(
            found[2], found[0], _secrets.token_urlsafe(18), registered.script, srcdoc=True
        )
    return web.json_response(body, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------------------
# Frame document
# ---------------------------------------------------------------------------

# The frame's runtime, shared by every point. Not a security boundary: the app's
# own code runs beside it and could post anything. The dashboard checks every
# message (`website/src/appFrame/`).
_RUNTIME = r"""
const P = window.parent;
const CFG = JSON.parse(document.getElementById('frame-config').textContent);
// A srcdoc document (the dashboard set it from the mint): no URL of its own, and its
// network goes through the dashboard (`relay`), which holds the page's cookies.
const SRCDOC = CFG.srcdoc === true;
const ENTRY_PATH = CFG.entry;
const FETCH_PATH = CFG.fetchBase;
// Behind a reverse proxy at a sub-path the gateway never sees the mount, but this
// document's own URL carries it: prefix the module and fetch paths with it. A
// srcdoc document is told the dashboard's mount in `init`.
let MOUNT = SRCDOC ? '' : location.pathname.slice(0, Math.max(0, location.pathname.indexOf('/app-frame/')));
const setMount = (m) => { MOUNT = m; CFG.entry = MOUNT + ENTRY_PATH; CFG.fetchBase = MOUNT + FETCH_PATH; };
setMount(MOUNT);
const BASE_HREF = SRCDOC ? 'https://frame.invalid/' : location.href;
const TAG = 'kirocrew-app-frame';
let cap = null;
let handler = null;
let renewWaiters = [];
let RELAY = null;
// True once this frame's own requests are known to be refused (its module import
// was): from then on its fetches go through the dashboard too.
let VIA_RELAY = SRCDOC;
const send = (type, data) => { try { P.postMessage(Object.assign({ [TAG]: 1, type }, data || {}), '*'); } catch (_) {} };

// The relay: one request the dashboard makes on this frame's behalf, exactly as the
// frame would have made it (path, method, headers, body). The dashboard checks the
// path is this app's own and answers with what a CORS read would have exposed.
let relaySeq = 0;
const relayWaits = new Map();
async function relayBody(b, headers) {
  if (b === undefined || b === null) return null;
  if (typeof b === 'string') { if (!headers.has('content-type')) headers.set('content-type', 'text/plain;charset=UTF-8'); return b; }
  // Every other body (FormData, Blob, URLSearchParams, a buffer or view) through the
  // platform's own serialization, so a multipart body keeps its generated boundary.
  const r = new Request('https://frame.invalid/', { method: 'POST', body: b });
  const type = r.headers.get('content-type');
  if (type && !headers.has('content-type')) headers.set('content-type', type);
  return await r.arrayBuffer();
}
const aborted = () => new DOMException('The operation was aborted.', 'AbortError');
async function relayFetch(path, init) {
  init = init || {};
  const signal = init.signal;
  if (signal && signal.aborted) throw aborted();
  const h = new Headers(init.headers || {});
  const body = await relayBody(init.body, h);
  // An abort while the body was read cancels before anything is sent.
  if (signal && signal.aborted) throw aborted();
  const headers = [];
  h.forEach((v, k) => headers.push([k, v]));
  return new Promise((resolve, reject) => {
    relaySeq += 1;
    const id = relaySeq;
    const w = { resolve, reject, controller: null, signal };
    relayWaits.set(id, w);
    if (signal) {
      signal.addEventListener('abort', () => {
        if (!relayWaits.has(id)) return;
        relayWaits.delete(id);
        send('relay.abort', { nonce: RELAY, id });
        if (w.controller) { try { w.controller.error(aborted()); } catch (_) {} } else reject(aborted());
      }, { once: true });
    }
    const msg = { [TAG]: 1, type: 'relay', nonce: RELAY, id, path, method: String(init.method || 'GET').toUpperCase(), headers, body };
    try { P.postMessage(msg, '*', body instanceof ArrayBuffer ? [body] : []); } catch (err) { relayWaits.delete(id); reject(err); }
  });
}
// The answer streams: `relay.response` (status and headers) resolves the fetch at
// once, then `relay.chunk`s feed its body until `relay.end` or `relay.error`, so a
// long-lived response (an event stream) reaches the frame as it arrives.
function relayAnswer(m) {
  const w = relayWaits.get(m.id);
  if (!w) return;
  if (m.type === 'relay.chunk') {
    if (w.controller && m.chunk instanceof ArrayBuffer) { try { w.controller.enqueue(new Uint8Array(m.chunk)); } catch (_) {} }
    return;
  }
  if (m.type === 'relay.end' || m.type === 'relay.error') {
    relayWaits.delete(m.id);
    if (w.controller) {
      try { if (m.type === 'relay.end') w.controller.close(); else w.controller.error(new TypeError('Failed to fetch')); } catch (_) {}
    }
    return;
  }
  // A refusal, a network error, or a response CORS would not have let this frame read.
  if (m.ok !== true) { relayWaits.delete(m.id); w.reject(new TypeError('Failed to fetch')); return; }
  const status = Number(m.status);
  const nullBody = status === 204 || status === 205 || status === 304;
  const init = { status, statusText: String(m.statusText || ''), headers: Array.isArray(m.headers) ? m.headers : [] };
  try {
    if (nullBody) { relayWaits.delete(m.id); send('relay.abort', { nonce: RELAY, id: m.id }); w.resolve(new Response(null, init)); return; }
    const id = m.id;
    const stream = new ReadableStream({
      start(controller) { w.controller = controller; },
      cancel() { if (relayWaits.delete(id)) send('relay.abort', { nonce: RELAY, id }); },
    });
    w.resolve(new Response(stream, init));
  } catch (err) { relayWaits.delete(m.id); w.reject(err); }
}

// The registration contract: a module that cannot be imported by URL (behind an
// authenticating reverse proxy the frame's own request for it is refused) runs as an
// inline module in this document and hands over its entry with
// `globalThis.kirocrew.register(activate)`: the same function it exports. Read only while
// that inline module evaluates, so a module imported by URL that also registers is
// activated once, through its `activate` export.
let registered = null;
let accepting = false;
globalThis.kirocrew = Object.freeze({
  register(entry) {
    if (!accepting || registered !== null) return;
    if (typeof entry === 'function') registered = entry;
  },
});
async function loadInline() {
  const res = await relayFetch(ENTRY_PATH, { method: 'GET' });
  if (!res.ok) throw new Error('module not served (' + res.status + ')');
  const code = await res.text();
  // A fixed name and suffix: the text run inline is then the module's bytes plus a
  // constant, so the gateway can publish its hash (`INLINE_MODULE_SUFFIX`).
  const done = '__kirocrewModuleDone';
  return new Promise((resolve, reject) => {
    const s = document.createElement('script');
    const cleanup = () => { accepting = false; window.removeEventListener('error', onError); window.removeEventListener('securitypolicyviolation', onBlocked); try { delete globalThis[done]; } catch (_) {} };
    const onError = (e) => { cleanup(); reject(e.error || new Error(String(e.message || 'module error'))); };
    // The page's policy names this module's hash only from the page load after the
    // app last changed; a page loaded before that blocks it, and a reload fixes it.
    // Blocked, the module never runs, so without this the load would wait forever.
    const onBlocked = (e) => {
      if (e.target !== s || e.disposition !== 'enforce') return;
      cleanup();
      reject(new Error('module blocked by the page policy; reload the page'));
    };
    globalThis[done] = () => { cleanup(); resolve(registered); };
    window.addEventListener('error', onError);
    window.addEventListener('securitypolicyviolation', onBlocked);
    accepting = true;
    s.type = 'module';
    s.nonce = CFG.nonce;
    s.textContent = code + '\n;globalThis.__kirocrewModuleDone();\n';
    document.head.appendChild(s);
  });
}

function relativeOnly(rel) {
  return !(/^[a-z][a-z0-9+.-]*:/i.test(rel) || rel.startsWith('/') || rel.includes('\\'));
}
function renew() {
  return new Promise((done) => {
    renewWaiters.push(done);
    send('capabilityExpired');
    setTimeout(done, 5000);
  });
}
async function capFetch(path, init) {
  const rel = String(path || '');
  if (!relativeOnly(rel)) throw new Error('[app-frame] ' + CFG.app + ': path must be relative to the app routes');
  const url = new URL(rel, new URL(CFG.fetchBase, BASE_HREF));
  if (!url.pathname.startsWith(CFG.fetchBase)) throw new Error('[app-frame] ' + CFG.app + ': path leaves the app routes');
  const go = () => {
    const headers = new Headers((init && init.headers) || {});
    if (cap) headers.set('X-KiroCrew-Capability', cap);
    // srcdoc: the same request, made by the dashboard (the path without its mount).
    if (VIA_RELAY) return relayFetch(url.pathname.slice(MOUNT.length) + url.search, Object.assign({}, init || {}, { headers }));
    return fetch(url.pathname + url.search, Object.assign({}, init || {}, { headers, credentials: 'omit', mode: 'cors' }));
  };
  // A refused capability arrives as a network error: the refusal carries no CORS
  // headers. Renew once and try again.
  try {
    const res = await go();
    if (res.status !== 401) return res;
  } catch (_) {}
  await renew();
  return go();
}
const clampNum = (n) => (Number.isFinite(n) ? n : 0);
function call(name, ...args) {
  if (!handler || typeof handler[name] !== 'function') return;
  try { handler[name](...args); } catch (err) { console.error('[app-frame] ' + CFG.app + ':', err); }
}
async function start() {
  try {
    let mod = null;
    let loadErr = null;
    try { mod = await import(CFG.entry); } catch (err) { loadErr = err; }
    let entry;
    if (mod) {
      if (typeof mod.activate !== 'function') throw new Error('module exports no activate(ctx)');
      entry = mod.activate;
    } else if (RELAY) {
      // The module request was refused (an authenticating reverse proxy answers the
      // frame's own, cookieless request with its login page): fetch the source
      // through the dashboard and run it here, for a module that registers.
      VIA_RELAY = true;
      entry = await loadInline();
      if (!entry) throw loadErr || new Error('module did not register');
    } else {
      throw loadErr;
    }
    const h = typeof entry === 'function' ? entry(POINT.ctx) : entry;
    if (!POINT.accepts(h)) throw new Error(POINT.missing);
    handler = h;
    send('ready');
  } catch (err) {
    console.error('[app-frame] ' + CFG.app + ' failed to load:', err);
    send('failed', { message: String((err && err.message) || err).slice(0, 200) });
  }
}
let started = false;
window.addEventListener('message', (e) => {
  if (e.source !== P) return;
  const m = e.data;
  if (!m || typeof m !== 'object' || m[TAG] !== 1) return;
  switch (m.type) {
    case 'init':
      if (started) return;
      started = true;
      cap = typeof m.capability === 'string' ? m.capability : null;
      CFG.theme = m.theme === 'dark' ? 'dark' : 'light';
      RELAY = typeof m.relay === 'string' ? m.relay : null;
      if (SRCDOC) {
        setMount(typeof m.base === 'string' && /^(\/[A-Za-z0-9._~-]+)*$/.test(m.base) ? m.base : '');
      }
      start();
      return;
    case 'relay.response': case 'relay.chunk': case 'relay.end': case 'relay.error': relayAnswer(m); return;
    case 'capability':
      cap = typeof m.capability === 'string' ? m.capability : null;
      renewWaiters.splice(0).forEach((done) => done());
      return;
    case 'theme': CFG.theme = m.theme === 'dark' ? 'dark' : 'light'; call('theme', CFG.theme); return;
    case 'dispose': call('dispose'); handler = null; return;
    case 'invoke.cancel':
      if (typeof m.invocationId !== 'string') return;
      abortInvocation(m.invocationId);
      call('cancel', m.invocationId, String(m.reason || 'other'));
      return;
    case 'result.ack': settleOffer(m, { ok: true }); return;
    case 'result.error': settleOffer(m, { ok: false, code: String(m.code || 'error') }); return;
    default: POINT.message(m);
  }
});
// Keys the dashboard would see if the frame were its own element.
window.addEventListener('keydown', (e) => { if (e.key === 'Escape') send('escape'); });
// Links leave through the dashboard's link bridge: this frame may not open a window.
const input = () => { try { P.postMessage({ type: 'kirocrew-dashboard:input' }, '*'); } catch (_) {} };
['keydown', 'mousedown', 'pointerdown', 'pointerup', 'touchend'].forEach((t) => window.addEventListener(t, input, { capture: true, passive: true }));
function webUrl(raw) {
  try { const u = new URL(String(raw || ''), location.href); return u.protocol === 'http:' || u.protocol === 'https:' ? u.href : null; } catch (_) { return null; }
}
// Bubble phase on the window, after every handler of the frame: a click the app
// handled itself (in-frame navigation, a nested card) is left alone.
const onLink = (e) => {
  if (e.defaultPrevented) return;
  if (e.type === 'auxclick' && e.button !== 1) return;
  if (e.type === 'click' && e.button !== 0) return;
  const path = e.composedPath();
  const a = path.find((n) => n && n.nodeType === 1 && n.localName === 'a' && n.hasAttribute('href'));
  if (!a) return;
  const raw = a.getAttribute('href') || '';
  if (raw.startsWith('#')) return;
  e.preventDefault();
  const url = webUrl(new URL(raw, a.baseURI || location.href).href);
  if (!url) return;
  // tab: a middle or modified click asks for a new tab, so the dashboard does not
  // open one of its own pages in place for it (as the widget shim marks it).
  const m = { type: 'kirocrew-dashboard:open', url };
  if (e.type === 'auxclick' || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) m.tab = true;
  try { P.postMessage(m, '*'); } catch (_) {}
};
window.addEventListener('click', onLink);
window.addEventListener('auxclick', onLink);
window.open = (raw) => { const url = webUrl(raw); if (url) { try { P.postMessage({ type: 'kirocrew-dashboard:open', url }, '*'); } catch (_) {} } return null; };
// The gateway's document is running: the dashboard keeps this frame on its URL.
send('boot');
"""

# The invocation contract, for a point whose work starts with one user act. The host
# mints `invocationId` and sends it in the point's own invoke message; the point
# script hands its handler `invocationControls(invocationId)`, which is null for an
# id that is malformed or was already used, so one id starts one invocation. Every
# control is frozen to that id, so a late call from an earlier invocation names the
# earlier id and the host refuses it. `signal` aborts on the host's `invoke.cancel`,
# before the handler's `cancel` is called. Each offer carries a rising `seq` and resolves on the
# host's `result.ack` / `result.error` for that seq (handled in `_RUNTIME`); the
# host sends `invoke.cancel` when the invocation ends without a result. Host side:
# `website/src/appFrame/invocation.ts`.
_INVOCATION = r"""
let offerSeq = 0;
const pendingOffers = new Map();
function settleOffer(m, outcome) {
  const done = pendingOffers.get(m.seq);
  if (!done) return;
  pendingOffers.delete(m.seq);
  done(outcome);
}
const INVOCATION_ID = /^[A-Za-z0-9_-]{8,64}$/;
const usedInvocations = new Set();
const invocationAborts = new Map();
function abortInvocation(invocationId) {
  const ac = invocationAborts.get(invocationId);
  if (!ac) return;
  invocationAborts.delete(invocationId);
  ac.abort();
}
function invocationControls(invocationId) {
  if (typeof invocationId !== 'string' || !INVOCATION_ID.test(invocationId) || usedInvocations.has(invocationId)) return null;
  usedInvocations.add(invocationId);
  const ac = new AbortController();
  invocationAborts.set(invocationId, ac);
  const offer = (kind, value) => new Promise((done) => {
    offerSeq += 1;
    pendingOffers.set(offerSeq, done);
    send('result.offer', { invocationId, seq: offerSeq, kind, value: String(value == null ? '' : value) });
  });
  return Object.freeze({
    invocationId,
    signal: ac.signal,
    offerCopy: (text) => offer('copy', text),
    offerOpen: (url) => offer('open', url),
    offerInsert: (text) => offer('insert', text),
    resize: (size) => send('invocation.resize', { invocationId, width: clampNum(size && size.width), height: clampNum(size && size.height) }),
    close: () => send('invocation.close', { invocationId }),
    error: (message) => send('invocation.error', { invocationId, message: String(message == null ? '' : message).slice(0, 200) }),
  });
}
"""


#: Stands for the dashboard's own origin in a ``srcdoc`` frame document's policy. The
#: dashboard replaces it with ``location.origin`` before it sets ``srcdoc``
#: (``website/src/appFrame/sandboxFrame.ts``): a srcdoc document is an opaque
#: origin with no URL of its own, so ``'self'`` there would match nothing.
SRCDOC_SELF = "__kirocrew_frame_self__"

#: What the runtime appends to an app module it runs inline (the relay fallback,
#: ``loadInline`` in :data:`_RUNTIME`, which spells the same text). Fixed, so the
#: script the browser runs is a function of the module's bytes alone and its hash can
#: be published (``apps/frame_script_hashes.py``).
INLINE_MODULE_SUFFIX = "\n;globalThis.__kirocrewModuleDone();\n"


def frame_module_text(script: str) -> str:
    """The text of a frame document's nonce'd module for a point's *script*."""
    return f"{_RUNTIME}{_INVOCATION}{script}"


def inline_module_text(code: str) -> str:
    """The text of the inline module the runtime makes from an app module's *code*."""
    return code + INLINE_MODULE_SUFFIX


def _frame_html(name: str, entry: str, nonce: str, script: str, *, srcdoc: bool = False) -> str:
    config: dict[str, object] = {
        "app": name,
        "entry": f"/apps/{name}/ui/{entry}",
        "fetchBase": f"{FETCH_PREFIX}{name}/",
        "theme": "light",
    }
    head_policy = ""
    if srcdoc:
        # The document the dashboard sets as the frame's ``srcdoc``. It has no
        # response headers, so its policy travels as a <meta>: the same directives
        # as `frame_csp` (sandboxing comes from the iframe's own attribute).
        config["srcdoc"] = True
        head_policy = (
            f'<meta http-equiv="Content-Security-Policy" content="{frame_meta_csp(nonce)}">'
        )
    # Any document may run its module inline (the relay fallback), with this nonce.
    config["nonce"] = nonce
    # ``</`` cannot appear inside the JSON island: a `<` is always escaped.
    island = json.dumps(config).replace("<", "\\u003c")
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        f"{head_policy}"
        '<meta name="referrer" content="no-referrer">'
        "<style>html,body{margin:0;padding:0;background:transparent;}</style>"
        f'<script type="application/json" id="frame-config">{island}</script>'
        f'<script type="module" nonce="{nonce}">{frame_module_text(script)}</script>'
        "</head><body></body></html>"
    )


def frame_meta_csp(nonce: str) -> str:
    """`frame_csp` as a srcdoc document's ``<meta>`` policy.

    The same fetch directives, with ``'self'`` as :data:`SRCDOC_SELF` (the
    dashboard's origin, which is the frame URL's origin today). ``sandbox`` and
    ``frame-ancestors`` are left out: a ``<meta>`` policy cannot carry them, the
    iframe's ``sandbox`` attribute is the boundary, and the dashboard builds the
    document itself, so there is no framing to restrict.
    """
    kept = [
        d.strip()
        for d in frame_csp(nonce, "'none'").split(";")
        if d.strip() and d.split()[0] not in ("sandbox", "frame-ancestors")
    ]
    return "; ".join(kept).replace("'self'", SRCDOC_SELF)


def frame_csp(nonce: str, frame_ancestors: str) -> str:
    """The frame document's policy. ``sandbox allow-scripts`` is the boundary.

    ``sandbox`` with ``allow-scripts`` and nothing else gives the document an opaque
    origin wherever it is opened, which is what keeps it from the dashboard's DOM,
    cookies and storage. The fetch directives keep the app's own code on its own
    module (``script-src 'self'`` plus the bootstrap's nonce) and its network on the
    gateway (``connect-src 'self'``); ``'self'`` is resolved by the browser against
    the frame's real URL, so it stays right behind a tunnel that rewrites Host.
    Images may come from any https host, as a card shows avatars and icons.
    """
    return (
        "sandbox allow-scripts; "
        "default-src 'none'; "
        f"script-src 'self' 'nonce-{nonce}'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' https: data: blob:; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "media-src 'none'; worker-src 'none'; frame-src 'none'; child-src 'none'; "
        "manifest-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'; "
        f"frame-ancestors {frame_ancestors}"
    )


async def handle_app_frame(request: web.Request) -> web.Response:
    """``GET /app-frame/{name}/{point}/{id}/{frame_id}/{token}`` — the frame document."""
    name = request.match_info.get("name", "")
    point = request.match_info.get("point", "")
    point_id = request.match_info.get("point_id", "")
    frame_id = request.match_info.get("frame_id", "")
    token = request.match_info.get("token", "")
    key = _point_key(point, point_id)
    registered = _POINTS.get(point)
    parent = (
        _frame_token_parent(token, name, request.remote or "", frame_id, point, point_id)
        if registered is not None
        and _FRAME_ID_RE.fullmatch(frame_id)
        and POINT_ID_RE.fullmatch(point_id)
        else None
    )
    if parent is None or registered is None:
        _audit("app_frame", "denied", name, "bad frame token", key)
        raise web.HTTPNotFound()
    found = await asyncio.to_thread(_point_entry, name, point, point_id)
    if found is None:
        _audit("app_frame", "denied", name, "point not enabled or not granted", key)
        raise web.HTTPNotFound()
    _audit("app_frame", "granted", name, point=key)
    from kiro_crew.dashboard.origin import frame_ancestors_value
    from kiro_crew.dashboard.server import parent_port_frame_ancestors

    nonce = _secrets.token_urlsafe(18)
    resp = web.Response(
        text=_frame_html(found[2], found[0], nonce, registered.script),
        content_type="text/html",
        charset="utf-8",
    )
    # The embedding parent (an Instances embed) comes from the signed token, not
    # from a cookie this credentialless request never carries.
    resp.headers["Content-Security-Policy"] = frame_csp(
        nonce, frame_ancestors_value(parent_port_frame_ancestors(parent) if parent else [])
    )
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------

#: Request headers the frame may send. ``content-type`` covers JSON bodies.
_CORS_ALLOW_HEADERS = f"content-type, {CAPABILITY_HEADER.lower()}"
_FETCH_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_CORS_ALLOW_METHODS = ", ".join(sorted(_FETCH_METHODS))
#: Marks a request whose response carries the frame's CORS headers: a preflight,
#: or a request whose capability verified. A refusal carries none.
_CORS_KEY = "app_frame_cors"


def _capability_point(capability: str, name: str, client: str) -> tuple[str, str] | None:
    """``(point, id)`` of a ``<frame id>~<point>~<id>~<token>`` minted for this app and client."""
    if len(capability) > 300:
        return None
    parts = capability.split("~")
    if len(parts) != 4:
        return None
    frame_id, point, point_id, token = parts
    if (
        not _FRAME_ID_RE.fullmatch(frame_id)
        or not POINT_RE.fullmatch(point)
        or not POINT_ID_RE.fullmatch(point_id)
        or not token
    ):
        return None
    if not _signer("fetch").verify(token, name, client, frame_id, point, point_id):
        return None
    return point, point_id


def _capability_ok(capability: str, name: str, client: str) -> bool:
    """Whether the capability was minted for this app, client, frame and point entry."""
    return _capability_point(capability, name, client) is not None


def _cors_headers() -> dict[str, str]:
    # The opaque origin of a sandboxed frame serializes as "null". Credentials are
    # never allowed: the capability header is the only credential this route reads.
    return {
        "Access-Control-Allow-Origin": "null",
        "Access-Control-Allow-Methods": _CORS_ALLOW_METHODS,
        "Access-Control-Allow-Headers": _CORS_ALLOW_HEADERS,
        "Access-Control-Max-Age": "600",
        "Vary": "Origin",
    }


async def add_app_frame_cors(request: web.Request, response: web.StreamResponse) -> None:
    """``on_response_prepare`` hook: CORS headers on every answer of the fetch route.

    A hook rather than headers on each response, because the proxied response is
    prepared inside the reverse proxy. Only a preflight (which carries no credential
    by design and returns no data) and a request whose capability verified get them,
    so the opaque origin can read nothing without a valid capability. A refusal is
    therefore an opaque network error to the frame, which renews and retries once.
    """
    if request.get(_CORS_KEY) is True:
        for key, value in _cors_headers().items():
            response.headers[key] = value
    # An app's backend never sets the dashboard's cookies. The fetch route reaches
    # it with the frame's capability, and the dashboard may relay that request with
    # the page's own credentials (`appFrame/frameRelay.ts`), so a `Set-Cookie` here
    # would land on the dashboard's origin (overwrite or expire its session), and a
    # `Clear-Site-Data` would wipe its cookies and storage.
    # The proxy already drops them from a process backend's answer; this also covers
    # an app's registered routes, which the fetch route dispatches without the proxy.
    if request.path.startswith(FETCH_PREFIX):
        # Through the route facade, the one import path of the proxy.
        from kiro_crew.apps import routes as _routes

        for header in _routes.APP_RESPONSE_HEADERS_DROPPED:
            response.headers.popall(header, None)


def _unauthorized(name: str, why: str, point: str = "") -> web.Response:
    _audit("app_frame_fetch", "denied", name, why, point)
    return web.json_response({"code": "capability_invalid", "error": why}, status=401)


async def handle_app_frame_fetch(request: web.Request) -> web.StreamResponse:
    """``/app-frame-fetch/{name}/{path}`` — the frame's ``ctx.fetch``."""
    name = request.match_info.get("name", "")
    path = request.match_info.get("path", "")
    if request.method == "OPTIONS":
        request[_CORS_KEY] = True
        # A preflight carries no credential by design; it grants nothing by itself.
        return web.Response(status=204)
    if request.method not in _FETCH_METHODS:
        return web.json_response(
            {"code": "method_not_allowed", "error": "method not allowed"}, status=405
        )
    if ".." in path or path.startswith("/") or "\\" in path:
        return web.json_response({"code": "invalid_path", "error": "invalid path"}, status=400)
    capability = request.headers.get(CAPABILITY_HEADER, "")
    bound = _capability_point(capability, name, request.remote or "") if capability else None
    if bound is None:
        return _unauthorized(name, "missing or invalid capability")
    key = _point_key(*bound)
    found = await asyncio.to_thread(_point_entry, name, *bound)
    from kiro_crew.apps.boot_start import is_starting, start_or_refuse

    if found is not None and is_starting(name, backend=found[1]):
        # An app starts after a gateway start when it is first used. Resolved again after
        # the wait: the app can be disabled, or the point's grant revoked, meanwhile.
        starting = await start_or_refuse(name, backend=found[1])
        if starting is not None:
            request[_CORS_KEY] = True
            return starting
        found = await asyncio.to_thread(_point_entry, name, *bound)
    if found is None:
        return _unauthorized(name, "point not enabled or not granted", key)
    _audit("app_frame_fetch", "granted", name, point=key)
    request[_CORS_KEY] = True
    # The app's own identity, as an app token would carry: the proxy's cross-app
    # guard and its principal claim read it.
    request["app"] = name
    if found[1]:
        # Through the route facade, the one import path of the proxy.
        from kiro_crew.apps import routes as _routes

        return await _routes.handle_app_api_proxy(request)
    from kiro_crew.apps.hooks_integration import get_route_registry

    registry = get_route_registry()
    if registry is None:
        return web.json_response({"code": "not_found", "error": "not found"}, status=404)
    # Only the routes the app registered: the registry's own dispatch, never the
    # router, so a core route under /api/apps/<name>/ cannot match.
    request.match_info["app_name"] = name
    return await registry.dispatch(request)


def register_app_frame_routes(app: web.Application) -> None:
    """Register the mint, the frame document, the fetch route and its CORS hook."""
    app.router.add_post("/api/apps/{name}/frames/{point}/{point_id}", handle_app_frame_mint)
    app.router.add_get(
        FRAME_PREFIX + "{name}/{point}/{point_id}/{frame_id}/{token}", handle_app_frame
    )
    app.router.add_route("*", FETCH_PREFIX + "{name}/{path:.*}", handle_app_frame_fetch)
    if add_app_frame_cors not in app.on_response_prepare:
        app.on_response_prepare.append(add_app_frame_cors)


# ---------------------------------------------------------------------------
# Point: linkPreviews
# ---------------------------------------------------------------------------


def _provider_entry(name: str, provider_id: str | None = None) -> FrameEntry | None:
    """The link-preview provider's served entry, for an enabled app that declares one.

    The name is the manifest's own, so what the frame document embeds comes from the
    installed app, never from the request path. With *provider_id*, the provider's
    own id must match. None when there is no such provider, or no host and no text
    pattern of it is approved.
    """
    if not is_app_enabled(name):
        return None
    manifest = get_app_manifest(name)
    if manifest is None or not manifest.contributes.linkPreviews:
        return None
    provider = manifest.contributes.linkPreviews[0]
    if provider_id is not None and provider.id != provider_id:
        return None
    entry = clean_entry(provider.entry)
    if entry is None or manifest.name != name:
        return None
    # Revoked or never approved: no host and no text pattern the owner approved.
    grant = link_preview_grant_row(name, manifest).get("linkPreviewGrant") or {}
    if not grant.get("hosts") and not grant.get("textPatterns"):
        return None
    return entry, process_backed(manifest), manifest.name


def _resolve_link_preview(name: str, provider_id: str) -> FrameEntry | None:
    # Through the module global, so a test that stands in for `_provider_entry` is
    # what every route reads.
    return _provider_entry(name, provider_id)


# A link-preview card. Card controls belong to one show: each carries that show's
# invocation, fixed when it is made, so a slow completion for an earlier hover
# names the earlier show and the dashboard drops it. Its show/card messages are the
# point's own (`website/src/linkPreview/linkPreviewProtocol.ts`), not the shared
# invocation contract.
_LINK_PREVIEW_POINT = r"""
function cardControls(invocation) {
  return Object.freeze({
    open: () => send('open', { invocation }),
    close: () => send('close', { invocation }),
    resize: (size) => send('resize', { invocation, width: clampNum(size && size.width), height: clampNum(size && size.height) }),
    pin: (pinned) => send('pin', { invocation, pinned: pinned === true }),
    dragBy: (dx, dy) => send('drag', { invocation, dx: clampNum(dx), dy: clampNum(dy) }),
    dock: (edge) => send('dock', { invocation, edge: edge === 'left' || edge === 'right' ? edge : null }),
  });
}
const ctx = {
  appName: CFG.app,
  theme: () => CFG.theme,
  fetch: capFetch,
  setTextPatternsOff: (ids) => send('textPatternsOff', { ids: Array.isArray(ids) ? ids.map(String).slice(0, 64) : [] }),
  // Overlay mode: the frame covers the viewport, clipped to these rects.
  setRegions: (rects) => send('regions', {
    rects: (Array.isArray(rects) ? rects : []).slice(0, 32).map((r) => ({
      left: clampNum(r && r.left), top: clampNum(r && r.top), width: clampNum(r && r.width), height: clampNum(r && r.height),
    })),
  }),
};
const POINT = {
  ctx,
  accepts: (p) => !!p && typeof p.show === 'function',
  missing: 'activate(ctx) returned no provider',
  message(m) {
    switch (m.type) {
      case 'show': {
        if (!Number.isInteger(m.invocation)) return;
        const link = { rect: m.rect, theme: m.theme === 'dark' ? 'dark' : 'light', card: cardControls(m.invocation) };
        if (typeof m.url === 'string') link.url = m.url;
        if (typeof m.text === 'string') link.text = m.text;
        if (m.modifiers && typeof m.modifiers === 'object') {
          const k = m.modifiers;
          link.modifiers = { alt: k.alt === true, shift: k.shift === true, ctrl: k.ctrl === true, meta: k.meta === true };
        }
        CFG.theme = link.theme;
        call('show', link);
        return;
      }
      case 'leave': call('leave'); return;
      case 'hide': call('hide', String(m.reason || 'other')); return;
      case 'key': {
        if (typeof m.key !== 'string' || m.key.length !== 1) return;
        const init = { key: m.key, code: typeof m.code === 'string' ? m.code : '', shiftKey: m.shift === true, bubbles: true, composed: true, cancelable: true };
        const target = document.activeElement || document.body;
        target.dispatchEvent(new KeyboardEvent('keydown', init));
        target.dispatchEvent(new KeyboardEvent('keyup', init));
        return;
      }
    }
  },
};
"""

#: The link-preview frame's whole bootstrap; one name for its tests.
_BOOTSTRAP = _RUNTIME + _INVOCATION + _LINK_PREVIEW_POINT


# ---------------------------------------------------------------------------
# Point: messageActions
# ---------------------------------------------------------------------------


def _message_action_entry(name: str, action_id: str) -> FrameEntry | None:
    """One message action's served entry: declared, and at least one role approved."""
    if not is_app_enabled(name):
        return None
    manifest = get_app_manifest(name)
    if manifest is None or manifest.name != name:
        return None
    action = next((a for a in manifest.contributes.messageActions if a.id == action_id), None)
    entry = clean_entry(action.entry) if action is not None else None
    if entry is None:
        return None
    # No approved role: the action is not offered, so its frame is not served.
    if approved_message_action(name, manifest, action_id) is None:
        return None
    return entry, process_backed(manifest), manifest.name


def _resolve_message_action(name: str, action_id: str) -> FrameEntry | None:
    return _message_action_entry(name, action_id)


def _admit_message_action(name: str, action_id: str, query: Mapping[str, str]) -> bool:
    """Whether the click's ``role`` and ``format`` are within the live approved row.

    Every mint names both: a role outside the approved row, or ``markdown`` where
    only plain is approved, is refused before the host sends any text.
    """
    role = query.get("role")
    fmt = query.get("format")
    if role not in ("assistant", "user") or fmt not in ("plain", "markdown"):
        return False
    manifest = get_app_manifest(name)
    if manifest is None or manifest.name != name:
        return False
    row = approved_message_action(name, manifest, action_id)
    if row is None or role not in row.get("roles", ()):
        return False
    return fmt == "plain" or row.get("format") == "markdown"


# A message action. One invocation per click: the host's `message.invoke` carries
# the one message's text and the invocation id, and the handler gets that
# invocation's frozen controls (the shared contract in `_INVOCATION`).
_MESSAGE_ACTION_POINT = r"""
const POINT = {
  ctx: { appName: CFG.app, theme: () => CFG.theme, fetch: capFetch },
  accepts: (h) => !!h && typeof h.invoke === 'function',
  missing: 'activate(ctx) returned no handler with invoke()',
  message(m) {
    if (m.type !== 'message.invoke' || typeof m.invocationId !== 'string') return;
    const message = {
      text: typeof m.text === 'string' ? m.text : '',
      format: m.format === 'markdown' ? 'markdown' : 'plain',
      truncated: m.truncated === true,
      role: m.role === 'user' ? 'user' : 'assistant',
    };
    call('invoke', message, invocationControls(m.invocationId));
  },
};
"""

# Registered points. A new frame-backed point adds its resolver and script here.
register_frame_point("linkPreviews", _resolve_link_preview, _LINK_PREVIEW_POINT)
register_frame_point(
    "messageActions", _resolve_message_action, _MESSAGE_ACTION_POINT, _admit_message_action
)

from kiro_crew.apps.link_open_frame import (  # noqa: E402
    LINK_OPEN_POINT_SCRIPT,
    admit_link_open,
    resolve_link_open,
)

register_frame_point("linkOpen", resolve_link_open, LINK_OPEN_POINT_SCRIPT, admit_link_open)

from kiro_crew.apps import composer_action_frame as _composer_action_frame  # noqa: E402


def _resolve_composer_action(name: str, action_id: str) -> FrameEntry | None:
    # Through the module, so a test that stands in for the resolver is what every route reads.
    return _composer_action_frame.resolve_composer_action(name, action_id)


register_frame_point(
    _composer_action_frame.COMPOSER_ACTION_POINT,
    _resolve_composer_action,
    _composer_action_frame.COMPOSER_ACTION_SCRIPT,
)

from kiro_crew.apps.selection_action_frame import (  # noqa: E402
    SELECTION_ACTION_SCRIPT,
    SELECTION_ACTIONS_POINT,
    admit_selection_action,
    resolve_selection_action,
)

register_frame_point(
    SELECTION_ACTIONS_POINT,
    resolve_selection_action,
    SELECTION_ACTION_SCRIPT,
    admit_selection_action,
)


__all__: list[str] = [
    "CAPABILITY_HEADER",
    "FETCH_PREFIX",
    "FRAME_PREFIX",
    "POINT_ID_RE",
    "POINT_RE",
    "Admit",
    "FrameEntry",
    "FramePoint",
    "Resolver",
    "add_app_frame_cors",
    "clean_entry",
    "frame_csp",
    "frame_module_text",
    "handle_app_frame",
    "handle_app_frame_fetch",
    "handle_app_frame_mint",
    "inline_module_text",
    "process_backed",
    "register_app_frame_routes",
    "register_frame_point",
    "registered_frame_points",
]
