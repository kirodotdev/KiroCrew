"""The trusted front: a port for a front that authenticates the person itself.

Some deployments put their own authenticating service in front of the gateway: an
identity-aware reverse proxy, or a web backend that already holds the person's
session. Such a front connects from an address a program on this machine may also
use, so it gets a port of its own (``KIROCREW_TRUSTED_FRONT_PORT``, off unless
``KIROCREW_TRUSTED_FRONT_MODE`` names a mode), and a request came through the front
because of the socket it arrived on, never because of anything it says. This is the
rule of the SSM listener (:mod:`kiro_crew.dashboard.ssm_gate`) and of the entry port
(:mod:`kiro_crew.dashboard.entry_gate`).

Two layers decide a request on the port:

* :func:`trusted_front_middleware` runs in the dashboard chain just inside the entry
  gate, outer to the deny-audit boundary and every barrier and auth layer. It marks
  the request (``origin.TRUSTED_FRONT_REQUEST_KEY``) and replaces ``request.remote``
  with :data:`TRUSTED_FRONT_REMOTE`, which is no address, so no later layer reads the
  request as this machine's own. It refuses a header that authenticates a process on
  this machine, a strict internal path, the routes no remote caller reaches
  (``kiro_relay.limits.remote_route_limit``, and :data:`_CREDENTIAL_ROUTES`, which
  issue, end or disclose a credential) and a ``Host`` that names neither the
  address the connection arrived on nor a configured front origin's host. It takes
  the header that names the person, and in ``signed`` mode the headers the front
  verifier declares, off the request, so no barrier, handler, app backend or log
  line ever reads them, and keeps what they carried for :func:`admit`.
* :func:`admit` runs in token auth before any branch that reads a Crew credential,
  so no Crew token, cookie or internal secret is read, honored or issued on the
  port. In ``header`` mode it admits the request when the front named exactly the
  configured owner subject, as the owner's own dashboard subject, the way token
  auth admits the relayed owner of a personal Crew. In ``signed`` mode the edition's
  front verifier (``PlatformContext.front_verifier``) says whom the front's
  credential names, and the same subject rule applies; the response is closed when
  the credential expires. Every other request is refused.

``header`` mode trusts the front for who the person is, and the port for who the
front is. Any program that can connect to the port can send the header, so the mode
binds loopback only and suits a machine where the gateway and the front are the only
tenants; commands an agent runs and app backends are programs on this machine too.

The settings are environment variables, because they describe the deployment, not a
person's preference. A value that cannot be served stops the gateway's start; an
unknown mode leaves the port off. The headless API server (``--slack-only``) opens no
trusted-front port.

Known limits: the listeners have no listener guard, so on Windows a failed accept
closes the port until the gateway restarts; the liveness probe paths are not exempt
here, so a health check uses the gateway's own port.
"""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import math
import re
import socket
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from aiohttp import web
from multidict import CIMultiDict

from kiro_crew.dashboard.kiro_relay.admission import relay_owner_subject
from kiro_crew.dashboard.kiro_relay.caller import published_relay_caller
from kiro_crew.dashboard.kiro_relay.limits import (
    INSTANCES_OFF,
    LOCAL_CREDENTIAL,
    LOCAL_CREDENTIAL_HEADERS,
    NONCANONICAL_PATH,
    SHUTDOWN,
    RemoteLimit,
    remote_route_limit,
)
from kiro_crew.dashboard.origin import (
    TRUSTED_FRONT_APP_KEY,
    TRUSTED_FRONT_AUDIT_LABEL,
    TRUSTED_FRONT_MODE_ENV,
    TRUSTED_FRONT_REQUEST_KEY,
    mark_audit_claimed,
    trusted_front_host_allowed,
)

logger = logging.getLogger(__name__)

ENV_MODE = TRUSTED_FRONT_MODE_ENV
ENV_PORT = "KIROCREW_TRUSTED_FRONT_PORT"
ENV_BIND = "KIROCREW_TRUSTED_FRONT_BIND"
ENV_OWNER_SUBJECT = "KIROCREW_TRUSTED_FRONT_OWNER_SUBJECT"
ENV_ORIGINS = "KIROCREW_TRUSTED_FRONT_ORIGINS"
ENV_SUBJECT_HEADER = "KIROCREW_TRUSTED_FRONT_SUBJECT_HEADER"

