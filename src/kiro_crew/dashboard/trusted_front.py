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
  the header that names the person off the request, so no barrier, handler, app
  backend or log line ever reads it, and keeps what it carried for :func:`admit`.
* :func:`admit` runs in token auth before any branch that reads a Crew credential,
  so no Crew token, cookie or internal secret is read, honored or issued on the
  port. In ``header`` mode it admits the request when the front named exactly the
  configured owner subject, as the owner's own dashboard subject, the way token
  auth admits the relayed owner of a personal Crew. Every other request is refused.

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
import re
import socket
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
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
from kiro_crew.dashboard.relay_headers import is_relay_header
from kiro_crew.dashboard.token_auth_paths import redact_capability_in_path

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
_MODES = frozenset({MODE_HEADER})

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

#: Headers the front may not name the person in: the core reads them itself.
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
        "expect",
        "x-forwarded-proto",
        "x-forwarded-host",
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
    lowered = name.lower()
    if (
        lowered in _RESERVED_HEADERS
        or lowered.startswith("sec-websocket-")
        or is_relay_header(name)
    ):
        # The gateway reads such a header itself, and this port's layer takes the
        # subject header off the request, which would hide it from the check that
        # reads it. With the relay prefix (the relay-header layer removes it first)
        # or ``Host`` (gone when the layer's own host check reads it) every request
        # would be refused.
        raise TrustedFrontError(
            f"{ENV_SUBJECT_HEADER} names a header the gateway reads or removes itself"
        )
    return name


def _port(value: str) -> int:
    text = value.strip()
    if text.isascii() and text.isdigit() and PORT_MIN <= int(text) <= PORT_MAX:
        return int(text)
    raise TrustedFrontError(
        f"{ENV_PORT} must be a port from {PORT_MIN} to {PORT_MAX} when {ENV_MODE} is set"
    )


def _bind(value: str) -> str:
    """The loopback address *value* asks for, ``""`` for both loopback addresses.

    The port binds loopback only: any other address stops the start.
    """
    text = value.strip()
    if not text:
        return ""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        raise TrustedFrontError(f"{ENV_BIND} must be an IP address") from None
    if not address.is_loopback:
        raise TrustedFrontError(f"the trusted front binds loopback only; {ENV_BIND} names {text}")
    return str(address)


def load_settings(environ: Mapping[str, str]) -> Settings:
    """The settings *environ* asks for; off when no mode is named.

    A wrong value narrows: the mode is ``off`` or ``header`` exactly as written,
    any other value leaves the port off, and an LTS build ignores the mode. Raises
    :class:`TrustedFrontError` when a mode is named and the port or the bind address
    cannot be served.
    """
    mode = environ.get(ENV_MODE, "")
    if mode in ("", MODE_OFF):
        return Settings()
    if mode not in _MODES:
        logger.warning("Ignoring %s: not one of off, header; the trusted front stays off", ENV_MODE)
        return Settings()
    from kiro_crew.edition_locks import local_enable_locked

    if local_enable_locked("trusted_front"):
        return Settings()
    settings = Settings(
        mode=mode,
        port=_port(environ.get(ENV_PORT, "")),
        bind=_bind(environ.get(ENV_BIND, "")),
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
        return host == ipaddress.ip_address(self.bind.split("%", 1)[0])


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
            "loopback",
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
            resources=redact_capability_in_path(request.path),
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


def _fronted(request: web.Request, settings: Settings) -> web.Request | None:
    """The request the rest of the chain serves: marked, with a peer that is no
    address, and without the header that names the person.

    What that header carried is kept under a request key for :func:`admit`. ``None``
    when the headers cannot be rebuilt without it; such a request is refused rather
    than served with it.
    """
    name = settings.subject_header.lower()
    presented = tuple(request.headers.getall(settings.subject_header, ()))
    try:
        if presented:
            kept = CIMultiDict((k, v) for k, v in request.headers.items() if k.lower() != name)
            fronted = request.clone(headers=kept, remote=TRUSTED_FRONT_REMOTE)
        else:
            fronted = request.clone(remote=TRUSTED_FRONT_REMOTE)
    except UnicodeEncodeError:
        return None
    fronted[TRUSTED_FRONT_REQUEST_KEY] = True
    fronted[_PRESENTED_KEY] = presented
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
        # First, so every later layer and each refusal below reads it as forwarded.
        fronted = _fronted(request, settings)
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
    settings = ref.settings if ref is not None else Settings()
    if settings.mode == MODE_HEADER:
        refused = _header_refusal(settings, presented)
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
    log_auth(request, TRUSTED_FRONT_AUDIT_LABEL, "granted", "trusted front header")
    await publish(request)
    return await handler(request)
