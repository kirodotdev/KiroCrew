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
    without asking the issuer.
    """

    def clear():
        # Only when a test already loaded the module: one loaded later starts clear.
        store = sys.modules.get("kiro_crew.auth.store")
        if store is not None:
            with store._REFUSED_LOCK:
                store._REFUSED_IN_PROCESS.clear()

    clear()
    try:
        yield
    finally:
        clear()
