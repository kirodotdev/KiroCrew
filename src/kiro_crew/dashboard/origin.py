"""Shared origin-validation helpers for CSRF and WebSocket checks.

Centralises dashboard URL parsing, bind-address resolution, origin-set
construction, and per-request origin validation so that ``server.py``
(CSRF middleware), ``ws.py`` (WebSocket handshake), and ``gateway.py``
(startup messages) all share a single source of truth.

The only user-facing config is ``dashboard.url`` — a single URL like
``http://my-host.example.com:8080``.  Everything else (port, bind
address, allowed origins) is derived from it.

This module holds the checks that inspect a live ``web.Request``. The
request-independent URL / host / origin-set arithmetic lives in the stdlib-only
:mod:`kiro_crew.dashboard.urls` leaf and is re-exported below, so ``from
kiro_crew.dashboard.origin import ...`` keeps working for every existing caller
while CLI and MCP-stdio callers can import the leaf directly and skip the
``aiohttp`` stack.
"""

from __future__ import annotations

import ipaddress
import logging
import re

# ``socket`` is not used directly here (the hostname helpers live in
# ``urls``), but it is re-exported on purpose: callers and tests patch
# ``origin.socket.gethostname`` / ``.gethostbyname``, and because this is the one
# shared stdlib module object, patching it through this name still reaches the
# helpers in ``urls``.
import socket  # noqa: F401
import time
from typing import TYPE_CHECKING, TypedDict

# Re-exported so every name this module owns stays importable from it.
from kiro_crew.dashboard.urls import (  # noqa: F401
    _BIND_ALL,
    _BIND_LOCAL,
    _CANONICALIZABLE_LOOPBACK_HOSTS,
    _DEFAULT_PORT,
    _ENV_BIND,
    _ensure_scheme,
    _host_without_port,
    bind_address_for,
    build_allowed_hosts,
    build_allowed_origins,
    build_dashboard_url,
    dashboard_link_origin,
    dashboard_origin,
    dashboard_socket_path,
    devspaces_proxy_url,
    format_dashboard_urls,
    is_local_only,
    is_loopback,
    machine_hostname,
    origin_floor,
    origin_permitted,
    parse_dashboard_url,
    resolve_dashboard_host,
    served_pod_link_tag,
    should_canonicalize_host,
)
from kiro_crew.shared_crew import access
from kiro_crew.shared_crew.contracts import SSM_GUEST_REQUEST_KEY, SSM_REQUEST_KEY, SsmGuest

if TYPE_CHECKING:  # aiohttp is needed for annotations only
    import asyncio
    from collections.abc import Iterable

    from aiohttp import web

logger = logging.getLogger(__name__)

#: Liveness/readiness probe paths. Orchestrators (Kubernetes kubelet, Docker
#: HEALTHCHECK behind a remapped port, load balancers) address these by pod /
#: container IP, so their Host header can never appear in the dashboard's
#: host allowlist. The probe surface is exempted from the DNS-rebinding Host
#: barrier — safe because the handlers are token-free, secret-free, and
#: reveal build identity only when BOTH direct-local AND the Host allowlist
#: agree (see handlers.core._liveness_payload), so a rebound request gets
#: only the liveness bit an attacker can infer from the TCP connect anyway.
PROBE_PATHS = frozenset({"/api/health", "/api/live", "/api/ready"})


#: Headers that proxies/tunnels attach when forwarding a request. Browsers
#: never send these themselves, so their presence on a loopback-peer request
#: means the true client is somewhere else (tunnel, nginx, Caddy, ALB, …).
_PROXY_FORWARD_HEADERS = (
    "Forwarded",
    "X-Forwarded-For",
    "X-Forwarded-Host",
    "X-Forwarded-Proto",
    "X-Real-IP",
)


def is_ssm_request(request: web.Request) -> bool:
    """Whether the SSM listener admitted *request*.

    An AWS Systems Manager port forward reaches the gateway as a loopback
    connection with no forwarding header, the exact shape of the machine's own
    user. The listener marks what it admits, and no peer-address test may trust
    such a request as local.
    """
    read = getattr(request, "get", None)
    if read is None:
        return False
    return read(SSM_REQUEST_KEY) is True or isinstance(read(SSM_GUEST_REQUEST_KEY), SsmGuest)


#: Request key the entry gate sets on a request that arrived on the entry port
#: (``dashboard.entry_gate``). A proxy in front connects from loopback, so the tests
#: that would take it for this machine's own user, or for one client, read it through
#: :func:`is_entry_request`: :func:`is_direct_local_request`,
#: :func:`is_host_forwarded_request` and :func:`is_proxied_request` here, the
#: forwarded tailnet checks in ``dashboard.tailnet``, and the address pin in
#: ``dashboard.token_auth``. Other loopback tests read the peer address alone (the
#: missing ``Origin`` and ``Host`` carve-outs, ``X-Forwarded-Proto`` in
#: :func:`is_https_request`, token auth's internal-path branch). On the entry port the
#: gate refuses a ``Host`` that does not name loopback, a local credential header and
#: any path outside the Crew API, and requires a bearer token, so a caller behind the
#: proxy still needs a valid token whatever those tests answer.
ENTRY_REQUEST_KEY = "auth_entry"


def is_entry_request(request: web.Request) -> bool:
    """Whether *request* arrived on the entry port.

    The port is for a reverse proxy that forwards callers on other machines. A
    request is an entry request because of the socket it arrived on, never because
    of a header, so it is never direct local and always forwarded, whatever
    forwarding headers the proxy added or left out.
    """
    read = getattr(request, "get", None)
    return read is not None and read(ENTRY_REQUEST_KEY) is True


