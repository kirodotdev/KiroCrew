"""The pane-relay capability store and the owner-only route that mints one.

A Remote Crew pane is an iframe the hub frames at
``http://<page host>:<forward port>`` -- a loopback port only the hub has, so a
hub reached over an HTTPS tunnel or Tailscale Serve cannot open it. The relay
(RFC ``docs/request-for-change/rfc-remote-crew-pane-relay.md``) serves the pane
under ``/instance-pane/<capability>/...`` on the hub's own origin and forwards each
request over the forward the hub already holds.

This module holds the capability layer: the in-memory capability store and the
owner-only mint and renew routes. A capability is a short-lived, pane-scoped bearer
secret that the relay route (``instance_pane_relay_route``) trades for one
instance's forward. Minting and renewing are owner-only, refused while the
``instances.pane_relay`` setting is off, and a mint is refused unless that
instance's forward is up. Renewal carries the original one-hour hard deadline
forward, so an open pane cannot extend relay authority past it.

The store holds every capability only in memory, keyed by a hash of the secret so
a store dump never reveals a live capability.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from dataclasses import dataclass, field

from aiohttp import web

from kiro_crew import platform_compat
from kiro_crew.config import KiroCrewConfig
from kiro_crew.dashboard import tailnet_live
from kiro_crew.dashboard.handlers_instances_gate import (
    _audit,
    _guard,
    _manager_unavailable_response,
)
from kiro_crew.dashboard.instance_pane_bounds import CapabilityBounds
from kiro_crew.dashboard.instance_pane_doc_capability import DocCapabilityStore
from kiro_crew.dashboard.instance_pane_store_slot import PANE_STORE_SLOT_KEY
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
#: The most live pane capabilities the store holds. Each mint prunes and scans the
#: store, and nothing else bounds how often an owner's dashboard mints, so past the
#: count the oldest is dropped.
#: shortcut: 64 is far above the panes one dashboard keeps warm (its warm-set cap);
#: raise it only if a real dashboard is seen losing a pane it still shows.
CAPABILITY_MAX_LIVE = 64
#: The longest ``pane_slot`` a mint keeps, so each kept capability is bounded too.
PANE_SLOT_MAX_CHARS = 512


def _hash_capability(capability: str) -> str:
    """The store key for a capability: its SHA-256, so the plaintext is never a
    key and a store dump never reveals a live capability. ``surrogatepass`` because
    the renew body's JSON can hold a lone surrogate, which must miss, not raise."""
    return hashlib.sha256(capability.encode("utf-8", "surrogatepass")).hexdigest()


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
    #: The request rate and open-socket count this capability may spend, kept for
    #: its whole life: a renewal extends the entry in place and keeps them.
    bounds: CapabilityBounds = field(default_factory=CapabilityBounds)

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
        #: The per-document capabilities minted under these pane capabilities.
        self.docs = DocCapabilityStore()

    def is_live_digest(self, digest: str, *, now: float | None = None) -> bool:
        """Whether the pane capability with this hash is still live. A doc
        capability holds its pane capability only by hash, and dies with it."""
        now = platform_compat.deadline_now() if now is None else now
        entry = self._by_hash.get(digest)
        return entry is not None and entry.is_live(now)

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
        now = platform_compat.deadline_now() if now is None else now
        self._prune(now)
        while len(self._by_hash) >= CAPABILITY_MAX_LIVE:
            # Insertion order is mint order, so the first key is the oldest.
            del self._by_hash[next(iter(self._by_hash))]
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

    def renew(self, capability: str, *, now: float | None = None) -> tuple[float, float] | None:
        """Extend a LIVE capability's soft expiry IN PLACE and return
        ``(soft_secs, hard_secs)``: the lifetime now left before the soft expiry and
        before the original hard deadline. Returns ``None`` when the capability is
        unknown, already lapsed, or past its hard deadline.

        The secret does NOT change. A relayed pane loads under
        ``/instance-pane/<capability>/`` and every request it makes carries that
        exact secret in its path, so replacing the secret would 404 the pane that
        is using it (and force the dashboard to navigate the live document to a new
        URL, losing unsent drafts and terminal state). Extending in place keeps the
        loaded document valid.

        Renewal is the ONLY way a pane extends relay authority, and it can never
        outrun the original one-hour ``hard_expires_at``: the soft window is
        clamped to it, and the hard deadline is carried, never reset (a fresh
        ``mint`` starts a new hour, so re-minting each tick would hold authority
        forever). The binding (instance, forward generation, port, peer) is
        untouched, so the capability is no broader after renewal than before."""
        now = platform_compat.deadline_now() if now is None else now
        digest = _hash_capability(capability)
        entry = self._by_hash.get(digest)
        if entry is None or not entry.is_live(now):
            self._by_hash.pop(digest, None)
            return None
        # A renewal cannot push the soft expiry past the ORIGINAL hard deadline.
        entry.expires_at = min(now + CAPABILITY_TTL_SECS, entry.hard_expires_at)
        return max(0.0, entry.expires_at - now), max(0.0, entry.hard_expires_at - now)

    def lookup(self, capability: str, *, now: float | None = None) -> PaneCapability | None:
        """The live entry for *capability*, or ``None`` for an unknown, expired
        or hard-expired one. The hash is computed either way and a lapsed entry
        is dropped and answered ``None``, the same answer an unknown capability
        gets, so a caller cannot tell the two apart by the reply. (The 256-bit
        random secret, not a constant-time path, is what makes the capability
        unguessable; this does not claim timing indistinguishability.)"""
        now = platform_compat.deadline_now() if now is None else now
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

    def bounds_for_digest(self, digest: str) -> CapabilityBounds | None:
        """The bounds of the pane capability with this hash, or ``None`` when no
        entry has it. A doc capability spends from its pane capability's bounds.
        No clock is read: liveness is the caller's check (:meth:`is_live_digest`),
        and this only finds the bucket to spend from."""
        entry = self._by_hash.get(digest)
        return entry.bounds if entry is not None else None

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
    """The dashboard's pane-capability store: the one :func:`init_store` attached,
    else the one in the dashboard's reserved slot (``instance_pane_store_slot``),
    created on this first use so a gateway that never relays builds none."""
    store = app.get(PANE_CAPABILITY_STORE_KEY)
    if store is not None:
        return store
    slot = app[PANE_STORE_SLOT_KEY]
    if slot.store is None:
        slot.store = PaneCapabilityStore()
    return slot.store


