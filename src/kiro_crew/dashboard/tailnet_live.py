"""The running gateway's tailnet trust and origin, following ``dashboard.tailscale`` live.

Six settings decide whom the gateway admits over Tailscale and from which origin:
``enabled`` and ``https_port`` (the trusted MagicDNS origin), and ``trust_identity``,
``allowed_logins``, ``pin_scope`` and ``bind_refresh_chains`` (the identity trust).

The trust is one :class:`TailnetTrustHolder`, swapped whole under its lock. Token auth
and the handlers it lets through read it with :func:`request_trust`, which pins one
value to a request the first time the request asks: a request that was running when
the trust changed sees the old value from its start to its end, never part of each.

A connection open across a change is judged again. One the new trust would refuse (a
forwarded tailnet peer whose login the new trust does not allow, or that resolved to no
allowed login) is closed, so a WebSocket or an event stream does not outlive its
person's access; it reconnects and is admitted, or not, as a new request. So is one
from an origin the change withdrew (access turned off, or the HTTPS port moved): its
page's ``Origin`` is that origin, or its ``Host`` names a host the new trust leaves out.
While Shared Crew's derived access set is installed it decides the login, so a changed
list narrows that set's seed first (:func:`_narrow_shared_crew_seed`).

A section the loader read as defaults defers the change: the trust and origin in force
stay until the document validates (``live.ConfigDeferred``), as every authorization
applier does. A list that lost one entry applies what loaded, enforced.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
from collections.abc import Awaitable, Callable, Iterator
from typing import TYPE_CHECKING, Any, Union

from aiohttp import web

from kiro_crew.dashboard import tailnet
from kiro_crew.dashboard.tailnet import ForwardedPeer, TailnetTrust

if TYPE_CHECKING:
    from kiro_crew.config.live import ConfigChange
    from kiro_crew.config.loader import KiroCrewConfig

logger = logging.getLogger(__name__)

#: The app key the trust holder is stored under, for the handlers token auth lets through.
TRUST_APP_KEY = "tailnet_trust"
_TRUST_REQUEST_KEY = "tailnet_live.trust"
_PEER_REQUEST_KEY = "tailnet_live.peer"
_SUBSCRIPTION_APP_KEY = "tailnet_live.subscription"

#: The identity-trust settings. ``dashboard.tailscale.keep_awake`` has its own applier.
TRUST_PATHS = (
    "dashboard.tailscale.trust_identity",
    "dashboard.tailscale.allowed_logins",
    "dashboard.tailscale.pin_scope",
    "dashboard.tailscale.bind_refresh_chains",
)
#: The settings the trusted tailnet origin is built from.
ORIGIN_PATHS = ("dashboard.tailscale.enabled", "dashboard.tailscale.https_port")

#: The sections whose loss defers a change here; the whole-file marker is not one, since
#: a document torn as a whole never reaches an applier (``live._section_applier``). Only
#: a section held as defaults defers: a tailnet section read with a part dropped (a list
#: with a blank entry, a quoted ``trust_identity``) applies what loaded, and the trust
#: resolved with it named enforces the logins that parsed and refuses every other peer.
_DEFERRING_SECTIONS = frozenset({"dashboard", "dashboard.tailscale"})

_MISSING = object()

Resolve = Callable[..., Awaitable[TailnetTrust]]


class TailnetTrustHolder:
    """The trust in force, replaced whole, and the requests it admitted that are still open."""

    def __init__(self, trust: TailnetTrust, files: tuple[bool, bool] | None = None) -> None:
        self._lock = threading.Lock()
        self._in_force = trust
        #: Which of ``config.json`` and ``config.local.json`` stood at the read the trust
        #: in force was built from (:func:`_config_files`).
        self.files = _config_files() if files is None else files
        #: The missing files the last deferred read logged, so the line is logged once.
        self.waiting_for: tuple[str, ...] = ()
        # Keyed by id: an aiohttp request is a mapping and so cannot be hashed.
        # Touched on the event loop only.
        self._open: dict[int, web.Request] = {}

    def current(self) -> TailnetTrust:
        with self._lock:
            return self._in_force

    def swap(self, trust: TailnetTrust) -> TailnetTrust:
        """Put *trust* in force and return the value it replaced."""
        with self._lock:
            old, self._in_force = self._in_force, trust
        return old

    @contextlib.contextmanager
    def holding(self, request: web.Request) -> Iterator[None]:
        """Count *request* as open while its handler runs."""
        self._open[id(request)] = request
        try:
            yield
        finally:
            self._open.pop(id(request), None)

    def close_refused(self, trust: TailnetTrust) -> int:
        """Close every open request admitted under another trust that *trust* refuses."""
        return self._close(lambda r: _pinned(r) is not trust and _refused(r, trust))

    def close_from(self, origin: str, trusted_hosts: set[str]) -> int:
        """Close every open request from *origin*, an origin the change withdrew.

        *trusted_hosts* is the ``Host`` allowlist in force now (``build_allowed_hosts``).
        """
        return self._close(lambda r: _from_withdrawn(r, origin, trusted_hosts))

    def _close(self, closes: Callable[[web.Request], bool]) -> int:
        closed = 0
        for request in list(self._open.values()):
            if not closes(request):
                continue
            transport = getattr(request, "transport", None)
            if transport is not None:
                transport.close()
                closed += 1
        return closed


TrustSource = Union[TailnetTrust, TailnetTrustHolder, None]


def _pinned(request: Any) -> Any:
    try:
        return request[_TRUST_REQUEST_KEY] if _TRUST_REQUEST_KEY in request else _MISSING
    except TypeError:
        return _MISSING


def _resolve_source(source: Any) -> TailnetTrust | None:
    if isinstance(source, TailnetTrustHolder):
        return source.current()
    return source if isinstance(source, TailnetTrust) else None


def request_trust(request: Any, source: Any = _MISSING) -> TailnetTrust | None:
    """The tailnet trust *request* is judged by: the one it was first given, for its life.

    *source* is token auth's own (a holder or a fixed value); without it the app's
    holder is read. Anything else, or nothing, is no trust.
    """
    pinned = _pinned(request)
    if pinned is not _MISSING:
        return pinned if isinstance(pinned, TailnetTrust) else None
    if source is _MISSING:
        app = getattr(request, "app", None)
        source = app.get(TRUST_APP_KEY) if isinstance(app, (web.Application, dict)) else None
    trust = _resolve_source(source)
    with contextlib.suppress(TypeError):
        request[_TRUST_REQUEST_KEY] = trust
    return trust


def current_trust(app: Any) -> TailnetTrust | None:
    """The trust in force for *app* now: for a question about the process, not one request."""
    return (
        _resolve_source(app.get(TRUST_APP_KEY))
        if isinstance(app, (web.Application, dict))
        else None
    )


@contextlib.contextmanager
def held_open(request: web.Request, source: Any) -> Iterator[None]:
    """Count *request* as open on *source* while it runs, when *source* is a holder."""
    if not isinstance(source, TailnetTrustHolder):
        yield
        return
    with source.holding(request):
        yield


def note_peer(request: Any, peer: ForwardedPeer | None) -> None:
    """Record the verified peer token auth admitted *request* as, for a later re-judgement."""
    if peer is not None:
        with contextlib.suppress(TypeError):
            request[_PEER_REQUEST_KEY] = peer


def _refused(request: Any, trust: TailnetTrust) -> bool:
    """Whether *trust* would refuse the open *request*. A check that cannot run refuses."""
    try:
        if not tailnet.is_forwarded_tailnet_request(request, trust):
            return False
        peer = request[_PEER_REQUEST_KEY] if _PEER_REQUEST_KEY in request else None
        return not (
            isinstance(peer, ForwardedPeer)
            and tailnet.login_allowed(peer.login, trust.allowed_logins)
        )
    except Exception:  # noqa: BLE001 - an unjudgeable connection is not kept open
        logger.debug("tailnet live: an open request could not be judged", exc_info=True)
        return True


def _from_withdrawn(request: Any, origin: str, trusted_hosts: set[str]) -> bool:
    """Whether open *request* came from the withdrawn *origin*. One that cannot be read did."""
    from kiro_crew.dashboard.origin import _canonical_host, _canonical_origin, _split_authority

    try:
        withdrawn = _canonical_origin(origin)
        if withdrawn is None:
            return False
        scheme, sep, rest = (request.headers.get("Origin") or "").partition("://")
        authority = rest.partition("/")[0]
        if sep and _canonical_origin(f"{scheme}{sep}{authority}") == withdrawn:
            return True
        host = _split_authority(request.headers.get("Host", ""))
        return (
            host is not None
            and _canonical_host(host[0]) == withdrawn[1]
            and withdrawn[1] not in {_canonical_host(h) for h in trusted_hosts}
        )
    except Exception:  # noqa: BLE001 - an unjudgeable connection is not kept open
        logger.debug("tailnet live: an open request could not be judged", exc_info=True)
        return True


def install(app: web.Application, trust: TailnetTrust, *, resolve: Resolve) -> TailnetTrustHolder:
    """Hold *trust* for *app* and follow the six settings. Call before the app freezes.

    *resolve* is the startup surfaces' own trust builder
    (``server_runtime.middleware_chain._resolve_tailnet_trust``), so the live value is
    built, governance ceiling included, exactly as the boot value was.
    """
    holder = TailnetTrustHolder(trust)
    app[TRUST_APP_KEY] = holder
    from kiro_crew.config import live

    async def _apply(change: ConfigChange) -> None:
        await apply_change(app, holder, resolve, change)

    subscription = live.subscribe(
        *TRUST_PATHS, *ORIGIN_PATHS, callback=_apply, name="dashboard.tailscale"
    )
    app[_SUBSCRIPTION_APP_KEY] = subscription
    if trust.identity_unknown:
        # A start that could not read the list waits for no diff: a repair to the values
        # it loaded as defaults changes none, so the first whole read rebuilds the trust.
        live.redeliver(subscription.name, TRUST_PATHS)

    async def _stop(_app: web.Application) -> None:
        subscription.cancel()
        # Recovery may have been started by a live opt-in, which registers no hook.
        await tailnet._stop_origin_recovery(_app)

    app.on_cleanup.append(_stop)
    return holder


def _config_paths() -> tuple[str, str]:
    from kiro_crew.config.loader import config_local_path, config_path

    return str(config_path()), str(config_local_path())


def _config_files() -> tuple[bool, bool]:
    """Which of ``config.json`` and ``config.local.json`` stand on disk now (a link counts)."""
    return os.path.lexists(_config_paths()[0]), os.path.lexists(_config_paths()[1])


def _files_read_whole(holder: TailnetTrustHolder, cfg: KiroCrewConfig) -> tuple[bool, bool] | None:
    """The files that stand now, or ``None`` while the tailnet trust must not change.

    It must not change while a file that stood at the read the trust in force was built
    from is missing, or a file that stands does not parse: such a read holds the tailnet
    settings at their defaults, or without the overlay that narrows them, which would
    widen the login check and empty Shared Crew's stored seed. Nor while ``config.json``
    stands but the read did not read it, because it was away for the load; a config built
    in memory has no read record and counts as read. A file that never stood is not
    missing, so a setup with only ``config.local.json`` applies at once. BLOCKING.
    """
    from kiro_crew.config.live import ConfigWatch

    present = _config_files()
    missing = tuple(
        path for path, was, now in zip(_config_paths(), holder.files, present) if was and not now
    )
    if missing:
        if missing != holder.waiting_for:
            logger.warning(
                "tailnet: %s is missing, so a change to the tailnet settings waits until it "
                "is back; a restart takes the settings as the files stand then",
                " and ".join(missing),
            )
        holder.waiting_for = missing
        return None
    holder.waiting_for = ()
    loaded = cfg._read_degraded_sections is not None
    if present[0] and loaded and not cfg._base_read:
        return None
    unread = cfg._base_unreadable or cfg._overlay_unreadable or cfg._config_layer_unread
    if unread or ConfigWatch._document_is_torn():
        return None
    return present


async def apply_change(
    app: web.Application, holder: TailnetTrustHolder, resolve: Resolve, change: ConfigChange
) -> None:
    """Apply one reload's tailnet changes to *holder* and *app*'s origin set."""
    from kiro_crew.config.live import ConfigDeferred
    from kiro_crew.config.resolution import (
        DEGRADED_WHOLE_CONFIG,
        degraded_now,
        held_as_defaults,
    )

    sections = degraded_now(change.new)
    files = await asyncio.to_thread(_files_read_whole, holder, change.new)
    if held_as_defaults(change.new) & _DEFERRING_SECTIONS or files is None:
        raise ConfigDeferred(change.under("dashboard.tailscale"))
    holder.files = files
    if change.touched(*TRUST_PATHS):
        trust = await resolve(change.new, sections=sections - {DEGRADED_WHOLE_CONFIG})
        if change.touched("dashboard.tailscale.allowed_logins"):
            await _narrow_shared_crew_seed(change.new)
        holder.swap(trust)
        closed = holder.close_refused(trust)
        if closed:
            logger.info(
                "tailnet trust changed: closed %d connection(s) it no longer admits", closed
            )
    if change.touched(*ORIGIN_PATHS):
        withdrawn = await _apply_origin(app, change)
        if withdrawn:
            from kiro_crew.dashboard.urls import build_allowed_hosts

            hosts = build_allowed_hosts(app.get("allowed_origins") or set())
            closed = holder.close_from(withdrawn, hosts)
            if closed:
                logger.info(
                    "tailnet origin withdrawn: closed %d connection(s) opened from it", closed
                )
    await _refresh_shared_crew(app, change.new, holder.current())


def _also_trusted(origin: str, change: ConfigChange) -> bool:
    """Whether *origin* is trusted for a reason other than the tailnet setting."""
    import os

    from kiro_crew.dashboard.urls import dashboard_origin

    urls = {change.new.dashboard.url, change.old.dashboard.url if change.old else ""}
    if origin in {dashboard_origin(u) for u in urls if u}:
        return True
    return origin in {o.strip() for o in os.environ.get("KIROCREW_CORS_ORIGINS", "").split(",")}


async def _apply_origin(app: web.Application, change: ConfigChange) -> str:
    """Move, withdraw or start resolving the trusted tailnet origin.

    Returns the origin this change stopped trusting, or ``""``.
    """
    state = app.get(tailnet._ORIGIN_RUNTIME_STATE_KEY)
    allowed = app.get("allowed_origins")
    if not isinstance(state, tailnet.TailnetOriginState) or not isinstance(allowed, set):
        return ""
    ts = change.new.dashboard.tailscale
    held = tailnet.tailnet_https_origin(state.host, state.https_port) if state.host else ""
    withdrawn = ""
    if not ts.enabled:
        await tailnet._stop_origin_recovery(app)
        if held and not _also_trusted(held, change):
            allowed.discard(held)
            withdrawn = held
        state.host, state.resolved_at, state.https_port = "", 0, ts.https_port
        logger.info("tailnet access turned off: the tailnet origin is no longer trusted")
        return withdrawn
    if state.host and ts.https_port != state.https_port:
        if await tailnet._origin_governance_pinned(audit_tool="tailnet_origin_live"):
            moved = ""
        else:
            moved = tailnet.tailnet_https_origin(state.host, ts.https_port)
        if held and not _also_trusted(held, change):
            allowed.discard(held)
            withdrawn = held
        if moved:
            allowed.add(moved)
        else:
            state.host, state.resolved_at = "", 0
    state.https_port = ts.https_port
    if state.host:
        return withdrawn
    state.on_activated = lambda: _renote_shared_crew(app)
    # One attempt now, so the save that turned access on answers with the origin
    # trusted; a daemon not ready yet is retried in the background as at start.
    if await tailnet._try_activate_origin(app, state) is None:
        await tailnet._start_origin_recovery(app)
    else:
        await tailnet._stop_origin_recovery(app)
    return withdrawn


async def _narrow_shared_crew_seed(cfg: KiroCrewConfig) -> None:
    """Narrow Shared Crew's seed to the list *cfg* loaded, before open connections are judged.

    While the derived access set is installed it decides a tailnet login and
    ``allowed_logins`` is not read (``tailnet.login_allowed``), so a login the list
    dropped leaves the seed here, as the next start would take it out. Only a list that
    read whole, with the identity policy known (``resolution.tailnet_identity_unknown``),
    is written to the stored seed; any other list denies the seed entries it does not
    name until the next change, as a start with it does.
    """
    from kiro_crew.shared_crew.preview import preview_enabled

    if not preview_enabled():
        return
    from kiro_crew.dashboard import tailnet_live_allowlist

    if tailnet_live_allowlist.snapshot() is None:
        return
    from kiro_crew.config.resolution import degraded_now, tailnet_identity_unknown
    from kiro_crew.config.sections_tailnet import allowlist_read_whole
    from kiro_crew.shared_crew import access_set

    tailscale = cfg.dashboard.tailscale
    whole = allowlist_read_whole(tailscale) and not tailnet_identity_unknown(degraded_now(cfg))
    entries = tuple(tailscale.allowed_logins)
    await asyncio.to_thread(access_set.narrow_seed, entries, readable=whole)


async def _refresh_shared_crew(
    app: web.Application, cfg: KiroCrewConfig, trust: TailnetTrust
) -> None:
    """Bring Shared Crew's record of the tailnet path, and its access set, up to date."""
    from kiro_crew.shared_crew.preview import preview_enabled

    _renote_shared_crew(app, cfg=cfg, trust=trust)
    if not preview_enabled():
        return
    from kiro_crew.dashboard import tailnet_direct_listener, tailnet_live_allowlist

    # A tailnet path turned on after start is judged by the derived access set, as
    # one that was on at start is, never by allowed_logins alone.
    on = cfg.dashboard.tailscale.enabled or cfg.dashboard.shared_crew.tailnet_direct
    if on and tailnet_live_allowlist.snapshot() is None:
        tailnet_direct_listener.prepare_access_set(cfg)
        await tailnet_direct_listener.finish_access_set()


def _renote_shared_crew(
    app: web.Application, *, cfg: KiroCrewConfig | None = None, trust: TailnetTrust | None = None
) -> None:
    from kiro_crew.config import live
    from kiro_crew.config.resolution import degraded_now, tailnet_identity_unknown
    from kiro_crew.shared_crew import access

    if cfg is None:
        snap = live.snapshot()
        cfg = None if snap is None or "dashboard" in degraded_now(snap) else snap
    if trust is None:
        holder = app.get(TRUST_APP_KEY)
        trust = holder.current() if isinstance(holder, TailnetTrustHolder) else None
    if cfg is None or trust is None:
        return
    access.renote_tailnet(
        enabled=bool(cfg.dashboard.tailscale.enabled),
        host=tailnet.running_tailnet_origin(app)[0],
        identity_trust=trust.enforces_identity and not trust.identity_unknown,
        identity_config_unreadable=tailnet_identity_unknown(degraded_now(cfg)),
    )
