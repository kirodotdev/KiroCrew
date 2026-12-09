"""Per-test resets of process-global ``kiro_crew.auth.store`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_refused_refresh_tokens():
    """Forget the refresh tokens this process saw the issuer refuse, around each test.

    ``auth.store._REFUSED_IN_PROCESS`` lives for the process and is keyed on the
    vault directory and slot, and ``ensure_fresh`` raises ``RefreshRejected`` with no
    issuer call for a token found there. pytest removes a passing test's ``tmp_path``
    (``tmp_path_retention_policy = failed``), so the next test of the same name gets
    the same path back; two such tests that save the same fixture token would share
    one refusal, and the later test's refresh would never reach its own fake issuer.
    Read from ``sys.modules`` so a test that never imports the store pays nothing.
    """

    def clear():
        store = sys.modules.get("kiro_crew.auth.store")
        refused = getattr(store, "_REFUSED_IN_PROCESS", None)
        if refused is not None:
            refused.clear()

    clear()
    try:
        yield
    finally:
        clear()
