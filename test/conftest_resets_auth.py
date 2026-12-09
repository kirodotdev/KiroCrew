"""Per-test resets of process-global ``kiro_crew.auth`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_refresh_refusals():
    """Start and end every test with no refresh refusal remembered in this process.

    ``store._REFUSED_IN_PROCESS`` is keyed on the vault folder, and a passing test's
    ``tmp_path`` is handed again to the next test of the same name on the worker, so
    a refusal one test recorded would refuse the next test's refresh unasked.
    """

    def clear():
        module = sys.modules.get("kiro_crew.auth.store")
        if module is not None:
            with module._REFUSED_LOCK:
                module._REFUSED_IN_PROCESS.clear()

    clear()
    try:
        yield
    finally:
        clear()
