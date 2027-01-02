"""Per-test restore of the interpreter's switch interval.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _keep_the_switch_interval():
    """A test that drives the gateway's start sets the interval of this worker, which would
    then change how the threads of every later test share the interpreter lock."""
    before = sys.getswitchinterval()
    yield
    if sys.getswitchinterval() != before:
        sys.setswitchinterval(before)
