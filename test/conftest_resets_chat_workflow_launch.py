"""Per-test reset of how a session start reads a chat's "Use workflows" pick.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_workflow_launch_picks(_floor_monkeypatch):
    """Start every test with no reader of the chats' own "Use workflows" picks installed.

    ``launch_setting._OWN_PICKS`` holds the dashboard state it was made for, and tests
    reuse chat ids, so one left behind would send a later test's session the pick of
    another test's chat. Only reset when the module is loaded, so the floor imports nothing.
    """
    module = sys.modules.get("kiro_crew.kas_workflows.launch_setting")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_OWN_PICKS", None)
