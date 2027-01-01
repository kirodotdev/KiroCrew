"""Per-test reset of the sessions that follow their chat's title (``kiro_crew.session_names``).

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_title_followers():
    """Start and end each test with no session to tell of a stored title.

    ``session_names._FOLLOWERS`` holds the running sessions weakly, so one that a test
    leaves in a reference cycle stays until the next collection, and a later test that
    stores a title under the same key would rename it.
    """

    def clear():
        module = sys.modules.get("kiro_crew.session_names")
        if module is not None:
            module._FOLLOWERS.clear()

    clear()
    try:
        yield
    finally:
        clear()
