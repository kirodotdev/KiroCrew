"""Per-test reset of the channel auto-title counts in ``kiro_crew.messaging.auto_title``.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_channel_title_skips():
    """Start and end each test with no channel exchange counted as unnamed.

    ``auto_title._unnamed`` counts, per session key, the exchanges that gave a
    conversation no name. The count alone decides which exchange gets the next naming
    turn; the claim is released every time. Channel tests share a handful of session
    keys, so a count one test left would put a later test's exchange in a gap.
    """

    def clear():
        module = sys.modules.get("kiro_crew.messaging.auto_title")
        if module is not None:
            module._unnamed.clear()

    clear()
    try:
        yield
    finally:
        clear()
