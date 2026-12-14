"""Per-test resets of process-global ``kiro_crew.acp.chat_runtime_sharing`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_isolated_people_warning(_floor_monkeypatch):
    """Start every test with the unreadable-Shared-Crew-switch warning not yet given.

    ``isolates_people`` warns once per process when it isolates people because that
    switch could not be read, so a test that drives it would otherwise silence it for
    every later test on the same worker. Set only when the module is already imported.
    """
    module = sys.modules.get("kiro_crew.acp.chat_runtime_sharing_fabric")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_isolate_warned", False)
