"""Per-test resets of what a runner chat's Kiro Crew keeps for its process.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

import pytest


@pytest.fixture(autouse=True)
def _reset_runner_crew_state():
    """No hosted conversation, dashboard callback or attached runtime outlives its test.

    Only loaded modules are read: a test that never loads one has nothing to leave.
    """

    def clear():
        for name, attribute, empty in (
            ("hosted_sessions", "HOSTED", {}),
            ("runner_engine", "_ATTACHED", {}),
            ("runner_crew", "_about", None),
            ("runner_crew", "_serving", None),
            ("runner_crew", "_keeps", None),
            ("runner_crew", "_rules", None),
            ("runner_crew", "_on_approvals", None),
        ):
            module = sys.modules.get("kiro_crew.connected_servers." + name)
            if module is None:
                continue
            if isinstance(empty, dict):
                getattr(module, attribute).clear()
            else:
                setattr(module, attribute, empty)

    clear()
    try:
        yield
    finally:
        clear()
