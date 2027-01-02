"""Per-test reset of what the readers of the agent specs remember.

Part of ``test/conftest.py``, which imports and re-binds this name so pytest registers
the fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _forget_declared_agent_names():
    """Start each test with no agent spec file's declared name and no judged agent list.

    ``agent_spec_names._NAMES`` rules a file out by the name its path, inode, size and
    timestamps were last read to declare. A test that freezes the clock or sets a file's
    timestamps back could otherwise meet an entry an earlier test left for the same path.
    ``crew_api_models._LAST`` is compared with the texts and rules it was made of, not
    with the detector a test puts in the place of the real one. Only when already
    imported, and read with ``getattr`` so a tree without them still runs its tests.
    """
    names = getattr(sys.modules.get("kiro_crew.agent_spec_names"), "_NAMES", None)
    if names is not None:
        names.clear()
    models = sys.modules.get("kiro_crew.dashboard.crew_api_models")
    if getattr(models, "_LAST", None) is not None:
        models._LAST = None
    yield
