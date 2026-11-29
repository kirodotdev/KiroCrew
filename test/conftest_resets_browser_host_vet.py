"""Per-test reset of ``kiro_crew.browser_harness.host_vet``'s resolver and answer cache.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_browser_host_lookups(_floor_monkeypatch):
    """Answer the browser gate's host-name lookups as "did not resolve", per test.

    ``host_vet`` resolves every public host name the browser route opens, so a route
    test on ``https://example.com/`` would ask a real DNS server. Unresolved keeps the
    gate as it is without the lookup; a test of the lookup sets ``host_vet.resolve``
    itself. The answer cache starts empty in each test. Rebound only when the module
    is already imported.
    """
    vet = sys.modules.get("kiro_crew.browser_harness.host_vet")
    if vet is not None:

        async def _unresolved(host: str):
            raise OSError(f"no DNS in tests: {host}")

        _floor_monkeypatch.setattr(vet, "resolve", _unresolved)
        _floor_monkeypatch.setattr(vet, "_cache", {})
    yield
