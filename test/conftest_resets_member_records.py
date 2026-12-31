"""Per-test reset of the process-local state ``kiro_crew.member_records`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _isolate_member_records_seal(_floor_monkeypatch):
    member_records = sys.modules.get("kiro_crew.member_records")
    if member_records is None:
        return
    _floor_monkeypatch.setattr(member_records, "_sealed_homes", set(), raising=False)
    _floor_monkeypatch.setattr(member_records, "_stranded_checked", set(), raising=False)
