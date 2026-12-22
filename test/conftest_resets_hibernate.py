"""Per-test reset of the sessions an idle sweep hibernated.

Part of ``test/conftest.py``, which binds the fixture so pytest runs it for every test.
Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_hibernation_marks():
    """Drop the sessions a test's idle sweep hibernated (``session_hibernate._left_early``).

    A mark left by one test would put the "tools restarted" line into the first prompt a
    later test builds under the same key. Not imported here: off, nothing loads it.
    """
    yield
    hibernate = sys.modules.get("kiro_crew.session_hibernate")
    if hibernate is not None:
        hibernate._left_early.clear()
