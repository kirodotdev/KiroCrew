"""Per-test resets of what ``kiro_crew.taskq`` keeps per ``tasks.db`` file across tests.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
the fixtures as the suite conftest's own; see the import block there. Plain module,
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


@per_test_guard
def _forget_open_task_stores():
    """Start and end each test with no task store registered for the ``-wal`` check.

    ``kiro_crew.taskq.store_wal._OPEN`` holds every store that opened in the process. A
    store an earlier test never closed stays there until the collector runs, and once
    that test's ``tmp_path`` is gone a later test's check would reopen it there. Only
    when already imported, and read with ``getattr`` so a tree without the set still runs.
    """

    def forget() -> None:
        store_wal = sys.modules.get("kiro_crew.taskq.store_wal")
        if getattr(store_wal, "_OPEN", None) is not None:
            with store_wal._OPEN_LOCK:
                store_wal._OPEN.clear()

    forget()
    yield
    forget()