async def _mint_peer_key(request: web.Request) -> str:
    """The pin key the mint binds the capability to -- the SAME key a hub session
    gets (RFC §2), so the relay slice can pin a request the way the dashboard
    pins a session. With a tailnet peer resolved (Tailscale Serve plus
    ``trust_identity`` and ``allowed_logins``) the key names the login and node;
    otherwise it falls back to ``ip:127.0.0.1`` on the entry port, or
    ``ip:<remote>``, which behind a same-host tunnel is loopback and so does not
    separate clients (open question 2)."""
    trust: TailnetTrust | None = tailnet_live.request_trust(request)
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
    denied = await _guard(request, "pane_relay_mint")
    if denied is not None:
        # _guard audits its own owner/enabled denials; nothing more to add here.
        return denied

    cfg = await asyncio.to_thread(KiroCrewConfig.load)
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

    # The remote's own dashboard bundle is what runs in the relayed pane, and only
    # a build with the opaque-origin guards boots in the relay's sandbox. The same
    # version read that fences remote execution decides it: the remote must run
    # the hub's release, in either build's spelling of it (the desktop's
    # ``X.Y.Z-<label>.N`` and the CLI wheel's ``X.Y.ZrcN``), so an older or
    # unknown remote is refused, never relayed into a pane that cannot mount.
    # The remote must also advertise the relay protocol this hub relies on: the
    # restrictions that keep a capability holder from durable control are
    # enforced on the remote, so a build without them is refused even when its
    # package version matches (a source checkout reports the release it forked).
    from kiro_crew import __version__ as hub_version
    from kiro_crew.apps.version import same_release
    from kiro_crew.dashboard.instance_pane_marker import PANE_RELAY_PROTOCOL

    version_ok, version_reply = await mgr.peer_capability(instance_id, "/api/version")
    remote_version = version_reply.get("version") if isinstance(version_reply, dict) else None
    remote_protocol = (
        version_reply.get("pane_relay_protocol") if isinstance(version_reply, dict) else None
    )
    if (
        not version_ok
        or not same_release(hub_version, remote_version)
        or remote_protocol != PANE_RELAY_PROTOCOL
    ):
        _audit("pane_relay_mint", "denied", request_id=instance_id, error="remote version")
        return web.json_response(
            {
                "error": "the remote crew runs another version; update it to use the relay",
                "code": "pane_relay_remote_unsupported",
            },
            status=409,
        )

    pane_slot = request.query.get("pane_slot", "")
    # The store keeps it for the capability's lifetime, so it is bounded like the
    # store's row count (a slot key is far shorter).
    if len(pane_slot) > PANE_SLOT_MAX_CHARS:
        return web.json_response(
            {"error": "pane_slot is too long", "code": "pane_slot_too_long"}, status=400
        )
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
            # The forward generation the capability is bound to, so the dashboard
            # can tell a same-port rebuild (a new connected_at) from its own forward.
            "forward_generation": status.connected_at,
        },
        headers={"Cache-Control": "no-store"},
    )