#: Request key the trusted-front layer sets on a request that arrived on the
#: trusted-front port (``dashboard.trusted_front``). The front connects from an
#: address this machine may also use, so that layer also replaces ``request.remote``
#: with a value that is no address, and every peer-address test reads the request as
#: remote. A copy of the request reads the socket's peer again but keeps this key, so
#: the tests that decide "this machine's own user" read it through
#: :func:`is_trusted_front_request` as well.
TRUSTED_FRONT_REQUEST_KEY = "auth_trusted_front"
#: aiohttp app key holding the trusted-front port's gate holder
#: (``dashboard/trusted_front.py``). Set only when a mode is configured, so its
#: absence is how the chain knows the feature is off.
TRUSTED_FRONT_APP_KEY = "trusted_front"
#: The setting that names the trusted front's mode. The gateway's start reads it
#: before it imports ``dashboard/trusted_front.py``: unset, empty or ``off`` loads
#: nothing of the feature.
TRUSTED_FRONT_MODE_ENV = "KIROCREW_TRUSTED_FRONT_MODE"
#: The name audit rows file a request admitted on the trusted-front port under.
TRUSTED_FRONT_AUDIT_LABEL = "trusted-front"


def is_trusted_front_request(request: web.Request) -> bool:
    """Whether *request* arrived on the trusted-front port.

    Decided by the socket the request arrived on, never by a header. Such a request
    is never direct local and always forwarded.
    """
    read = getattr(request, "get", None)
    return read is not None and read(TRUSTED_FRONT_REQUEST_KEY) is True


def is_direct_local_request(request: web.Request) -> bool:
    """Return ``True`` only for a request made directly from this machine.

    A loopback TCP peer alone is NOT sufficient: the gateway binds loopback
    and remote access is delivered via a same-host tunnel or reverse proxy,
    so a forwarded remote request also arrives from 127.0.0.1. Standard
    proxies (including the AEA tunnel path, nginx, Caddy, ALB) attach
    ``Forwarded``/``X-Forwarded-*``/``X-Real-IP`` headers; a browser talking
    to localhost directly never does. So: loopback peer AND no forwarding
    headers ⇒ direct local. Anything else is treated as remote (fail-closed
    for the secret-reveal and config-write gates). A request the SSM listener
    admitted is never direct local (:func:`is_ssm_request`), nor is one that
    arrived on the entry port (:func:`is_entry_request`) or on the trusted-front
    port (:func:`is_trusted_front_request`).

    Known limits: an SSH port-forward (``ssh -L``), socat relay, or a proxy
    that strips all forwarding headers is indistinguishable from a local
    client at this layer. Establishing any of those requires SSH credentials
    or code execution on this host, which already grants direct read/write
    access to ``.env`` and config.json — so the gate is not the protection
    boundary against host-level actors and does not try to be. Its job is to
    stop a dashboard-token-only attacker arriving through the product's
    remote paths (tunnel, reverse proxy), which all attach forwarding
    headers. Hosted/multi-user deployments should force read-only via a
    server-side policy regardless of request origin.
    """
    if is_ssm_request(request) or is_entry_request(request) or is_trusted_front_request(request):
        return False
    if not is_loopback(request.remote or ""):
        return False
    return not any(h in request.headers for h in _PROXY_FORWARD_HEADERS)


def names_its_own_port(request: web.Request) -> bool:
    """Whether *request*'s ``Host`` names the port its TCP connection arrived on.

    A browser writes in ``Host`` the port it connected to (none for HTTP's 80). A relay
    from another computer to this one (``kirocrew cloud connect``, an ``ssh -L`` from
    another port) delivers the browser's own port instead, so the two differ. A relay
    that keeps the port number reads as this machine still, as
    :func:`is_direct_local_request` documents.
    """
    transport = request.transport
    sockname = transport.get_extra_info("sockname") if transport is not None else None
    if not isinstance(sockname, tuple) or len(sockname) < 2:
        return False
    parts = _split_authority(request.headers.get("Host", ""))
    if parts is None or not parts[0]:
        return False
    return (parts[1][1:] or "80") == str(sockname[1])


def is_host_forwarded_request(request: web.Request) -> bool:
    """Return ``True`` for a port forward the container's host delivered to loopback.

    Some development containers run their SSH server on the host rather than in
    the container. An ``ssh -L`` forward to the container's ``127.0.0.1`` then
    arrives from the host's end of the container's link-local link (a peer such
    as ``169.254.255.193``), not from loopback, so :func:`is_direct_local_request`
    refuses it although it is the same SSH forward that arrives from loopback
    on an ordinary host.

    Admitted only when the socket's own address is loopback and the peer is
    link-local. The kernel drops a packet for ``127.0.0.0/8`` that arrives on a
    real interface, so a non-loopback peer on a loopback socket exists only where
    the host itself routes into the container's loopback: the same host-level
    position as SSH to this machine, which :func:`is_direct_local_request`
    already accepts. Forwarding headers and the Session Manager listener are
    refused exactly as there.

    For app web origins only. The secret-reveal and config-write gates keep
    :func:`is_direct_local_request`.
    """
    if is_ssm_request(request) or is_entry_request(request) or is_trusted_front_request(request):
        return False
    if any(h in request.headers for h in _PROXY_FORWARD_HEADERS):
        return False
    transport = request.transport
    sockname = transport.get_extra_info("sockname") if transport is not None else None
    if not isinstance(sockname, tuple) or not sockname or not is_loopback(str(sockname[0])):
        return False
    try:
        return ipaddress.ip_address(request.remote or "").is_link_local
    except ValueError:
        return False


