"""The relay-path header rule, and the seam the Crew's relay client hands requests through.

The rule: Crew trusts ``x-kiro-relay-user`` only on a request its own relay client
handed over, never on a local, tailnet, tunnel or any other request; on those, the
client-sent strip just inside this layer drops every ``x-kiro-relay-*`` header.

How a request is "handed over". The relay client runs in this process. It turns each
request the relay sends down the host connection into an HTTP request to this
gateway's own loopback listener, and builds that request's headers with
:meth:`RelayIngress.stamp_headers`. The stamp drops every relay header the person's
client sent, then adds ``x-kiro-relay-user`` from the relay's own message and the
per-process handover credential. The credential is random, lives only in this
process's memory, is never written to disk, the environment or a log, and is rotated
whenever the host connection is unbound, so no other process on the machine can mark
a request as the relay's.

:func:`relay_ingress_middleware` runs right after route latency in both gateway
chains, outer to every other layer that reads a header. It does exactly one of three
things:

* no handover credential, or the relay is off: hand the request on unchanged, so the
  client-sent strip just inside drops every relay header it carries and it is served
  as the ordinary local, tailnet or tunnel request it is;
* a handover that does not verify, arrives on any transport but loopback TCP, names
  no valid person, or names someone this Crew does not honor: refuse it, typed;
* a verified handover: apply the remote limits, send a plain page load of the bare
  root to ``/chat`` (the relay root is the Crew address the control plane hands
  out), and otherwise serve a copy of the request
  with every relay header removed, ``request.remote`` set to
  :data:`~.caller.RELAY_REMOTE`, and the caller published under
  :data:`~.caller.RELAY_CALLER_KEY` for token auth.

The client-sent strip (:mod:`kiro_crew.dashboard.relay_headers`) sits just inside
this layer, reads the same prefix, ``relay_headers.RELAY_HEADER_PREFIX``, and is the
one place a client-sent relay header is dropped. A verified handover this layer
serves carries no relay header, so the strip passes it through as the same object
and cannot clone away the identity set here (a clone would reset ``request.remote``
to the socket's peer).

Off unless the relay is selected (``edition_locks.relay_selected``). Otherwise no :class:`RelayIngress` accepts a
stamp, so the only behaviour left is the strip.
"""

from __future__ import annotations

import hmac
import logging
import secrets
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from aiohttp import web
from multidict import CIMultiDict

from kiro_crew.dashboard.kiro_relay.caller import (
    RELAY_CALLER_KEY,
    RELAY_HANDOVER_HEADER,
    RELAY_REMOTE,
    RELAY_USER_EMAIL_HEADER,
    RELAY_USER_HEADER,
    RELAY_USER_NAME_HEADER,
    HostBinding,
    decode_display_name,
    display_email,
    encode_display_name,
    is_kiro_user_id,
    published_relay_caller,
)
from kiro_crew.dashboard.kiro_relay.limits import RemoteLimit, remote_limit_for
from kiro_crew.dashboard.origin import request_is_unix_socket
from kiro_crew.dashboard.relay_headers import without_relay_headers
from kiro_crew.dashboard.urls import is_loopback

logger = logging.getLogger(__name__)

#: aiohttp app key holding the app's :class:`RelayIngress`. Absent on the headless
#: API server, which serves no relay, so the rule hands every request on there.
RELAY_INGRESS_APP_KEY = "kiro_relay_ingress"

_Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

#: Refusals of the handover itself, beside the remote limits in :mod:`.limits`.
HANDOVER_INVALID = RemoteLimit(
    "relay_handover_invalid", "This request didn't come from the Crew's relay client."
)
HANDOVER_TRANSPORT = RemoteLimit(
    "relay_handover_transport", "The relay client hands requests over loopback TCP only."
)
NOT_CONNECTED = RemoteLimit("relay_not_connected", "The Crew isn't connected to the relay.")
USER_INVALID = RemoteLimit("relay_user_invalid", "The relay didn't name one valid Kiro user.")
NOT_OWNER = RemoteLimit("relay_not_owner", "Only this Crew's owner can reach it through the relay.")
#: A request carrying a relay header whose headers cannot be rebuilt without it.
HEADER_INVALID = RemoteLimit("relay_header_invalid", "A request header couldn't be read.")