#: The header a front names the person in when the deployment names no other.
DEFAULT_SUBJECT_HEADER = "X-Forwarded-User"
#: An HTTP field name (RFC 9110 ``token``).
_HEADER_NAME_RE = re.compile(r"\A[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}\Z")

MODE_OFF = "off"
MODE_HEADER = "header"
MODE_SIGNED = "signed"
_MODES = frozenset({MODE_HEADER, MODE_SIGNED})

PORT_MIN, PORT_MAX = 1024, 65535

#: ``request.remote`` of a request that arrived on the port. Not an address, so no
#: loopback-trusting check can read such a request as local.
TRUSTED_FRONT_REMOTE = "trusted-front"

#: Refusals of this layer. The route limits keep the boundary the relay holds every
#: remote caller to, under this port's own codes; ``instances_disabled`` is the code
#: the dashboard already reads as "no instances here".
LOCAL_ONLY = RemoteLimit(
    "trusted_front_local_only", "This route is only for processes on the Crew's own computer."
)
_ROUTE_LIMITS = {
    INSTANCES_OFF.code: RemoteLimit(
        INSTANCES_OFF.code, "Instances can't be managed through the trusted front."
    ),
    LOCAL_CREDENTIAL.code: RemoteLimit(
        "trusted_front_local_credential",
        "Crew's local tokens and secrets aren't available through the trusted front.",
    ),
    SHUTDOWN.code: RemoteLimit(
        "trusted_front_shutdown_refused", "The Crew can't be shut down through the trusted front."
    ),
    NONCANONICAL_PATH.code: RemoteLimit(
        "trusted_front_path_noncanonical", "This address isn't in a form the trusted front accepts."
    ),
}
#: Routes the relay's table leaves open that issue, read, end or disclose a
#: credential. Making an entry grant answers a client secret the entry port honours
#: long after the front's session; a logout reads the Crew cookies it is sent,
#: revokes them and answers ``Set-Cookie``; the reveal of a hidden value answers a
#: stored credential in plain text, as the secrets vault does. None happens on this
#: port.
_CREDENTIAL_ROUTES = frozenset(
    {
        ("POST", "/v1/crew/owner/grants"),
        ("POST", "/api/auth/logout"),
        ("POST", "/api/security/redacted-value"),
    }
)
HOST_REFUSED = RemoteLimit(
    "trusted_front_host",
    "Host must name the address the trusted front connects to, or a configured front origin.",
)
SOCKET_UNREADABLE = RemoteLimit("trusted_front_socket", "The connection's socket cannot be read.")
HEADER_INVALID = RemoteLimit("trusted_front_header_invalid", "A request header couldn't be read.")
NOT_ADMITTED = RemoteLimit("trusted_front_refused", "The trusted front can't open this Crew.")

#: Request key under which the layer keeps the values of the header it took off the
#: request, for :func:`admit`, which removes it.
_PRESENTED_KEY = "_trusted_front_presented"
#: The same for the headers the front verifier declares, in ``signed`` mode.
_CREDENTIAL_KEY = "_trusted_front_credentials"

#: Seconds :func:`admit` waits for the front verifier before it refuses.
VERIFY_TIMEOUT_SECS = 5.0
#: Seconds an admitted ``signed`` response may stay open when the verifier gave no
#: expiry. A WebSocket or event stream is closed then, and the page reconnects.
STREAM_CAP_SECS = 900.0
#: Headers a front verifier may not declare: the core reads them itself.
_RESERVED_HEADERS = frozenset(
    {
        "host",
        "origin",
        "referer",
        "cookie",
        "content-length",
        "content-type",
        "content-encoding",
        "transfer-encoding",
        "connection",
        "upgrade",
        *(name.lower() for name in LOCAL_CREDENTIAL_HEADERS),
    }
)

_Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class TrustedFrontError(RuntimeError):
    """A trusted-front setting is set and the port cannot be served as configured."""