def is_proxied_request(request: web.Request) -> bool:
    """Return ``True`` when ``request.remote`` is a PROXY rather than the client.

    The question this answers is narrow and specific: *can anything keyed on
    ``request.remote`` identify one client?* It cannot when a proxy terminated
    the connection, because then every client behind that proxy presents the
    same address.

    The signal is the presence of any :data:`_PROXY_FORWARD_HEADERS` entry, and
    **peer locality is deliberately NOT part of the test**. Two proxy shapes
    exist and both collapse the address:

    * **same-host** — a tunnel or reverse proxy on this machine (cloudflared,
      ngrok, ``tailscale serve``, a local nginx) connecting from loopback; and
    * **upstream** — a proxy on *another* host (an nginx box, a container
      bridge, a LAN jump host) in front of a widened bind
      (``KIROCREW_BIND``), which presents a NON-loopback peer.

    Requiring a loopback peer would be wrong: that rests on the premise that a
    non-loopback peer is the client itself, which holds only when no upstream
    proxy exists — with one, the non-loopback peer is the proxy and the address
    is just as shared. Scoping to loopback therefore reports the second shape as
    per-client, which is the untrue claim this predicate exists to remove.

    Accepted trade-off, stated because it is a deliberate direction: a client
    that sends a forwarding header with no proxy in the path (a transparent
    forward proxy, a misconfigured client) is reported as proxied when its
    address is in fact its own. That is an OVER-warning. On a surface whose job
    is to say whether a security control is effective, over-warning is the safe
    error and under-warning is not.

    This is NOT the inverse of :func:`is_direct_local_request`, which also
    requires loopback because it answers a different question ("is this the
    local machine", for the secret-reveal and config-write gates).

    A request the Kiro relay delivered is proxied by construction: every person
    on the relay reaches this gateway through the one relay client, so it answers
    ``True`` whatever headers the person's client sent. So is a request that arrived
    on the entry port or the trusted-front port: every caller behind the proxy
    presents the proxy's address.
    """
    if is_entry_request(request) or is_trusted_front_request(request):
        return True
    # Imported here, not at module level: the relay package reads the prefix from
    # ``relay_headers``, which imports aiohttp, and this module is on the slim MCP
    # entry's import path (``port_resolution``), which must not load aiohttp.
    from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller

    if published_relay_caller(request) is not None:
        return True
    return any(h in request.headers for h in _PROXY_FORWARD_HEADERS)


def is_https_request(request: web.Request) -> bool:
    """Return ``True`` when the browser reached the dashboard over HTTPS.

    ``request.scheme`` alone is insufficient behind a TLS-terminating reverse
    proxy or tunnel: the proxy terminates HTTPS at its edge and forwards **plain
    HTTP to the loopback-bound gateway**, so ``request.scheme`` reads ``"http"``
    even though the browser's connection — and therefore the ``wss://`` dashboard
    WebSocket — is secure. When that happens the auth cookie is set WITHOUT
    ``Secure`` and modern mobile browsers withhold it from the ``wss://`` upgrade,
    so the live WebSocket 403s and the dashboard flaps online/offline.

    We therefore also honour ``X-Forwarded-Proto: https`` — but ONLY when the
    immediate peer is loopback. The gateway binds ``127.0.0.1``, so a loopback
    peer is the local tunnel/reverse-proxy; a remote attacker cannot reach the
    socket to forge the header. (Even if the header were spoofed over plain
    HTTP, the only effect is a ``Secure`` cookie the spoofer's own HTTP client
    then refuses to send back — a self-inflicted no-op, never a downgrade.)
    """
    if request.scheme == "https":
        return True
    xfp = request.headers.get("X-Forwarded-Proto", "")
    # X-Forwarded-Proto may be a comma-separated chain (proxy1, proxy2); the
    # left-most value is the original client-facing scheme.
    proto = xfp.split(",")[0].strip().lower()
    if proto == "https" and is_loopback(request.remote or ""):
        return True
    # The trusted front terminates TLS the same way, and its peer is no address.
    return proto == "https" and is_trusted_front_request(request)


def caller_origin(request: web.Request) -> str:
    """The gateway's ``scheme://host[:port]`` as the client that sent *request* reaches it.

    For an address shown to a person. ``https`` when :func:`is_https_request` says so, which
    alone decides whether a forwarded header counts. A proxy that rewrites ``Host`` to this
    listener's own loopback address leaves the address that works here, plain HTTP, as it is.
    """
    origin = request.url.origin()
    own = is_loopback(origin.host or "") and names_its_own_port(request)
    if is_https_request(request) and not own:
        origin = origin.with_scheme("https")
    return str(origin)


# ---------------------------------------------------------------------------
# Per-request origin check
# ---------------------------------------------------------------------------


# ``socket.AF_UNIX`` does not exist on Windows CPython; resolved once so the
# per-request discriminator below can never raise AttributeError there.
_AF_UNIX = getattr(socket, "AF_UNIX", None)


def request_is_unix_socket(request: web.Request) -> bool:
    """True iff *request* arrived on an ``AF_UNIX`` transport.

    Requests on the dashboard's unix socket (``server._start_unix_site``) have
    no loopback peer IP (``request.remote`` is empty), yet are same-machine by
    a strictly STRONGER guarantee than loopback TCP: connecting requires
    traversing the 0700 data home, and the kernel reports the peer's
    credentials (consumed by ``token_auth``'s peer verification). Used by the
    no-Origin CSRF branch and the token-auth internal branch as the
    loopback-equivalent discriminator. Never raises — returns ``False`` for
    TCP requests, mocked/absent transports, and platforms without AF_UNIX.
    """
    if _AF_UNIX is None:
        return False
    transport = getattr(request, "transport", None)
    if transport is None:
        return False
    try:
        sock = transport.get_extra_info("socket")
    except Exception:
        return False
    return sock is not None and getattr(sock, "family", None) == _AF_UNIX


