"""Per-test reset of the personal app ids ``metrics.feature_usage`` keeps.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_personal_app_ids():
    """Start each test with personal app ids unwanted and none filled.

    ``metrics.feature_usage`` keeps whether the recorder labels personal apps, whether
    this process has ever done so, and the ``personal.<id>`` map it filled. A test that
    installs a recorder or refreshes the app ids would otherwise leave that state set
    for the next test on the worker. ``metrics.personal_app_ids`` keeps whether it has
    warned that its record was not written, which would silence the next test's warning.
    """

    def clear():
        module = sys.modules.get("kiro_crew.metrics.feature_usage")
        if module is not None:
            module._personal_ids_wanted = False
            module._personal_ids_ever_wanted = False
            module._personal_app_ids_filled = False
            module._personal_ids_decided = False
            module._personal_read_warned = False
            module._unread_app_ids = frozenset()
            module._personal_scan_failed = False
            module._personal_app_ids = {}
        record = sys.modules.get("kiro_crew.metrics.personal_app_ids")
        if record is not None:
            record._write_warned = False

    clear()
    try:
        yield
    finally:
        clear()
