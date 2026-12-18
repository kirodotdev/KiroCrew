"""Per-test reset of the agents streaming cron turns note for the spawn gate.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_cron_turn_agents():
    """Start each test with no cron turn's agent noted.

    ``cron_turn_agents._AGENTS`` maps a cron session key to the agent its streaming
    turn is judged as, process-wide. Tests reuse keys, so a note one test left would
    judge the next test's spawn under that key by the wrong profile.
    """

    def clear():
        module = sys.modules.get("kiro_crew.cron_turn_agents")
        if module is not None:
            module._AGENTS.clear()

    clear()
    try:
        yield
    finally:
        clear()
