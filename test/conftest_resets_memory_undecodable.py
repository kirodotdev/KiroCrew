"""Per-test reset of the memory UTF-8 probe's kept verdicts.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_memory_utf8_verdicts():
    """Start every test with no verdict an earlier scan kept.

    ``memory_undecodable._verdict_cache`` keeps each memory file's verdict with its
    ``lstat`` signature, so a test that scanned a folder would answer a later test's
    file of the same path and signature without reading it.
    """
    probe = sys.modules.get("kiro_crew.memory_undecodable")
    cache = getattr(probe, "_verdict_cache", None)
    if cache is not None:
        cache.clear()
