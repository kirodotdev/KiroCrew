"""Per-test reset of the Slack post record's once-a-day state.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@per_test_guard
def _fresh_slack_sent_log_state(_floor_monkeypatch):
    """Let every test's data home get its own retention sweep and full-file warning,
    and write every row a test queued before its data home goes.

    ``slack.sent_log`` sweeps once per UTC day per process (``_swept_on``) and warns
    once per full day-file (``_full_reported``). Each test pins its own data home, so
    a sweep an earlier test on the same worker ran would skip this test's home, and a
    full file it reported would silence this test's warning. Read through
    ``sys.modules``: a test that never loads the module has nothing to leave.
    """
    mod = sys.modules.get("kiro_crew.slack.sent_log")
    if mod is not None:
        _floor_monkeypatch.setattr(mod, "_swept_on", None, raising=False)
        _floor_monkeypatch.setattr(mod, "_full_reported", set(), raising=False)
    yield
    # Rows a test queued are written before its data home is restored. Waited on by
    # the pending count, not a job queued behind them: the first post's row is
    # submitted only once the off-loop build has started the writer.
    mod = sys.modules.get("kiro_crew.slack.sent_log")
    if mod is not None:
        drained = mod.drain_for_shutdown(timeout=FALLBACK_TIMEOUT_SECS)
        assert drained, "a queued Slack post row was never written"