#: Request key meaning "a layer has already recorded, or deliberately owns, the
#: audit for this request's refusal". Read by ONE consumer — the deny-audit
#: boundary middleware in ``server.py``, which records a raised 401/403 that
#: nobody claimed, so a barrier written tomorrow is audited by POSITION instead
#: of by remembering a helper call. It lives here rather than in ``server.py``
#: because the barriers that must claim do not all live there: the two
#: middlewares do, but the WebSocket origin refusals in ``ws.py`` /
#: ``stt_stream.py`` / ``handlers.terminal`` are handlers, and importing
#: ``server`` from a handler is a cycle. Same reason ``check_origin`` itself
#: lives here.
AUDIT_CLAIMED_KEY = "_kc_audit_claimed"

#: Request key meaning "this response is a refusal its handler counted into a
#: summary row instead of writing a row for it". Read by both chains'
#: ``sel_audit_middleware``, which then writes no request row for it either: the
#: summary row is the record, and one request row per refusal would bring back
#: the log volume the count removes. Only server code sets it, after the
#: handler has decided; nothing a client sends can.
AUDIT_COUNTED_KEY = "_kc_audit_counted"


def _split_authority(authority: str) -> tuple[str, str] | None:
    """Split ``host[:port]`` (IPv6 in brackets) into ``(host, ":port" or "")``.

    Strict on purpose: ``None`` (refuse) for an unclosed or non-IPv6 bracket, a
    bare IPv6 literal, an empty or non-digit port, or anything after ``]`` that
    is not ``:port``. The port is returned as written, so callers compare it
    exactly (``:80`` is not the same as no port).
    """
    a = (authority or "").strip()
    if a.startswith("["):
        end = a.find("]")
        if end == -1:
            return None
        host, rest = a[1:end], a[end + 1 :]
        try:
            ipaddress.IPv6Address(host)
        except ValueError:
            return None
        if rest and not (rest.startswith(":") and rest[1:].isascii() and rest[1:].isdigit()):
            return None
        return host, rest
    if a.count(":") > 1:
        return None
    host, sep, port = a.partition(":")
    if sep and not (port.isascii() and port.isdigit()):
        return None
    return host, sep + port


def _canonical_host(host: str) -> str:
    """The one canonical spelling of a host name or IP literal.

    Lower-cases, compresses an IP literal (``0:0:0:0:0:0:0:1`` -> ``::1``), and
    drops ONE trailing root dot from a DNS name (``localhost.`` -> ``localhost``).
    Anything else is returned lower-cased and unchanged, so it can only match
    itself: ``localhost..`` stays ``localhost..``, and an IP literal with a dot
    (``127.0.0.1.``) is not treated as a name.
    """
    h = (host or "").lower()
    try:
        return str(ipaddress.ip_address(h))
    except ValueError:
        pass
    if len(h) > 1 and h.endswith(".") and not h.endswith(".."):
        stem = h[:-1]
        try:
            ipaddress.ip_address(stem)
        except ValueError:
            return stem
    return h


def _canonical_origin(origin: str) -> tuple[str, str, str] | None:
    """``(scheme, canonical host, ":port" or "")`` for ``scheme://authority``."""
    scheme, sep, authority = (origin or "").partition("://")
    if not sep or not scheme or "/" in authority:
        return None
    parts = _split_authority(authority)
    if parts is None:
        return None
    host = _canonical_host(parts[0])
    if not host:
        return None
    return scheme, host, parts[1]


def mark_audit_claimed(request: web.Request) -> None:
    """Declare that this request's refusal is already audited.

    Call it at a deny site that writes its OWN audit record, so the boundary
    does not add a second, less specific one. Not calling it is the safe
    direction: the boundary then records the refusal itself under a generic
    reason, which is the whole point of the guarantee being positional.
    """
    request[AUDIT_CLAIMED_KEY] = True


def mark_audit_counted(request: web.Request) -> None:
    """Declare that this request's refusal is counted in a summary row.

    Call it only where a module writes that summary itself
    (``app_token_denials``). The request audit then skips its own row for this
    request; a raised error is still recorded.
    """
    request[AUDIT_COUNTED_KEY] = True


#: Seconds during which a repeat refusal for the same (reason, origin) pair is
#: not logged again. A reconnecting dashboard retries ``/api/ws`` every few
#: seconds, and a hostile page can send refused requests at will; without the
#: throttle either one fills the size-capped, rotating gateway log.
_REFUSAL_LOG_INTERVAL_SECS = 60.0

#: Most refusal lines written per interval across ALL origins. The per-origin
#: throttle alone does not bound the log: the origin is attacker-chosen, so a
#: peer that varies it on every request would get a line each time and could
#: rotate every retained ``gateway.log`` file away. Past the budget one
#: "suppressed" line is written and the rest of the interval stays silent.
_REFUSAL_LOG_BUDGET = 20

#: Most (reason, origin) pairs remembered by the throttle. The keys come from a
#: request header, so the map is cleared when it reaches this size instead of
#: growing without bound.
_REFUSAL_LOG_MAX_KEYS = 256

#: Longest request path written to the log, in characters.
_REFUSAL_LOG_PATH_CHARS = 200

_refusal_log_last: dict[tuple[str, str], float] = {}
_refusal_window = {"start": 0.0, "count": 0}


