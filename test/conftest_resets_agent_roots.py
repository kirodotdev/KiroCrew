"""Per-test isolation of the agent roots spawn tracking records in memory."""

from __future__ import annotations

from conftest_guards import per_test_guard


@per_test_guard
def _no_recorded_agent_roots(_floor_monkeypatch):
    """No test inherits the agent roots an earlier test's spawn tracking recorded.

    ``session_pid_tracking._AGENT_ROOTS`` holds every root ``_track_session_pid``
    saw, and the Windows owner-token check walks those roots, so a synthetic root
    left by one test would change another test's admission.
    """
    from kiro_crew import session_pid_tracking

    _floor_monkeypatch.setattr(session_pid_tracking, "_AGENT_ROOTS", {})
