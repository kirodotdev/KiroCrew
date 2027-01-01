"""Per-test reset of ``kiro_crew.security.bundled_audit_vet``'s kept allows.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_kept_bundled_audit_allows(_floor_monkeypatch):
    """``_KEPT_ALLOWS`` is keyed on a test's home, deny list and context, so a kept
    allow would answer a later test's judgement: every test starts with none. Reset
    only when the module is already imported."""
    vet = sys.modules.get("kiro_crew.security.bundled_audit_vet")
    if vet is not None:
        _floor_monkeypatch.setattr(vet, "_KEPT_ALLOWS", type(vet._KEPT_ALLOWS)())
