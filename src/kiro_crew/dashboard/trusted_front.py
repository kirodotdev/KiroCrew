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
  the headers the front verifier declares off the request, so no barrier, handler,
  app backend or log line ever reads them, and keeps what they carried for
  :func:`admit`.
* :func:`admit` runs in token auth before any branch that reads a Crew credential,
  so no Crew token, cookie or internal secret is read, honored or issued on the
  port. The edition's front verifier (``PlatformContext.front_verifier``) says whom
  the front's credential names, and the request is admitted when that is exactly
  the configured owner subject, as the owner's own dashboard subject, the way token
  auth admits the relayed owner of a personal Crew; the response is closed when the
  credential expires. Every other request is refused.

The port is for who the front is; the credential is for who the person is. Any
program on this machine can connect to the port, commands an agent runs and app
backends included, so nothing a request says without a verified credential admits
it, and the public build, whose verifier verifies nothing, admits nobody.

The settings are environment variables, because they describe the deployment, not a
person's preference. A value that cannot be served stops the gateway's start; an
unknown mode leaves the port off. The headless API server (``--slack-only``) opens no
trusted-front port.

Known limits: on Windows a listener guard that cannot rebind, or a listener that
was closed before its guard was armed, closes the port's listeners until the
gateway restarts; the liveness probe paths are not exempt here, so a health check
uses the gateway's own port.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import ipaddress
import logging
import math
import re
import socket
import time
import weakref
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

from aiohttp import web
from multidict import CIMultiDict

from kiro_crew import platform_compat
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

#: An HTTP field name (RFC 9110 ``token``).
_HEADER_NAME_RE = re.compile(r"\A[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}\Z")

MODE_OFF = "off"
#: The one mode that opens the port: the front sends a credential the edition's
#: front verifier checks.
MODE_SIGNED = "signed"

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
#: Routes that issue, read, end or disclose a credential. The relay's table leaves
#: the first two open and holds the third, which is named here too so that this
#: port's rule does not rest on that table. Making an entry grant answers a client secret the entry port honours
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

#: Request key under which the layer keeps the values of the headers the front
#: verifier declares, which it took off the request, for :func:`admit`, which
#: removes it.
_CREDENTIAL_KEY = "_trusted_front_credentials"

#: Seconds :func:`admit` waits for the front verifier before it refuses.
VERIFY_TIMEOUT_SECS = 5.0
#: Seconds an admitted response may stay open when the verifier gave no
#: expiry. A WebSocket or event stream is closed then, and the page reconnects.
STREAM_CAP_SECS = 900.0
#: Seconds between two reads of the wall clock while a response waits for its
#: credential's end.
_EXPIRY_STEP_SECS = 1.0
#: The dashboard's own WebSocket, and the close code it gets when the credential it
#: was opened with ends: the page reads it as "ask again at once", and the front
#: presents its current credential on that upgrade.
WS_PATH = "/api/ws"
WS_CLOSE_CREDENTIAL_EXPIRED = 4401
#: Seconds the close handshake of that socket may take before the connection is cut.
_WS_CLOSE_SECS = 2.0
#: Request key under which :func:`note_socket` keeps a WebSocket opened on the port.
_SOCKET_KEY = "_trusted_front_socket"
#: Headers a front verifier may not declare. The core reads them itself, or (the
#: last four) a layer outside this port's own, or the access log, reads them off
#: the request as it arrived, before the credential headers are taken off it.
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
        "user-agent",
        "x-request-id",
        "x-session-key",
        "x-session-token",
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
    #: Every origin the deployment lists, those the origin policy refuses too: each
    #: is this dashboard to the managed browser, trusted or not.
    listed_origins: frozenset[str] = frozenset()


#: A host name or an address in brackets, then a port in digits when a colon follows.
_AUTHORITY_RE = re.compile(r"\A(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9._-]+)(?::[0-9]+)?\Z")


