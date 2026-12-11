"""Per-test resets of process-global dev-fleet fleet cache state.

Part of ``test/conftest.py``, which imports and re-binds these names so pytest registers
each fixture as the suite conftest's own; see the import block there. Plain module,
never collected.
"""

from __future__ import annotations

import sys

from conftest_guards import per_test_guard


@per_test_guard
def _fresh_dev_fleet_inflight_begun(_floor_monkeypatch):
    """Start every test with dev-fleet's in-flight fleet build not yet begun.

    ``fleet_state._fleet_build`` sets ``_FLEET_INFLIGHT_BEGUN`` on its first step,
    and a ``fresh=1`` read that finds it set waits for a newer build. A test that
    drives a build would otherwise leave it set for the next test on the worker.
    Read from ``sys.modules`` so a test that never imports dev-fleet pays nothing.
    """
    fleet_state = sys.modules.get("kiro_crew.apps.builtins.dev_fleet.fleet_state")
    if fleet_state is not None:
        _floor_monkeypatch.setattr(fleet_state, "_FLEET_INFLIGHT_BEGUN", False)


@per_test_guard
def _fresh_dev_fleet_grant_card():
    """Start every test with no Dev Fleet grant card open and no owner's no remembered.

    ``grant_card`` keeps the one open card's task and a person's no in module state
    for the gateway's life; left set, the next test on the worker would find no card
    raised. Read from ``sys.modules`` so a test that never imports dev-fleet pays
    nothing. A task left unfinished is cancelled before it is dropped.
    """
    grant_card = sys.modules.get("kiro_crew.apps.builtins.dev_fleet.grant_card")
    if grant_card is not None:
        grant_card.reset()
    yield
    grant_card = sys.modules.get("kiro_crew.apps.builtins.dev_fleet.grant_card")
    if grant_card is not None:
        grant_card.reset()
