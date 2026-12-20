"""Per-test reset of the process-local state a background job's Slack wake keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_slack_wake_state_carried(_floor_monkeypatch):
    """No test inherits Slack wake state (read via ``sys.modules``, never imported here)."""
    background_tasks = sys.modules.get("kiro_crew.agent_sdk.background_tasks")
    if background_tasks is not None:
        _floor_monkeypatch.setattr(background_tasks, "_SLACK_BINDINGS", {})
    wake_turns = sys.modules.get("kiro_crew.slack.wake_turns")
    if wake_turns is not None:
        for name in ("_RUNNERS", "_WAKES", "_PAUSED", "_HANDOFF", "_WATCHED", "_CAP_NOTICE_OWED"):
            _floor_monkeypatch.setattr(wake_turns, name, type(getattr(wake_turns, name))())
