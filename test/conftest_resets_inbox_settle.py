"""The Smart notification inbox's settle tasks start empty in every test."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _reset_inbox_settle_tasks(_floor_monkeypatch):
    """The tasks that settle answered notes are module state: each test starts with an
    empty set, and a task one leaves behind is cancelled before the next begins."""
    from kiro_crew.dashboard import inbox_settle

    pending: set = set()
    _floor_monkeypatch.setattr(inbox_settle, "_pending", pending)
    yield
    for task in list(pending):
        task.cancel()
    pending.clear()
