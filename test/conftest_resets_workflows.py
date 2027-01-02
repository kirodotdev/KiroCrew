"""Per-test resets of process-global ``kiro_crew.workflows`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_workflow_steps(_floor_monkeypatch):
    """Start every test with no workflow step placed on a KAS process and no step transcript.

    ``shared_nodes._placed`` counts the steps on each chat's process for the
    per-parent cap, ``_closing`` holds the places of cancelled opens still in
    flight, and ``_teardowns`` the tasks that end them, which are bound to the
    loop of the test that made them. Any of them left by one test would count
    against, or be awaited by, a later test on the same worker.
    ``step_transcripts._table`` holds every live call's transcript a test's run
    streamed, keyed by run and call id, and ``_let_go`` the keys of those the table
    let go, so one left by one test would answer a later test's read of the same
    ids. ``workflow_start_ask._PARKED`` holds the starts waiting on an approval
    prompt, each with a task bound to the loop of the test that parked it, so one
    left by one test would answer a later test's collect of the same id. Each module
    is only reset when it is loaded, so the floor imports nothing.
    """
    shared_nodes = sys.modules.get("kiro_crew.workflows.shared_nodes")
    if shared_nodes is not None:
        _floor_monkeypatch.setattr(shared_nodes, "_placed", {})
        _floor_monkeypatch.setattr(shared_nodes, "_origins", {})
        _floor_monkeypatch.setattr(shared_nodes, "_closing", set())
        _floor_monkeypatch.setattr(shared_nodes, "_teardowns", set())
    step_transcripts = sys.modules.get("kiro_crew.workflows.step_transcripts")
    if step_transcripts is not None:
        _floor_monkeypatch.setattr(step_transcripts, "_table", type(step_transcripts._table)())
        _floor_monkeypatch.setattr(step_transcripts, "_let_go", type(step_transcripts._let_go)())
    start_ask = sys.modules.get("kiro_crew.dashboard.handlers.workflow_start_ask")
    if start_ask is not None:
        _floor_monkeypatch.setattr(start_ask, "_PARKED", {})
