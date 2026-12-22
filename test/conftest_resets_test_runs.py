"""Per-test guards for ``kiro_crew.session_pid_test_runs``, the sweep of leftover test runs.

``conftest.py`` imports these by name, which is what makes pytest run them.
"""

from __future__ import annotations

from conftest_guards import per_test_guard


@per_test_guard
def _no_first_look_for_leftover_test_runs(_floor_monkeypatch):
    """A real ``SessionManager`` must not look for leftover test runs on this host.

    The cleanup loop starts with that look: a real process-table scan on ``mc-maint``,
    which ``close_all()`` cannot stop, so it would end inside a later test. A test of the
    look hands the loop its own finder.
    """
    from kiro_crew.session_parts import sweeps

    _floor_monkeypatch.setattr(sweeps, "find_leftover_test_runs", lambda *a, **kw: [])


@per_test_guard
def _forget_ended_spawn_instances():
    """An agent one test ended must not let a later test's run skip the age floor."""
    from kiro_crew.session_pid_test_runs import _ended_spawn_instances

    _ended_spawn_instances.clear()
    yield
    _ended_spawn_instances.clear()
