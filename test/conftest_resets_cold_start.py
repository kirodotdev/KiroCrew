"""Per-test reset of the main-width cold-start permits ``cold_start_sizing`` keeps.

Part of ``test/conftest.py``, which imports and re-binds the name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_unshared_cold_start_permits():
    """Start each test with no main-width cold-start semaphore sized by an earlier one.

    ``cold_start_sizing._UNSHARED`` keeps, per ``_start_sem``, the second semaphore a
    start off the sharing backend holds, sized from the config at its first such
    start; a semaphore a test keeps alive would hand the next test that width.
    """

    def clear():
        module = sys.modules.get("kiro_crew.cold_start_sizing")
        if module is not None:
            module._UNSHARED.clear()

    clear()
    try:
        yield
    finally:
        clear()
