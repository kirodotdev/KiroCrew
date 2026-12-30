"""The owner's own request through ``tailscale serve``, admitted without a token.

With the Shared Crew preview's direct tailnet listener active, identity trust
switched on and a login allowlist, a request the kernel proves came from the
Tailscale daemon and whose ``whois`` login is this machine's own Tailscale user
is the owner's, as on the direct listener, and needs no token. Everything else
gets ``(None, None)`` and the token flow; an irreversible action without the
confirmation header gets the owner's peer with a 428.

Left to the token flow: a host whose proof names only the socket owner's uid
(Linux), a bearer on any path, a ``?token=`` on a Crew API path, an app credential
(it keeps its scope) and a request with an internal secret.
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from typing import TYPE_CHECKING, Any, Awaitable, Callable

from aiohttp import web

from kiro_crew.dashboard import crew_api_auth, tailnet_owner, tailnet_proxy_proof
from kiro_crew.dashboard.crew_api_errors import is_crew_api_path
from kiro_crew.dashboard.tailnet import (
    ForwardedPeer,
    TailnetTrust,
    login_allowed,
    resolve_forwarded_peer,
)
from kiro_crew.dashboard.token_auth_tokens import (
    _cookie_port_from_host,
    validate_token_with_app_off_loop,
)
from kiro_crew.executors import subprocess_executor

if TYPE_CHECKING:
    from kiro_crew.dashboard.tailnet_direct import DirectGate, SelfNode


logger = logging.getLogger(__name__)

#: What the daemon said about this machine when a connection first reached the
#: owner arm: its own node when serve reaches the gateway only through an HTTP
#: handler, ``None`` when a raw TCP forward does. A connection keeps the nature it
#: was accepted with, so the answer stays true for as long as the connection does.
_connections: "weakref.WeakKeyDictionary[Any, SelfNode | None]" = weakref.WeakKeyDictionary()


def _serves_ssh(status: Any) -> bool:
    """Whether this node runs the Tailscale SSH server, which can relay raw TCP to loopback.

    ``ssh -L`` through it reaches the gateway from the daemon with the client's own
    bytes, so a forwarded header on such a connection proves nothing.
    """
    self_node = status.get("Self") if isinstance(status, dict) else None
    return isinstance(self_node, dict) and bool(self_node.get("SSH_HostKeys"))


def _read_machine(port: int) -> tuple[bool, SelfNode | None]:
    """``(definite, node)``: serve's reach to local *port* and this machine's node. Blocking.

    ``X-Forwarded-For`` is the daemon's word only when serve's HTTP proxy writes
    it; a raw TCP forward to *port* passes the client's own header through, so a
    tailnet peer could name the owner's address. ``definite`` is false for a read
    that failed, which proves nothing and is not remembered.
    """
    from kiro_crew.dashboard import tailnet_localapi, tailnet_serve
    from kiro_crew.dashboard.tailnet_direct import parse_status

    forwards = tailnet_serve.tcp_forwards_to(port)
    if forwards is None:
        return False, None
    if forwards:
        return True, None
    data = tailnet_localapi.status().data
    if _serves_ssh(data):
        return True, None
    node = parse_status(data)
    complete = node is not None and bool(node.addresses and node.login and node.user_id)
    return complete, node


async def _machine(
    request: web.Request, gate: DirectGate, *, fresh: bool = False
) -> SelfNode | None:
    """This machine's node as the daemon reports it now, for a connection serve reached over HTTP.

    Read once per connection, so a re-enrolled address or a new raw TCP forward
    shows on the next connection instead of waiting out a timer. ``None`` when serve
    forwards raw TCP, or the daemon cannot be read. *fresh* skips what the connection
    remembered and asks the daemon again.
    """
    transport = getattr(request, "transport", None)
    if not fresh and transport is not None and transport in _connections:
        return _connections[transport]
    loop = asyncio.get_running_loop()
    definite, node = await loop.run_in_executor(subprocess_executor(), _read_machine, gate.port)
    if not definite:
        return None
    if transport is not None:
        _connections[transport] = node
    return node


def _configured(login: str, allowed: tuple[str, ...]) -> bool:
    """Whether *login* is on the operator's own list, whatever the live access set says."""
    return any(login.lower() == entry.strip().lower() for entry in allowed)


async def _carries_credential(request: web.Request, port: int) -> bool:
    """Whether a sign-in link, or a session cookie that validates, rides on *request*.

    Either stays with the token flow, which exchanges the link and bounds what a
    session may mint; only an absent or stale cookie gets the token-free path.
    """
    if request.query.get("token"):
        return True
    cookie = request.cookies.get(f"mc_token_{_cookie_port_from_host(request, port)}", "")
    return (
        bool(cookie) and (await validate_token_with_app_off_loop(cookie, use_session_exp=True))[0]
    )


