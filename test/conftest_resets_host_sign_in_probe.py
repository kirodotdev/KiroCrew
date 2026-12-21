"""Per-test reset of the host sign-in probe and its last answer.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_host_sign_in_probe():
    """No host sign-in probe running and no answer known (``kiro_crew.preflight``).

    A probe that an earlier test started finds its slot cleared and does not
    publish its answer into a later test.
    """

    def forget() -> None:
        module = sys.modules.get("kiro_crew.preflight")
        if module is not None:
            module._host_sign_in_probe = None
            module._host_sign_in_last = None

    forget()
    yield
    forget()
