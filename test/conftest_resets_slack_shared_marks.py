"""Per-test resets of process-global ``kiro_crew.slack.turn_requester`` marks.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_shared_session_marks(_floor_monkeypatch):
    """Give every test its own set of sessions a Slack shared user drives.

    ``slack.turn_requester`` never evicts a mark (a missing one reads as the owner's),
    so a mark one test routes would leave its session refused in later tests of the
    worker. Unloaded per test, so each test reads the record from its own pinned
    data home (empty unless it writes one). Read through ``sys.modules``: a test that
    never loads the module has no mark to leave; ``raising=False`` keeps a tree
    without the record (prove.py's reverted run) working.
    """
    mod = sys.modules.get("kiro_crew.slack.turn_requester")
    if mod is not None:
        for name, fresh in (
            ("_shared_sessions", None),
            ("_pending_marks", set()),
            ("_session_senders", {}),
            ("_marks_write_due", False),
            ("_marks_warned", False),
            ("_marks_write_warned", False),
            ("_last_marks_write", None),
        ):
            _floor_monkeypatch.setattr(mod, name, fresh, raising=False)


@per_test_guard
def _reset_reported_trust_problems():
    """Forget which ``slack.shared_access`` trust problems the config builder logged.

    ``_build_shared_access`` logs each problem once per process, so a test that
    builds a bad section would silence the same error in every later test.
    """
    from kiro_crew.config.section_builders import reset_reported_trust_problems

    reset_reported_trust_problems()
    yield
    reset_reported_trust_problems()
