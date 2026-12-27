"""No webhook inbox an earlier test started reaches the next one."""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _no_running_webhook_inbox(_floor_monkeypatch):
    """``kiro_crew.dashboard.webhook_inbox._running`` names a store under the test that
    started it, and the send route writes to it: every test starts with none."""
    inbox = sys.modules.get("kiro_crew.dashboard.webhook_inbox")
    if inbox is not None:
        _floor_monkeypatch.setattr(inbox, "_running", None)