def _log_origin_refusal(request: web.Request, reason: str, origin_base: str) -> None:
    """Write one throttled WARNING for an origin refusal to the gateway log.

    Every caller already records the refusal in the SEL, but the SEL is a
    separate file. Without this line a dashboard served from an origin that is
    not allowlisted (for example a tunnel URL missing from ``dashboard.url``)
    reconnect-loops with nothing in ``gateway.log`` to say why.

    Only the origin's ``scheme://host[:port]`` is logged, never the raw header:
    with ``fallback_header="Referer"`` the value is a full URL, and dashboard
    URLs can carry a token in their query string. The request path is logged
    without its query string for the same reason.

    Every request-derived value is formatted with ``%r``: ``request.path`` is
    percent-DECODED, so an encoded ``%0A`` would otherwise start a forged line
    in a log that operators and agents read.
    """
    key = (reason, origin_base)
    now = time.monotonic()
    last = _refusal_log_last.get(key)
    if last is not None and now - last < _REFUSAL_LOG_INTERVAL_SECS:
        return
    window = _refusal_window
    if now - window["start"] >= _REFUSAL_LOG_INTERVAL_SECS:
        window["start"] = now
        window["count"] = 0
    if window["count"] >= _REFUSAL_LOG_BUDGET:
        if window["count"] == _REFUSAL_LOG_BUDGET:
            logger.warning(
                "Origin check refused more than %d requests in %ds; further "
                "refusals are not logged until the interval ends.",
                _REFUSAL_LOG_BUDGET,
                int(_REFUSAL_LOG_INTERVAL_SECS),
            )
        window["count"] += 1
        return
    window["count"] += 1
    if len(_refusal_log_last) >= _REFUSAL_LOG_MAX_KEYS:
        _refusal_log_last.clear()
    _refusal_log_last[key] = now
    logger.warning(
        "Origin check refused %s %r: %s (origin=%r, peer=%r). If this is the "
        "dashboard's own address, add it to dashboard.url or "
        "KIROCREW_ALLOWED_LOOPBACK_PORTS. Repeats are suppressed for %ds.",
        request.method[:16],
        request.path[:_REFUSAL_LOG_PATH_CHARS],
        reason,
        origin_base,
        request.remote or "unknown",
        int(_REFUSAL_LOG_INTERVAL_SECS),
    )


def _ssm_origins_for(request: web.Request) -> set[str]:
    """The SSM listener's own origins, only for a request that arrived on its port.

    They are deliberately NOT in the shared ``allowed_origins``: that set is read by
    every listener, so a local process squatting the same port on the other loopback
    family would otherwise pass the dashboard's own CSRF check.
    """
    holder = request.app.get("ssm_gate_ref")
    gate = getattr(holder, "gate", None)
    if gate is None or getattr(holder, "withdrawn", False) or not gate.owns(request):
        return set()
    from kiro_crew.dashboard import ssm_gate

    return ssm_gate.origins(gate.port)


def _own_pod_link_tag(request: web.Request, origin: str) -> bool:
    """Whether *origin* is a tag of the pod link this gateway serves (``urls.served_pod_link_tag``)."""
    port = request.app.get("served_port") or request.app.get("port")
    return isinstance(port, int) and served_pod_link_tag(origin, port)


class _PeerKeyword(TypedDict, total=False):
    """The one ``request.clone`` keyword :func:`trusted_front_peer` may pass."""

    remote: str


def trusted_front_peer(request: web.Request) -> _PeerKeyword:
    """``request.clone`` keywords that keep the peer of a request on the trusted-front port.

    aiohttp reads the peer address off the socket again when a request is copied,
    which for this port is the front's loopback address, so a test of
    ``request.remote`` alone would take the copy for this machine's own. Every copy
    made inside the trusted-front layer passes these. Empty for any other request,
    whose copy is made as before.
    """
    if not is_trusted_front_request(request):
        return {}
    from kiro_crew.dashboard.trusted_front import TRUSTED_FRONT_REMOTE

    return {"remote": TRUSTED_FRONT_REMOTE}


def trusted_front_origins(app: web.Application) -> frozenset[str]:
    """Every browser origin the trusted front is configured to serve the dashboard on.

    Empty when the feature is off. These are names of this dashboard whichever
    listener asks and whatever the origin policy says of them, so the managed browser
    refuses them as it refuses the gateway's own; :func:`_trusted_front_origins_for`
    says which of them are trusted, and for which requests.
    """
    settings = getattr(app.get(TRUSTED_FRONT_APP_KEY), "settings", None)
    listed = getattr(settings, "listed_origins", ())
    return frozenset(getattr(settings, "origins", ())) | frozenset(listed)


def _trusted_front_origins_for(request: web.Request) -> set[str]:
    """The configured front origins the origin policy permits, only for a request
    that arrived on that port.

    Never in the shared ``allowed_origins``, for the reason the SSM origins are not:
    every listener reads that set, and a front's public origin is trusted only for
    what the front itself delivered.
    """
    if not is_trusted_front_request(request):
        return set()
    settings = getattr(request.app.get(TRUSTED_FRONT_APP_KEY), "settings", None)
    return set(getattr(settings, "origins", ()))


