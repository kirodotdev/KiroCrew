"""Per-test resets of process-global ``kiro_crew`` sandbox probe state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

#: The argument-less resolvers in ``sandbox_startup_seals`` that cache a value read from
#: ``HOME``, the data home or the interpreter's site directories.
_HOST_RESOLVER_CACHES = ("_resolved_gateway_site_targets",)


@per_test_guard
def _forget_sandbox_state(_floor_monkeypatch):
    """Reset the process-global sandbox state a test could hand to a later one.

    * Why the last ``sandbox-exec`` probe failed: ``sandbox_probe._probe_sandbox_exec``
      keeps that reason in a module global for ``detect_backend`` to report, so a
      test that drives a failing probe would hand its reason to a later darwin
      ``detect_backend`` test on the same worker.
    * The ``sandbox_startup_seals`` host-path resolver caches: each is an ``lru_cache`` with
      no arguments, so the first test on a worker would otherwise fix its value
      (that test's ``HOME`` and data home) for every later test on the same worker.
    * ``gateway-site`` entries a test's ``ensure_data_home`` appended to ``sys.path``
      are dropped afterwards, so the path does not grow with deleted temp directories.
    """

    def clear():
        probe = sys.modules.get("kiro_crew.sandbox_probe")
        if probe is not None:
            probe._last_sandbox_exec_failure = None
        tiers = sys.modules.get("kiro_crew.sandbox_startup_seals")
        if tiers is None:
            return
        for name in _HOST_RESOLVER_CACHES:
            cached = getattr(tiers, name, None)
            if callable(getattr(cached, "cache_clear", None)):
                cached.cache_clear()

    before = set(sys.path)
    clear()
    try:
        yield
    finally:
        clear()
        sys.path[:] = [p for p in sys.path if p in before or "gateway-site" not in p]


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