@dataclass(frozen=True)
class Settings:
    """The trusted-front deployment settings, read once at gateway start."""

    mode: str = MODE_OFF
    port: int = 0
    #: The one address to bind, canonical; ``""`` binds both loopback addresses.
    bind: str = ""
    #: What the front calls the owner, in the front's own namespace. Compared byte
    #: for byte; empty refuses every request.
    owner_subject: str = ""
    #: The browser origins the front serves the dashboard on, trusted only for a
    #: request that arrived on the port.
    origins: frozenset[str] = frozenset()
    #: The header the front names the person in.
    subject_header: str = DEFAULT_SUBJECT_HEADER


def _origins(value: str) -> frozenset[str]:
    """The front origins *value* lists, without those the origin policy refuses."""
    from kiro_crew.dashboard.urls import dashboard_origin, origin_permitted

    origins: set[str] = set()
    for entry in (part.strip() for part in value.split(",")):
        if not entry:
            continue
        origin = dashboard_origin(entry) if entry.startswith(("http://", "https://")) else ""
        if not origin:
            raise TrustedFrontError(
                f"{ENV_ORIGINS} must list origins such as https://crew.example.com"
            )
        if not origin_permitted(origin, audit_tool="trusted_front_origin"):
            logger.warning(
                "%s: %s is not permitted by governance (dashboard_origins); not trusted",
                ENV_ORIGINS,
                origin,
            )
            continue
        origins.add(origin)
    return frozenset(origins)


def _subject_header(value: str) -> str:
    name = value.strip() or DEFAULT_SUBJECT_HEADER
    if not _HEADER_NAME_RE.match(name):
        raise TrustedFrontError(f"{ENV_SUBJECT_HEADER} must be an HTTP header name")
    return name


def _port(value: str) -> int:
    text = value.strip()
    if text.isascii() and text.isdigit() and PORT_MIN <= int(text) <= PORT_MAX:
        return int(text)
    raise TrustedFrontError(
        f"{ENV_PORT} must be a port from {PORT_MIN} to {PORT_MAX} when {ENV_MODE} is set"
    )


def _bind(mode: str, value: str) -> str:
    """The address *value* asks for, ``""`` for both loopback addresses.

    Only ``signed`` mode may bind an address that is not loopback, and only one the
    ``bind_address`` policy permits; a refused address binds loopback.
    """
    text = value.strip()
    if not text:
        return ""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        raise TrustedFrontError(f"{ENV_BIND} must be an IP address") from None
    if address.is_loopback:
        return str(address)
    if mode != MODE_SIGNED:
        raise TrustedFrontError(
            f"{ENV_MODE}={mode} binds loopback only; {ENV_BIND} may name another address "
            f"only with {ENV_MODE}={MODE_SIGNED}"
        )
    from kiro_crew.dashboard.urls import bind_permitted

    if not bind_permitted(str(address), audit_tool="trusted_front_bind"):
        logger.warning(
            "%s=%s is not permitted by governance (bind_address); binding loopback",
            ENV_BIND,
            address,
        )
        return ""
    return str(address)


def load_settings(environ: Mapping[str, str]) -> Settings:
    """The settings *environ* asks for; off when no mode is named.

    A wrong value narrows: the mode is one of the three values exactly as written,
    any other value leaves the port off, and an LTS build ignores the mode. Raises
    :class:`TrustedFrontError` when a mode is named and the port or the bind address
    cannot be served.
    """
    mode = environ.get(ENV_MODE, "")
    if mode in ("", MODE_OFF):
        return Settings()
    if mode not in _MODES:
        logger.warning(
            "Ignoring %s: not one of off, header, signed; the trusted front stays off", ENV_MODE
        )
        return Settings()
    from kiro_crew.edition_locks import local_enable_locked

    if local_enable_locked("trusted_front"):
        return Settings()
    settings = Settings(
        mode=mode,
        port=_port(environ.get(ENV_PORT, "")),
        bind=_bind(mode, environ.get(ENV_BIND, "")),
        owner_subject=environ.get(ENV_OWNER_SUBJECT, ""),
        origins=_origins(environ.get(ENV_ORIGINS, "")),
        subject_header=_subject_header(environ.get(ENV_SUBJECT_HEADER, "")),
    )
    if not settings.owner_subject:
        logger.warning(
            "%s is not set: every request on the trusted-front port is refused",
            ENV_OWNER_SUBJECT,
        )
    return settings