def _is_origin(entry: str) -> bool:
    """Whether *entry* is exactly an origin as a browser sends one.

    A path, a query, a user name, port 0, a colon with no port after it or a host
    that holds anything but letters, digits, dots, hyphens and underscores is none:
    the reader this list is handed to would drop or change such a part, or keep a
    host no browser sends, so the port would trust something other than what was
    listed. A tab or a line break is looked for in the entry itself, because
    ``urlsplit`` drops both before the host is read.
    """
    if not entry.isascii() or not entry.isprintable():
        return False
    if not entry.startswith(("http://", "https://")):
        return False
    try:
        parts = urlsplit(entry)
        port = parts.port
    except ValueError:
        return False
    if parts.path not in ("", "/") or "?" in entry or "#" in entry:
        return False
    return _AUTHORITY_RE.match(parts.netloc) is not None and port != 0


def _origins(value: str) -> tuple[frozenset[str], frozenset[str]]:
    """The front origins *value* lists: those the origin policy permits, and all of them."""
    from kiro_crew.apps.app_web_origin import APP_WEB_ORIGIN_SUFFIX, parse_app_host
    from kiro_crew.dashboard.urls import dashboard_origin, origin_permitted
    from kiro_crew.relay_viewer.browser_origin import RELAY_ORIGIN_PREFIX, parse_relay_host

    permitted: set[str] = set()
    listed: set[str] = set()
    for entry in (part.strip() for part in value.split(",")):
        if not entry:
            continue
        origin = dashboard_origin(entry) if _is_origin(entry) else ""
        if not origin:
            raise TrustedFrontError(
                f"{ENV_ORIGINS} must list origins such as https://crew.example.com: "
                "a scheme, an ASCII host and a port, nothing after them"
            )
        authority = origin.split("://", 1)[1]
        if parse_app_host(authority) is not None:
            # The app web origin router answers such a ``Host`` before this port's
            # admission does, so no dashboard request under it could be served.
            raise TrustedFrontError(
                f"{ENV_ORIGINS} must not list a name under {APP_WEB_ORIGIN_SUFFIX}: "
                "those are the apps' own web origins"
            )
        if parse_relay_host(authority) is not None:
            # The relay viewer answers such a ``Host`` first, in the same way.
            raise TrustedFrontError(
                f"{ENV_ORIGINS} must not list a {RELAY_ORIGIN_PREFIX} name under localhost: "
                "those are the relay viewer's own origins"
            )
        listed.add(origin)
        if not origin_permitted(origin, audit_tool="trusted_front_origin"):
            logger.warning(
                "%s: %s is not permitted by governance (dashboard_origins); not trusted",
                ENV_ORIGINS,
                origin,
            )
            continue
        permitted.add(origin)
    return frozenset(permitted), frozenset(listed)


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
    """The settings *environ* asks for; off unless the mode is ``signed``.

    A wrong value narrows: the mode is ``off`` or ``signed`` exactly as written, any
    other value leaves the port off, and an LTS build ignores the mode. Raises
    :class:`TrustedFrontError` when the mode is set and the port or the bind address
    cannot be served.
    """
    mode = environ.get(ENV_MODE, "")
    if mode in ("", MODE_OFF):
        return Settings()
    if mode != MODE_SIGNED:
        # The setting's name is written out: a logged value that comes from a name with
        # "trusted" in it reads as a secret to CodeQL's clear-text-logging query.
        logger.warning(
            "Ignoring KIROCREW_TRUSTED_FRONT_MODE: not off or signed; the trusted front stays off"
        )
        return Settings()
    from kiro_crew.edition_locks import local_enable_locked

    if local_enable_locked("trusted_front"):
        return Settings()
    settings = Settings(
        mode=mode,
        port=_port(environ.get(ENV_PORT, "")),
        bind=_bind(environ.get(ENV_BIND, "")),
        owner_subject=environ.get(ENV_OWNER_SUBJECT, ""),
        origins=(found := _origins(environ.get(ENV_ORIGINS, "")))[0],
        listed_origins=found[1],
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
    #: The port's listener guards, in the order they were armed (Windows only).
    guards: list[Any] = field(default_factory=list)
    #: Why the port's listeners were closed while the gateway kept running.
    closed: str = ""


def arm_listener_guards(runner: web.AppRunner, sites: Iterable[web.SockSite], ref: GateRef) -> None:
    """Watch each listener of the port and rebind it if it dies. Windows only.

    One failed ``accept()`` there closes a LISTEN socket for good while the process
    lives on, as for the gateway's own listener and the entry port's
    (``listener_claims._arm_entry_listener_guards``). Each site gets its own guard,
    kept on *ref*. A guard sends no request, which would need a credential: it reads
    that the LISTEN socket is open and hears a failed accept from the loop. When a
    guard cannot rebind, or a listener was closed before its guard was armed, the
    port's listeners are closed and the gateway keeps serving its own. Call it after
    the entry guards are armed and before the second loopback's; the guards are
    stopped in the reverse of that order.
    """
    if not platform_compat.IS_WINDOWS:
        return
    # The gateway's own guard and bind helper, read from the server module.
    from kiro_crew.dashboard import server

    loop = asyncio.get_running_loop()

    def _given_up(reason: str) -> None:
        # A guard runs its hooks on a worker thread; the listeners belong to the loop.
        loop.call_soon_threadsafe(_close_listeners, ref, reason)

    def _rebound() -> None:
        # A rebind that was under way when the port was closed still lands.
        loop.call_soon_threadsafe(_close_reopened, ref)

    for site in sites:
        if not getattr(getattr(site, "_server", None), "sockets", None):
            continue
        guard = server.ListenerGuard(
            runner,
            site,
            server.shutdown_event,
            bind_factory=server._bind_once,
            probe=_no_request_probe,
            on_listener_restored=_rebound,
            on_give_up=_given_up,
        )
        guard.arm()
        ref.guards.append(guard)
    if listener_closed(ref):
        # A guard reads the name it rebinds from the live socket, and a closed one
        # has none: the port is closed as when a guard gives up.
        _close_listeners(ref, "a listener closed before its guard was armed")


async def _no_request_probe(host: str, port: int, *, timeout: float) -> bool:
    return True


def listener_closed(ref: GateRef) -> bool:
    """Whether a listener of the port was already closed when its guard was armed.
    Such a guard has no name to rebind. ``False`` off Windows, where none is armed."""
    return any(not guard.listener_open() for guard in ref.guards)


def _close_listeners(ref: GateRef, reason: str) -> None:
    """Close the port's listeners after a guard gave up. On the loop.

    The gate stays set, so a connection the front still holds is one on this port.
    Nothing reopens the port: a restart of the gateway does.
    """
    if ref.closed:
        return
    ref.closed = reason or "closed"
    from kiro_crew.dashboard import server

    # Retired and not stopped: a rebind already under way finishes, and
    # :func:`_close_reopened` closes the listener it opened.
    for guard in reversed(ref.guards):
        guard.retire()
    for guard in ref.guards:
        server.release_site(guard.site)
    # shortcut: the owner is told in the log alone; push a notification as the entry
    # port does when a deployment runs the port on Windows.
    logger.error(
        "the trusted-front port is closed until the gateway restarts: "
        "a listener could not be rebound (%s)",
        reason,
    )


def _close_reopened(ref: GateRef) -> None:
    if not ref.closed:
        return
    from kiro_crew.dashboard import server

    for guard in ref.guards:
        server.release_site(guard.site)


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
        "trusted front on port %d at %s",
        settings.port,
        " and ".join(str(s.getsockname()[0]) for s in socks),
    )
    return sites


