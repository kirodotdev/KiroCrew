"""GET /instance-doc/<doc-capability>/<path> -- serve one relayed document.

The pane relay redirects a relayed pane's request for a model-written document
(``sandbox-doc/<id>/<token>``, ``api/artifact-downloads/<id>``) here, with a doc
capability minted for exactly that path (``instance_pane_doc_capability``). This
route fetches that one document over the instance's forward and nothing else:

* the tail and query must equal the ones the capability was minted for, so the
  capability reaches no ``/api`` route, no other document and no WebSocket;
* GET only (aiohttp answers anything else ``405``), and a cross-site ``Origin``
  is refused;
* the pane capability it came from, its forward (port and generation) and its
  peer must all still hold, and the doc capability lives 5 minutes;
* the remote's own CSP is kept (the document's restrictive policy), never the
  pane CSP, and there is no ``Access-Control-Allow-Origin``;
* every GET spends one request from the pane capability's bucket
  (``instance_pane_bounds``), so a document is no way around the pane's request
  bound; past it the answer is a plain ``429`` with ``Retry-After: 1``.

A doc capability that does not hold, a WebSocket and a path it does not cover
all get the same plain 404, so the status is no oracle for which; a cross-site
``Origin`` gets ``403`` and the request bound ``429``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.handlers_instances_gate import _audit
from kiro_crew.dashboard.instance_pane_body_redaction import (
    BodyTooLarge,
    BodyUnredactable,
    read_bounded,
    redact_body,
    scans_body,
)
from kiro_crew.dashboard.instance_pane_doc_capability import DocCapability
from kiro_crew.dashboard.instance_pane_relay import _mint_peer_key, get_store
from kiro_crew.dashboard.instance_pane_relay_route import (
    _RELAY_RESP_ALLOW_HEADERS,
    DOC_RELAY_PREFIX,
    _decode_tail,
    _is_websocket_upgrade,
    _relay_forwarded_header,
    stream_while_authorized,
)
from kiro_crew.instances.ssh_tunnel_manager import TunnelState
from kiro_crew.instances.ssh_tunnel_manager_peer import ProxyRequestError

logger = logging.getLogger(__name__)

#: The policy a relayed document gets when the remote sent none: opaque (no
#: ``allow-same-origin``) and able to run its own script, as a direct sandbox
#: document is.
_FALLBACK_DOC_CSP = "sandbox allow-scripts allow-popups allow-modals allow-downloads"


def doc_csp(remote_csp: str | None) -> str:
    """The CSP a relayed document is served with: the remote's own policy, kept
    so the document stays as restricted as it is when served directly, with two
    changes. The document now sits on the HUB's origin, so it must be opaque
    whatever the remote sent: a ``sandbox`` directive is always present and never
    carries ``allow-same-origin``. And ``frame-ancestors`` is dropped: the remote
    named its own origin there, which the hub's frames do not match, and no
    source expression matches the opaque pane between them.

    A header may carry several comma-separated policies (a stashed MCP App
    carries the dashboard's own as a second); each is kept, each loses its
    ``frame-ancestors`` and its ``allow-same-origin``."""
    policies = []
    sandboxed = False
    for policy in (remote_csp or "").split(","):
        directives = []
        for directive in policy.split(";"):
            directive = directive.strip()
            name = directive.split(" ", 1)[0].lower()
            if not directive or name == "frame-ancestors":
                continue
            if name == "sandbox":
                flags = [f for f in directive.split()[1:] if f.lower() != "allow-same-origin"]
                directive = " ".join(["sandbox", *flags])
                sandboxed = True
            directives.append(directive)
        if directives:
            policies.append("; ".join(directives))
    if not sandboxed:
        # The sandbox joins the first policy, as it did with a single one.
        first = policies[0] if policies else ""
        policies[:1] = ["; ".join(p for p in (_FALLBACK_DOC_CSP, first) if p)]
    return ", ".join(policies)


def _doc_capability_and_tail(request: web.Request) -> tuple[str, str]:
    """``(doc_capability, raw_tail)`` from the ENCODED path, as at the pane relay."""
    raw = request.raw_path.split("?", 1)[0]
    if not raw.startswith(DOC_RELAY_PREFIX):
        return "", ""
    capability, _, raw_tail = raw[len(DOC_RELAY_PREFIX) :].partition("/")
    return capability, raw_tail


async def _valid_doc(request: web.Request, doc_cap: str) -> tuple[DocCapability | None, str]:
    """The live doc entry for *doc_cap* and this exact request, or ``(None, why)``.

    Reads the setting itself, like the pane check, so the body watchdog closes an
    open document stream once ``instances.pane_relay`` is turned off. Loaded in a
    thread: a load stats the config files, which can block on a slow disk."""
    if not (await asyncio.to_thread(KiroCrewConfig.load)).instances.pane_relay:
        return None, "relay disabled"
    store = get_store(request.app)
    entry = store.docs.lookup(doc_cap)
    if entry is None:
        return None, "unknown or expired"
    if not store.is_live_digest(entry.pane_digest):
        return None, "pane capability gone"
    _cap, raw_tail = _doc_capability_and_tail(request)
    forward_path = _decode_tail(raw_tail)
    if forward_path is None or not entry.covers(forward_path, request.rel_url.raw_query_string):
        return None, "other path"
    peer = await _mint_peer_key(request)
    # Both lives are judged again on a clock read after that await: a host that slept
    # through the peer read may have outlived the doc capability or its pane capability.
    now = platform_compat.deadline_now()
    if now >= entry.expires_at:
        return None, "unknown or expired"
    if not store.is_live_digest(entry.pane_digest, now=now):
        return None, "pane capability gone"
    if peer != entry.peer:
        return None, "peer mismatch"
    mgr = getattr(request.app["state"], "instances_manager", None)
    status = mgr.status(entry.instance_id) if mgr is not None else None
    if (
        status is None
        or status.state is not TunnelState.CONNECTED
        or status.local_port != entry.forward_port
        or status.connected_at != entry.forward_generation
    ):
        return None, "forward moved"
    return entry, ""


async def api_instance_doc_relay(request: web.Request) -> web.StreamResponse:
    """GET /instance-doc/{doc_capability}/{path} -- one relayed document."""
    if not (await asyncio.to_thread(KiroCrewConfig.load)).instances.pane_relay:
        return web.Response(status=404)
    doc_cap, raw_tail = _doc_capability_and_tail(request)
    entry, reason = await _valid_doc(request, doc_cap)
    # Valid only when covered, so the tail decodes: the document itself, or a file
    # in the one theme asset folder the capability also covers.
    forward_path = _decode_tail(raw_tail) or ""
    if entry is None or _is_websocket_upgrade(request):
        logger.debug("pane doc relay: refused (%s)", reason or "websocket")
        _audit("pane_relay_doc_serve", "denied", error=reason or "websocket")
        return web.Response(status=404)
    origin = request.headers.get("Origin")
    if origin is not None and origin != "null":
        _audit("pane_relay_doc_serve", "denied", request_id=entry.instance_id, error="origin")
        return web.Response(status=403)
    # A document a pane capability hands out spends from that pane's bucket, so the
    # redirect is no way around the pane's request bound. A request the checks
    # above refuse spends nothing.
    bounds = get_store(request.app).bounds_for_digest(entry.pane_digest)
    if bounds is None:
        logger.debug("pane doc relay: refused (pane capability gone)")
        _audit(
            "pane_relay_doc_serve",
            "denied",
            request_id=entry.instance_id,
            error="pane capability gone",
        )
        return web.Response(status=404)
    if not bounds.take_request():
        # Only the first refusal of a spell is audited, so a flood writes no audit
        # line per request.
        if bounds.first_refusal():
            _audit(
                "pane_relay_doc_serve", "denied", request_id=entry.instance_id, error="rate bound"
            )
        logger.debug("pane doc relay: request rate bound reached")
        return web.Response(status=429, headers={"Retry-After": "1", "Cache-Control": "no-store"})

    mgr = request.app["state"].instances_manager
    extra = _relay_forwarded_header()
    for name in ("Range", "If-Range"):
        value = request.headers.get(name)
        if value is not None:
            extra[name] = value
    try:
        async with mgr.proxy_request(
            entry.instance_id,
            "GET",
            forward_path,
            params=list(request.query.items()),
            extra_request_headers=extra,
            remint_on_auth_failure=False,
        ) as upstream:
            _audit("pane_relay_doc_serve", "success", request_id=entry.instance_id)
            return await _doc_response(request, upstream, doc_cap)
    except ProxyRequestError as e:
        logger.debug("pane doc relay: forward failed (%s)", e)
        return web.Response(status=getattr(e, "http_status", 502) or 502)


def _apply_doc_headers(resp: web.StreamResponse, up_headers: Any) -> None:
    for name, value in up_headers.items():
        if name.lower() in _RELAY_RESP_ALLOW_HEADERS:
            resp.headers[name] = value
    resp.headers["Content-Security-Policy"] = doc_csp(up_headers.get("Content-Security-Policy"))
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "no-store"


async def _doc_response(request: web.Request, upstream: object, doc_cap: str) -> web.StreamResponse:
    status = getattr(upstream, "status", 502)
    if status in (301, 302, 303, 307, 308):
        # A document never redirects onward: following one would leave the path
        # the capability names.
        return web.Response(status=502)
    up_headers = getattr(upstream, "headers", {})
    if request.method != "HEAD" and scans_body(
        up_headers.get("Content-Type"), up_headers.get("Content-Length")
    ):
        # The same credential pass every relayed text body gets
        # (instance_pane_body_redaction): a model-written document can hold one.
        if status == 206:
            # A slice can split a credential so the pass sees neither half.
            return web.Response(status=502)
        try:
            raw = await read_bounded(getattr(upstream, "content", None))
        except BodyTooLarge:
            return web.Response(status=502)
        # Off the loop: a pass over a large body runs for seconds.
        try:
            body = await asyncio.to_thread(redact_body, raw, up_headers.get("Content-Type"))
        except BodyUnredactable:
            return web.Response(status=502)
        scanned = web.Response(status=status, body=body)
        _apply_doc_headers(scanned, up_headers)
        return scanned
    resp = web.StreamResponse(status=status)
    _apply_doc_headers(resp, up_headers)
    await resp.prepare(request)

    async def _still_valid() -> bool:
        entry, _reason = await _valid_doc(request, doc_cap)
        return entry is not None

    if await stream_while_authorized(
        request, resp, getattr(upstream, "content", None), _still_valid
    ):
        await resp.write_eof()
    return resp