class RelayIngressError(RuntimeError):
    """The relay client asked for something the ingress cannot do in its state."""


class RelayIngress:
    """The relay client's door into this gateway: one per dashboard app.

    The relay client calls :meth:`bind_host` once its host connection is up, with
    what the lease told it (the Crew's kind and, for a personal Crew, its owner's
    Kiro user ID), :meth:`stamp_headers` for every request it hands over, and
    :meth:`unbind_host` when the connection ends. Every method runs on the event
    loop; the binding is an immutable value swapped in one assignment.
    """

    def __init__(
        self, *, enabled: bool, handle_email_domains: Iterable[str] = (), team_capable: bool = True
    ) -> None:
        self._enabled = bool(enabled)
        # Whether the lease settings the relay client started with could bind this
        # Crew as a team (a team key or a workload identity, not the Crew's own Kiro
        # sign-in). Fixed at gateway start, as the client's settings are, so an
        # unbound window answers from what the running client will lease as.
        self._team_capable = team_capable is not False
        self._handover = secrets.token_urlsafe(32) if self._enabled else ""
        self._binding: HostBinding | None = None
        self._handle_email_domains = frozenset(handle_email_domains)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def team_capable(self) -> bool:
        return self._team_capable

    @property
    def handle_email_domains(self) -> frozenset[str]:
        """``tunnel.relay_handle_email_domains``: labels only, read on each request."""
        return self._handle_email_domains

    def set_handle_email_domains(self, domains: Iterable[str]) -> None:
        """Adopt a saved ``tunnel.relay_handle_email_domains``; the next request labels by it."""
        self._handle_email_domains = frozenset(domains)

    @property
    def binding(self) -> HostBinding | None:
        return self._binding

    def bind_host(self, binding: HostBinding) -> None:
        """Start honoring stamps for the host connection *binding* describes."""
        if not self._enabled:
            raise RelayIngressError("the relay is off")
        if not isinstance(binding, HostBinding):
            raise TypeError("binding must be a HostBinding")
        self._binding = binding

    def unbind_host(self) -> None:
        """Stop honoring stamps, and retire the handover credential they carried."""
        self._binding = None
        if self._enabled:
            self._handover = secrets.token_urlsafe(32)

    def stamp_headers(
        self,
        client_headers: Iterable[tuple[str, str]],
        *,
        relay_user: str,
        relay_email: str = "",
        relay_name: str = "",
    ) -> CIMultiDict[str]:
        """The headers for one handed-over request.

        *client_headers* are the person's request headers as the relay forwarded
        them; *relay_user* is the verified ID from the relay's own message. Any
        relay header among *client_headers* is dropped first, so the stamp always
        overwrites a client value, never sits beside it. *relay_email* and
        *relay_name* are the display labels from the same message: each is stamped
        only when it is a valid, non-empty label, and a bad one is left off rather
        than refusing the request.
        """
        if not self._enabled:
            raise RelayIngressError("the relay is off")
        if self._binding is None:
            raise RelayIngressError("no host connection is bound")
        if not is_kiro_user_id(relay_user):
            raise ValueError("relay_user is not a Kiro user ID")
        stamped = without_relay_headers(client_headers)
        stamped[RELAY_USER_HEADER] = relay_user
        email = display_email(relay_email)
        if email:
            stamped[RELAY_USER_EMAIL_HEADER] = email
        if relay_name:
            try:
                stamped[RELAY_USER_NAME_HEADER] = encode_display_name(relay_name)
            except ValueError:
                pass
        stamped[RELAY_HANDOVER_HEADER] = self._handover
        return stamped

    def handed_over(self, presented: str) -> bool:
        """Whether *presented* is the live handover credential."""
        if not self._enabled or not self._handover or not isinstance(presented, str):
            return False
        # Bytes, so attacker-chosen non-ASCII header text gets a verdict, not a TypeError.
        return hmac.compare_digest(
            presented.encode("utf-8", "surrogatepass"),
            self._handover.encode("utf-8", "surrogatepass"),
        )


