"""Per-test reset of the once-per-process unknown-pid-age WARNING flag.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_pid_age_unknown_warning(_floor_monkeypatch):
    """Start every test with the unknown-pid-age line not yet given.

    ``_warn_pid_age_unknown_once`` logs once per process, so a test that reaches it
    would otherwise silence it for every later test on the same worker.
    """
    tracking = sys.modules.get("kiro_crew.session_pid_tracking")
    if tracking is not None:
        _floor_monkeypatch.setattr(tracking, "_pid_age_unknown_logged", False, raising=False)
