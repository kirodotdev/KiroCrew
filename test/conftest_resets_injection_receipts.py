"""Per-test reset of the injection receipts module's process state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_unreceipted_stamp_pacing():
    """Start each test with no store's unreceipted stamp attempt remembered.

    ``injection_receipts._UNRECEIPTED_LAST`` is keyed by store name only, while the
    stamp lands under whatever receipt directory a test points at. A stamp one test
    made would otherwise suppress the next test's stamp for the same store for ten
    minutes.
    """

    def clear():
        module = sys.modules.get("kiro_crew.injection_receipts")
        if module is not None:
            module._UNRECEIPTED_LAST.clear()

    clear()
    try:
        yield
    finally:
        clear()
