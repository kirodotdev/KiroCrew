"""Per-test reset of the kiro-cli identity store reads ``kiro_prerequisite`` reuses.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def _clear_identity_store_reads() -> None:
    module = sys.modules.get("kiro_crew.kiro_prerequisite_identity")
    reads = getattr(module, "_store_reads", None)
    if reads is not None:
        with module._store_reads_lock:
            reads.clear()


@per_test_guard
def _forget_identity_store_reads():
    """Start and end every test with no identity store read kept for reuse.

    ``kiro_prerequisite_identity.store_identity_fingerprint`` reuses an answer per
    store path while the store's stat is unchanged. With
    ``tmp_path_retention_policy = failed`` a passing test's ``tmp_path`` is removed
    at teardown, so a parametrized sibling is handed the SAME path, and a store
    that is missing in both has the same stat: the earlier test's answer would
    answer the later one. Read from ``sys.modules`` so a test that never imports
    the module pays nothing.
    """
    _clear_identity_store_reads()
    yield
    _clear_identity_store_reads()
