"""Per-test floors for the skill catalog: its cold-start wait and the catalog loader
of ``agent_sdk.named_skill_allows``.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard

from kiro_crew.testing.wait import default_timeout


@per_test_guard
def _patient_cold_skill_catalog(_floor_monkeypatch):
    """Let a fresh ``SkillsLoader``'s first enumeration wait for its walk.

    A live turn waits at most ``_COLD_CATALOG_WAIT_SECS`` for the background walk of a
    root with no listed catalog, then serves ``[]`` and marks the scope ``"building"``.
    A test is not a live turn: on a loaded host the walk outlasts that budget, a
    positive assertion reads an empty catalog, and a negative one passes for the
    trivial reason. The floor lifts the budget to a lost-run bound, which only a wedged
    walk reaches. It is patched through the ``kiro_crew.skills`` facade, which the
    catalog reads it from and which mirrors the write into ``skills_discovery``. A test
    of the cold-start budget sets its own value with ``monkeypatch``, which wins.
    """
    import kiro_crew.skills as skills

    _floor_monkeypatch.setattr(skills, "_COLD_CATALOG_WAIT_SECS", default_timeout())


@per_test_guard
def _forget_named_allows_catalog_loader():
    """Start and end each test with no loader in ``named_skill_allows._catalog_loader``.

    ``agent_sdk.named_skill_allows`` keeps one ``SkillsLoader`` for the process. A
    loader reads the skills folder of the data home it was built under, so a loader
    that one test leaves reads that test's data home in the next test. The floor
    closes the loader with the other loaders a test opens. This fixture drops the
    reference to it.
    """

    def forget():
        module = sys.modules.get("kiro_crew.agent_sdk.named_skill_allows")
        if module is not None:
            module._catalog_loader = None

    forget()
    try:
        yield
    finally:
        forget()
