"""Per-test reset of the start models ``kiro_crew.llm_helpers_parts.background_turns`` keeps.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_lite_start_models():
    """Start and end each test with no ``_consolidate`` provider's start model kept.

    ``background_turns._lite_start_models`` keeps the session generation and model of
    the last session started on the key. Each test's manager counts generations from
    the start again, so without this a later test's session could match an earlier
    test's entry and be compared with that test's model.
    """

    def clear():
        module = sys.modules.get("kiro_crew.llm_helpers_parts.background_turns")
        # Absent while prove.py runs these tests with the production hunks reverted.
        starts = getattr(module, "_lite_start_models", None)
        if starts is not None:
            starts.clear()

    clear()
    try:
        yield
    finally:
        clear()
