"""No MCP App origins warning an earlier test gave silences the next one."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_mcp_app_origins_warning(_floor_monkeypatch):
    """``kiro_crew.mcp_app_origins._warned_unreadable`` makes the unreadable-store
    warning a once-per-process line, so a test that met an unreadable store would
    leave the next test on the worker unable to see that warning: every test starts
    with it ungiven."""
    origins = sys.modules.get("kiro_crew.mcp_app_origins")
    if origins is not None:
        _floor_monkeypatch.setattr(origins, "_warned_unreadable", False)
