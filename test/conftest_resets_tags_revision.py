"""Per-test reset of the process-global tag revision epoch.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_unsaved_tags_revision_epoch():
    """Forget that a test could not save the tag revision epoch.

    ``state_parts.slot_sidebar`` claims one epoch for the life of a process. When the file
    cannot be written it keeps ``-1`` instead, and every later revision is a random id with
    no order. A test whose save fails, on purpose or because the file was held for a moment,
    would leave that to every later test of its worker. A claimed epoch stays: it orders
    revisions for any test, and a claim costs a synced write.
    """
    try:
        yield
    finally:
        sidebar = sys.modules.get("kiro_crew.dashboard.state_parts.slot_sidebar")
        if (
            sidebar is not None
            and sidebar._TAGS_REVISION_EPOCH == sidebar._TAGS_REVISION_EPOCH_UNPERSISTED
        ):
            sidebar._TAGS_REVISION_EPOCH = None
