"""Per-test reset of the Windows command-line-unread warn-once set."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_command_line_unread_warnings():
    """Clear the Windows command-line-unread warn-once set before and after each test.

    ``process_command_line_log._LOGGED`` holds the pids this process logged once per
    reason, and ``_SUPPRESSED`` how many reads past each reason's cap went unlogged, so one
    test's entry would silence a later test's line. A test that never imported the
    module pays one dict lookup.
    """

    def clear():
        log = sys.modules.get("kiro_crew.process_command_line_log")
        if log is not None:
            log._LOGGED.clear()
            log._SUPPRESSED.clear()

    clear()
    try:
        yield
    finally:
        clear()
