"""Per-test reset of the V1 cosine scorer's once-per-process vecdot check.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

_SEMANTIC = "kiro_crew.vector_memory_runtime.semantic"


@per_test_guard
def _forget_vecdot_check():
    """Every test scores its first cosine chunk with the vecdot check unrun.

    ``semantic._chunk_dots`` checks ``np.vecdot`` against the per-row dot once per
    process and keeps the answer in ``_vecdot_exact``. Left set, a later test on
    the worker would skip the check, or keep a fallback an earlier test forced.
    The module is looked up in ``sys.modules`` so a test that never loads memory
    ranking does not import it here.
    """

    def forget() -> None:
        semantic = sys.modules.get(_SEMANTIC)
        if semantic is not None:
            semantic._vecdot_exact = None

    forget()
    try:
        yield
    finally:
        forget()
