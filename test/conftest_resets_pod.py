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
        module._refusal_blocked = False
        module._lent_identity = ""


def _forget_detached_pod_children() -> None:
    """Reap and forget the pods ``kiro_crew.pod.detached`` started in this process."""
    module = sys.modules.get("kiro_crew.pod.detached")
    if module is None:
        return
    for proc in list(module._CHILDREN.values()):
        proc.poll()
    module._CHILDREN.clear()
    module._warned_values.clear()


@per_test_guard
def _reset_detached_pod_children():
    """Start and end each test with no detached pod child or backend warning remembered.

    ``detached._CHILDREN`` keeps each child ``pod up`` started so a stop can reap it,
    so one test's child would read as this process's own in the next test.
    """
    _forget_detached_pod_children()
    yield
    _forget_detached_pod_children()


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
