"""Per-test resets of the cached session-health verdict.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def _clear_session_health() -> None:
    health = sys.modules.get("kiro_crew.dashboard.handlers.sessions_parts.health")
    if health is not None:
        health._health_cache = {}
        health._health_cache_ts = 0.0
    # The Bot health route's own monitor remembers when each chat's turn last moved.
    bots = sys.modules.get("kiro_crew.dashboard.crew_api_owner_bot_health")
    if bots is not None:
        bots._MONITOR._progress.clear()


@per_test_guard
def _forget_session_health():
    """Give every test no cached session-health verdict.

    ``sessions_parts.health`` keeps the last verdict in ``_health_cache`` for
    ``_HEALTH_REFRESH_SECS``, whoever asked, so a test that asks within that time of
    an earlier test on the same worker would read that test's sessions. The Bot health
    monitor keeps each turn's last progress by chat key, which tests share. Cleared before
    and after, looked up each time: a test can be the first to import the module.
    """
    _clear_session_health()
    yield
    _clear_session_health()
