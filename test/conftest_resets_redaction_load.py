"""Per-test reset of the credential detectors' loaded flag.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _cold_redaction_load():
    """Start each test before the first detector load (``compat._LOADED`` False).

    ``redaction_structured.compat._load`` skips its load once a load succeeded, so a
    test on a worker an earlier test warmed would never drive the first load.
    """

    def clear():
        module = sys.modules.get("kiro_crew.security.redaction_structured.compat")
        if module is not None:
            module._LOADED = False

    clear()
    try:
        yield
    finally:
        clear()
