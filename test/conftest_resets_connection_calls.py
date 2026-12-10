"""Per-test reset of the state ``apps/connection_calls`` and ``apps/connection_mcp`` keep.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def _clear() -> None:
    mcp = sys.modules.get("kiro_crew.apps.connection_mcp")
    if mcp is not None:
        mcp._tools_cache.clear()
        mcp._closing.clear()
    calls = sys.modules.get("kiro_crew.apps.connection_calls")
    if calls is not None:
        calls._in_flight.clear()


@per_test_guard
def _forget_connection_call_state():
    """Give every test no Connection tool list and no in-flight count from an earlier one.

    ``connection_mcp._tools_cache`` keeps each Connection's ``tools/list`` answer for five
    minutes, keyed by slug alone, so a later test on the worker would validate against a
    schema its own fake server never served. ``connection_calls._in_flight`` counts each
    app's running calls, so a count a test left would refuse the next test's calls.
    ``connection_mcp._closing`` holds the background session ``DELETE`` tasks, which
    belong to the test's own event loop. Cleared before and after, so a test that never
    imported the modules pays two dict lookups.
    """
    _clear()
    yield
    _clear()
