"""Per-test reset of the file diff engine's table of running diffs.

``kiro_crew.dashboard.file_diff.engine._jobs`` joins a request to a job already
running for the same file, base, view and identity, so a job one test left in the
table would answer another test's request.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

_ENGINE = "kiro_crew.dashboard.file_diff.engine"


@per_test_guard
def _isolate_file_diff_jobs(_floor_monkeypatch):
    """Give each test its own table of running file diffs.

    Read from ``sys.modules`` so a test that never imports the engine pays nothing.
    """
    engine = sys.modules.get(_ENGINE)
    if engine is None:
        return
    _floor_monkeypatch.setattr(engine, "_jobs", {})
    _floor_monkeypatch.setattr(engine, "_slots", {})
