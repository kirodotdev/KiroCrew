"""The entry port: a loopback port for a reverse proxy that forwards other machines.

The gateway listens on loopback, so a caller on another machine reaches it through a
proxy the deployer runs on this machine. Such a proxy connects from loopback,
which is what a program on this machine looks like. So the proxy gets a port of its
own (``dashboard.entry_port``, off by default), bound on both loopback addresses
(``127.0.0.1`` and ``::1``) beside the gateway's, and a request came through the
entry because of the port it arrived on, never because of anything it says. This is
the SSM listener's rule (:mod:`kiro_crew.dashboard.ssm_gate`). On Windows each entry
listener has a listener guard (``listener_claims._arm_entry_listener_guards``); when
one cannot rebind, the port is closed and the gateway keeps running
(:meth:`GateRef.close`).

:func:`entry_gate_middleware` runs in the dashboard chain, the one beside which the
entry port opens, just inside the relay header strip. Route latency, the Dashboard
card turn mark, the relay-path rule (which reads headers, can refuse, and verifies
a relay handover) and the relay-header strip run before it. It is outer to the
deny-audit boundary and every barrier and auth layer inside it. On the entry port it:

* marks the request (``origin.ENTRY_REQUEST_KEY``), so it is never a direct local
  request and always a forwarded one, whatever headers the proxy added or left out;
* refuses a header that authenticates a process on this machine
  (``limits.LOCAL_CREDENTIAL_HEADERS``), which no caller behind the proxy holds;
* serves the Crew API alone: any other path is answered 404;
* requires ``Host`` to name this machine's loopback, so no other web origin the
  gateway serves by host name is reachable;
* refuses every Owner route with 403, except the ones listed for the owner's own
  remote credential (:mod:`crew_api_owner_remote`), to that credential alone;
* requires ``Authorization: Bearer``: no cookie is read as a credential. The one
  exception is ``POST /v1/crew/token``, where an app trades an entry grant's secret for
  its first token.

A request that passes goes on to token auth, which verifies the bearer exactly as on
the main port. Arriving on the entry port grants nothing.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import ipaddress
import logging
import socket
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from aiohttp import web

from kiro_crew.dashboard import (
    crew_api_owner_remote,
    local_authorization,
    local_authorization_entry,
)
from kiro_crew.dashboard.crew_api_auth import (
    SECRET_EXCHANGE_ROUTES,
    bearer_credential,
    remote_audit,
)
from kiro_crew.dashboard.crew_api_errors import (
    contract_error,
    is_crew_api_path,
    is_owner_path,
    request_id_for,
)
from kiro_crew.dashboard.crew_api_scopes import route_key
from kiro_crew.dashboard.kiro_relay.limits import LOCAL_CREDENTIAL_HEADERS
from kiro_crew.dashboard.listener_guard import release_site
from kiro_crew.dashboard.origin import ENTRY_REQUEST_KEY, _split_authority, is_proxied_request
from kiro_crew.notifications.bus import NotificationPayload

logger = logging.getLogger(__name__)

#: aiohttp app key holding the app's :class:`GateRef`.
ENTRY_GATE_APP_KEY = "entry_gate"
#: The addresses the entry port binds: both loopback addresses. Not a setting.
BIND_ADDRESS = "127.0.0.1"
IPV6_BIND_ADDRESS = "::1"
PORT_MIN, PORT_MAX = 1024, 65535
#: What ``Host`` may name on the entry port. ``[::1]`` splits to ``::1``.
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})
#: Said where the port is announced: many proxies pass the client's ``Host`` through,
#: and the entry port answers 400 to a ``Host`` outside :data:`_LOOPBACK_HOSTS`.
HOST_HINT = "the proxy must send a Host that names 127.0.0.1, [::1] or localhost"
#: The bell note for a port closed while the gateway runs. It carries a key, so the
#: bell holds one, and the next start removes it (:func:`clear_closed_note`).
CLOSED_SOURCE = "system"
CLOSED_CHANNEL = "system.agent"
CLOSED_KEY = "entry-port-closed"
#: What the owner is told when the entry port is closed while the gateway runs.
CLOSED_TITLE = "Entry port closed"
CLOSED_BODY = (
    "The entry port ({port}) is closed: one of its listeners stopped and could not be "
    "reopened. Callers on other machines cannot reach this Kiro Crew through it. "
    "Restart the gateway to open it again."
)
#: Errors from binding ``::1`` that mean this machine has no IPv6 loopback: the
#: address is not configured (EADDRNOTAVAIL) or the kernel has no IPv6
#: (EAFNOSUPPORT, EPROTONOSUPPORT). EADDRINUSE, another process holding
#: ``[::1]:<port>``, is not among them, and neither is any other error.
_NO_IPV6_ERRNOS = frozenset({errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT, errno.EPROTONOSUPPORT})

_Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class EntryPortError(RuntimeError):
    """``dashboard.entry_port`` is set and the port cannot be served as configured."""


@dataclass(frozen=True)
class EntryGate:
    """Tells which requests arrived on the entry port."""

    port: int

    def owns(self, request: web.Request) -> bool:
        """Whether *request* arrived on the entry port's loopback socket."""
        transport = getattr(request, "transport", None)
        if transport is None:
            return False
        try:
            info = transport.get_extra_info("sockname")
        except Exception:  # noqa: BLE001 - an unreadable socket address owns nothing
            return False
        if not isinstance(info, (tuple, list)) or len(info) < 2:
            return False
        host, port = info[0], info[1]
        if not isinstance(host, str) or port != self.port:
            return False
        try:
            return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
        except ValueError:
            return False

    @staticmethod
    def can_read_socket(request: web.Request) -> bool:
        """Whether *request*'s local socket address can be read at all.

        A TCP socket names a ``(host, port, ...)`` tuple and the unix socket site a
        path ``str``; either one shows whether the request is on the entry port.
        Anything else, or an error, cannot show it is not.
        """
        transport = getattr(request, "transport", None)
        if transport is None:
            return False
        try:
            info = transport.get_extra_info("sockname")
        except Exception:  # noqa: BLE001 - an unreadable socket address is unknown
            return False
        return isinstance(info, str) or (isinstance(info, (tuple, list)) and len(info) >= 2)


