"""Per-test reset of the spec hash matches ``kiro_crew.hook_event_governance`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_kept_rehash_matches(_floor_monkeypatch):
    """``_REHASH_MATCH_MEMO`` keeps an agents folder entry's proven match by its real path
    and metadata, so a match one test kept could answer a later test that reuses the
    path: every test starts with none. Reset only when the module is already imported."""
    module = sys.modules.get("kiro_crew.hook_event_governance")
    if module is not None:
        # ``raising=False``: prove.py runs these tests against the base's module too.
        _floor_monkeypatch.setattr(module, "_REHASH_MATCH_MEMO", set(), raising=False)
