"""Per-test reset of the ``tasks.db`` journal choices ``kiro_crew.taskq`` keeps per file.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_taskq_journal_choices():
    """Start each test with no ``tasks.db`` journal mode chosen.

    ``kiro_crew.taskq._JOURNAL_CHOICES`` holds, per file path, the mode the openers in
    the process agreed on, so a later test whose ``tmp_path`` reuses that path would open
    in an earlier test's mode. Only when already imported, and read with ``getattr`` so a
    tree without the map still runs its tests.
    """
    taskq = sys.modules.get("kiro_crew.taskq")
    choices = getattr(taskq, "_JOURNAL_CHOICES", None)
    if choices is not None:
        choices.clear()
    yield
