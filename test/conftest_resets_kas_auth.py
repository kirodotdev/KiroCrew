"""Per-test resets of process-global ``kiro_crew.auth`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_refused_refresh_tokens():
    """Start and end every test with no refresh refusal remembered by this process.

    ``auth.store._REFUSED_IN_PROCESS`` is keyed on the store's ``kas`` directory and
    the identity kind. With ``tmp_path_retention_policy = failed`` a passing test's
    ``tmp_path`` is removed at teardown, so the next test with the same name prefix
    (a parametrized sibling) is handed the SAME path. A refusal a test recorded would
    then make a later test's ``ensure_fresh`` refuse the same fixture refresh token
    without asking the issuer. ``auth.store._RENEWAL_HOLDS`` is keyed the same way.
    """

    def clear():
        # Only when a test already loaded the module: one loaded later starts clear.
        store = sys.modules.get("kiro_crew.auth.store")
        if store is not None:
            with store._REFUSED_LOCK:
                store._REFUSED_IN_PROCESS.clear()
                getattr(store, "_RENEWAL_HOLDS", {}).clear()
        # ``auth.refresh._identity_locks`` is the per-identity lock registry refreshes
        # serialize on. Emptied so a lock a test left held, or stood in for, is not the
        # one a later test's refresh of the same identity waits on.
        refresh = sys.modules.get("kiro_crew.auth.refresh")
        if refresh is not None:
            refresh._identity_locks.clear()

    clear()
    try:
        yield
    finally:
        clear()