def check_ports(settings: Settings, taken: Mapping[str, int | None]) -> None:
    """Raise :class:`TrustedFrontError` when the port is one of the gateway's other ports.

    *taken* maps what a port is called to its number; ``0`` or ``None`` is not in use.
    """
    if settings.mode == MODE_OFF:
        return
    for name, port in taken.items():
        if port and port == settings.port:
            raise TrustedFrontError(f"{ENV_PORT} must differ from {name}")


def _local_address(request: web.Request) -> tuple[str, int] | None:
    """The local ``(host, port)`` of *request*'s TCP socket, the host without a zone."""
    transport = getattr(request, "transport", None)
    if transport is None:
        return None
    try:
        info = transport.get_extra_info("sockname")
    except Exception:  # noqa: BLE001 - an unreadable socket address names nothing
        return None
    if not isinstance(info, (tuple, list)) or len(info) < 2:
        return None
    host, port = info[0], info[1]
    if not isinstance(host, str) or not isinstance(port, int):
        return None
    return host.split("%", 1)[0], port


@dataclass(frozen=True)
class TrustedFrontGate:
    """Tells which requests arrived on the trusted-front port."""

    port: int
    bind: str = ""

    def owns(self, request: web.Request) -> bool:
        """Whether *request* arrived on the port, at an address the listener bound."""
        local = _local_address(request)
        if local is None or local[1] != self.port:
            return False
        try:
            host = ipaddress.ip_address(local[0])
        except ValueError:
            return False
        if not self.bind:
            return host.is_loopback
        bound = ipaddress.ip_address(self.bind.split("%", 1)[0])
        if bound.is_unspecified:
            return host.version == bound.version
        return host == bound


@dataclass
class GateRef:
    """The gate the chain reads, filled in once the port is bound.

    Put on the app before its runner is set up, since a started app takes no new key.
    """

    gate: TrustedFrontGate | None = None
    settings: Settings = field(default_factory=Settings)


async def start(
    ref: GateRef,
    runner: web.AppRunner,
    settings: Settings,
    taken: Mapping[str, int | None],
) -> list[web.SockSite]:
    """Bind the trusted-front port on *runner*. ``[]`` when it is off.

    With no bind address set, ``127.0.0.1:<port>`` is bound, and ``[::1]:<port>`` too
    unless this machine has no IPv6 loopback, so no other process can hold the other
    family. Raises :class:`TrustedFrontError` when the port is one of *taken* or an
    address cannot be bound, and then leaves no listener and no gate behind. The gate
    is set before a site accepts a connection, so a connection on this port is never
    served unmarked.
    """
    check_ports(settings, taken)
    if settings.mode == MODE_OFF:
        return []
    # The gateway's own bind helper, read from the server module, its patch surface.
    from kiro_crew.dashboard import server
    from kiro_crew.dashboard.entry_gate import _bind_ipv6_loopback, _release

    socks: list[socket.socket] = []
    sites: list[web.SockSite] = []
    try:
        first = settings.bind or "127.0.0.1"
        socks.append(await asyncio.to_thread(server._bind_once, first, settings.port))
        if not settings.bind:
            ipv6 = await _bind_ipv6_loopback(server._bind_once, settings.port)
            if ipv6 is not None:
                socks.append(ipv6)
        ref.settings = settings
        ref.gate = TrustedFrontGate(port=settings.port, bind=settings.bind)
        for sock in socks:
            site = web.SockSite(runner, sock)
            # Kept before start(), so a half-started site is released too.
            sites.append(site)
            await site.start()
    except OSError as exc:
        ref.gate = None
        _release(sites, socks)
        raise TrustedFrontError(
            f"the trusted front could not bind port {settings.port}: {exc}"
        ) from exc
    except BaseException:
        ref.gate = None
        _release(sites, socks)
        raise
    logger.info(
        "trusted front (%s mode) on port %d at %s",
        settings.mode,
        settings.port,
        " and ".join(str(s.getsockname()[0]) for s in socks),
    )
    if settings.mode == MODE_HEADER:
        logger.warning(
            "trusted front header mode: any process that can connect to port %d is "
            "believed about who the person is. Use it only on a host where the gateway "
            "is the only tenant and the front is the only other process that can reach "
            "loopback; on any other host use signed mode",
            settings.port,
        )
    return sites


