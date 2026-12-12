"""Per-test resets of process-global ``kiro_crew`` sandbox probe state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_sandbox_exec_failure():
    """Forget why the last ``sandbox-exec`` probe failed.

    ``sandbox_probe._probe_sandbox_exec`` keeps that reason in a module global for
    ``detect_backend`` to report, so a test that drives a failing probe would hand
    its reason to a later darwin ``detect_backend`` test on the same worker.
    """

    def clear():
        module = sys.modules.get("kiro_crew.sandbox_probe")
        if module is not None:
            module._last_sandbox_exec_failure = None

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_scope_stops():
    """Start each test with no scope stop held.

    ``runtime_liveness._SCOPE_STOPS`` holds the stop tasks a root's exit started. The
    scope ``OOMPolicy`` answer is pinned by :func:`_pin_scope_oom_policy_answer`.
    """

    def clear():
        liveness = sys.modules.get("kiro_crew.acp.runtime_liveness")
        if liveness is not None:
            liveness._SCOPE_STOPS.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_slice_memory_high_restore():
    """Start each test with no slice ``MemoryHigh`` restore logged yet.

    ``sandbox_slice._SLICE_MEMHIGH_RESTORED`` makes the sampler's second restore log
    at INFO; left set by an earlier test, a later one's first restore would too.
    """
    slice_module = sys.modules.get("kiro_crew.sandbox_slice")
    if slice_module is not None:
        slice_module._SLICE_MEMHIGH_RESTORED = False
    yield


@per_test_guard
def _forget_slice_reclaim_episode():
    """Start each test with no slice page-cache reclaim run or skip logged yet.

    ``sandbox_slice_reclaim._SLICE_RECLAIM_LAST_AT`` holds when the last reclaim ran,
    and the next one waits out the minimum interval from it, so a reclaim an earlier
    test drove would hold off a later one's first. ``_SLICE_RECLAIM_SKIP_LOGGED``
    logs each skip reason once per process, so a later test would miss its first log.
    """

    def clear():
        reclaim = sys.modules.get("kiro_crew.sandbox_slice_reclaim")
        if reclaim is not None:
            reclaim._SLICE_RECLAIM_LAST_AT = None
            reclaim._SLICE_RECLAIM_SKIP_LOGGED.clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _pin_scope_oom_policy_answer():
    """Start and end each test with the scope ``OOMPolicy=`` probe answered "no".

    The answer is process state the gateway fills once. Left unanswered (None), the
    next ``cgroup_scope_argv`` starts a thread that runs a real ``systemd-run``; left
    at another test's True, a later test's argv would carry a property it did not ask
    for. A test of the probe sets the value it needs with ``monkeypatch``.
    """
    import kiro_crew.sandbox as sb

    def pin():
        sb._SCOPE_OOM_POLICY_OK = False
        sb._SCOPE_OOM_POLICY_PROBED_AT = None

    pin()
    try:
        yield
    finally:
        pin()


@per_test_guard
def _hide_host_session_bus_from_plans():
    """Plan every test's sandbox as if this host had no session bus or user manager.

    The live plan host lists the real ``/run/user/<uid>`` endpoints it finds, and the
    tests that replay a plan's mounts against a model of the filesystem move each
    target aside, so a developer's real session bus socket would be renamed. The gh
    keyring hand-off would read the developer's real keyring the same way. A test of
    either calls the function it imported directly.
    """
    import kiro_crew.gh_keyring_handoff as gh_keyring_handoff
    import kiro_crew.sandbox_argv as sandbox_argv

    real_endpoints = sandbox_argv._session_service_endpoints
    real_keyring = gh_keyring_handoff._keyring_token
    sandbox_argv._session_service_endpoints = lambda uid, environ: ((), ())
    gh_keyring_handoff._keyring_token = lambda host, environ: ""
    try:
        yield
    finally:
        sandbox_argv._session_service_endpoints = real_endpoints
        gh_keyring_handoff._keyring_token = real_keyring