#: The app's relay ingress: the one holder, read by the sharing gate
#: (``caller.relay_team_may_reach``) and by the relay client
#: (``relay_client.provider.gateway_ingress``). Kept here, in the light ingress
#: module, so the boot path publishes it without importing the relay client;
#: ``relay_client.provider.publish_gateway_ingress`` writes through to it when the
#: tunnel starts.
_published_ingress: RelayIngress | None = None


def published_relay_ingress() -> RelayIngress | None:
    """The relay ingress published at app build, or None when the relay is not selected."""
    return _published_ingress


def install_relay_ingress(app: Any, cfg: Any) -> RelayIngress:
    """Build the app's relay ingress from *cfg* and publish it before any request.

    Built off unless the relay is selected (``edition_locks.relay_selected``), and
    ``team_capable`` from the lease settings the relay client starts with. When the
    relay is selected the ingress is published for the sharing gate here, at app
    build, so a chat or route that runs before the tunnel starts already sees the
    relay on and unbound (``caller.relay_team_may_reach``), never "no relay". No
    relay client module is imported here.
    """
    global _published_ingress
    from kiro_crew.edition_locks import relay_selected
    from kiro_crew.remote_control.hosting import personal_sign_in

    selected = relay_selected(cfg)
    ingress = RelayIngress(
        enabled=selected,
        handle_email_domains=cfg.tunnel.relay_handle_email_domains,
        team_capable=not personal_sign_in(cfg.tunnel),
    )
    app[RELAY_INGRESS_APP_KEY] = ingress
    _published_ingress = ingress if selected else None
    return ingress


def _clone(request: web.Request, **changes: Any) -> web.Request | None:
    """*request* with every relay header dropped, plus *changes*.

    ``None`` when the clone cannot re-encode a header value: the caller refuses
    such a request rather than serving it with its relay header.
    """
    try:
        return request.clone(headers=without_relay_headers(request.headers.items()), **changes)
    except UnicodeEncodeError:
        return None


def _audit_refusal(
    request: web.Request,
    caller_label: str,
    limit: RemoteLimit,
    *,
    operation: str = "relay_ingress",
) -> None:
    """Record one refusal of a relayed request in the SEL, best-effort."""
    try:
        from kiro_crew.sel import sel

        sel().log_api_access(
            caller=caller_label or (request.remote or ""),
            forwarded=True,
            operation=operation,
            outcome="denied",
            source="kiro_relay",
            resources=request.path,
            error=limit.code,
        )
    except Exception:
        logger.debug("relay ingress refusal audit failed", exc_info=True)


def _refuse(
    request: web.Request, caller_label: str, limit: RemoteLimit, *, status: int = 403
) -> web.Response:
    _audit_refusal(request, caller_label, limit)
    return web.json_response({"error": limit.message, "code": limit.code}, status=status)


def refuse_relayed(request: web.Request, limit: RemoteLimit, *, operation: str) -> web.Response:
    """A handler's typed 403 for an admitted relayed request, with the ingress's SEL row.

    For a remote limit a handler applies itself, where the path alone cannot decide
    it (the request body names the resource), so the refusal reads the same in the
    security event log as one the ingress gave.
    """
    caller = published_relay_caller(request)
    _audit_refusal(request, caller.audit_label if caller else "", limit, operation=operation)
    return web.json_response({"error": limit.message, "code": limit.code}, status=403)


