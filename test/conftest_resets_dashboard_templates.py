"""Per-test reset of the memo ``kiro_crew.dashboard_templates.catalog`` keeps of logged left-out fields.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_logged_left_out_templates():
    """Start each test with no template's left-out fields already logged.

    ``dashboard_templates.catalog._left_out_logged`` holds, per template directory, the
    left-out names this process logged, which would silence this test's line. Cleared
    in place before and after, when imported, read with ``getattr`` so a tree without
    it runs its tests.
    """

    def clear():
        catalog = sys.modules.get("kiro_crew.dashboard_templates.catalog")
        if (held := getattr(catalog, "_left_out_logged", None)) is not None:
            held.clear()

    clear()
    try:
        yield
    finally:
        clear()
