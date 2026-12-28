"""Per-test reset of the ``agent`` field warnings ``config.sections_agent_fields`` logs once.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_agent_field_warnings():
    """Start each test with no ``agent`` field coercion warning already logged.

    ``config.sections_agent_fields._WARNED_AGENT_FIELDS`` holds the warnings logged
    since the last disk read, so one test's entry would silence a later test's WARNING
    when no disk read comes between them.
    Only when already imported, and read with ``getattr`` so a tree without the set
    still runs its tests.
    """
    fields = sys.modules.get("kiro_crew.config.sections_agent_fields")
    warned = getattr(fields, "_WARNED_AGENT_FIELDS", None)
    if warned is not None:
        warned.clear()
    yield
