"""Per-test reset of the App names ``kiro_crew.dashboard.crew_api_app_chat_labels`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_app_chat_labels():
    """Start each test with no App name kept (``_NAMES``) and no grant read in flight
    (``_READING``): they hold what an earlier test's data home said."""

    def clear():
        module = sys.modules.get("kiro_crew.dashboard.crew_api_app_chat_labels")
        forget = getattr(module, "forget_all", None)
        if forget is not None:
            forget()

    clear()
    try:
        yield
    finally:
        clear()
