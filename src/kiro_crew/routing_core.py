"""Which mode each part of the event-routing core runs in (``routing.core``).

Every part on the core (the event sources on the Event Router, the per-watch
controller, the shared delivery path and the shared clock) asks :func:`mode` with
its own name from ``config.service_sections.ROUTING_PARTS``. The answer is
``off`` (today's code), ``shadow`` (today's code acts; the core runs alongside
and only records) or ``on``. A part listed in ``routing.fallback`` answers
``off`` whatever ``routing.core`` says. Anything unreadable answers ``off``, so
a broken config keeps today's code.
"""

from __future__ import annotations

from kiro_crew.config.service_sections import ROUTING_MODES, RoutingConfig


def routing_of(cfg: object) -> RoutingConfig | None:
    """*cfg*'s ``routing`` section, or ``None`` when it has none."""
    routing = getattr(cfg, "routing", None)
    return routing if isinstance(routing, RoutingConfig) else None


def mode(part: str, cfg: object = None) -> str:
    """The mode *part* runs in under *cfg* (the live config when ``None``).

    A process with no config watcher (the stdio MCP servers) reads the config file,
    so its tool list and write wrappers see the mode the gateway runs in.
    """
    try:
        if cfg is None:
            from kiro_crew.config import live

            cfg = live.snapshot()
            if cfg is None:
                from kiro_crew.config.loader import KiroCrewConfig

                cfg = KiroCrewConfig.load()
        routing = routing_of(cfg)
        answer = routing.mode(part) if routing is not None else "off"
    except Exception:
        return "off"
    return answer if answer in ROUTING_MODES else "off"


def gateway_mode(gateway: object, part: str) -> str:
    """The mode *part* runs in for *gateway*: the live config, else its own ``_cfg``.

    Never raises: anything unreadable is ``off``.
    """
    try:
        from kiro_crew.config import live

        cfg = live.snapshot() or getattr(gateway, "_cfg", None)
    except Exception:
        return "off"
    return mode(part, cfg)