async def _refuse(request: web.Request, limit: RemoteLimit, *, status: int = 403) -> web.Response:
    """One refusal: its audit row, written off the event loop, then the typed body."""

    def write(caller: str, resources: str) -> None:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller,
            forwarded=True,
            operation="trusted_front",
            outcome="denied",
            source="trusted_front",
            resources=resources,
            error=limit.code,
        )

    try:
        peer = None
        transport = getattr(request, "transport", None)
        if transport is not None:
            peer = transport.get_extra_info("peername")
        await asyncio.to_thread(
            write,
            str(peer[0]) if isinstance(peer, (tuple, list)) and peer else "",
            redact_capability_in_path(request.path),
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
    ``Origin``, ``Cookie``, ``Expect``, a body or upgrade header,
    ``X-Forwarded-Proto``, ``X-Forwarded-Host``, a local credential header), makes
    the whole set unusable, so ``signed`` mode refuses rather than strip a header a
    barrier needs. So does one that is read or removed before this port's layer
    takes the credential off the request: ``User-Agent`` (the access log),
    ``X-Request-Id``, ``X-Session-Key``, ``X-Session-Token`` and a relay header.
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
        if (
            lowered in _RESERVED_HEADERS
            or lowered.startswith("sec-websocket-")
            or is_relay_header(name)
        ):
            return None
    return names


