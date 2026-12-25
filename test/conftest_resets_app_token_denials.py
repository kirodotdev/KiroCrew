"""Per-test resets of process-global ``kiro_crew.dashboard.app_token_denials`` state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_app_token_refusal_streaks():
    """Start and end every test with an empty table of repeated app token refusals.

    ``app_token_denials`` keys ``_streaks`` on the app name for the process's life, so
    a test that refuses app ``foo`` would make the next test's first refusal of ``foo``
    on the same worker a counted refusal instead of its row. Its
    ``_reset`` also cancels the flush timer in ``_flush_handle`` and forgets
    ``_flush_loop``, the loop that timer runs on. The reset runs again at teardown, so
    a test leaves no counts and no reference to its event loop on the worker. The
    module is looked up again at teardown, so a test that first imports it is reset
    too. A test that never imported the module pays one dict lookup each time.
    """

    def clear():
        denials = sys.modules.get("kiro_crew.dashboard.app_token_denials")
        if denials is not None:
            denials._reset()

    clear()
    try:
        yield
    finally:
        clear()
