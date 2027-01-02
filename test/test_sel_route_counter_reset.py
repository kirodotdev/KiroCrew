"""The per-test reset clears every piece of module state the `_sel` route keeps.

``_writes_in_flight`` is a counter rebound through ``global``; a test that ends with a write
still pending leaves it above zero, and the next route test on the same worker would start
with those writes counted against the burst limit.
"""

from __future__ import annotations

from conftest_resets_sel_client import _settle_and_forget_sel_route_clients

import kiro_crew.apps.sel_routes as routes_module


def test_the_reset_clears_the_in_flight_write_count(monkeypatch) -> None:
    monkeypatch.setattr(routes_module, "_writes_in_flight", 7)
    _settle_and_forget_sel_route_clients()
    assert routes_module._writes_in_flight == 0
