"""Per-test resets of each chat's "Use workflows" pick, in ``kas_workflows.launch_setting``.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_workflow_launch_picks(_floor_monkeypatch):
    """Start every test with no chat's own "Use workflows" pick held in memory.

    ``launch_setting._CHAT_PICKS`` keeps each chat's pick by chat id for the process,
    and tests reuse chat ids, so a pick one test made would be the value a later test's
    chat with the same id shows and sends to its first session. Only reset when the
    module is loaded, so the floor imports nothing.
    """
    module = sys.modules.get("kiro_crew.kas_workflows.launch_setting")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_CHAT_PICKS", {})
