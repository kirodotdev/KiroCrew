"""Per-test reset of ``kiro_crew.security.deny_gate_memory``'s kept allows.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_kept_deny_gate_allows(_floor_monkeypatch):
    """A kept allow answers the same command without judging it, so it would hide what a
    later test patched in the gate: every test starts with none. Reset only when the module
    is already imported."""
    memory = sys.modules.get("kiro_crew.security.deny_gate_memory")
    if memory is not None:
        _floor_monkeypatch.setattr(memory, "_KEPT", type(memory._KEPT)())
