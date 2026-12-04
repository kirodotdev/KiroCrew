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
def _no_user_site_created_in_the_real_home(_floor_monkeypatch):
    """Building a live sandbox plan never creates the user site-packages in the real HOME.

    ``sandbox_tiers._ensure_enabled_user_site`` creates the interpreter's user site when
    it is enabled (a non-venv interpreter, as on CI), and ``site`` caches that path
    from the real HOME at interpreter start. It is pinned to a no-op here, patched
    through the facade so every module holding the name sees it; the real function
    stays reachable as ``__wrapped__`` for the test that exercises it under a tmp path.
    It also drops any ``gateway-site`` entry a test's ``ensure_data_home`` appended to
    ``sys.path``, so the path does not grow with deleted temp directories.
    """
    from kiro_crew import sandbox, sandbox_tiers

    real = sandbox_tiers._ensure_enabled_user_site

    def _noop() -> None:
        return None

    _noop.__wrapped__ = real  # type: ignore[attr-defined]
    _floor_monkeypatch.setattr(sandbox, "_ensure_enabled_user_site", _noop)
    before = set(sys.path)
    try:
        yield
    finally:
        sys.path[:] = [p for p in sys.path if p in before or "gateway-site" not in p]


#: The argument-less resolvers in ``sandbox_tiers`` that cache a value read from
#: ``HOME``, the data home or the interpreter's site directories.
_HOST_RESOLVER_CACHES = (
    "_resolved_startup_surface_targets",
    "_resolved_site_package_dir_targets",
    "_resolved_gateway_site_targets",
)


@per_test_guard
def _forget_sandbox_host_resolvers():
    """Empty the ``sandbox_tiers`` host-path resolver caches around each test.

    Each resolver is an ``lru_cache`` with no arguments, so the first test on a
    worker would otherwise fix its value (that test's ``HOME`` and data home) for
    every later test on the same worker.
    """

    def clear():
        module = sys.modules.get("kiro_crew.sandbox_tiers")
        if module is None:
            return
        for name in _HOST_RESOLVER_CACHES:
            cached = getattr(module, name, None)
            if callable(getattr(cached, "cache_clear", None)):
                cached.cache_clear()

    clear()
    try:
        yield
    finally:
        clear()
