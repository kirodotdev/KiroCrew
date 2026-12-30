"""Per-test end of the lesson embed jobs ``lesson_embed_after`` runs.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _end_lesson_embed_jobs():
    """End each test with no lesson embed job running and the scheduler open.

    ``vector_memory_runtime.lesson_embed_after`` keeps one thread and a job per
    store process-wide. A job left running would embed into the next test's view
    of a store, and a gateway stop in one test would refuse the next one's jobs.
    """
    try:
        yield
    finally:
        module = sys.modules.get("kiro_crew.vector_memory_runtime.lesson_embed_after")
        if module is not None:
            module.stop(wait=True)
            module.resume()
