"""Per-test reset of the background pools and the listing flights.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_background_pools():
    """Start and end each test with no sweep or reclaim pool and no listing flight.

    ``background_pools`` builds its two pools on first use and keeps them, and
    ``history_listing_async`` keeps one running and one queued flight per log. A test that
    builds a pool would otherwise hand it to the next test on the worker, and a flight a
    test left would make the next one join it. The modules are looked up, not imported, so
    a run that never used them pays nothing.
    """

    def reset() -> None:
        pools = sys.modules.get("kiro_crew.background_pools")
        if pools is not None:
            pools._shutdown_background_pools()
        flights = sys.modules.get("kiro_crew.history_listing_async")
        if flights is not None:
            flights._running.clear()
            flights._queued.clear()

    reset()
    try:
        yield
    finally:
        reset()
