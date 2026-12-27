"""Per-test reset of the channel settings pool's build in ``kiro_crew.executors``.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_channel_settings_build():
    """Start and end each test with no build of the channel settings pool on record.

    ``executors._channel_settings_build`` keeps the latest build, so a test that ends
    while one is held would make the next test's first read wait for it.
    """

    def clear():
        module = sys.modules.get("kiro_crew.executors")
        if module is not None:
            module._channel_settings_build = None

    clear()
    try:
        yield
    finally:
        clear()
