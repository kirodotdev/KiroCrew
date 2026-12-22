"""Per-test reset of the cron pool width ``kiro_crew.executors`` keeps."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _reset_cron_worker_width():
    """Restore the configured cron pool width before and after every test."""

    def reset():
        executors = sys.modules.get("kiro_crew.executors")
        if executors is not None:
            from kiro_crew.config.service_sections import CRON_MAX_WORKERS_DEFAULT

            executors._cron_workers = CRON_MAX_WORKERS_DEFAULT

    reset()
    try:
        yield
    finally:
        reset()
