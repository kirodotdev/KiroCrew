"""Per-test reset of the reads ``kiro_crew.git_coord_output`` holds past their call.

Split from ``conftest_resets`` for the file-line cap. Part of ``test/conftest.py``, which
imports and re-binds these names so pytest registers each fixture as the suite conftest's
own; see the import block there. Plain module, never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _drop_held_git_output_reads():
    """Start and end every test holding no read of a git child's output.

    ``read_until_exit`` keeps a read in ``_HELD_READS`` until the job holding the
    pipes closes them. A test that fails before its job ends leaves one there, on an
    event loop the pinned pytest-asyncio closes without cancelling it, so it never
    ends; the next test on the worker would count it, or wait for it. A read whose
    loop is still open is cancelled, which closes its pipes once that loop runs; one
    whose loop is closed can only be dropped.
    """

    def drop():
        module = sys.modules.get("kiro_crew.git_coord_output")
        held = getattr(module, "_HELD_READS", None)
        if not held:
            return
        for read in list(held):
            try:
                read.cancel()
            except RuntimeError:
                pass  # its loop is closed, so nothing can run what the cancel schedules
        held.clear()

    drop()
    try:
        yield
    finally:
        drop()
