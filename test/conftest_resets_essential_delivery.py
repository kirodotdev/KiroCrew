"""Per-test reset of the receipts ``essential_delivery`` keeps across providers.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_retained_essential_receipts():
    """Start and end each test with no conversation's receipts kept.

    ``essential_delivery._RETAINED`` keeps, per (session key, native session id),
    what a conversation acknowledged, so a later provider resuming it adopts them.
    One test's entry would otherwise let a later test on the same worker strip a
    block its conversation never received. Only when already imported.
    """
    delivery = sys.modules.get("kiro_crew.essential_delivery")
    if delivery is not None:
        delivery.reset_retained_for_tests()
    yield
    delivery = sys.modules.get("kiro_crew.essential_delivery")
    if delivery is not None:
        delivery.reset_retained_for_tests()