def _refuse(request: web.Request, limit: RemoteLimit, *, status: int = 403) -> web.Response:
    """One refusal: its audit row, then the typed body."""
    try:
        from kiro_crew.sel import sel

        peer = None
        transport = getattr(request, "transport", None)
        if transport is not None:
            peer = transport.get_extra_info("peername")
        sel().log_api_access(
            caller=str(peer[0]) if isinstance(peer, (tuple, list)) and peer else "",
            forwarded=True,
            operation="trusted_front",
            outcome="denied",
            source="trusted_front",
            resources=request.path,
            error=limit.code,
        )
    except Exception:
        logger.debug("trusted front refusal audit failed", exc_info=True)
    return web.json_response(
        {"error": limit.message, "code": limit.code},
        status=status,
        headers={"Cache-Control": "no-store"},
    )


def _at_or_under(path: str, root: str) -> bool:
    trimmed = path.rstrip("/") or "/"
    return trimmed == root or path.startswith(root + "/")


def _route_refusal(
    request: web.Request, strict_internal_paths: frozenset[str]
) -> RemoteLimit | None:
    """The limit that refuses this request's headers or path, ``None`` when none does."""
    if any(name in request.headers for name in LOCAL_CREDENTIAL_HEADERS):
        return LOCAL_ONLY
    path = request.path
    limit = remote_route_limit(path)
    if limit is NONCANONICAL_PATH:
        return _ROUTE_LIMITS[limit.code]
    if any(_at_or_under(path, entry) for entry in strict_internal_paths):
        return LOCAL_ONLY
    if (request.method, path.rstrip("/") or "/") in _CREDENTIAL_ROUTES:
        return _ROUTE_LIMITS[LOCAL_CREDENTIAL.code]
    return None if limit is None else _ROUTE_LIMITS.get(limit.code, LOCAL_ONLY)


def _current_verifier() -> Any:
    """The edition's :class:`~kiro_crew.platform.interfaces.FrontVerifier`, or ``None``.

    Fail-closed through ``safe_context_call``: a host that could not compose its
    companion raises, any other failure reads as no verifier.
    """
    from kiro_crew.platform.context import current_context, safe_context_call

    return safe_context_call(
        lambda: current_context().front_verifier,
        fallback=None,
        log_message="front_verifier unreadable; signed mode admits no caller",
    )


def _declared_headers(verifier: Any) -> tuple[str, ...] | None:
    """The header names *verifier* declares, ``None`` when it declares no usable set.

    A name that is not a header name, or one the core itself must read (``Host``,
    ``Origin``, ``Cookie``, a body or upgrade header, a local credential header),
    makes the whole set unusable, so ``signed`` mode refuses rather than strip a
    header a barrier needs.
    """
    try:
        names = tuple(verifier.credential_headers())
    except Exception:  # noqa: BLE001 - a failing declaration declares nothing
        logger.warning("front verifier credential_headers failed", exc_info=True)
        return None
    if not names:
        return None
    for name in names:
        if not isinstance(name, str) or not _HEADER_NAME_RE.match(name):
            return None
        lowered = name.lower()
        if lowered in _RESERVED_HEADERS or lowered.startswith("sec-websocket-"):
            return None
    return names


def _fronted(
    request: web.Request, settings: Settings, credential_names: tuple[str, ...]
) -> web.Request | None:
    """The request the rest of the chain serves: marked, with a peer that is no
    address, and without the header that names the person or the headers that carry
    the front's credential.

    What those headers carried is kept under request keys for :func:`admit`. ``None``
    when the headers cannot be rebuilt without them; such a request is refused
    rather than served with them.
    """
    taken = {settings.subject_header.lower(), *(name.lower() for name in credential_names)}
    presented = tuple(request.headers.getall(settings.subject_header, ()))
    credentials = {name: tuple(request.headers.getall(name, ())) for name in credential_names}
    try:
        if any(name.lower() in taken for name in request.headers):
            kept = CIMultiDict((k, v) for k, v in request.headers.items() if k.lower() not in taken)
            fronted = request.clone(headers=kept, remote=TRUSTED_FRONT_REMOTE)
        else:
            fronted = request.clone(remote=TRUSTED_FRONT_REMOTE)
    except UnicodeEncodeError:
        return None
    fronted[TRUSTED_FRONT_REQUEST_KEY] = True
    fronted[_PRESENTED_KEY] = presented
    fronted[_CREDENTIAL_KEY] = credentials
    return fronted


