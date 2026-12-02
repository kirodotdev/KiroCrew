"""The pane-relay capability store and the owner-only route that mints one.

A Remote Crew pane is an iframe the hub frames at
``http://<page host>:<forward port>`` -- a loopback port only the hub has, so a
hub reached over an HTTPS tunnel or Tailscale Serve cannot open it. The relay
(RFC ``docs/request-for-change/rfc-remote-crew-pane-relay.md``) will serve the
pane under ``/instance-pane/<capability>/...`` on the hub's own origin and forward
each request over the forward the hub already holds.

This module holds the capability layer only: the in-memory capability store and
the owner-only mint route. A capability is a short-lived, pane-scoped bearer
secret that a later phase's relay route will trade for one instance's forward.
This is the DARK first slice -- the store and the mint ship here, and NOTHING
consumes a capability yet. The relay route that would forward a request, and its
auth and CSRF exemptions, wait for the phase whose pane consumer defines the route
set the relay must allowlist. Minting is owner-only, refused while the
``instances.pane_relay`` setting is off, and refused unless that instance's
forward is up; with the setting on, a capability is minted and audited but opens
no pane, because nothing reads it.

The store holds every capability only in memory, keyed by a hash of the secret so
a store dump never reveals a live capability.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from dataclasses import dataclass

from aiohttp import web

from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard.handlers_instances_gate import (
    _audit,
    _guard,
    _manager_unavailable_response,
)
from kiro_crew.dashboard.origin import is_entry_request
from kiro_crew.dashboard.tailnet import TailnetTrust, peer_pin_key, resolve_forwarded_peer
from kiro_crew.instances.ssh_tunnel_manager import TunnelState

logger = logging.getLogger(__name__)

#: 32 random bytes, URL-safe. A bearer secret in a URL, never written to disk.
_CAPABILITY_BYTES = 32

#: A capability is valid for 15 minutes from the mint or the last renewal, and
#: never past 1 hour from the first mint however often it is renewed.
CAPABILITY_TTL_SECS = 15 * 60
CAPABILITY_HARD_TTL_SECS = 60 * 60


def _hash_capability(capability: str) -> str:
    """The store key for a capability: its SHA-256, so the plaintext is never a
    key and a store dump never reveals a live capability."""
    return hashlib.sha256(capability.encode("utf-8")).hexdigest()


@dataclass
class PaneCapability:
    """One minted capability's binding. Held only in the store, never on disk.

    ``forward_generation`` is the forward's ``connected_at`` time: a forward
    rebuilt on a new port gets a fresh one, so a capability minted against the
    old forward stops validating. ``peer`` is the pin key the mint was made from,
    the same key a hub session is pinned to; the relay route (a later slice) pins
    each request to it, because a capability request carries no hub credential
    that would trigger the pin on its own.
    """

    instance_id: str
    forward_generation: float
    forward_port: int
    pane_slot: str
    peer: str
    minted_at: float
    expires_at: float
    hard_expires_at: float

    def is_live(self, now: float) -> bool:
        """Whether the capability has neither lapsed nor hit its hard cap."""
        return now < self.expires_at and now < self.hard_expires_at


class PaneCapabilityStore:
    """In-memory store of live pane capabilities, keyed by a hash of the secret.

    One per gateway, held on the dashboard app. Every capability dies with the
    gateway because nothing here is persisted. Every method runs on the event
    loop with no ``await``, so the store is serialized by the loop; it is not
    safe for calls from arbitrary threads.
    """

    def __init__(self) -> None:
        self._by_hash: dict[str, PaneCapability] = {}

    def _prune(self, now: float) -> None:
        """Drop every lapsed entry. Called on each mint so an abandoned
        capability, never looked up again, cannot sit in the store until the
        gateway restarts."""
        self._by_hash = {h: e for h, e in self._by_hash.items() if e.is_live(now)}

    def mint(
        self,
        *,
        instance_id: str,
        forward_generation: float,
        forward_port: int,
        pane_slot: str,
        peer: str,
        now: float | None = None,
    ) -> str:
        """Mint a capability for one pane and return its secret. The secret is
        the only time the plaintext exists outside the caller; the store keeps
        only its hash."""
        now = time.monotonic() if now is None else now
        self._prune(now)
        capability = secrets.token_urlsafe(_CAPABILITY_BYTES)
        entry = PaneCapability(
            instance_id=instance_id,
            forward_generation=forward_generation,
            forward_port=forward_port,
            pane_slot=pane_slot,
            peer=peer,
            minted_at=now,
            expires_at=now + CAPABILITY_TTL_SECS,
            hard_expires_at=now + CAPABILITY_HARD_TTL_SECS,
        )
        self._by_hash[_hash_capability(capability)] = entry
        return capability

    def lookup(self, capability: str, *, now: float | None = None) -> PaneCapability | None:
        """The live entry for *capability*, or ``None`` for an unknown, expired
        or hard-expired one. The hash is computed either way and a lapsed entry
        is dropped and answered ``None``, the same answer an unknown capability
        gets, so a caller cannot tell the two apart by the reply. (The 256-bit
        random secret, not a constant-time path, is what makes the capability
        unguessable; this does not claim timing indistinguishability.)"""
        now = time.monotonic() if now is None else now
        digest = _hash_capability(capability)
        entry = self._by_hash.get(digest)
        if entry is None:
            return None
        if not entry.is_live(now):
            # Drop the lapsed entry so the store does not grow; the answer is the
            # same ``None`` an unknown capability gets.
            self._by_hash.pop(digest, None)
            return None
        return entry

    def __len__(self) -> int:
        return len(self._by_hash)


#: Typed key the store is held under on the dashboard ``web.Application``. A
#: typed ``AppKey`` is aiohttp's supported slot and is set while the application
#: is built, before it is frozen.
PANE_CAPABILITY_STORE_KEY: web.AppKey[PaneCapabilityStore] = web.AppKey(
    "pane_capability_store", PaneCapabilityStore
)


def init_store(app: web.Application) -> PaneCapabilityStore:
    """Create and attach the pane-capability store. Called once while the
    dashboard application is built, so the slot is never written after
    aiohttp freezes the application on startup."""
    store = PaneCapabilityStore()
    app[PANE_CAPABILITY_STORE_KEY] = store
    return store


def get_store(app: web.Application) -> PaneCapabilityStore:
    """The dashboard's pane-capability store. :func:`init_store` set it while the
    application was built, so it is always present here."""
    return app[PANE_CAPABILITY_STORE_KEY]


async def _mint_peer_key(request: web.Request) -> str:
    """The pin key the mint binds the capability to -- the SAME key a hub session
    gets (RFC §2), so the relay slice can pin a request the way the dashboard
    pins a session. With a tailnet peer resolved (Tailscale Serve plus
    ``trust_identity`` and ``allowed_logins``) the key names the login and node;
    otherwise it falls back to ``ip:127.0.0.1`` on the entry port, or
    ``ip:<remote>``, which behind a same-host tunnel is loopback and so does not
    separate clients (open question 2)."""
    trust: TailnetTrust | None = request.app.get("tailnet_trust")
    if trust is not None and trust.enforces_identity:
        peer = await resolve_forwarded_peer(request, trust)
        if peer is not None:
            return peer_pin_key(peer, trust.pin_scope)
    if is_entry_request(request):
        # Every connection on the entry port is the same-machine proxy, which
        # dials loopback.
        return "ip:127.0.0.1"
    return f"ip:{request.remote or 'unknown'}"


async def api_instances_pane_relay(request: web.Request) -> web.Response:
    """POST /api/instances/{id}/pane-relay -- mint a pane-relay capability.

    Owner-only (via the shared instances gate). Refused with 403 while the
    ``instances.pane_relay`` setting is off, and refused with 409 unless the
    instance's forward is up. On success returns the capability secret and its
    lifetime to the owner's browser only; the capability is never logged.
    """
    instance_id = request.match_info.get("id", "")
    denied = _guard(request, "pane_relay_mint")
    if denied is not None:
        # _guard audits its own owner/enabled denials; nothing more to add here.
        return denied

    cfg = KiroCrewConfig.load()
    if not cfg.instances.pane_relay:
        # Default-off: while the relay is off nothing is minted. A dedicated code
        # so the dashboard can word it without parsing prose, like the
        # feature-disabled answer the shared gate gives. Audited like the sibling
        # token mints: a refused capability mint is a security event too.
        _audit("pane_relay_mint", "denied", request_id=instance_id, error="pane_relay disabled")
        return web.json_response(
            {
                "error": "the remote pane relay is off (set instances.pane_relay=true)",
                "code": "pane_relay_disabled",
            },
            status=403,
        )

    mgr = getattr(request.app["state"], "instances_manager", None)
    if mgr is None:
        _audit("pane_relay_mint", "denied", request_id=instance_id, error="manager unavailable")
        return _manager_unavailable_response()

    status = mgr.status(instance_id)
    if status is None or status.state is not TunnelState.CONNECTED or not status.local_port:
        # No live forward to relay to. A capability minted now would name a
        # forward that is not there, so refuse rather than mint a dead one.
        _audit("pane_relay_mint", "denied", request_id=instance_id, error="forward down")
        return web.json_response(
            {
                "error": "the instance's forward is not up; connect it first",
                "code": "forward_down",
            },
            status=409,
        )

    pane_slot = request.query.get("pane_slot", "")
    peer = await _mint_peer_key(request)
    store = get_store(request.app)
    capability = store.mint(
        instance_id=instance_id,
        forward_generation=status.connected_at,
        forward_port=status.local_port,
        pane_slot=pane_slot,
        peer=peer,
    )
    # The mint is a security event: record that a pane capability was minted, for
    # which instance. The capability itself is a bearer secret and is NEVER put in
    # the record.
    _audit("pane_relay_mint", "success", request_id=instance_id)
    # Delivered to the owner's browser only. Never logged, never in a list or a
    # status; the capability is a bearer secret in a URL. ``no-store`` keeps the
    # browser and any intermediary from retaining the secret in a cache.
    return web.json_response(
        {
            "capability": capability,
            "expires_in_secs": CAPABILITY_TTL_SECS,
            "hard_expires_in_secs": CAPABILITY_HARD_TTL_SECS,
        },
        headers={"Cache-Control": "no-store"},
    )