def _fronted(request: web.Request, credential_names: tuple[str, ...]) -> web.Request | None:
    """The request the rest of the chain serves: marked, with a peer that is no
    address, and without the headers that carry the front's credential.

    What those headers carried is kept under a request key for :func:`admit`. ``None``
    when the headers cannot be rebuilt without them; such a request is refused
    rather than served with them.
    """
    taken = {name.lower() for name in credential_names}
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
            return await _refuse(request, SOCKET_UNREADABLE, status=400)
        if local is None or not gate.owns(request):
            return await handler(request)
        verifier = _current_verifier()
        names = (_declared_headers(verifier) if verifier is not None else None) or ()
        # First, so every later layer and each refusal below reads it as forwarded.
        fronted = _fronted(request, names)
        if fronted is None:
            return await _refuse(request, HEADER_INVALID, status=400)
        if published_relay_caller(request) is not None:
            # The relay client hands requests to the gateway's own port, never here.
            return await _refuse(fronted, LOCAL_ONLY)
        limit = _route_refusal(fronted, strict_internal_paths)
        if limit is not None:
            return await _refuse(fronted, limit)
        if not trusted_front_host_allowed(fronted):
            return await _refuse(fronted, HOST_REFUSED)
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
    credentials = request.pop(_CREDENTIAL_KEY, None)
    settings = ref.settings if ref is not None else Settings()
    expires: float | None = None
    capped = 0.0
    if settings.mode == MODE_SIGNED:
        refused, expires = await _signed_refusal(settings, credentials)
        # Nothing was awaited since the verifier's answer was read, so this is when
        # the credential was verified: the cap for one that states no expiry counts
        # from here, not from when the response is first watched.
        capped = platform_compat.deadline_now() + STREAM_CAP_SECS
    else:
        refused = "the port is off"
    if refused:
        return _not_admitted(request, log_auth, refused)
    request["user"] = relay_owner_subject(request)
    # PRESENT and empty: the positive "not an app" claim the owner predicate reads.
    request["app"] = ""
    # No Crew credential authenticated this request, so none is published.
    request["auth_token"] = ""
    request["is_dashboard_user"] = True
    request["auth_from_query_token"] = False
    await publish(request)
    # The actor was awaited since the credential was verified.
    if expires is None:
        ended = capped <= platform_compat.deadline_now()
    else:
        ended = expires <= time.time()
    if ended:
        return _not_admitted(request, log_auth, "the credential has expired")
    # One row for one request: the grant is written once nothing can refuse it.
    log_auth(request, TRUSTED_FRONT_AUDIT_LABEL, "granted", "trusted front")
    return await _close_at(request, handler, expires, capped)


