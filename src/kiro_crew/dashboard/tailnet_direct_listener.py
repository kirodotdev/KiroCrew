"""Start the direct tailnet listener beside the loopback one, or record why not.

The middleware chain is built before the bind with an empty gate holder
(:class:`~kiro_crew.dashboard.tailnet_direct.GateRef`); once the loopback
listener is up, the gate is resolved and the sites are bound on the same port. :func:`start` records the outcome for the Shared Crew capabilities and
adds the listener's own origins to the CSRF and ``Host`` allowlists.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
from typing import TYPE_CHECKING

from kiro_crew.config.resolution import tailnet_effective_allowed_logins, tailnet_identity_unknown
from kiro_crew.dashboard import tailnet, tailnet_direct
from kiro_crew.executors import subprocess_executor
from kiro_crew.shared_crew import access

if TYPE_CHECKING:
    from aiohttp import web

    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections_shared_crew import SharedCrewConfig

logger = logging.getLogger(__name__)

#: Why the listener does not run when the gateway is not bound to loopback.
REASON_BIND_NOT_LOOPBACK = "bind_not_loopback"
#: Why the listener did not run that still leaves a tailnet path needing the owner.
_OWNER_AFTER_START = (tailnet_direct.REASON_DISABLED, REASON_BIND_NOT_LOOPBACK)
#: The config :func:`resolve` saw, for the access-set install :func:`start` runs.
_PENDING_INSTALL: list[KiroCrewConfig] = []


def _shared(cfg: KiroCrewConfig) -> SharedCrewConfig:
    """``dashboard.shared_crew`` as the preview gate lets it read.

    Without ``KIROCREW_SHARED_CREW_PREVIEW=1`` ``tailnet_direct`` reads as off
    whatever config.json says, so the listener never starts.
    """
    from kiro_crew.config.sections_shared_crew import SharedCrewConfig
    from kiro_crew.shared_crew.preview import preview_enabled

    return cfg.dashboard.shared_crew if preview_enabled() else SharedCrewConfig()


def _install_access_set(cfg: KiroCrewConfig) -> None:
    """Publish Shared Crew's derived access set, seeding it once from the config list.

    An unreadable tailnet section, or a list that did not read whole, seeds and
    shrinks nothing (the seed is taken only from a list that was read), and a
    later start seeds from it then. Until the next change it admits only the seed
    entries the list loaded, as the same list taken live does
    (``tailnet_live._narrow_shared_crew_seed``).
    """
    from kiro_crew.config.sections_tailnet import allowlist_read_whole
    from kiro_crew.shared_crew import access_set

    tailscale = cfg.dashboard.tailscale
    whole = allowlist_read_whole(tailscale) and not tailnet_identity_unknown(cfg.degraded_sections)
    access_set.install(tuple(tailscale.allowed_logins), readable=whole)


def _resolve_blocking(
    cfg: KiroCrewConfig, port: int, local_only: bool
) -> tailnet_direct.DirectResolution:
    prepare_access_set(cfg)
    return _resolve_gate(cfg, port, local_only)


def prepare_access_set(cfg: KiroCrewConfig) -> None:
    """Before the bind: publish an owner-only placeholder set when a tailnet path is on.

    Reads nothing, so the boot path never waits on the store; a request before
    :func:`finish_access_set` runs is refused rather than judged by
    ``allowed_logins``. Both the dashboard and the headless API server call it.
    """
    from kiro_crew.shared_crew.preview import preview_enabled

    _PENDING_INSTALL.clear()
    if not preview_enabled():
        # Without the preview no derived set is installed: allowed_logins keeps
        # deciding the tailscale serve path exactly as before Shared Crew.
        return
    if not (cfg.dashboard.tailscale.enabled or _shared(cfg).tailnet_direct):
        # No tailnet path is on: nothing reads the access set.
        return
    from kiro_crew.shared_crew import access_set

    access_set.install_placeholder()
    _PENDING_INSTALL.append(cfg)


async def finish_access_set(resolution: tailnet_direct.DirectResolution | None = None) -> None:
    """After the bind: read the access set and learn the owner. Never raises."""
    try:
        await asyncio.to_thread(_install_after_bind, resolution)
    except Exception:  # noqa: BLE001 - the placeholder keeps refusing everyone but the owner
        logger.warning("shared crew access set setup after start failed", exc_info=True)


def _publish_owner(owner: tailnet_direct.SelfNode | None) -> None:
    if owner is not None and owner.login and owner.user_id:
        from kiro_crew.shared_crew import access_set
        from kiro_crew.shared_crew import owner as owner_label

        access_set.set_owner(owner.login, owner.user_id)
        owner_label.set_tailnet_host_name(owner.host_name)
        owner_label.set_tailnet_display_name(owner.display_name)


def _learn_owner_from_daemon() -> None:
    """Ask the daemon who owns this machine. Blocking; run after the dashboard binds."""
    _publish_owner(tailnet_direct.parse_status(tailnet_direct.tailnet_localapi.status().data))


def _install_after_bind(resolution: tailnet_direct.DirectResolution | None) -> None:
    """Read the access set and learn the owner, once the dashboard answers. Blocking."""
    if not _PENDING_INSTALL:
        return
    cfg = _PENDING_INSTALL.pop()
    try:
        _install_access_set(cfg)
    except Exception:  # noqa: BLE001 - the placeholder keeps refusing everyone but the owner
        logger.warning("shared crew access set could not be installed", exc_info=True)
    if resolution is not None and resolution.gate is not None:
        _publish_owner(resolution.gate.owner)
    elif resolution is None or resolution.reason in _OWNER_AFTER_START:
        # The owner is admitted by every tailnet path, not just this listener.
        _learn_owner_from_daemon()


def _resolve_gate(
    cfg: KiroCrewConfig, port: int, local_only: bool
) -> tailnet_direct.DirectResolution:
    if not _shared(cfg).tailnet_direct:
        return tailnet_direct.DirectResolution(
            tailnet_direct.STATE_OFF, tailnet_direct.REASON_DISABLED
        )
    if not local_only:
        # A widened bind already accepts tailnet traffic on its own socket;
        # the direct listener runs only beside the loopback-only default.
        return tailnet_direct.DirectResolution(
            tailnet_direct.STATE_UNAVAILABLE, REASON_BIND_NOT_LOOPBACK
        )
    ts = cfg.dashboard.tailscale
    return tailnet_direct.resolve(
        port=port,
        allowed_logins=tailnet_effective_allowed_logins(cfg.degraded_sections, ts.allowed_logins),
        identity_unknown=tailnet_identity_unknown(cfg.degraded_sections),
        governance_pinned=tailnet.is_governance_pinned_off(audit_tool="tailnet_direct_startup"),
    )


async def resolve(
    cfg: KiroCrewConfig, port: int, local_only: bool
) -> tailnet_direct.DirectResolution:
    """Decide, off the event loop, whether the direct listener runs. Never raises."""
    try:
        resolution = await asyncio.to_thread(_resolve_blocking, cfg, port, local_only)
    except Exception:  # noqa: BLE001 - the listener is an addition; its failure adds nothing
        logger.warning("tailnet direct listener could not be resolved", exc_info=True)
        resolution = tailnet_direct.DirectResolution(
            tailnet_direct.STATE_UNAVAILABLE, tailnet_direct.REASON_TAILSCALE_NOT_RUNNING
        )
    _note(resolution, ())
    if resolution.state != tailnet_direct.STATE_ACTIVE:
        logger.info(
            "tailnet direct listener %s (%s)", resolution.state, resolution.reason or "no reason"
        )
    return resolution


def _note(
    resolution: tailnet_direct.DirectResolution,
    urls: tuple[str, ...],
    origins: frozenset[str] = frozenset(),
) -> None:
    gate = resolution.gate
    access.note_tailnet_direct(
        access.DirectTailnet(
            state=resolution.state,
            reason=resolution.reason,
            method=resolution.method,
            urls=urls,
            owner_login=gate.owner.login if gate is not None else "",
            addresses=gate.owner.addresses if gate is not None else (),
            origins=origins,
        )
    )


async def start(
    app: web.Application,
    runner: web.AppRunner,
    bound_port: int,
    resolution: tailnet_direct.DirectResolution,
    ref: tailnet_direct.GateRef | None = None,
    https_port: int = 0,
    reserved_ports: tuple[int, ...] = (),
) -> list[web.BaseSite]:
    """Bind the direct sites for an active *resolution* and publish the result.

    *ref* is the holder the middleware chain reads; it gets the gate before the
    first direct site accepts a connection, and loses it if none bound. A non-zero
    *https_port* also starts the TLS sites in the background (:func:`_serve_https`),
    so a certificate that takes a while never holds the plain listener or the boot.
    """
    gate = resolution.gate
    await finish_access_set(resolution)
    if resolution.state != tailnet_direct.STATE_ACTIVE or gate is None:
        return []
    gate.port = bound_port
    if ref is not None:
        ref.gate = gate
    sites = await tailnet_direct.start_sites(runner, bound_port, gate)
    if not sites:
        if ref is not None:
            ref.gate = None
        _note(
            tailnet_direct.DirectResolution(
                tailnet_direct.STATE_UNAVAILABLE,
                tailnet_direct.REASON_BIND_FAILED,
                gate=gate,
                method=resolution.method,
            ),
            (),
        )
        return []
    bound = {site.name for site in sites}
    allowed = app.get("allowed_origins")
    if isinstance(allowed, set):
        allowed.update(tailnet_direct.direct_origins(gate, bound_port))
    _note(
        resolution,
        tuple(tailnet_direct.direct_urls(gate, bound_port)),
        frozenset(tailnet_direct.direct_origins(gate, bound_port)),
    )
    logger.info("tailnet direct listener active on %s", ", ".join(sorted(bound)))
    if https_port:
        gate.tls_renewal = asyncio.create_task(
            _serve_https(app, runner, bound_port, resolution, https_port, reserved_ports)
        )
    return sites


class _HttpsSites:
    """One generation of HTTPS sites and the certificate they present.

    Owned by the task that serves them (:func:`_serve_https_unguarded`): it binds a
    generation, replaces it with a new one when the certificate changes and releases
    it when it ends. No listener guard watches them: a site Windows closes after a
    failed accept stays down until the gateway restarts.
    """

    def __init__(self, sites: list[web.BaseSite] | None = None, pem: bytes = b"") -> None:
        self.sites: list[web.BaseSite] = sites or []
        self.pem = pem

    @property
    def serving(self) -> bool:
        return bool(self.sites)

    def release(self) -> None:
        sites, self.sites = self.sites, []
        tailnet_direct.release_sites(sites)


async def _port_free(bound_port: int, https_port: int) -> tuple[bool | None, str]:
    """Whether ``tailscale serve status`` shows *https_port* free, and its detail. Off the loop.

    ``True`` is free, ``False`` is in use, and ``None`` is a status that could not be read.
    """
    from kiro_crew.dashboard import tailnet_serve

    loop = asyncio.get_running_loop()
    state = await loop.run_in_executor(
        subprocess_executor(),
        functools.partial(tailnet_serve.serve_state, bound_port, https_port=https_port),
    )
    return state.port_free, state.detail


class _Https:
    """What one HTTPS task publishes, and the generation of sites it holds."""

    def __init__(
        self,
        app: web.Application,
        runner: web.AppRunner,
        bound_port: int,
        resolution: tailnet_direct.DirectResolution,
        gate: tailnet_direct.DirectGate,
        https_port: int,
    ) -> None:
        self.app = app
        self.runner = runner
        self.bound_port = bound_port
        self.resolution = resolution
        self.gate = gate
        self.https_port = https_port
        self.held = _HttpsSites()
        #: The allowlist origins this task added, which leave again with its sites.
        self.added: set[str] = set()
        #: Whether this process has served the HTTPS dashboard, whose HSTS header makes a
        #: browser rewrite the plain ``http://<magicdns-name>`` link to ``https``.
        self.https_served = False

    def publish(self) -> None:
        """Publish the links and origins of what is bound: the HTTPS ones only while it serves.

        The HTTPS origin joins ``allowed_origins`` while the sites serve and leaves when
        they do not, unless it was there before this task added it. Once HTTPS has been
        served, the plain MagicDNS link stays out of the links even when the sites are
        withdrawn: a browser that saw the HSTS header could not open it.
        """
        gate, serving = self.gate, self.held.serving
        origins = tailnet_direct.direct_origins(gate, self.bound_port)
        allowed = self.app.get("allowed_origins")
        if serving:
            https = tailnet_direct.direct_origins(gate, self.https_port, https=True)
            if isinstance(allowed, set):
                new = https - allowed
                allowed |= new
                self.added |= new
            origins |= https
        else:
            if isinstance(allowed, set):
                allowed -= self.added
            self.added = set()
        urls = tailnet_direct.direct_urls(
            gate,
            self.bound_port,
            https_port=self.https_port if serving else 0,
            omit_plain_name=self.https_served,
        )
        _note(self.resolution, tuple(urls), frozenset(origins))

    def withdraw(self) -> None:
        """Release the sites and publish what still serves."""
        self.held.release()
        self.publish()

    async def renew(self) -> None:
        """One round: check the port, then load the certificate and rebind when it is new.

        While the sites serve, the round first asks ``tailscale serve status``: a port it
        shows in use by Serve withdraws the sites, their link and the origin this task
        added, and a status it cannot read keeps the sites and asks again next round.
        Sites that do not serve are bound only onto a port the status shows free. A round
        that gets no certificate keeps the sites in service, and the same certificate,
        while the sites serve, changes nothing. Otherwise the sites are replaced; when the
        new ones do not all bind, the HTTPS link is withdrawn and the next round tries
        again. The plain listener is never touched.
        """
        from kiro_crew.dashboard import tailnet_direct_tls

        free, detail = await _port_free(self.bound_port, self.https_port)
        if free is False and self.held.serving:
            logger.warning(
                "tailnet direct HTTPS: Tailscale Serve uses port %d (%s); "
                "its link is withdrawn until the port is free again",
                self.https_port,
                detail,
            )
            self.withdraw()
            return
        if free is not True:
            logger.warning(
                "tailnet direct HTTPS: Tailscale Serve may use port %d (%s); "
                "the sites are not rebound this round",
                self.https_port,
                detail,
            )
            return
        certificate = await tailnet_direct_tls.load(self.gate.owner.dns_name)
        if certificate is None:
            return
        if self.held.serving and certificate.pem == self.held.pem:
            return
        was_serving = self.held.serving
        self.held.release()
        sites = await tailnet_direct.start_sites(
            self.runner, self.https_port, self.gate, certificate.context, require_all=True
        )
        if not sites:
            if was_serving:
                logger.warning(
                    "tailnet direct HTTPS: the sites did not bind again on port %d; "
                    "its link is withdrawn until the next renewal",
                    self.https_port,
                )
            self.publish()
            return
        self.held = _HttpsSites(sites, certificate.pem)
        self.https_served = True
        self.publish()
        logger.info(
            "tailnet direct HTTPS listener active on %s",
            ", ".join(sorted(site.name for site in sites)),
        )


async def _serve_https_unguarded(
    app: web.Application,
    runner: web.AppRunner,
    bound_port: int,
    resolution: tailnet_direct.DirectResolution,
    https_port: int,
    reserved_ports: tuple[int, ...],
) -> None:
    """Bind the TLS sites on *https_port*, publish them, and renew them each day.

    Nothing is bound when the port is not one an unprivileged process binds, is the
    dashboard's or Tailscale Serve's own, or the machine has no MagicDNS name; each
    reason is logged, the plain listener runs as before, and this task ends. Otherwise
    each round (:meth:`_Https.renew`) runs now and then every
    :data:`~kiro_crew.dashboard.tailnet_direct_tls.RENEW_INTERVAL_SECS`, and the sites
    are withdrawn (:meth:`_Https.withdraw`) when the task ends.
    """
    gate = resolution.gate
    if gate is None:
        return
    # Imported here: the HTTPS pieces load only once a port is asked for.
    from kiro_crew.dashboard import tailnet_direct_tls

    name = gate.owner.dns_name
    if (
        https_port < tailnet_direct_tls.MIN_PORT
        or https_port == bound_port
        or https_port in reserved_ports
        or not name
    ):
        logger.warning(
            "tailnet direct HTTPS is off: port %d with MagicDNS name %r cannot be used",
            https_port,
            name,
        )
        return
    free, detail = await _port_free(bound_port, https_port)
    if free is not True:
        logger.warning(
            "tailnet direct HTTPS is off: Tailscale Serve may already use port %d (%s)",
            https_port,
            detail,
        )
        return
    https = _Https(app, runner, bound_port, resolution, gate, https_port)
    try:
        while True:
            try:
                await https.renew()
            except Exception:  # noqa: BLE001 - a round that cannot run keeps what serves
                logger.warning("tailnet direct HTTPS renewal failed to run", exc_info=True)
                # It may have raised after releasing the sites: publish what still serves.
                https.publish()
            await asyncio.sleep(tailnet_direct_tls.RENEW_INTERVAL_SECS)
    finally:
        https.withdraw()


async def _serve_https(
    app: web.Application,
    runner: web.AppRunner,
    bound_port: int,
    resolution: tailnet_direct.DirectResolution,
    https_port: int,
    reserved_ports: tuple[int, ...],
) -> None:
    """:func:`_serve_https_unguarded`, with whatever it raises logged: HTTPS is optional."""
    try:
        await _serve_https_unguarded(
            app, runner, bound_port, resolution, https_port, reserved_ports
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - the plain listener must keep running
        logger.warning("tailnet direct HTTPS stopped", exc_info=True)


async def stop_https_renewal(ref: tailnet_direct.GateRef) -> None:
    """Cancel the HTTPS task and wait for it to release its sites, on shutdown."""
    gate = ref.gate
    task = gate.tls_renewal if gate is not None else None
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


def prepare_tailnet_path(
    cfg: KiroCrewConfig,
    *,
    host: str,
    trust: tailnet.TailnetTrust,
    local_only: bool,
) -> None:
    """Before the bind: record the tailnet path and install the placeholder access set.

    The part of :func:`prepare_at_start` that is not about the direct listener. A
    headless gateway, which starts no direct listener, calls it alone and then
    :func:`finish_access_set` after the bind, so the ``tailscale serve`` path is
    judged by the same derived set as on an ordinary gateway.
    """
    access.note_tailnet(
        enabled=bool(cfg.dashboard.tailscale.enabled),
        host=host,
        identity_trust=trust.enforces_identity and not trust.identity_unknown,
        loopback_only=local_only,
        proof_gap=None,
        identity_config_unreadable=tailnet_identity_unknown(cfg.degraded_sections),
    )
    prepare_access_set(cfg)


def prepare_at_start(
    cfg: KiroCrewConfig,
    *,
    host: str,
    trust: tailnet.TailnetTrust,
    local_only: bool,
) -> tailnet_direct.GateRef:
    """Before the bind: record the tailnet path and return the chain's empty gate holder.

    ``start_dashboard`` calls this once it knows this machine's tailnet name and
    identity trust, before it builds the middleware chain. It reads nothing: the
    daemon read that decides the gate runs in :func:`start_after_bind`, and the
    proxy-proof probe after the bind too (``host_power.probe_after_start``), so
    the path is recorded with no proof gap here.
    """
    prepare_tailnet_path(cfg, host=host, trust=trust, local_only=local_only)
    return tailnet_direct.GateRef()


async def start_after_bind(
    app: web.Application,
    runner: web.AppRunner,
    bound_port: int,
    cfg: KiroCrewConfig,
    ref: tailnet_direct.GateRef,
    *,
    local_only: bool,
) -> list[web.BaseSite]:
    """After the bind: :func:`resolve` the gate, then :func:`start` its sites into *ref*."""
    resolution = await resolve(cfg, bound_port, local_only)
    return await start(
        app,
        runner,
        bound_port,
        resolution,
        ref,
        https_port=_shared(cfg).tailnet_direct_https_port,
        reserved_ports=_serve_ports(cfg),
    )


def _serve_ports(cfg: KiroCrewConfig) -> tuple[int, ...]:
    """The port the Tailscale Serve integration claims, while it is on.

    Off, the port is free for the HTTPS sites; whether Serve itself uses it
    is read live (``tailnet_serve.serve_state``) all the same.
    """
    ts = cfg.dashboard.tailscale
    return (ts.https_port,) if ts.enabled else ()


__all__ = [
    "REASON_BIND_NOT_LOOPBACK",
    "finish_access_set",
    "prepare_access_set",
    "prepare_at_start",
    "prepare_tailnet_path",
    "resolve",
    "start",
    "start_after_bind",
    "stop_https_renewal",
]