def withdraw_trusted_front_origins(app: web.Application, loop: asyncio.AbstractEventLoop) -> None:
    """Withdraw each trusted-front origin ``dashboard_origins`` now refuses.

    It leaves the set the port trusts for ``Host`` and ``Origin`` and stays a name of
    this dashboard for the managed browser. Asked on the refresher thread and changed
    on *loop*, as :func:`withdraw_refused_origins` does for the gateway's own. With
    the feature off nothing is asked and its module is not loaded. A widened policy
    adds nothing until a restart.
    """
    ref = app.get(TRUSTED_FRONT_APP_KEY)
    trusted = getattr(getattr(ref, "settings", None), "origins", None)
    if not trusted:
        return
    refused = {
        o
        for o in trusted
        if not origin_permitted(o) and not origin_permitted(o, audit_tool="trusted_front_origin")
    }
    if not refused:
        return
    logger.warning(
        "trusted-front origins no longer permitted by governance (dashboard_origins), "
        "withdrawn: %s",
        ", ".join(sorted(refused)),
    )

    def _narrow() -> None:
        from dataclasses import replace

        ref.settings = replace(ref.settings, origins=ref.settings.origins - refused)

    loop.call_soon_threadsafe(_narrow)


def trusted_front_host_allowed(request: web.Request) -> bool:
    """Whether ``Host`` is one the trusted-front port serves *request* under.

    The address the connection arrived on (``localhost`` too when that address is
    loopback), or the host of a configured front origin. The port in ``Host`` is
    not compared. A missing or malformed ``Host`` is refused. So no app web origin,
    relay browser origin or other name the gateway serves is reachable on the port.
    """
    parts = _split_authority(request.headers.get("Host", ""))
    if parts is None or not parts[0]:
        return False
    named = _canonical_host(parts[0])
    for origin in _trusted_front_origins_for(request):
        canon = _canonical_origin(origin)
        if canon is not None and canon[1] == named:
            return True
    transport = getattr(request, "transport", None)
    sockname = transport.get_extra_info("sockname") if transport is not None else None
    if not isinstance(sockname, (tuple, list)) or not sockname:
        return False
    try:
        local = ipaddress.ip_address(str(sockname[0]).split("%", 1)[0])
    except ValueError:
        return False
    return named == str(local) or (local.is_loopback and named == "localhost")


def check_origin(
    request: web.Request,
    *,
    require: bool = True,
    fallback_header: str | None = None,
) -> bool:
    """Validate the request origin against ``app["allowed_origins"]``.

    Loopback requests (127.0.0.1, ::1) without an Origin header are
    always trusted — local processes like mcp-core and doctor don't
    send Origin headers but are not cross-origin attacks.  A browser
    on the same machine would always send an Origin header.

    Every ``False`` result is a refusal at all call sites, so each one is
    also logged here (see :func:`_log_origin_refusal`).
    """
    allowed: set[str] = request.app["allowed_origins"]
    allowed = allowed | _ssm_origins_for(request) if "ssm_gate_ref" in request.app else allowed
    fronted = is_trusted_front_request(request)
    if fronted:
        # The front's own origins and nothing else: the gateway's origins are not
        # served on that port.
        allowed = _trusted_front_origins_for(request)
    origin = request.headers.get("Origin") or ""
    if not origin and fallback_header:
        origin = request.headers.get(fallback_header, "")
    if not origin:
        # No Origin header: trust loopback and the dashboard's own unix
        # socket (local processes like mcp-core and doctor send no Origin;
        # a browser cannot connect to the unix socket at all, so the CSRF
        # threat model — cookie-attaching cross-origin pages — does not
        # exist on that transport). Reject others.
        if is_loopback(request.remote or "") or request_is_unix_socket(request):
            return True
        if require:
            _log_origin_refusal(request, "no Origin header from a non-loopback peer", "")
        return not require
    origin_base = "/".join(origin.split("/")[:3]) if "://" in origin else ""
    if origin_base in allowed:
        return True
    if not fronted and _own_pod_link_tag(request, origin_base):
        # A pod's own link names the gateway's own port, which is not served here.
        return True
    # Same-origin loopback fallback: allow a loopback Origin when it
    # matches the request's own Host, i.e. a genuine same-origin request. This
    # is what the multi-instance embedded iframe produces — it is served at
    # ``<host>:<tunnelPort>`` and opens its WebSocket to that very same
    # ``location.host``, so Origin == Host. It does NOT reopen CSE SEC-016: a
    # malicious local page on an arbitrary port sends its own Origin (e.g.
    # ``localhost:9999``) while the Host is the gateway's port, so they differ
    # and this branch rejects it. Browsers forbid scripts from forging either
    # the Origin or Host header, so the equality is a sound CSRF boundary.
    #
    # Both checks compare canonical spellings: the host goes
    # through ``_canonical_host`` on both sides, the scheme and port must match
    # exactly. So only a different spelling of an allowed origin newly passes.
    canon = _canonical_origin(origin_base)
    if canon is not None:
        _scheme, canon_host, canon_port = canon
        # An LTS build matches a non-loopback origin exactly as listed
        # (``dashboard_origins`` is an exact-origin list): no other spelling passes.
        # Each approved origin is stored in ``urls.stored_origin`` form (the
        # ``origin_policy_item`` spelling a browser sends), so the exact
        # ``origin_base in allowed`` test above is the comparison in that form.
        from kiro_crew import edition

        exact_only = edition.is_lts() and not is_loopback(canon_host)
        if not exact_only and any(_canonical_origin(a) == canon for a in allowed):
            return True
        # Not on the trusted-front port: there ``Host`` is what the front sends, so
        # an ``Origin`` equal to it is no proof of a same-origin page.
        if is_loopback(canon_host) and not fronted:
            req = _split_authority(request.headers.get("Host", ""))
            if req is not None and req[0]:
                if (_canonical_host(req[0]), req[1]) == (canon_host, canon_port):
                    # Not on the allowlist, so an extra origin: the
                    # ``dashboard_origins`` policy decides it, audited (oss with
                    # no policy: allowed).
                    from kiro_crew.dashboard.urls import origin_permitted

                    return origin_permitted(origin_base, audit_tool="dashboard_origin_request")
    # NOTE (CSE SEC-016): we deliberately do NOT blanket-trust every loopback
    # origin regardless of port. A browser always sends an Origin header, so a
    # malicious local web page on an arbitrary port would otherwise pass this
    # CSRF check (cookies are auto-attached). SSH-tunnel users whose browser
    # sends a different local port must opt that port in via
    # ``KIROCREW_ALLOWED_LOOPBACK_PORTS`` (folded into the allowed set above).
    if origin_base:
        _log_origin_refusal(request, "origin not in the allowlist", origin_base[:100])
    elif origin == "null":
        # Opaque origin: a sandboxed iframe, a file:// page or a redirect chain.
        _log_origin_refusal(request, "opaque origin", "null")
    else:
        _log_origin_refusal(request, "malformed origin header", "")
    return False


