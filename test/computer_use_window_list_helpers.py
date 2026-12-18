"""Kiro Crew's own dashboard window, for the per-platform window listing tests."""

from __future__ import annotations

import pytest

from kiro_crew.computer_use import enable_state
from kiro_crew.computer_use.types import ComputerUseError, DriverResult

#: Tab titles of the dashboard: the default name, and a bot renamed "Atlas" in the
#: shapes the target policy recognises (a page label, the unread badge, Edge's tab
#: count, a right-to-left browser's direction marks).
DASHBOARD_TITLES = [
    "Kiro Crew - Google Chrome",
    "Settings — Atlas - Google Chrome",
    "(2) Atlas - Google Chrome",
    "Atlas and 2 more pages - Personal - Microsoft Edge",
    "\u202aSettings — Atlas\u202c - Google Chrome",
]


def route_through(monkeypatch: pytest.MonkeyPatch, fake, module) -> list:
    """Make the dispatcher resolve and list windows with *module*'s own code.

    Returns the list of apps ``list_windows`` was asked about, so a test can show the
    listing was never reached.
    """
    listed: list = []
    monkeypatch.setattr(enable_state, "dashboard_bot_name", lambda: "Atlas")
    monkeypatch.setattr(
        fake, "resolve_app", lambda query: DriverResult(ok=True, app=module.resolve_app(query))
    )

    def resolve_window(app, window_id):
        try:
            return DriverResult(ok=True, app=module.resolve_window(app, window_id))
        except ComputerUseError as exc:
            return DriverResult(ok=False, text=str(exc))

    monkeypatch.setattr(fake, "resolve_window", resolve_window)

    def list_windows(app):
        listed.append(app)
        return DriverResult(ok=True, windows=module.list_windows(app))

    monkeypatch.setattr(fake, "list_windows", list_windows)
    return listed
