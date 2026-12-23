"""Per-test resets of the cached credit reading and its refresh state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def _clear_session_usage() -> None:
    usage = sys.modules.get("kiro_crew.dashboard.handlers.sessions_parts.usage_refresh")
    if usage is not None:
        usage._usage_cache = {}
        usage._usage_cache_ts = 0.0
        usage._usage_cache_vault_fp = ""
        usage._usage_cache_user_id = None
        usage._vault_signin_marker = None
        usage._usage_fetching = False
        usage._usage_scrape_failures = 0
        usage._usage_scrape_backoff_until = 0.0


@per_test_guard
def _forget_session_usage():
    """Give every test no cached credit reading, no running refresh and no scrape back-off.

    ``sessions_parts.usage_refresh`` keeps the last reading, whose it was, the vault
    sign-in marker, the running flag and the back-off for the life of the process, so a
    test's reading or a parked scrape would answer a later test on the same worker.
    Cleared before and after, looked up each time: a test can be the first to import the
    module.
    """
    _clear_session_usage()
    yield
    _clear_session_usage()
