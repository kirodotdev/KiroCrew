"""The daemon's telemetry: which provider its recorder is built with.

The first build runs before the event loop starts and composes nothing. A consenting
host's edition provider is composed on a background thread and swapped in after it.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from kiro_crew.mcp_gateway.daemon import logger

if TYPE_CHECKING:
    from kiro_crew.mcp_gateway import gatewayd as facade
else:
    from kiro_crew.mcp_gateway.daemon import facade


def _compose_telemetry_provider() -> object:
    """The edition's telemetry provider for this daemon (see ``_prepare_telemetry``)."""
    from kiro_crew.platform.bootstrap import compose_telemetry_provider

    return compose_telemetry_provider(facade.KiroCrewConfig.load())


class _NoDestinations:
    """Telemetry provider stand-in while the edition's is not composed: no egress."""

    def otlp_destinations(self, cfg: object) -> tuple:
        return ()


def _provider_before_composition() -> object:
    """The provider the startup build uses: the context's when one resolves.

    A standalone host resolves the lazy default context here, so its configured
    ``telemetry.otlp_endpoint`` is live from the first build exactly as before. A
    non-standalone host has no context in this process and gets no destinations
    until :func:`_compose_and_apply` lands, without logging a failure for it.
    """
    from kiro_crew.platform.context import PlatformCompositionError, current_context

    try:
        return current_context().telemetry
    except PlatformCompositionError:
        return _NoDestinations()


def _compose_and_apply() -> None:
    """Compose the edition provider OFF the startup path, then route egress to it.

    Runs on its own daemon thread. Composing builds the edition's whole context
    (admission gate, plugin load, its providers), which can take as long as the
    edition needs, so nothing on gatewayd's boot path or event loop waits for it.
    Only when composition adds a destination the startup build lacked is the
    recorder dropped and rebuilt (``shutdown`` flushes the old one to the local
    sink; the rebuild runs on the provider's own worker thread). Counters and
    histograms recorded before that swap stay local; the pool gauges are read
    live, so they lose nothing.
    """
    from kiro_crew.metrics import provider as metrics_provider

    try:
        cfg = facade.KiroCrewConfig.load().telemetry
        had_egress = metrics_provider.otlp_egress_active(cfg)
        composed = _compose_telemetry_provider()
    except Exception:
        logger.warning(
            "gatewayd telemetry provider unavailable; OTLP egress disabled (local-only)",
            exc_info=True,
        )
        # A later rebuild (a consent or telemetry config change) retries.
        metrics_provider.use_telemetry_provider(_compose_telemetry_provider)
        return
    metrics_provider.use_telemetry_provider(lambda: composed)
    try:
        if not had_egress and metrics_provider.otlp_egress_active(cfg):
            metrics_provider.shutdown()
            metrics_provider.get_recorder()  # schedules the rebuild off this thread
    except Exception:
        logger.warning("gatewayd telemetry rebuild failed", exc_info=True)


def _prepare_telemetry() -> None:
    """Build this daemon's recorder now, and send its metrics where the edition's go.

    gatewayd never boots the platform, so on a non-standalone profile
    ``current_context()`` raises, and a recorder resolving destinations through it
    builds local-only: every metric the daemon emits (backend acquire, lazy load,
    warm pool, its process gauges) stays in the local sink.

    The first build runs HERE, before the event loop starts, so the pool gauges
    exist from startup rather than from the first metric call. It composes
    nothing: a consenting host then composes ONLY the edition's telemetry
    provider on a background thread (:func:`_compose_and_apply`), installing no
    context, so no other ``current_context()`` reader here changes and a slow
    edition never delays the daemon. An off-consent host composes nothing; if it
    opts in later, the provider's off-loop rebuild composes lazily. Best-effort:
    a failure costs telemetry, never the daemon.
    """
    try:
        from kiro_crew.metrics import provider as metrics_provider

        # Before the first build, so every resource this daemon exports carries
        # kirocrew.process.role=gatewayd and its kirocrew.process.* gauges can be
        # told apart from the main process's without a join.
        metrics_provider.mark_gatewayd_process()
        metrics_provider.use_telemetry_provider(_provider_before_composition)
        recorder = metrics_provider.get_recorder()
        if recorder.enabled:
            threading.Thread(
                target=_compose_and_apply, name="gatewayd-telemetry-compose", daemon=True
            ).start()
        else:
            metrics_provider.use_telemetry_provider(_compose_telemetry_provider)
    except Exception:
        logger.warning("gatewayd telemetry setup failed; metrics disabled", exc_info=True)
