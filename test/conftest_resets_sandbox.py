"""Per-test resets of process-global ``kiro_crew`` sandbox probe and hooks-seal state.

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
def _no_rejected_hooks_dir_already_warned(_floor_monkeypatch):
    """No test inherits the rejected ``agent.kiro_hooks_dir`` warnings an earlier one gave.

    The per-turn hooks reader warns once per setting and reason per process, so a set an
    earlier test filled would swallow the warning a later test on the worker expects.
    """
    # Only a module some test already loaded holds a filled set; a fresh import starts
    # empty, so the floor does not load the hooks module for every test.
    kiro_hooks = sys.modules.get("kiro_crew.agent_materialization.kiro_hooks")
    if kiro_hooks is not None:
        _floor_monkeypatch.setattr(
            kiro_hooks, "_WARNED_REJECTED_KIRO_HOOKS_DIRS", set(), raising=False
        )