def _not_admitted(
    request: web.Request, log_auth: Callable[[web.Request, str, str, str], None], refused: str
) -> web.Response:
    """The refusal of a request the port does not admit: its audit record, then the body."""
    mark_audit_claimed(request)
    log_auth(request, "", "denied", f"trusted front: {refused}")
    return web.json_response(
        {"error": NOT_ADMITTED.message, "code": NOT_ADMITTED.code},
        status=403,
        headers={"Cache-Control": "no-store"},
    )


def _unread(answering: asyncio.Future[Any]) -> None:
    """Take the outcome of a verifier call nobody waits for, so it is not reported lost."""
    if not answering.cancelled():
        answering.exception()


async def _signed_refusal(settings: Settings, credentials: object) -> tuple[str, float | None]:
    """Why the port refuses this request, and when its response must end.

    ``("", deadline)`` admits it. Every failure refuses, and nothing else the request
    says admits it: no verifier, a declaration the core cannot use (the public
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
    from kiro_crew.platform.interfaces import FRONT_ENTRY_TRUSTED_FRONT_PORT

    try:
        answering = asyncio.ensure_future(
            verifier.verify(MappingProxyType(given), entry=FRONT_ENTRY_TRUSTED_FRONT_PORT)
        )
    except Exception:  # noqa: BLE001 - a verifier that cannot be asked verifies nothing
        logger.warning("front verifier failed; request refused", exc_info=False)
        return "the front verifier failed", None
    try:
        answered, _waiting = await asyncio.wait({answering}, timeout=VERIFY_TIMEOUT_SECS)
    finally:
        if not answering.done():
            # The cutoff, or this request went away. The call is cancelled and not
            # waited for: what it does while it ends, and an answer it still gives,
            # decide nothing.
            answering.cancel()
            answering.add_done_callback(_unread)
    if not answered:
        return "the front verifier did not answer in time", None
    try:
        verified = answering.result()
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
    if expires is None:
        return "", None
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        return "the credential's expiry is not a time", None
    try:
        expires = float(expires)
    except OverflowError:
        return "the credential's expiry is not a time", None
    if not math.isfinite(expires) or expires <= time.time():
        return "the credential has expired", None
    return "", expires


async def _until(deadline: float) -> None:
    """Return at *deadline*, a time on the wall clock.

    In short steps, reading the wall clock before each: the event loop's own clock
    stands still while the host is suspended and knows nothing of a clock that was
    set forward, so one sleep for the whole time would end that much late.
    """
    while (left := deadline - time.time()) > 0:
        await asyncio.sleep(min(left, _EXPIRY_STEP_SECS))


async def _capped(end: float) -> None:
    """Return at *end*, the cap of a credential that states no expiry:
    :data:`STREAM_CAP_SECS` after it was verified.

    A length of time and not a time of day, so it is counted on the clock that keeps
    counting while the host is suspended and that a change of the system time does
    not move: a wall clock set back would make the cap that much longer.
    """
    while (left := end - platform_compat.deadline_now()) > 0:
        await asyncio.sleep(min(left, _EXPIRY_STEP_SECS))


def _queued(transport: Any) -> bool:
    """Whether *transport* holds bytes it has not handed to the socket.

    Closing or not: a transport that is closed gracefully keeps sending what it
    holds. One that was aborted holds nothing.
    """
    try:
        return transport.get_write_buffer_size() > 0
    except Exception:  # noqa: BLE001 - a transport that cannot be asked holds nothing
        return False


#: The tasks that keep an expiry armed after its request's task ended.
_RETIRING: set[asyncio.Task[None]] = set()
#: The watcher armed for the last response on each connection that is still open,
#: so the next request on it can end one whose response has left the transport.
_ARMED: weakref.WeakKeyDictionary[Any, asyncio.Task[None]] = weakref.WeakKeyDictionary()


def _take_over(transport: Any, watcher: asyncio.Task[None]) -> None:
    """Arm *watcher* for *transport* and end the one armed for the response before it
    on the same connection, when that response has left the transport.

    The request *watcher* serves was verified on its own, so the earlier deadline is
    not its. While bytes of the earlier response are still held, that watcher stays,
    until the transport is empty or its own expiry; that expiry then drops the
    connection for the later request too, and no byte is sent late.
    """
    try:
        earlier = _ARMED.get(transport)
        _ARMED[transport] = watcher
    except TypeError:  # no transport, or one that takes no weak reference
        return
    watcher.add_done_callback(lambda done: _forget(transport, done))
    if earlier is not None and not _queued(transport):
        earlier.cancel()


def _forget(transport: Any, watcher: asyncio.Task[None]) -> None:
    """Take *watcher*, which is done, out of the registry, unless a later one took
    its place. A done watcher still holds its transport, and the registry holds the
    watcher, so the entry and the closed connection would otherwise stay for good."""
    if _ARMED.get(transport) is watcher:
        del _ARMED[transport]


async def note_socket(request: web.Request, response: web.StreamResponse) -> None:
    """``on_response_prepare``: keep the WebSocket a request on the port opens, so the
    credential's end can close it with a code (:func:`_close_at`)."""
    if isinstance(response, web.WebSocketResponse) and request.get(TRUSTED_FRONT_REQUEST_KEY):
        request[_SOCKET_KEY] = response