def _qualifies(candidate: ForwardedPeer, own: SelfNode, trust: TailnetTrust) -> bool:
    """Whether the daemon-named *candidate* is the owner on a device other than this one."""
    # Imported here: the direct listener's modules load only once the gate exists.
    from kiro_crew.dashboard.tailnet_direct import is_owner_login

    return not (
        # A process on this machine dialling its own MagicDNS name reaches serve as
        # the machine's own address; the caller is local, not the owner's device.
        candidate.address in own.addresses
        or not _configured(candidate.login, trust.allowed_logins)
        or not login_allowed(candidate.login, trust.allowed_logins)
        or not is_owner_login(candidate.login, own)
    )


async def admit(
    request: web.Request,
    peer: ForwardedPeer | None,
    *,
    gate: DirectGate | None,
    trust: TailnetTrust | None,
    port: int,
) -> tuple[ForwardedPeer | None, web.Response | None]:
    """``(peer, None)`` to admit the owner, ``(peer, 428)`` to refuse their irreversible action, else ``(None, None)``.

    *peer* is the forwarded peer the middleware already resolved, if any. The
    switch is the operator's own opt-in: ``trust_identity`` with a readable,
    non-empty allowlist that names the owner. A policy that is only partly
    readable (``identity_unknown``) makes the token flow stricter and grants
    nothing here. The serve configuration and session checks run only once the
    peer qualifies: serve must reach this port through an HTTP handler on this connection, and a
    request with a sign-in link or a valid session cookie stays with the token flow.
    """
    from kiro_crew.shared_crew.preview import preview_enabled

    if (
        gate is None
        or trust is None
        or not trust.trust_identity
        or trust.identity_unknown
        or not trust.allowed_logins
        or not preview_enabled()
        # Granting access needs the process that holds the socket, not only its uid.
        or not tailnet_proxy_proof.proves_holder()
    ):
        return None, None
    if "X-Internal-Secret" in request.headers or tailnet_owner.carries_app_credential(
        request, port
    ):
        return None, None
    # A bearer is a programmatic client's credential, on the Crew API and on the
    # mixed routes an OpenAI-compatible client calls; the dashboard never sends one.
    if crew_api_auth.bearer_credential(request) is not None or (
        is_crew_api_path(request.path) and "token" in request.query
    ):
        return None, None
    if request.headers.get("Upgrade", "").lower() == "websocket":
        # A socket sends owner data before its first re-check, so its upgrade needs
        # the daemon's answer now, as the direct listener's does.
        candidate = await resolve_forwarded_peer(request, trust, fresh=True)
    else:
        candidate = peer if peer is not None else await resolve_forwarded_peer(request, trust)
    if (
        candidate is None
        or not _configured(candidate.login, trust.allowed_logins)
        or not login_allowed(candidate.login, trust.allowed_logins)
    ):
        return None, None
    if await _carries_credential(request, port):
        return None, None
    own = await _machine(request, gate)
    if own is None or not _qualifies(candidate, own, trust):
        return None, None
    _subject, unconfirmed = tailnet_owner.admit_owner(request)
    return candidate, unconfirmed


async def _still_owner(
    request: web.Request, peer: ForwardedPeer, gate: DirectGate, trust: TailnetTrust
) -> bool:
    """Whether the daemon, asked now, still names *peer* as the owner on another device."""
    again = await resolve_forwarded_peer(request, trust, fresh=True)
    if again is None or again.address != peer.address or again.login.lower() != peer.login.lower():
        return False
    own = await _machine(request, gate, fresh=True)
    return own is not None and _qualifies(again, own, trust)


async def run_with_reverify(
    request: web.Request,
    peer: ForwardedPeer,
    handler: Callable[[web.Request], Awaitable[Any]],
    *,
    gate: DirectGate,
    trust: TailnetTrust,
) -> Any:
    """Run *handler*, closing the connection when *peer* stops being the verified owner.

    For a WebSocket or an event stream: the daemon is asked again every
    ``WEBSOCKET_REVERIFY_SECS``, serve's configuration and this machine's node
    included, and a peer it stops naming as the owner, or cannot name at all, loses
    the connection. A short request finishes first.
    """
    from kiro_crew.dashboard.tailnet_direct import WEBSOCKET_REVERIFY_SECS

    async def _watch() -> None:
        while True:
            await asyncio.sleep(WEBSOCKET_REVERIFY_SECS)
            try:
                verified = await _still_owner(request, peer, gate, trust)
            except Exception:  # noqa: BLE001 - a check that cannot run verifies nobody
                logger.debug("tailnet serve owner re-check failed to run", exc_info=True)
                verified = False
            if not verified:
                logger.info("tailnet serve owner no longer verifies; closing its connection")
                transport = getattr(request, "transport", None)
                if transport is not None:
                    transport.close()
                return

    watcher = asyncio.create_task(_watch())
    try:
        return await handler(request)
    finally:
        watcher.cancel()
