"""Per-test reset of the organization sign-in row (``kiro_crew.connections.mint_kas_idp``).

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _isolate_org_sign_in_row(_floor_monkeypatch):
    """Give each test an empty organization sign-in row and no unsettled writes.

    The row is the gateway's one sign-in, so a row a test left ``waiting`` or
    ``signed_in`` would answer for the next test's start. Only an imported module
    holds one, so a run that never imports it pays nothing.
    """
    module = sys.modules.get("kiro_crew.connections.mint_kas_idp")
    if module is None:
        return
    _floor_monkeypatch.setattr(module, "_row", {})
    _floor_monkeypatch.setattr(module, "_unsettled", set())
    _floor_monkeypatch.setattr(module, "_draining", 0)
    _floor_monkeypatch.setattr(module, "_releases", set())
    _floor_monkeypatch.setattr(module, "_release_tasks", set())