def check_ws_origin(request: web.Request) -> None:
    """Reject cross-origin WebSocket upgrades.

    Browsers always send an Origin header on WebSocket handshakes.
    We allow only the dashboard's own origins and reject everything else,
    including missing Origin (non-browser clients are not expected).
    """
    from aiohttp import web

    if not check_origin(request, require=True):
        raise web.HTTPForbidden(text="WebSocket origin not allowed")


def check_host(request: web.Request) -> bool:
    """Validate the request ``Host`` header against the dashboard's host allowlist.

    Independent DNS-rebinding barrier. A rebound request arrives on
    the loopback socket (the victim's browser resolved the attacker domain to
    127.0.0.1) but carries the attacker's domain in ``Host``. So, unlike
    :func:`check_origin`, this:

    * runs for EVERY method — GET-based data exfiltration is the rebinding
      payload, and CSRF only guards mutating methods; and
    * does NOT trust a loopback ``request.remote`` — the whole point of DNS
      rebinding is that the connection *is* loopback while the ``Host`` is forged.

    A missing/empty ``Host`` is allowed ONLY from a loopback ``request.remote``:
    HTTP/1.1 browsers ALWAYS send ``Host``, so a browser-driven rebinding attack
    always presents a non-empty forged host (rejected below) and never reaches
    this branch; only non-browser local IPC clients (mcp-core, doctor) omit
    ``Host``, and those are always loopback. Rather than blanket-allowing a
    headerless request, we positively confirm the loopback origin — a headerless
    request from a non-loopback remote is denied (deny-by-default). This mirrors
    :func:`check_origin`, which likewise trusts only loopback when the Origin
    header is absent.

    A missing/empty ``allowed_origins`` is treated as a DENIAL (deny-by-default),
    not fail-open: ``build_allowed_origins`` always returns at least the loopback
    origins, so at runtime the set is never empty — a falsy value therefore means
    misconfiguration or a bug/race, and silently bypassing the whole Host check in
    that case would be a fail-open authorization hole.
    """
    allowed_origins: set[str] | None = request.app.get("allowed_origins")
    if not allowed_origins:
        # Deny-by-default: never skip the Host check because the allowlist is
        # missing/None (unset key, race) or empty. The allowlist is populated at
        # startup before this middleware runs, so this only fires on a bug.
        return False
    if is_trusted_front_request(request):
        # That port serves its own address and the front's origins, not this set.
        return trusted_front_host_allowed(request)
    raw_host = request.headers.get("Host", "")
    if not raw_host:
        # No Host header: positively confirm a loopback origin (local IPC) rather
        # than blanket-allowing. A headerless request from a non-loopback remote
        # is denied. Browser-driven rebinding always sends a forged non-empty Host
        # and is handled below, so this carve-out cannot weaken the barrier.
        return is_loopback(request.remote or "")
    # Derive the host allowlist live from allowed_origins (the SAME set the
    # tunnel adds to / discards from at connect / disconnect) so the Host check
    # and the CSRF Origin check can never drift out of sync.
    # Both sides go through the same canonicalizer, so a long-form
    # IPv6 literal or a root-dot name matches its short form and nothing else. A
    # malformed authority (unclosed bracket, bracketed non-IPv6, bad port) is refused.
    parts = _split_authority(raw_host)
    if parts is None:
        return False
    host = _canonical_host(parts[0])
    if not host:
        return False
    allowed = {_canonical_host(h) for h in build_allowed_hosts(allowed_origins)}
    # A tag of this pod's own link names its port too.
    return host in allowed or _own_pod_link_tag(request, f"http://{host}{parts[1]}")


