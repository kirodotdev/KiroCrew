"""Per-test reset of the sign-ins that ``kiro_crew.duplex_nova`` keeps while a conversation is open.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_nova_sign_ins():
    """Start and end each test signed in nowhere, with no conversation open."""

    def clear() -> None:
        duplex_nova = sys.modules.get("kiro_crew.duplex_nova")
        if duplex_nova is not None:
            duplex_nova._SIGN_INS.clear()
            duplex_nova._TALKS.clear()

    clear()
    yield
    clear()
