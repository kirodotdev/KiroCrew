"""Per-test resets of process-global pod host sign-in state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


def _clear_pod_host_lend_cache() -> None:
    module = sys.modules.get("kiro_crew.pod_host_sign_in")
    if module is not None:
        module._ready_until = 0.0
        module._refused_until = 0.0
        module._refusal = ""
        module._lent_identity = ""


@per_test_guard
def _reset_pod_host_lend_cache():
    """Start and end each test with no pod host lend or refusal cached.

    ``kiro_crew.pod_host_sign_in`` answers ``ready()`` from its last lend and
    repeats its last refusal for a short time, in module-level state keyed by
    nothing but the clock, so one test's lend or refusal would answer the next
    test's. Read from ``sys.modules`` so a test that never imports it pays nothing.
    """
    _clear_pod_host_lend_cache()
    yield
    _clear_pod_host_lend_cache()