def withdraw_refused_origins(app: web.Application, loop: asyncio.AbstractEventLoop) -> None:
    """Withdraw from *app*'s live origin set each extra ``dashboard_origins`` now refuses.

    An extra is asked only when it is added, so a live policy refresh runs this (a
    post-install hook) and :func:`check_origin` and the ``Host`` barrier narrow without
    a restart. It asks on the refresher thread, so an error reaches the hook runner's
    incident and no SEL write lands on *loop*; only the removal runs on *loop*, where
    requests read the set. Never asked, as at start: the floor and the tailnet origins
    (MagicDNS and the direct listener), which answer to ``capabilities.tailnet_origin``.
    The first ask is a pure read, since hooks run on every confirming poll. An error
    withdraws (fail-closed); a widened policy adds nothing until a restart.
    """
    # Deferred: the tailnet module loads the daemon and sandbox stack, which nothing
    # else in this module needs.
    from kiro_crew.dashboard.tailnet import running_tailnet_https_port, running_tailnet_origin

    def kept() -> set[str]:
        tailnet_origin = running_tailnet_origin(app)[0]
        https_port = running_tailnet_https_port(app)
        floor = origin_floor(app["port"], tailnet_origin, https_port)
        # Under --port auto app["port"] is the requested 0 and served_port the bound
        # one; the start-time set floors both, so the refresh keeps both.
        served = app.get("served_port")
        if served and served != app["port"]:
            floor |= origin_floor(served, tailnet_origin, https_port)
        # The bound listeners' origins, not the shown links: the plain MagicDNS link is
        # not shown while the HTTPS sites run, and its listener still serves.
        return floor | access.tailnet_direct().origins

    allowed: set[str] = app["allowed_origins"]
    refused = {
        o
        for o in allowed - kept()
        if not origin_permitted(o) and not origin_permitted(o, audit_tool="dashboard_origin")
    }
    if refused:
        logger.warning(
            "dashboard origins no longer permitted by governance (dashboard_origins), "
            "withdrawn: %s",
            ", ".join(sorted(refused)),
        )
        # ``kept`` again on the loop: tailnet recovery adds its origin there one step
        # before it records the host, so the read above can trail the set.
        loop.call_soon_threadsafe(lambda: allowed.difference_update(refused - kept()))
    _withdraw_ssm_origins(app, loop)
    withdraw_trusted_front_origins(app, loop)


def _withdraw_ssm_origins(app: web.Application, loop: asyncio.AbstractEventLoop) -> None:
    """Stop trusting the SSM listener's origins once the live policy refuses them.

    They are never in ``allowed_origins`` (see :func:`_ssm_origins_for`), so the set
    withdrawal above cannot reach them. Asked as it is: the first ask is a pure read,
    and only a refusal is audited. The gate itself stays, so a request on the SSM port
    is still judged by it; what ends is the origin trust and the management routes.
    One way: a widened policy adds nothing until a restart.

    Every way the SSM origins are trusted, so none is missed: ``check_origin`` (its only
    reader of them, called by the CSRF middleware, the dashboard, STT and terminal
    WebSockets, auth refresh and logout, and mobile auth and connect) reads ``withdrawn``
    through :func:`_ssm_origins_for`; the three owner routes read it through
    ``routes_ssm.governed``; and the bind-time check in ``ssm_gate.resolve`` only decides
    whether the listener starts.
    """
    holder = app.get("ssm_gate_ref")
    gate = getattr(holder, "gate", None)
    if gate is None or holder.withdrawn:
        return
    from kiro_crew.dashboard import ssm_gate

    refused = sorted(
        o
        for o in ssm_gate.origins(gate.port)
        if not origin_permitted(o) and not origin_permitted(o, audit_tool="ssm_listener")
    )
    if refused:
        logger.warning(
            "ssm listener origins no longer permitted by governance (dashboard_origins), "
            "withdrawn: %s",
            ", ".join(refused),
        )
        loop.call_soon_threadsafe(setattr, holder, "withdrawn", True)


# ---------------------------------------------------------------------------
# Frame-ancestor origin for sandboxed documents
# ---------------------------------------------------------------------------


# A CSP host-source is ``scheme://host[:port]`` where host admits only letters,
# digits and hyphens (CSP3 grammar). Ancestor origins are re-validated against this
# before they reach a header: a value carrying a space would smuggle a second
# source and one carrying a semicolon a whole directive. A bracketed IPv6 literal is
# also NOT expressible — ``http://[::1]:5476`` is refused by the browser with "the
# directive 'frame-ancestors' does not support the source expression" and the entry
# is dropped (verified in Chrome 152) — so there is no valid spelling for an
# IPv6-loopback ancestor and emitting one only adds console noise.
_FRAME_ANCESTOR_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9.\-]+(:[0-9]{1,5})?\Z")


def frame_ancestors_value(extra: "Iterable[str]" = ()) -> str:
    """The complete CSP ``frame-ancestors`` value for a framed, sandboxed response.

    ``'self'`` plus the ancestors ``'self'`` cannot express. Both halves are
    load-bearing, and each covers a case the other gets wrong:

    * **``'self'`` covers the serving origin, and a server-derived origin must NOT
      replace it.** ``'self'`` is resolved by the BROWSER against the frame's actual
      URL, so it is correct no matter what a proxy did to the request. Deriving the
      origin from ``Host`` instead breaks behind a TLS-terminating tunnel, which
      rewrites ``Host`` to the loopback backend and may not forward
      ``X-Forwarded-Proto``: the header then names ``http://localhost:<port>`` while
      the browser is on ``https://<tunnel-host>``, no ancestor matches, and the frame
      is refused — a breakage invisible on a direct loopback connection.
    * **``'self'`` alone is not enough, because the directive is matched against
      EVERY ancestor.** Kiro Crew frames at depth: the Instances embed puts a remote
      dashboard inside the local one, so a widget sits three levels down (local
      dashboard → embedded dashboard → widget) and its grandparent is a different
      origin. With only ``'self'`` the browser answers "Framing '...' violates ...
      frame-ancestors", which the user sees as a blank frame while the ``GET``
      returns 200.

    *extra* is those ancestor origins — for the dashboard, ``server.
    _extra_frame_ancestors``, which derives the embedding parent's port from a
    validly-signed token claim, so a local page with no token can never inject one.
    Every entry is re-validated against :data:`_FRAME_ANCESTOR_ORIGIN_RE`, so a
    malformed or inexpressible source cannot reach the header regardless of where
    the caller computed it.
    """
    origins = ["'self'"]
    for candidate in extra:
        if (
            candidate
            and _FRAME_ANCESTOR_ORIGIN_RE.fullmatch(candidate)
            and candidate not in origins
        ):
            origins.append(candidate)
    return " ".join(origins)
