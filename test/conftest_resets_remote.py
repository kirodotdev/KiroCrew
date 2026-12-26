"""Per-test resets of the remote session environments' process-global state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest
registers each fixture as the suite conftest's own (as ``conftest_resets`` is).
Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_session_resetter():
    """Give every test no gateway session reset registered before it.

    ``session_environment._session_resetter`` holds the gateway's
    ``SessionManager.reset_after_turns`` once a gateway boots. A test that booted
    one would otherwise hand a later test's lost-workspace retire a session
    manager that test never made. Cleared before and after.
    """
    module = sys.modules.get("kiro_crew.session_environment")
    if module is not None:
        getattr(module, "_session_resetter", []).clear()
    yield
    module = sys.modules.get("kiro_crew.session_environment")
    if module is not None:
        getattr(module, "_session_resetter", []).clear()
