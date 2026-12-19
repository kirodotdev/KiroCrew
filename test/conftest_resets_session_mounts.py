"""Per-test reset of the session workspaces ``kiro_crew.session_mounts`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_session_workspaces():
    """No session runs in a workspace an earlier test bound (``session_mounts._BOUND``).

    The registry lives for the process, and the launch, token auth, the provider
    factory and chat sharing all read it, so a binding left behind would confine a
    later test's session. Cleared before and after each test.
    """

    def clear():
        bound = getattr(sys.modules.get("kiro_crew.session_mounts"), "_BOUND", None)
        if bound is not None:
            bound.clear()

    clear()
    try:
        yield
    finally:
        clear()