def trusted_front_middleware(*, strict_internal_paths: frozenset[str]) -> Any:
    """The marking and narrowing layer for the trusted-front port.

    *strict_internal_paths* is the strict internal set the chain's token auth is
    built with, so this layer refuses exactly the paths token auth keeps to this
    machine's own processes.
    """

    @web.middleware  # type: ignore[misc]
    async def _trusted_front(request: web.Request, handler: _Handler) -> web.StreamResponse:
        ref = request.app.get(TRUSTED_FRONT_APP_KEY)
        gate = getattr(ref, "gate", None)
        if not isinstance(gate, TrustedFrontGate):
            return await handler(request)
        local = _local_address(request)
        if local is None and not _on_unix_socket(request):
            # The socket address cannot be read, so the request cannot show that it
            # is not on this port: refused rather than served as if it arrived on
            # the gateway's own.
            return _refuse(request, SOCKET_UNREADABLE, status=400)
        if local is None or not gate.owns(request):
            return await handler(request)
        settings = ref.settings
        names: tuple[str, ...] = ()
        if settings.mode == MODE_SIGNED:
            verifier = _current_verifier()
            names = (_declared_headers(verifier) if verifier is not None else None) or ()
        # First, so every later layer and each refusal below reads it as forwarded.
        fronted = _fronted(request, settings, names)
        if fronted is None:
            return _refuse(request, HEADER_INVALID, status=400)
        if published_relay_caller(request) is not None:
            # The relay client hands requests to the gateway's own port, never here.
            return _refuse(fronted, LOCAL_ONLY)
        limit = _route_refusal(fronted, strict_internal_paths)
        if limit is not None:
            return _refuse(fronted, limit)
        if not trusted_front_host_allowed(fronted):
            return _refuse(fronted, HOST_REFUSED)
        return await handler(fronted)

    return _trusted_front


def _on_unix_socket(request: web.Request) -> bool:
    """Whether *request*'s local socket address is a unix socket path."""
    transport = getattr(request, "transport", None)
    if transport is None:
        return False
    try:
        return isinstance(transport.get_extra_info("sockname"), str)
    except Exception:  # noqa: BLE001 - an unreadable socket address is unknown
        return False


def _same(presented: str, expected: str) -> bool:
    # Bytes, so a non-ASCII value is an ordinary mismatch, never a TypeError.
    return hmac.compare_digest(
        presented.encode("utf-8", "surrogatepass"), expected.encode("utf-8", "surrogatepass")
    )


def _header_refusal(settings: Settings, presented: object) -> str:
    """Why ``header`` mode refuses what the front *presented*, ``""`` when it admits it.

    The owner subject is compared byte for byte: no case folding, no trimming and no
    Unicode normalization. An unset owner subject refuses everything, an empty
    presented value included.
    """
    if not isinstance(presented, tuple):
        return "the request did not pass the trusted-front layer"
    if not settings.owner_subject:
        return "no owner subject is configured"
    if len(presented) != 1:
        return "the front named no single subject"
    if not _same(presented[0], settings.owner_subject):
        return "the subject is not the owner"
    return ""


