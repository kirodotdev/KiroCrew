"""Main's idle sweep cases, run again with the runtime fabric on.

With the fabric on, ``SessionCleanup._expire_idle`` hands the sweep to
``idle_sweep_fabric.expire_idle``, a copy of main's sweep with hibernation added
(``test_idle_sweep_fabric_seam.py``). Every kill, lease, reap and re-check rule in
that copy is main's, so main's own cases must hold on it unchanged: each class
below is one of main's, collected here a second time under ``runtime_fabric_on``.
A rule the copy dropped or bent turns its case red here while main's stays green.
"""

from __future__ import annotations

import pytest
import test_session_harness_background_work as _harness
import test_session_terminated_reap as _reap

# Main's ``cfg`` for the terminated-owner cases (a timeout no case reaches).
cfg = _reap.cfg
# Main's process route for the harness cases (``usefixtures`` names it).
_proc_route = _harness._proc_route


@pytest.fixture(autouse=True)
def _fabric(runtime_fabric_on) -> None:
    """Every case here runs with the fabric on: the copy, not main's sweep."""
    return None


class TestTerminatedSessionIsReapedOn(_reap.TestTerminatedSessionIsReaped):
    pass


class TestLiveSessionsAreNeverReapedOn(_reap.TestLiveSessionsAreNeverReaped):
    pass


class TestResumeBoundaryOn(_reap.TestResumeBoundary):
    pass


class TestSubagentWorkOutlivingItsTabOn(_reap.TestSubagentWorkOutlivingItsTab):
    pass


class TestPendingInjectionIsSparedOn(_reap.TestPendingInjectionIsSpared):
    pass


class TestIdleSweepHonoursHarnessWorkOn(_harness.TestIdleSweepHonoursHarnessWork):
    pass


class TestExpiryPastTheHoldIsAnnouncedOn(_harness.TestExpiryPastTheHoldIsAnnounced):
    pass
