"""What every test is told about the memory of the machine it runs on.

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


@per_test_guard
def _machine_is_not_small(_floor_monkeypatch):
    """Start every test on a machine that is not small (``embeddings_settings.small_memory_host``).

    A CI runner has 16 GB and a workstation has more, so what the real machine answers
    would decide whether the embedding model rests early and whether the agent's browser
    starts with the gateway. A test of a small machine empties the cached answer and sets
    ``platform_compat.host_total_mib`` itself with ``monkeypatch``.
    """
    from kiro_crew import embeddings_settings

    _floor_monkeypatch.setattr(embeddings_settings, "_small_host_cache", [False])
