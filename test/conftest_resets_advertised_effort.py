"""Per-test reset of ``kiro_crew.advertised_effort_cache``'s in-memory record.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _isolate_advertised_effort_cache():
    """Start every test with an empty remembered-effort record.

    ``advertised_effort_cache`` keeps its record in module state, so a test that
    drives a live Antigravity session through ``harness_effort`` would otherwise
    leave levels that a later test's draft answers from. Cleared in place, only
    when the module is already imported.
    """

    def clear():
        module = sys.modules.get("kiro_crew.advertised_effort_cache")
        levels = getattr(module, "_LEVELS", None)
        if levels is not None:
            levels.clear()

    clear()
    try:
        yield
    finally:
        clear()
