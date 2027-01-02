"""The session search's scan window: how many of the newest sessions one window reads.

Kept apart from :mod:`kiro_crew.history_search`, which re-exports both readers.
"""

from __future__ import annotations

from kiro_crew.config.sections_defaults import DEFAULT_SEARCH_SCAN_WINDOW


def _facade_search_scan_window() -> int:
    """The scan limit in force for this search, read without an import cycle.

    The import happens only when a search runs. A test or an embedder that sets
    ``kiro_crew.history._SEARCH_SCAN_WINDOW`` after construction overrides the
    config; left at ``None``, the window is ``session.search_scan_window``.
    """
    from kiro_crew import history as history_facade

    override = history_facade._SEARCH_SCAN_WINDOW
    if override is not None:
        return override
    return configured_search_scan_window()


def configured_search_scan_window() -> int:
    """``session.search_scan_window`` as of now, or its default when unreadable.

    Read at each search, not at import, so a config change applies to the next
    search with no restart. The gateway's config watcher holds the current
    config, which costs an attribute read; a process without one (the MCP server)
    loads the file. A window is a bound on reads, not an authorization, so a
    config that cannot be read falls back to the default rather than failing
    the search.
    """
    from kiro_crew.config import live

    cfg = live.snapshot()
    if cfg is None:
        try:
            from kiro_crew.config.loader import KiroCrewConfig

            cfg = KiroCrewConfig.load()
        except Exception:
            return DEFAULT_SEARCH_SCAN_WINDOW
    value = getattr(getattr(cfg, "session", None), "search_scan_window", None)
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return DEFAULT_SEARCH_SCAN_WINDOW
