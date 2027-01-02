"""Per-test floor for the kept list answers of the dashboard.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def forget_prepared_answers() -> None:
    """Drop every kept answer and every parsed file, so the next request builds."""
    if module := sys.modules.get("kiro_crew.dashboard.prepared_view"):
        for view in list(module._VIEWS):
            view._kept.clear()
    if module := sys.modules.get("kiro_crew.dashboard.parsed_files"):
        for files in list(module._MADE):
            with files._lock:
                files._kept.clear()
                files._held = 0


@per_test_guard
def _forget_prepared_views():
    """No answer an earlier test's build made (``dashboard.prepared_view._VIEWS``), and no
    parsed file (``dashboard.parsed_files._MADE``).

    A kept answer is keyed by the ``id`` of its owner, the home folder and the query, so a
    later test over a same-named temp tree could be given it while its facts still hold.
    """
    forget_prepared_answers()
    try:
        yield
    finally:
        forget_prepared_answers()
