"""Per-test reset of the memory provider preview switch's process snapshot.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_memory_provider_preview_snapshot():
    """Give every test a fresh memory provider preview snapshot.

    ``memory_provider.preview`` reads its keystone once per process and keeps the
    answer, so a later test on the worker would see an earlier data home's choice.
    Reset before and after; a test that never imported the module pays a dict lookup.
    """
    _reset()
    yield
    _reset()


def _reset() -> None:
    preview = sys.modules.get("kiro_crew.memory_provider.preview")
    if preview is not None:
        preview.reset_for_tests()
