"""Per-test state of the agent-memory total the memory lines are a percentage of.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

from conftest_guards import per_test_guard


@per_test_guard
def _agent_memory_total_unreadable(_floor_monkeypatch):
    """Start every test with the agent-memory total unreadable, so memory lines are the GB floors.

    At their shipped defaults the tight and critical lines are a percentage of the
    memory agents can use (``resource_status.resolve_memory_lines``). Read from the
    real machine, the same config would give 4 / 2 GB on a 16 GB runner and more on
    a big one. A test of the percentage sets the total itself with ``monkeypatch``
    or passes ``total_gb``.
    """
    from kiro_crew import resource_status

    _floor_monkeypatch.setattr(resource_status, "_read_agent_total_gb", lambda: -1.0)