async def api_instances_pane_relay_renew(request: web.Request) -> web.Response:
    """POST /api/instances/{id}/pane-relay/renew -- renew a LIVE pane capability.

    Owner-only, same gate and setting as the mint. The current capability is read
    from the JSON body (``{"capability": "..."}``), never the URL, so it is not in
    the request line any access log would keep. Renewal carries the ORIGINAL
    one-hour hard deadline forward (``PaneCapabilityStore.renew``), so a pane that
    stays open cannot extend relay authority past that ceiling by renewing -- the
    hook must call this, not mint, on each renewal. A capability that is unknown,
    lapsed or past its hard deadline is refused 404 (the same answer the relay
    gives an invalid capability), so this is no oracle either."""
    instance_id = request.match_info.get("id", "")
    denied = await _guard(request, "pane_relay_mint")
    if denied is not None:
        return denied

    cfg = await asyncio.to_thread(KiroCrewConfig.load)
    if not cfg.instances.pane_relay:
        _audit("pane_relay_renew", "denied", request_id=instance_id, error="pane_relay disabled")
        return web.json_response(
            {"error": "the remote pane relay is off", "code": "pane_relay_disabled"},
            status=403,
        )

    try:
        body = await request.json()
    except Exception:
        body = {}
    current = body.get("capability") if isinstance(body, dict) else None
    if not isinstance(current, str) or not current:
        return web.json_response(
            {"error": "capability required", "code": "bad_request"}, status=400
        )

    # Renewal answers to the SAME checks the relay applies on every request (peer
    # pin, a CONNECTED forward on the minted port AND generation), plus the
    # instance named in the URL. A same-port self-heal changes ``connected_at``
    # only, so without the generation check the hook would keep renewing a
    # capability every relayed request already refuses; a 404 here sends the
    # hook back to a fresh mint instead.
    from kiro_crew.dashboard.instance_pane_relay_route import _valid_capability

    entry, _reason = await _valid_capability(request, current)
    store = get_store(request.app)
    renewed = None
    generation = 0.0
    if entry is not None and entry.instance_id == instance_id:
        renewed = store.renew(current)
        generation = entry.forward_generation
    if renewed is None:
        # Unknown, lapsed, or past the hard deadline: the same plain 404 the relay
        # gives an invalid capability, so renewal is no oracle for which.
        _audit("pane_relay_renew", "denied", request_id=instance_id, error="not renewable")
        return web.json_response({"error": "not renewable", "code": "not_renewable"}, status=404)

    soft_secs, hard_secs = renewed
    _audit("pane_relay_renew", "success", request_id=instance_id)
    # The capability is returned UNCHANGED: the loaded pane's every request path
    # carries it, so the dashboard must not navigate the iframe to a new secret.
    # The soft window is CLAMPED to the hard deadline by the store, so a renewal
    # near the 1-hour cap gets less than a full TTL; report the ACTUAL lifetimes so
    # the frontend schedules its next renewal (and the hard-expiry hand-off) from
    # real deadlines, not an overstated one.
    return web.json_response(
        {
            "capability": current,
            "expires_in_secs": int(soft_secs),
            "hard_expires_in_secs": int(hard_secs),
            "forward_generation": generation,
        },
        headers={"Cache-Control": "no-store"},
    )