@dataclass
class GateRef:
    """The entry gate the middleware reads, filled in once the port is bound.

    Put on the app before its runner is set up, since a started app takes no new key.

    ``closed`` is why the port was closed while the gateway kept running (:meth:`close`),
    empty while it is open or was never on. The gate stays set after a close: a
    connection the proxy still holds open is known by the port it arrived on, so its
    requests stay entry requests and are refused, never served as local ones.
    """

    gate: EntryGate | None = None
    closed: str = ""

    def close(
        self, sites: Iterable[web.TCPSite | web.SockSite], reason: str
    ) -> NotificationPayload | None:
        """Close the entry port for the rest of this run; the gateway keeps serving.

        Stops every entry listener in *sites* and records *reason*. Returns the note
        the owner is told with, ``None`` when the port was closed already. Nothing
        reopens the port: a restart of the gateway does. Call it on the loop.
        """
        if self.closed:
            return None
        self.closed = reason or "closed"
        for site in sites:
            release_site(site)
        port = self.gate.port if self.gate is not None else 0
        return NotificationPayload(
            source=CLOSED_SOURCE,
            channel=CLOSED_CHANNEL,
            # Callers on other machines are cut off until the gateway restarts.
            priority="critical",
            title=CLOSED_TITLE,
            body=CLOSED_BODY.format(port=port),
            key=CLOSED_KEY,
        )


async def clear_closed_note(state: Any) -> bool:
    """Remove the note of an earlier run that said the entry port was closed.

    Call it once the start is past the entry port: the port is open again, or the
    owner turned it off, so what the note says is untrue. Only the note this module
    publishes is removed (``CLOSED_SOURCE`` and ``CLOSED_KEY``). Returns whether one
    was removed; a removal that could not be stored is logged and returns ``False``,
    and the start goes on.
    """
    held = any(
        note.get("source") == CLOSED_SOURCE and note.get("key") == CLOSED_KEY
        for note in getattr(state, "_notification_log", ())
    )
    if not held:
        return False
    try:
        removed, persisted = await state.dismiss_notification(source=CLOSED_SOURCE, key=CLOSED_KEY)
    except Exception:
        logger.warning(
            "The entry-port-closed note of an earlier run was not removed", exc_info=True
        )
        return False
    if not persisted:
        logger.warning("The entry-port-closed note of an earlier run was not removed")
    return bool(removed and persisted)