def _display_labels(request: web.Request) -> dict[str, str]:
    """The email and name a verified handover carries, each ``""`` when absent or bad.

    Labels only: a repeated, malformed or over-long value is ignored and the request
    is still served, never refused for it.
    """
    emails = request.headers.getall(RELAY_USER_EMAIL_HEADER, [])
    names = request.headers.getall(RELAY_USER_NAME_HEADER, [])
    return {
        "email": display_email(emails[0]) if len(emails) == 1 else "",
        "display_name": decode_display_name(names[0]) if len(names) == 1 else "",
    }


#: Where a relayed request for the bare root is sent: the dashboard's home page.
RELAY_ROOT_REDIRECT = "/chat"


def _is_bare_root_page_request(request: web.Request) -> bool:
    """Whether *request* is a plain page load of ``/``: GET or HEAD, no query, no upgrade.

    Only this one shape is redirected. ``raw_path`` carries the query, so ``/?x`` is
    left to the dashboard as before, rather than this layer deciding whether a
    redirect should carry the query. A WebSocket upgrade is never answered with a
    redirect.
    """
    return (
        request.method in ("GET", "HEAD")
        and request.raw_path == "/"
        and "Upgrade" not in request.headers
    )


async def _serve_handover(
    request: web.Request,
    handler: _Handler,
    ingress: RelayIngress,
    strict_internal_paths: frozenset[str],
) -> web.StreamResponse:
    """Verify a request presenting the handover credential, then serve or refuse it."""
    presented = request.headers.getall(RELAY_HANDOVER_HEADER, [])
    if len(presented) != 1 or not ingress.handed_over(presented[0]):
        return _refuse(request, "", HANDOVER_INVALID)
    # The relay client dials the loopback TCP listener. A credential arriving any
    # other way (the Unix socket, which several gates trust as local; a widened
    # bind) did not come from it.
    if request_is_unix_socket(request) or not is_loopback(request.remote or ""):
        return _refuse(request, "", HANDOVER_TRANSPORT)
    binding = ingress.binding
    if binding is None:
        return _refuse(request, "", NOT_CONNECTED)
    users = request.headers.getall(RELAY_USER_HEADER, [])
    if len(users) != 1 or not is_kiro_user_id(users[0]):
        return _refuse(request, "", USER_INVALID)
    caller = binding.caller_for(users[0], **_display_labels(request))
    if caller is None:
        return _refuse(request, f"relay:{users[0]}", NOT_OWNER)
    limit = remote_limit_for(
        request.path, request.headers, caller, strict_internal_paths=strict_internal_paths
    )
    if limit is not None:
        return _refuse(request, caller.audit_label, limit)
    relayed = _clone(request, remote=RELAY_REMOTE)
    if relayed is None:
        return _refuse(request, caller.audit_label, HEADER_INVALID, status=400)
    if _is_bare_root_page_request(relayed):
        # The address the control plane hands out for a Crew is its relay root, and
        # the dashboard's home is /chat. Relative, so the browser stays on the relay
        # host.
        raise web.HTTPFound(location=RELAY_ROOT_REDIRECT)
    relayed[RELAY_CALLER_KEY] = caller
    return await handler(relayed)


def relay_ingress_middleware(*, strict_internal_paths: frozenset[str]) -> Any:
    """The relay-path header rule as a middleware, outermost in both gateway chains.

    *strict_internal_paths* is the strict internal set the chain's token auth is
    built with, so the local-only limit refuses exactly the paths token auth keeps
    to loopback plus the internal secret.
    """

    @web.middleware  # type: ignore[misc]
    async def _relay_ingress(request: web.Request, handler: _Handler) -> web.StreamResponse:
        """Apply the rule before any other layer reads a header."""
        ingress = request.app.get(RELAY_INGRESS_APP_KEY)
        if (
            isinstance(ingress, RelayIngress)
            and ingress.enabled
            and RELAY_HANDOVER_HEADER in request.headers
        ):
            return await _serve_handover(request, handler, ingress, strict_internal_paths)
        # Not the relay client's request: the client-sent strip just inside this
        # layer drops whatever relay header it carries.
        return await handler(request)

    _relay_ingress._is_relay_ingress = True  # type: ignore[attr-defined]
    return _relay_ingress
