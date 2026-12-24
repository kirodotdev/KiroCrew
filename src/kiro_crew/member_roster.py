"""Which crews the roster on disk holds, by the slug each one derives."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def roster_slugs() -> tuple[dict[str, str], bool] | None:
    """``({slug: crew name}, complete)`` for every crew in the config ON DISK NOW.

    The base of ``crew_removal._member_slug_is_claimed``, and of the start-up refresh sweep
    (``page_refresh.sync_all``): the ROSTER decides which Bots exist. ``None`` when
    the roster cannot be read as a whole (a load that raises, or the whole-config
    degradation marker, under which the load returns defaults and reads empty).
    *complete* is ``False`` when a crew's own identity did not resolve: it is left out
    of the map, so a caller deciding about every slug at once treats the map as
    unsure. Blocking IO.
    """
    from kiro_crew import members as members_mod
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.resolution import DEGRADED_WHOLE_CONFIG

    try:
        cfg = KiroCrewConfig.load()
    except Exception:
        logger.warning("crew roster: the config cannot be read", exc_info=True)
        return None
    if DEGRADED_WHOLE_CONFIG in cfg.degraded_sections:
        logger.warning("crew roster: the config is not readable as a whole")
        return None
    out: dict[str, str] = {}
    complete = True
    for candidate in cfg.agents:
        try:
            out[members_mod.member_slug(candidate, cfg)] = candidate
        except Exception:
            # A crew whose persisted identity will not resolve derives no valid
            # slug, so it cannot be the owner of a given one; but a caller deciding
            # about every slug cannot tell which one it would have claimed.
            complete = False
    return out, complete
