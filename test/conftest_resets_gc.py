"""Per-test guard that keeps a gateway boot from changing this worker's garbage collector.

Split from ``conftest_resets.py`` for the file cap. Part of ``test/conftest.py``, which
imports and re-binds these names so pytest registers each fixture as the suite
conftest's own; see the import block there. Plain module, never collected.
"""

from __future__ import annotations

from conftest_guards import per_test_guard


@per_test_guard
def _no_boot_heap_freeze(_floor_monkeypatch):
    """A test that drives the gateway's ``run()`` must not freeze or retune this worker's GC.

    ``run()`` calls ``gc.freeze()`` once its socket is bound, which moves every
    object the worker holds into the permanent generation for the rest of the
    process: cyclic garbage alive at that moment is never collected, in whichever
    test runs next. A test of the freeze itself patches the same name inside its
    body (``TestRunFreezesBootHeap``) and so overrides this.

    The GC tuning (``kiro_crew.gc_tuning``) is on by default and would raise this worker's
    gen-2 threshold for every later test; a test of the tuning sets the switch itself.
    """
    import gc

    from kiro_crew import gc_tuning

    _floor_monkeypatch.setattr(gc, "freeze", lambda: None)
    _floor_monkeypatch.setenv(gc_tuning.SWITCH_ENV, "0")
