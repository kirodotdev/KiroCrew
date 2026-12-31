"""Per-test reset of Slack role-file warnings and notice attempts.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_slack_role_file_warnings(_floor_monkeypatch):
    """Let every test log its own record warnings and attempt the owner's notice.

    ``slack.people`` logs that warning once per record until the record reads again,
    and the record names are the same in every test's data home, so a test that left
    one unreadable would silence the next test's warning. The records themselves are
    read from the test's own pinned data home on every call and need no reset. Read
    through ``sys.modules``: a test that never loads the module has nothing to leave.
    """
    mod = sys.modules.get("kiro_crew.slack.people")
    if mod is not None:
        _floor_monkeypatch.setattr(mod, "_warned", set(), raising=False)

    def clear_notice_attempts():
        mod = sys.modules.get("kiro_crew.slack.roles_notice")
        if mod is not None:
            mod._tried.clear()

    clear_notice_attempts()
    try:
        yield
    finally:
        clear_notice_attempts()