async def _close_at(
    request: web.Request, handler: _Handler, deadline: float | None, capped: float = 0.0
) -> Any:
    """Run *handler*, closing the connection at *deadline* if the response is still open.

    *deadline* is the credential's expiry on the wall clock, or ``None`` for one that
    states none, which ends at *capped* (:func:`_capped`).
    A WebSocket, an event stream or a file being sent ends when its credential does,
    and what the server had not yet handed to the socket is discarded. What the
    operating system has already accepted is out of reach: it can still arrive at a
    slow reader, and some systems accept a whole write at once. The
    dashboard's own WebSocket (:data:`WS_PATH`) is closed with
    :data:`WS_CLOSE_CREDENTIAL_EXPIRED` first, when nothing waits in the transport.
    The watcher lives as long as the task aiohttp serves this one request in: that
    task sends the response body after *handler* returns (a ``web.FileResponse``
    streams its file then), and it ends before the connection serves another
    request, which is verified again. It lives on past that task while the transport
    still holds bytes of the response for a slow reader.
    """
    transport = getattr(request, "transport", None)

    async def _close() -> None:
        await (_capped(capped) if deadline is None else _until(deadline))
        logger.info("trusted front credential expired; closing its connection")
        if transport is None:
            return
        opened = request.get(_SOCKET_KEY)
        if opened is not None and request.path == WS_PATH and not _queued(transport):
            from kiro_crew.dashboard.ws_close_log import close_from_server

            with contextlib.suppress(Exception):
                closing = close_from_server(opened, WS_CLOSE_CREDENTIAL_EXPIRED, b"")
                await asyncio.wait_for(closing, _WS_CLOSE_SECS)
        # ``abort`` and not ``close``: ``close`` first sends what is still queued
        # for a slow reader, which would leave after the credential's deadline.
        transport.abort()

    async def _retire() -> None:
        while _queued(transport) and not watcher.done():
            await asyncio.sleep(_EXPIRY_STEP_SECS)
        watcher.cancel()

    def _served(_task: object) -> None:
        if transport is None or not _queued(transport):
            watcher.cancel()
            return
        retiring = asyncio.ensure_future(_retire())
        _RETIRING.add(retiring)
        retiring.add_done_callback(_RETIRING.discard)

    watcher = asyncio.create_task(_close())
    _take_over(transport, watcher)
    serving = asyncio.current_task()
    if serving is not None:
        serving.add_done_callback(_served)
        return await handler(request)
    try:
        return await handler(request)
    finally:
        watcher.cancel()
