"""Per-test reset of the channel sessions marked as running a non-owner's turn.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_owner_grants_withheld_turns():
    """Start each test with no session marked by ``owner_grants.withheld_turn``.

    ``messaging.owner_grants._withheld_turns`` counts, process-wide, the turns whose
    sender a channel denies the owner's grants. A test that abandons such a turn
    mid-run would leave its session marked for the next test.
    """

    def clear():
        module = sys.modules.get("kiro_crew.messaging.owner_grants")
        if module is not None:
            module._withheld_turns.clear()

    clear()
    try:
        yield
    finally:
        clear()
