"""Per-test reset of the ``agent.sandbox`` tier ``configured_sandbox_mode`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_kept_sandbox_tier(_floor_monkeypatch):
    """Start every test with no ``agent.sandbox`` tier kept, as a fresh process does.

    ``sandbox_tiers.configured_sandbox_mode`` keeps the tier it last read from config
    files that all parsed, and raises a later answer to it while a file does not
    parse. A tier an earlier test on the same worker read would otherwise raise this
    test's answer. Read with ``getattr`` so a tree without the record still runs.
    """
    module = sys.modules.get("kiro_crew.sandbox_tiers")
    if getattr(module, "_SANDBOX_MODE_KEPT", None) is not None:
        _floor_monkeypatch.setattr(module, "_SANDBOX_MODE_KEPT", {})
