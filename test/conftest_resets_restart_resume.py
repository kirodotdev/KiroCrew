"""Per-test reset of the build the restart-resume records name.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_running_build():
    """Start each test with no build read.

    ``dashboard.restart_resume.running_build`` reads the build once per process and
    keeps it, so a test that patches the version or the checkout would otherwise get
    the build an earlier test read.
    """

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.restart_resume")
        if module is not None:
            module._running_build = None

    clear()
    try:
        yield
    finally:
        clear()
