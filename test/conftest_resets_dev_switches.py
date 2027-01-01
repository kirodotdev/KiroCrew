"""No start values an earlier test's gateway recorded reach the next test."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_recorded_dev_switches(_floor_monkeypatch):
    """``kiro_crew.dashboard.dev_switches_at_start._at_start`` holds the values the last
    orchestrator built in this process started with, and ``/api/status`` reports them:
    every test starts with none recorded."""
    module = sys.modules.get("kiro_crew.dashboard.dev_switches_at_start")
    if module is not None:
        _floor_monkeypatch.setattr(module, "_at_start", None)
    # And the start facts of ``channel_servers.watches_on_events`` read beside them.
    watches = sys.modules.get("kiro_crew.dashboard.watches_on_events")
    if watches is not None:
        _floor_monkeypatch.setattr(watches, "_facts", None)
        _floor_monkeypatch.setattr(watches, "_gateway", None)
        # Each test is its own process start: its way back has not run yet.
        _floor_monkeypatch.setattr(watches, "_ran", {})
