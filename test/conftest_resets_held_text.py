"""Per-test reset of ``channel_host.held_text``'s process-wide registry.

Part of ``test/conftest.py``, which imports and re-binds it so pytest registers it as the
suite conftest's own. Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_held_texts():
    """Start each test with no held-text store registered and no loss already told.

    ``channel_host.held_text`` keeps the registered stores, the kinds that hand their
    rows over themselves and the references already told ``lost``, process-wide; a
    test's store or fixed reference would otherwise reach the next test.
    """

    def clear():
        module = sys.modules.get("kiro_crew.channel_host.held_text")
        if module is not None:
            module._STORES.clear()
            module._SELF.clear()
            module._TOLD.clear()

    clear()
    try:
        yield
    finally:
        clear()
