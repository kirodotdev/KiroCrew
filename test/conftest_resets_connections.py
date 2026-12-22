"""Per-test reset of the Connections tenants memo.

``kiro_crew.connections.tenants._cache`` keeps the last parsed
``connections.tenants`` map. It is keyed by the file's path and stat, so it cannot
answer for another home, but the floor starts every test without it all the same.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

from conftest_guards import per_test_guard


@per_test_guard
def _no_connection_tenants_memo(_floor_monkeypatch):
    """Each test reads ``connections.tenants`` from its own ``config.json``."""
    from kiro_crew.connections import tenants

    _floor_monkeypatch.setattr(tenants, "_cache", None)
    _floor_monkeypatch.setattr(tenants, "_saved", {})