def configured_port(value: object, dashboard_port: int, ssm_port: int | None = None) -> int:
    """The entry port *value* asks for, ``0`` when it is off.

    Raises :class:`EntryPortError` for a non-integer, an integer that is neither ``0`` nor a port from :data:`PORT_MIN` to
    :data:`PORT_MAX`, the gateway's own port, or *ssm_port* (the SSM listener's
    port, passed only when that listener is configured to run). Shared config
    validation runs before this check: wrong types become the default ``0`` with a
    warning, while ``"8443"`` and ``8443.0`` become integer 8443.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise EntryPortError("dashboard.entry_port must be a whole number")
    if value == 0:
        return 0
    if not PORT_MIN <= value <= PORT_MAX:
        raise EntryPortError(f"dashboard.entry_port must be 0 or {PORT_MIN} to {PORT_MAX}")
    if value == dashboard_port:
        raise EntryPortError("dashboard.entry_port must differ from the gateway's own port")
    if ssm_port is not None and value == ssm_port:
        raise EntryPortError("dashboard.entry_port must differ from dashboard.shared_crew.ssm_port")
    return value


async def _bind_ipv6_loopback(
    bind_once: Callable[[str, int], socket.socket], port: int
) -> socket.socket | None:
    """``[::1]:<port>`` bound and listening, or ``None`` when there is no IPv6 loopback.

    Raises :class:`OSError` for every other failure, ``EADDRINUSE`` included, so
    the start stops rather than leave ``[::1]:<port>`` to another process.
    """
    try:
        return await asyncio.to_thread(bind_once, IPV6_BIND_ADDRESS, port)
    except socket.gaierror as exc:
        # ``::1`` cannot even be resolved to an address here: no IPv6 loopback.
        reason: OSError = exc
    except OSError as exc:
        if exc.errno not in _NO_IPV6_ERRNOS:
            raise
        reason = exc
    logger.info("entry port: no IPv6 loopback on this machine (%s); 127.0.0.1 only", reason)
    return None


def _release(sites: list[web.SockSite], socks: list[socket.socket]) -> None:
    """Close every listener :func:`start` opened, started or not."""
    for site in sites:
        release_site(site)
    for sock in socks:
        with contextlib.suppress(OSError):
            sock.close()


async def start(
    ref: GateRef,
    runner: web.AppRunner,
    value: object,
    dashboard_port: int,
    ssm_port: int | None = None,
) -> list[web.SockSite]:
    """Bind the entry port on both loopback addresses on *runner*. ``[]`` when it is off.

    ``127.0.0.1:<port>`` is always bound; ``[::1]:<port>`` too unless this machine
    has no IPv6 loopback. Raises :class:`EntryPortError` when the validated value
    fails :func:`configured_port` or either address cannot be bound, and then
    leaves no listener and no gate behind. A wrong-typed config value becomes the
    default ``0`` in shared validation, so it binds nothing. The gate is set before
    a site accepts a connection, so a connection on this port is never served
    unmarked.
    """
    port = configured_port(value, dashboard_port, ssm_port)
    if not port:
        return []
    # The gateway's own bind helper, read from the server module, its patch surface.
    from kiro_crew.dashboard import server

    socks: list[socket.socket] = []
    sites: list[web.SockSite] = []
    try:
        # _bind_once sets SO_REUSEADDR on POSIX: without it the port cannot be rebound
        # for a while after a restart and the gateway would not start. The SSM listener
        # binds the same way (reuse_address on POSIX).
        socks.append(await asyncio.to_thread(server._bind_once, BIND_ADDRESS, port))
        ipv6 = await _bind_ipv6_loopback(server._bind_once, port)
        if ipv6 is not None:
            socks.append(ipv6)
        ref.gate = EntryGate(port=port)
        for sock in socks:
            site = web.SockSite(runner, sock)
            # Kept before start(), so a half-started site is released too.
            sites.append(site)
            await site.start()
    except OSError as exc:
        ref.gate = None
        _release(sites, socks)
        raise EntryPortError(f"the entry port could not bind loopback port {port}: {exc}") from exc
    except BaseException:
        ref.gate = None
        _release(sites, socks)
        raise
    logger.info(
        "entry port %d on %s (Crew API only); %s",
        port,
        " and ".join(str(s.getsockname()[0]) for s in socks),
        HOST_HINT,
    )
    return sites


def bound_port(app: object) -> int:
    """The entry port bound for *app*, ``0`` when none is.

    Read from the gate :func:`start` set, so it names the port that listens whatever a
    later read of the config says.
    """
    ref = app.get(ENTRY_GATE_APP_KEY) if isinstance(app, web.Application) else None
    gate = ref.gate if isinstance(ref, GateRef) else None
    return gate.port if isinstance(gate, EntryGate) else 0


def closed_reason(app: object) -> str:
    """Why the entry port of *app* was closed while the gateway runs, ``""`` when it was not."""
    ref = app.get(ENTRY_GATE_APP_KEY) if isinstance(app, web.Application) else None
    return ref.closed if isinstance(ref, GateRef) else ""


def _named_remote(request: web.Request) -> tuple[str, str] | None:
    """The caller and resources to audit when a working ``owner_remote`` credential sent
    *request*, so a use refused here names it as one refused by token auth does."""
    bearer = bearer_credential(request)
    if not bearer:
        return None
    try:
        found = local_authorization.gateway_local_authorization().verify(bearer)
    except Exception:
        logger.warning("Entry gate could not check whose token it refused")
        return None
    if found is None or found.kind != local_authorization.KIND_OWNER_REMOTE:
        return None
    return remote_audit(request, found)


async def _refuse(
    request: web.Request,
    status: int,
    code: str,
    message: str,
    headers: dict[str, str] | None = None,
) -> web.Response:
    """One refusal: its audit row, then the Crew API error body."""

    def write() -> None:
        from kiro_crew.sel import sel

        caller, resources = _named_remote(request) or (request.remote or "", request.path)
        sel().log_api_access(
            caller=caller,
            operation="entry_gate",
            outcome="denied",
            source="entry_gate",
            resources=resources,
            error=code,
            forwarded=is_proxied_request(request),
        )

    try:
        await asyncio.to_thread(write)
    except Exception:
        logger.warning("No audit row written for an entry gate refusal (%s)", code)
    response = contract_error(status, code, message, request_id_for(request), headers=headers)
    if headers and headers.get("Connection") == "close":
        # The header alone asks the caller to go; this closes the connection here.
        response.force_close()
    return response


def _names_loopback(request: web.Request) -> bool:
    parts = _split_authority(request.headers.get("Host", ""))
    return parts is not None and parts[0].lower() in _LOOPBACK_HOSTS


def _is_owner_route(request: web.Request) -> bool:
    """Whether the path, or the route it matched, is an Owner route."""
    resource = request.match_info.route.resource
    return is_owner_path(request.path) or (
        resource is not None and is_owner_path(resource.canonical)
    )


async def _for_remote_owner(request: web.Request) -> bool:
    """Whether token auth is to judge this Owner route in place of the 403 here.

    Only for a route on the ``owner_remote`` list, called with an access token that local
    authorization signed for such a grant. The owner's own session and every app's token
    are refused here as before. Token auth answers an expired or revoked token of such a
    grant 401, so its program knows to ask for the next token.
    """
    if route_key(request) not in crew_api_owner_remote.LISTED:
        return False
    bearer = bearer_credential(request) or ""
    try:
        return await asyncio.to_thread(
            lambda: local_authorization_entry.signed_for_remote_owner(
                local_authorization.gateway_local_authorization(), bearer
            )
        )
    except Exception:
        logger.warning("Entry gate could not check a token's signature")
        return False


@web.middleware
async def entry_gate_middleware(request: web.Request, handler: _Handler) -> web.StreamResponse:
    """Mark and narrow a request that arrived on the entry port."""
    ref = request.app.get(ENTRY_GATE_APP_KEY)
    gate = getattr(ref, "gate", None)
    if isinstance(gate, EntryGate) and not gate.can_read_socket(request):
        # The connection is gone or its socket address cannot be read, so it cannot
        # show that it is not the entry port: refused rather than served as if it
        # arrived on the gateway's own port.
        return await _refuse(
            request, 400, "invalid_request", "The connection's socket cannot be read."
        )
    on_entry_port = isinstance(gate, EntryGate) and gate.owns(request)
    if on_entry_port:
        # First, so every later layer and each refusal below reads it as forwarded.
        request[ENTRY_REQUEST_KEY] = True
    if not on_entry_port:
        return await handler(request)
    if getattr(ref, "closed", ""):
        # The port was closed while the gateway runs. This connection was accepted
        # before that: it is still an entry connection, and it is told to go away.
        return await _refuse(
            request,
            503,
            "instance_unavailable",
            "The entry port is closed.",
            headers={"Connection": "close"},
        )
    if any(name in request.headers for name in LOCAL_CREDENTIAL_HEADERS):
        # A request through the entry is not from one of this machine's own processes.
        return await _refuse(
            request,
            400,
            "local_credential_refused",
            "This machine's local credentials are not accepted on the entry port.",
        )
    # A path no route serves is refused here too: token auth matches internal paths by
    # prefix, so a child of a frozen path would reach a branch that reads a cookie or
    # a query token instead of the bearer. A wrong method on a routed path goes on and
    # is answered 405: token auth picks its branch by path, and a routed Crew API
    # path reads the bearer only.
    no_route = isinstance(request.match_info.http_exception, web.HTTPNotFound)
    if not is_crew_api_path(request.path) or no_route:
        return await _refuse(request, 404, "not_found", "The entry port serves the Crew API only.")
    if not _names_loopback(request):
        return await _refuse(
            request,
            400,
            "invalid_request",
            "On the entry port, Host must name 127.0.0.1, [::1] or localhost.",
        )
    if _is_owner_route(request) and not await _for_remote_owner(request):
        return await _refuse(
            request, 403, "owner_only", "Owner routes are answered on the Crew's own computer."
        )
    # The token exchange is the one route here that takes no bearer: its caller holds
    # an entry grant's secret, not a token yet (crew_api_entry_grants).
    takes_no_bearer = (request.method, request.path) in SECRET_EXCHANGE_ROUTES
    if bearer_credential(request) is None and not takes_no_bearer:
        return await _refuse(request, 401, "invalid_token", "Token required.")
    return await handler(request)
