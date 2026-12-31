"""Per-test isolation of what a first Connect is remembered by."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def _clear() -> None:
    module = sys.modules.get("kiro_crew.connections.connect_rollback")
    for table in ("_added", "_created", "_undone"):
        getattr(module, table, {}).clear()


@per_test_guard
def _forget_first_connects():
    """Start every test with no Connect on record.

    ``connect_rollback`` keeps, per provider, the entry a card's Connect wrote. One
    left by an earlier test would let a later test's refused sign-in remove an entry
    that test wrote itself.
    """
    _clear()
    yield
    _clear()