async def admit(
    request: web.Request,
    handler: _Handler,
    *,
    ref: GateRef | None,
    log_auth: Callable[[web.Request, str, str, str], None],
    publish: Callable[[web.Request], Awaitable[Any]],
) -> web.StreamResponse:
    """Decide *request*, which arrived on the trusted-front port, and run *handler*
    when it is admitted.

    *ref* holds the settings the port runs under; *log_auth* writes the audit
    record; *publish* publishes the Shared Crew actor. An admitted request gets the
    request keys token auth's own branches publish, with the owner's dashboard
    subject, so every owner gate decides for it as for the owner at the machine,
    while every gate that asks for a local request still refuses it. No value the
    front presented is logged.
    """
    presented = request.pop(_PRESENTED_KEY, None)
    credentials = request.pop(_CREDENTIAL_KEY, None)
    settings = ref.settings if ref is not None else Settings()
    deadline: float | None = None
    if settings.mode == MODE_HEADER:
        refused = _header_refusal(settings, presented)
    elif settings.mode == MODE_SIGNED:
        refused, deadline = await _signed_refusal(settings, credentials)
    else:
        refused = "this mode admits no caller"
    if refused:
        mark_audit_claimed(request)
        log_auth(request, "", "denied", f"trusted front: {refused}")
        return web.json_response(
            {"error": NOT_ADMITTED.message, "code": NOT_ADMITTED.code},
            status=403,
            headers={"Cache-Control": "no-store"},
        )
    request["user"] = relay_owner_subject(request)
    # PRESENT and empty: the positive "not an app" claim the owner predicate reads.
    request["app"] = ""
    # No Crew credential authenticated this request, so none is published.
    request["auth_token"] = ""
    request["is_dashboard_user"] = True
    request["auth_from_query_token"] = False
    log_auth(request, TRUSTED_FRONT_AUDIT_LABEL, "granted", f"trusted front {settings.mode}")
    await publish(request)
    if deadline is None:
        return await handler(request)
    return await _close_at(request, handler, deadline)


async def _signed_refusal(settings: Settings, credentials: object) -> tuple[str, float | None]:
    """Why ``signed`` mode refuses this request, and when its response must end.

    ``("", deadline)`` admits it. Every failure refuses, and none falls back to the
    subject header: no verifier, a declaration the core cannot use (the public
    default declares no header), a credential header sent twice or not at all, an
    exception, a timeout, an answer without a ``subject`` and an ``expires_at``, a
    subject that is not exactly the owner subject, and an expiry that has passed or
    is not a number.
    """
    if not settings.owner_subject:
        return "no owner subject is configured", None
    if not isinstance(credentials, dict):
        return "the request did not pass the trusted-front layer", None
    verifier = _current_verifier()
    if verifier is None:
        return "no front verifier is installed", None
    names = _declared_headers(verifier)
    if names is None:
        return "the front verifier declares no usable header", None
    if any(len(values) > 1 for values in credentials.values()):
        return "a credential header was sent more than once", None
    given = {name: values[0] for name, values in credentials.items() if values}
    if not given or set(given) - set(names):
        return "no credential was sent", None
    try:
        verified = await asyncio.wait_for(
            verifier.verify(MappingProxyType(given)), VERIFY_TIMEOUT_SECS
        )
    except asyncio.TimeoutError:
        return "the front verifier did not answer in time", None
    except Exception:  # noqa: BLE001 - any verifier failure is a refusal
        logger.warning("front verifier failed; request refused", exc_info=False)
        return "the front verifier failed", None
    try:
        # The two fields of ``VerifiedFront``, read off whatever class carries them.
        subject, expires = verified.subject, verified.expires_at
    except Exception:  # noqa: BLE001 - an answer that cannot be read names nobody
        return "the credential verifies nobody", None
    if not isinstance(subject, str):
        return "the credential verifies nobody", None
    if not _same(subject, settings.owner_subject):
        return "the subject is not the owner", None
    now = time.time()
    if expires is None:
        return "", now + STREAM_CAP_SECS
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        return "the credential's expiry is not a time", None
    if not math.isfinite(expires) or expires <= now:
        return "the credential has expired", None
    return "", float(expires)


async def _close_at(request: web.Request, handler: _Handler, deadline: float) -> Any:
    """Run *handler*, closing the connection at *deadline* if the response is still open.

    A WebSocket, an event stream or a file being sent ends when its credential does.
    The watcher lives as long as the task aiohttp serves this one request in: that
    task sends the response body after *handler* returns (a ``web.FileResponse``
    streams its file then), and it ends before the connection serves another
    request, which is verified again.
    """

    async def _close() -> None:
        await asyncio.sleep(max(0.0, deadline - time.time()))
        logger.info("trusted front credential expired; closing its connection")
        transport = getattr(request, "transport", None)
        if transport is not None:
            transport.close()

    watcher = asyncio.create_task(_close())
    serving = asyncio.current_task()
    if serving is not None:
        serving.add_done_callback(lambda _served: watcher.cancel())
        return await handler(request)
    try:
        return await handler(request)
    finally:
        watcher.cancel()
