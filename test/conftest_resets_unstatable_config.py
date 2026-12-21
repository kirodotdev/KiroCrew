"""Per-test reset of the unstat-able config file warnings ``config.unstatable`` logs once.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_unstatable_config_warnings():
    """Clear the unstat-able config file warn-once set before and after each test.

    ``config.unstatable._warned`` holds the (path, errno) pairs this process logged
    once, so one test's entry would silence a later test's WARNING. Only when already
    imported, and read with ``getattr`` so a tree without the set still runs its tests.
    """

    def clear():
        unstatable = sys.modules.get("kiro_crew.config.unstatable")
        warned = getattr(unstatable, "_warned", None)
        if warned is not None:
            warned.clear()

    clear()
    try:
        yield
    finally:
        clear()
