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
    # The same for the wake inbox's webhook half (``channel_servers.webhook_wake_inbox``).
    wake = sys.modules.get("kiro_crew.dashboard.webhook_wake_inbox")
    if wake is not None:
        _floor_monkeypatch.setattr(wake, "_running", None)
        _floor_monkeypatch.setattr(wake, "_starting", False)
        _floor_monkeypatch.setattr(wake, "_failed", False)
        _floor_monkeypatch.setattr(wake, "_store", None)
        # A rewind's drop writes, by chat: a task of another test's loop.
        _floor_monkeypatch.setattr(wake, "_drop_writes", {})
