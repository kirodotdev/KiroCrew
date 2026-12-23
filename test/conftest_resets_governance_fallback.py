"""Per-test resets of the state ``governance_profiles`` keeps between calls.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_declared_fallback_recorded_yet(_floor_monkeypatch):
    """Start each test with no declared-fallback substitution recorded.

    ``governance_profiles`` records each set of profile stems its declared fallback
    stands in for once per process, so a set one test's profiles left would keep a
    later test on the same worker from seeing its record. Patched only when the module
    is already imported.
    """
    module = sys.modules.get("kiro_crew.platform.governance_profiles")
    if module is not None:
        # ``raising=False``: prove.py runs these tests against the base's module too.
        _floor_monkeypatch.setattr(module, "_AUDITED_FALLBACK_STEMS", frozenset(), raising=False)


@per_test_guard
def _no_profile_listing_reused_yet(_floor_monkeypatch):
    """Start each test with no profiles-directory listing held for reuse.

    ``governance_profiles`` keeps the last listing of each profiles directory while
    the directory's stat is unchanged, so a listing one test took would otherwise be
    served to a later test on the same worker. Patched only when the module is
    already imported.
    """
    module = sys.modules.get("kiro_crew.platform.governance_profiles")
    if module is not None:
        # ``raising=False``: prove.py runs these tests against the base's module too.
        _floor_monkeypatch.setattr(module, "_LISTINGS", {}, raising=False)
        _floor_monkeypatch.setattr(module, "_LISTING_DIR_VERDICTS", {}, raising=False)
        _floor_monkeypatch.setattr(module, "_LISTING_PROBES", {}, raising=False)
