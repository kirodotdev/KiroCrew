"""Per-test state of the warn-once sets two readers keep.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_reader_warn_once_sets():
    """Clear the refused ``.kiroignore`` and missing machine-token warn-once sets.

    ``knowledge.kiroignore._REFUSAL_REPORTED`` and
    ``agent_sdk.kas_machine._MISSING_TOKEN_LOGGED`` hold the paths this process
    logged once, so one test's entry would silence a later test's WARNING.
    """

    def clear():
        for module_name, name in (
            ("kiro_crew.knowledge.kiroignore", "_REFUSAL_REPORTED"),
            ("kiro_crew.agent_sdk.kas_machine", "_MISSING_TOKEN_LOGGED"),
        ):
            warned = getattr(sys.modules.get(module_name), name, None)
            if warned is not None:
                warned.clear()

    clear()
    try:
        yield
    finally:
        clear()
