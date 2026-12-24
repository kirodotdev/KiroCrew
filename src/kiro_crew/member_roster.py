"""Which crews the roster on disk holds, by the slug each one derives."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def roster_slugs(*, this_read: bool = False) -> tuple[dict[str, list[str]], bool] | None:
    """``({slug: [crew names]}, complete)`` for every crew in the config ON DISK NOW.

    Every name a slug derives from is kept, in config order: two names can derive one
    slug, and both claim it.

    The base of ``crew_removal._member_slug_is_claimed``, and of the start-up refresh sweep
    (``page_refresh.sync_all``): the ROSTER decides which Bots exist. ``None`` when
    the roster cannot be read as a whole (a load that raises, or the whole-config
    degradation marker, under which the load returns defaults and reads empty).
    *complete* is ``False`` when a crew may be missing from the map: its own identity
    did not resolve, the loader repaired the ``agents`` section (dropping a row), or a
    config layer was unreadable or read as absent. A caller treats an incomplete map
    as unsure and removes nothing. Blocking IO.

    *this_read* judges the sections by this load's own markers
    (``_read_degraded_sections``), never the whole-config marker an earlier unreadable
    file leaves for the life of the process, so a repaired file is read again with no
    restart. A snapshot built by hand carries no such markers and is judged as without it.
    """
    from kiro_crew import members as members_mod
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

    try:
        cfg = KiroCrewConfig.load()
    except Exception:
        logger.warning("crew roster: the config cannot be read", exc_info=True)
        return None
    degraded = cfg.degraded_sections
    if this_read:
        read = getattr(cfg, "_read_degraded_sections", None)
        if isinstance(read, (set, frozenset)):
            degraded = frozenset(read)
    if DEGRADED_WHOLE_CONFIG in degraded:
        logger.warning("crew roster: the config is not readable as a whole")
        return None
    # A repaired ``agents`` section dropped a crew row, and an unreadable or linked
    # layer read as absent: either may have left a live crew out of the map.
    complete = not (
        "agents" in degraded
        or getattr(cfg, "_base_unreadable", False)
        or getattr(cfg, "_overlay_unreadable", False)
        or getattr(cfg, "_config_layer_unread", False)
    )
    out: dict[str, list[str]] = {}
    for candidate in cfg.agents:
        try:
            out.setdefault(members_mod.member_slug(candidate, cfg), []).append(candidate)
        except Exception:
            # A crew whose persisted identity will not resolve derives no valid
            # slug, so it cannot be the owner of a given one; but a caller deciding
            # about every slug cannot tell which one it would have claimed.
            complete = False
    return out, complete
