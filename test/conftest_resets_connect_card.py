"""Per-test isolation of the gateway-raised Connect card's records."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_connect_card_raise_records():
    """Start every test with no grant marked dead and no raise lock held.

    ``connect_card_raise._dead`` keeps the vault revision of a grant the Connection
    proxy refused, and ``_raise_locks`` keeps one ``asyncio.Lock`` per chat and
    provider. A dead mark one test left would make a later test's card read
    Reconnect, and a lock made on one test's event loop cannot be awaited on the
    next one's.
    """
    raised = sys.modules.get("kiro_crew.dashboard.connect_card_raise")
    if raised is not None:
        raised._dead.clear()
        raised._raise_locks.clear()
    yield
    raised = sys.modules.get("kiro_crew.dashboard.connect_card_raise")
    if raised is not None:
        raised._dead.clear()
        raised._raise_locks.clear()
