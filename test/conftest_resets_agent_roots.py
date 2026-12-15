"""Per-test isolation of the agent roots and agent job the gateway keeps in memory."""

from __future__ import annotations

import uuid

from conftest_guards import per_test_guard


@per_test_guard
def _no_recorded_agent_roots(_floor_monkeypatch):
    """No test inherits the agent roots or agent job an earlier test recorded.

    ``session_pid_tracking._AGENT_ROOTS`` holds every root ``_track_session_pid``
    saw, and the Windows owner-token check walks those roots, so a synthetic root
    left by one test would change another test's admission.
    """
    from kiro_crew import session_pid_tracking, windows_agent_job

    _floor_monkeypatch.setattr(session_pid_tracking, "_AGENT_ROOTS", {})
    # A Windows test that joined a real process to the agent job must not make
    # every later test's peer read as an agent.
    _floor_monkeypatch.setattr(windows_agent_job, "_JOB", [])
    # The job is named per user, so a test on a Windows machine must not open
    # (or add test processes to) the job of a gateway running there.
    prefix = f"Local\\KiroCrewAgentJobTest-{uuid.uuid4().hex}-"
    _floor_monkeypatch.setattr(windows_agent_job, "_JOB_NAME_PREFIX", prefix)
    # Spawn tests drive ``finish_suspended_spawn`` and the cron spawn with
    # synthetic pids, which no real job accepts; joining is pinned to succeed. A
    # test of the job itself puts ``REAL_JOIN`` back.
    if not REAL_JOIN:
        REAL_JOIN.append(windows_agent_job.join)
    _floor_monkeypatch.setattr(windows_agent_job, "join", lambda pid: True)


#: The unpinned ``windows_agent_job.join``, kept the first time the guard runs.
REAL_JOIN: list = []
