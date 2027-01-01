"""Per-test reset of the artifact store's creation-stamp marks and masked large bodies.

``kiro_crew.artifacts_writes._created_high_water`` keeps, per resolved artifact root,
the newest ``created_at`` a create stamped. Tests reuse roots and freeze or move the
clock, so a mark one test left would stamp another test's creates after it.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_artifact_creation_marks():
    """Start and end each test with no creation-stamp mark for any root.

    Read from ``sys.modules`` so a test that never imports the store pays nothing.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.artifacts_writes")
        getattr(module, "_created_high_water", {}).clear()

    clear()
    try:
        yield
    finally:
        clear()


@per_test_guard
def _forget_masked_artifact_bodies():
    """Start and end each test with no masked large body kept or in flight.

    ``kiro_crew.artifact_body_masking`` keeps masked text in ``_CACHE`` and the running
    passes in ``_IN_FLIGHT``; a test that stubs a pass must not read another test's text.
    Read from ``sys.modules`` so a test that never imports it pays nothing.
    """

    def clear() -> None:
        module = sys.modules.get("kiro_crew.artifact_body_masking")
        if module is not None:
            module._clear_for_tests()

    clear()
    try:
        yield
    finally:
        clear()
